"""Works out whether an asset got stronger or weaker against USD.

The measurement lives in the database, in the `currency_change()` SQL function
(`sql_fucntion/currency_change.sql`, carried verbatim by the f5a6b7c8d9e0
migration). One call returns one row per asset — start rate, end rate, percent
change and the slope of the window — so measuring the whole feed is a single
query instead of two per currency.

Why there and not here: `GET /news-history` recomputes every percentage on
every request, and the weekly generation pass measures the same thing before
calling OpenAI. Two call sites means two chances to disagree, so there is one
implementation and both call it. Changing the *formula* now means editing that
.sql file and reapplying it.

The split is measure/label. SQL measures; this module labels, because the
`Trend` constants live in `app/utils/performance.py` and `unknown` — no usable
data at all — can only be decided from the absence of a row, which SQL cannot
report. `classify()` turns the change and the slope into
stronger/weaker/flat, exactly as it did when the arithmetic was here too.

USD is not special-cased. Its rate column is always 1.0, so it measures as a
0.00% flat week like any other asset, and the prompt is what tells the model to
ignore that figure for the dollar card.
"""

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone

from sqlalchemy import String, bindparam, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.ext.asyncio import AsyncSession

from app.currency.models import CurrencyRate
from app.utils.performance import Trend, classify, round_percent

from .constants import (
    BASE_CURRENCY,
    AssetType,
    Sentiment,
    get_meta,
)

logger = logging.getLogger(__name__)

# Guards a requested code against anything that isn't a real rate column. The
# SQL function reads the columns through jsonb and would simply return no row
# for a name that does not exist, which is indistinguishable from "no data" —
# so the check stays here, where it can say which of the two it is.
_RESERVED_COLUMNS = {"id", "created_at"}
RATE_COLUMNS: frozenset[str] = frozenset(
    c.name for c in CurrencyRate.__table__.columns if c.name not in _RESERVED_COLUMNS
)

_MEASURE_SQL = text(
    """
    SELECT code,
           start_observed_at,
           end_observed_at,
           start_rate,
           end_rate,
           change_percent,
           slope
    FROM currency_change(:codes, :window_start, :window_end)
    """
).bindparams(bindparam("codes", type_=ARRAY(String)))


@dataclass
class TrendResult:
    currency_code: str
    currency_name: str
    asset_type: AssetType

    window_start: datetime
    window_end: datetime

    # USD value of one unit (the inverted, human-readable rate).
    start_rate: float | None = None
    end_rate: float | None = None
    start_observed_at: datetime | None = None
    end_observed_at: datetime | None = None

    change_percent: float | None = None   # rounded to 2dp, ready to display
    trend: str = Trend.UNKNOWN
    slope: float | None = None
    notes: list[str] = field(default_factory=list)

    @property
    def is_base(self) -> bool:
        """True for USD. Nothing in the measurement branches on it any more."""
        return self.currency_code == BASE_CURRENCY

    @property
    def sentiment(self) -> Sentiment:
        if self.trend == Trend.STRONGER:
            return Sentiment.BULLISH
        if self.trend == Trend.WEAKER:
            return Sentiment.BEARISH
        return Sentiment.NEUTRAL


def _as_utc(ts: datetime | None) -> datetime | None:
    """Force a timestamp to aware UTC.

    Postgres hands back aware datetimes for `DateTime(timezone=True)`, but a
    naive value would silently be read as local time by anything comparing it,
    so we normalise rather than trust the driver.
    """
    if ts is None:
        return None
    return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)


def _empty_result(code: str, window_start: datetime, window_end: datetime) -> TrendResult:
    """No row came back for this code: the window held no usable rate."""
    name, asset_type = get_meta(code)
    result = TrendResult(
        currency_code=code,
        currency_name=name,
        asset_type=asset_type,
        window_start=window_start,
        window_end=window_end,
    )
    result.notes.append("No valid rate rows inside the window.")
    return result


def _result_from_row(row, window_start: datetime, window_end: datetime) -> TrendResult:
    """Turn one `currency_change()` row into a labelled TrendResult."""
    code = row["code"]
    name, asset_type = get_meta(code)

    percent = row["change_percent"]
    # The function returns this already rounded to 2dp, which is both what gets
    # stored and what classify() compares against the flat threshold.
    # round_percent is still called to normalise -0.0, which would otherwise
    # print as "-0.00", and to turn the Decimal into a float.
    change = round_percent(float(percent)) if percent is not None else None
    slope = float(row["slope"]) if row["slope"] is not None else None

    result = TrendResult(
        currency_code=code,
        currency_name=name,
        asset_type=asset_type,
        window_start=window_start,
        window_end=window_end,
        start_rate=float(row["start_rate"]) if row["start_rate"] is not None else None,
        end_rate=float(row["end_rate"]) if row["end_rate"] is not None else None,
        start_observed_at=_as_utc(row["start_observed_at"]),
        end_observed_at=_as_utc(row["end_observed_at"]),
        change_percent=change,
        slope=slope,
        trend=classify(change, slope),
    )

    if result.start_observed_at == result.end_observed_at:
        result.notes.append("Only one observation available; treated as no move.")
    if result.trend == Trend.UNKNOWN:
        result.notes.append("Could not compute a reliable percentage.")

    return result


async def compute_trends(
    db: AsyncSession,
    codes: list[str] | tuple[str, ...],
    window_start: datetime,
    window_end: datetime,
) -> dict[str, TrendResult]:
    """Measure several assets in ONE query. Returns a result for every code.

    A code with no usable rows in the window comes back as `unknown` rather
    than being left out — the caller asked about it and deserves an answer per
    code. USD goes through the query like everything else; its column is always
    1.0, so it measures as a flat 0.00%.
    """
    wanted = [(code or "").upper() for code in codes]
    for code in wanted:
        if get_meta(code) is None:
            raise ValueError(f"Unsupported currency code: {code}")
        if code not in RATE_COLUMNS:
            raise ValueError(f"No rate column stored for: {code}")

    rows = {}
    if wanted:
        rows = {
            row["code"]: row
            for row in (
                await db.execute(
                    _MEASURE_SQL,
                    {
                        "codes": wanted,
                        "window_start": window_start,
                        "window_end": window_end,
                    },
                )
            ).mappings()
        }

    return {
        code: (
            _result_from_row(rows[code], window_start, window_end)
            if code in rows
            else _empty_result(code, window_start, window_end)
        )
        for code in wanted
    }


async def compute_trend(
    db: AsyncSession,
    code: str,
    window_start: datetime,
    window_end: datetime,
) -> TrendResult:
    """Measure one asset's move against USD over the window."""
    code = (code or "").upper()
    return (await compute_trends(db, [code], window_start, window_end))[code]
