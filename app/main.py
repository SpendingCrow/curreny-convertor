import logging.config
import asyncio
from datetime import datetime, timedelta, timezone
from app.currency.service import upload_to_s3, update_currency_rates
from app.currency.models import CurrencyRate
from app.utils.database import async_session
from fastapi import FastAPI
from app.utils.logging_config import LOGGING_CONFIG
from app.currency.routes import router as currency_router
from app.history.routes import router as history_router
from app.news.routes import router as news_router
from app.news.service import latest_insight_date, run_generation_pass
from app.news.sql_function import ensure_installed as ensure_currency_function
from app.core.config import env_var
from app.services.slack_service import send_slack_alert
from app.utils.rate_limit import RateLimitMiddleware
from app.utils.schedule import (
    describe_slot,
    next_run_at,
    previous_run_at,
    seconds_until,
    weekday_name,
    zone_name,
)
from sqlalchemy import select
# Load the logging config
logging.config.dictConfig(LOGGING_CONFIG)
logger = logging.getLogger(__name__)

app = FastAPI(
    title="Currency Converter API",
    description="Provides pre-signed download URLs for the latest fiat and cryptocurrency exchange rates (150+ fiat currencies and top 50 cryptos, base USD). Rates are refreshed periodically from OpenExchangeRates and CoinMarketCap.",
    version="1.1.0",
)

app.add_middleware(RateLimitMiddleware)
app.include_router(currency_router)
app.include_router(history_router)
app.include_router(news_router)

@app.on_event("startup")
async def start_background_tasks():

    # Before anything reads rates: bring currency_change() up to the version
    # this code expects. A no-op when the database is already current, and it
    # never raises — see app/news/sql_function.py for why Alembic cannot do it.
    await ensure_currency_function()

    
    async def periodic_s3_upload():
        """First background task - S3 upload every minute"""
        await asyncio.sleep(5)  # Initial delay
        while True:
            try:
                await upload_to_s3()
                logger.info("✅ Background S3 upload completed")
            except Exception as e:
                logger.error(f"❌ S3 upload failed: {e}")
            await asyncio.sleep(env_var.WRITE_FILE_ON_S3)
    
    async def periodic_currency_update():
        """Second background task - Update currency rates every hour"""
        await asyncio.sleep(10)  # Initial delay (different from first task)
        while True:
            try:
                async with async_session() as db:
                    await update_currency_rates(db)
                logger.info("✅ Currency rates update completed")
            except Exception as e:
                logger.error(f"❌ Currency rates update failed: {e}")
            await asyncio.sleep(env_var.FETCH_API_DATA)  # Wait 1 hour
    
    async def periodic_rate_staleness_check():
        """Third background task - alert on Slack if rates are stale for 12h"""
        await asyncio.sleep(60)  # Initial delay
        while True:
            try:
                async with async_session() as db:
                    result = await db.execute(
                        select(CurrencyRate.created_at)
                        .order_by(CurrencyRate.created_at.desc())
                        .limit(1)
                    )
                    row = result.scalar_one_or_none()

                if row is None:
                    logger.warning("No currency rate row found in DB")
                    await send_slack_alert(
                        ":warning: *Currency Converter Alert*\n"
                        "No currency rate records found in the database."
                    )
                else:
                    last_updated = row if row.tzinfo else row.replace(tzinfo=timezone.utc)
                    age = datetime.now(timezone.utc) - last_updated
                    if age > timedelta(hours=12):
                        hours_ago = int(age.total_seconds() // 3600)
                        await send_slack_alert(
                            f":rotating_light: *Currency Converter Alert*\n"
                            f"Currency rates have *not been updated for {hours_ago} hours*.\n"
                            f"Last update: `{last_updated.strftime('%Y-%m-%d %H:%M UTC')}`"
                        )
                        logger.warning(f"Stale rate alert sent — last update {hours_ago}h ago")
                    else:
                        logger.info(f"Rate freshness OK — last update {int(age.total_seconds() // 60)}m ago")
            except Exception as e:
                logger.error(f"Rate staleness check failed: {e}")
            await asyncio.sleep(3600)  # Check every hour

    async def periodic_news_insights():
        """Fourth background task - generate currency news insights weekly.

        Weekly rather than daily: every card describes a NEWS_WINDOW_DAYS
        window, so a daily pass spent ~13 OpenAI calls re-explaining the same
        week. The slot is a fixed weekday and hour (NEWS_INSIGHT_WEEKDAY,
        NEWS_INSIGHT_HOUR) rather than a sleep interval, because an interval
        loop restarts its clock on every deploy and would soon drift onto an
        arbitrary day.

        The weekday and hour are wall-clock times in NEWS_INSIGHT_TIMEZONE
        (UTC by default), so a slot pinned to a market's local close keeps that
        local time through both daylight-saving changes; the UTC moment it
        resolves to moves by an hour instead. Everything the loop handles and
        logs is still UTC.

        Each currency is independent: one failure is logged and the rest carry
        on. Already-generated currencies are skipped, so a restart costs
        nothing.

        Set NEWS_INSIGHT_WEEKDAY=-1 to turn this off and drive generation purely
        from an external scheduler hitting POST /news-history/refresh.
        NEWS_INSIGHT_INTERVAL=0 is still honoured for the same purpose, so a
        deployment that already disabled the job stays disabled.
        """
        weekday = env_var.NEWS_INSIGHT_WEEKDAY
        hour = env_var.news_slot_hour
        tz = env_var.news_slot_timezone

        if weekday < 0 or env_var.NEWS_INSIGHT_INTERVAL == 0:
            logger.info(
                "⏭️  In-process news generation disabled "
                "(NEWS_INSIGHT_WEEKDAY=%s, NEWS_INSIGHT_INTERVAL=%s); "
                "expecting an external cron to call POST /news-history/refresh",
                weekday, env_var.NEWS_INSIGHT_INTERVAL,
            )
            return

        async def run_pass(reason: str) -> None:
            """One full pass over every subject, never raising into the loop."""
            try:
                if not env_var.OPENAI_API_KEY:
                    logger.warning(
                        "⏭️  OPENAI_API_KEY not set — skipping news insight generation"
                    )
                    return
                async with async_session() as db:
                    summary = await run_generation_pass(db)
                logger.info(f"✅ News insights generated ({reason}): {summary}")
            except Exception as e:
                logger.error(f"❌ News insight generation failed ({reason}): {e}")

        await asyncio.sleep(120)  # Initial delay — let the rate tasks settle first

        # Catch up on a slot we were down for. Without this, a deploy an hour
        # after the weekly slot would leave the feed as it was for another full
        # week — and on a brand new database, with no cards at all.
        try:
            async with async_session() as db:
                last_generated = await latest_insight_date(db)
            due_since = previous_run_at(datetime.now(timezone.utc), weekday, hour, tz)
            if last_generated is None or last_generated < due_since.date():
                logger.info(
                    "🗓️  Last news insight is from %s, but the %s %02d:00 %s slot "
                    "passed at %s — catching up now",
                    last_generated or "never", weekday_name(weekday), hour,
                    zone_name(tz), describe_slot(due_since, tz),
                )
                await run_pass("catch-up")
        except Exception as e:
            logger.error(f"❌ News insight catch-up check failed: {e}")

        while True:
            now = datetime.now(timezone.utc)
            slot = next_run_at(now, weekday, hour, tz)
            delay = seconds_until(slot, now)
            logger.info(
                "🗓️  Next news generation: %s (in %.1f hours)",
                describe_slot(slot, tz), delay / 3600,
            )
            await asyncio.sleep(delay)
            await run_pass("weekly")

    # Start the background tasks
    asyncio.create_task(periodic_s3_upload())
    asyncio.create_task(periodic_currency_update())
    asyncio.create_task(periodic_rate_staleness_check())
    asyncio.create_task(periodic_news_insights())

    logger.info("🚀 Background tasks started successfully")