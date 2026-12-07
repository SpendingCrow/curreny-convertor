import os
from pydantic import BaseModel, Field, model_validator
from dotenv import load_dotenv

from app.utils.schedule import resolve_timezone

# Load environment variables
load_dotenv()

class GeneralConfig(BaseModel):
    # Environment
    ENV_STATE: str = Field(default="dev")
    API_URL: str = Field(default="http://localhost:8000")
    API_KEY: str | None = None

    # Database Settings
    POSTGRES_NAME: str | None = Field(default=None)
    POSTGRES_USER: str | None = Field(default=None)
    POSTGRES_PASSWORD: str | None = Field(default=None)
    POSTGRES_DATA_PATH: str | None = Field(default=None)
    DATABASE_URL: str | None = Field(default=None)
    

    # DigitalOcean Spaces (S3)
    DO_SPACES_ENDPOINT: str | None = None
    DO_SPACES_REGION: str | None = None
    DO_SPACES_KEY: str | None = None
    DO_SPACES_SECRET: str | None = None
    DO_SPACES_BUCKET: str | None = None
    DO_SPACES_CDN_URL: str | None = None

    # API Keys
    OPENEXCHANGERATES_API_KEY: str | None = None
    COINMARKETCAP_API_KEY: str | None = None
    OPENEXCHANGERATES_CRON_KEY: str | None = None

    # Shared secret for machine-only endpoints (the news refresh job). Sent as
    # the X-Cron-Key header. Deliberately separate from API_KEY: the public key
    # must never be able to trigger paid OpenAI work. Unset = endpoint disabled.
    CRON_KEY: str | None = None

    # OpenAI — powers the currency news insights
    OPENAI_API_KEY: str | None = None
    OPENAI_MODEL: str = Field(default="gpt-5-nano")
    # When the in-process news job runs. Weekly, not daily: every card
    # describes a NEWS_WINDOW_DAYS window, so a daily pass paid for ~13 OpenAI
    # calls to re-explain the same week.
    #
    # The slot is a weekday and an hour rather than an interval, because an
    # interval loop restarts its clock on every deploy and would soon fire on
    # an arbitrary day. 0 = Monday … 6 = Sunday; -1 disables the in-process
    # job and leaves generation to an external cron hitting
    # POST /news-history/refresh. Both the weekday and the hour are read in
    # NEWS_INSIGHT_TIMEZONE.
    NEWS_INSIGHT_WEEKDAY: int = Field(default=0, ge=-1, le=6)
    # Hour of that day. 06:00 UTC puts the fresh card in place before the
    # European morning, after the Asian session has closed its week.
    #
    # Two names for one setting: NEWS_INSIGHT_HOUR_UTC is the original and
    # still the default, NEWS_INSIGHT_HOUR is what to use once the slot is in
    # a named zone, where "HOUR_UTC=18" would read as a lie. Setting both to
    # different values is rejected rather than silently resolved.
    NEWS_INSIGHT_HOUR_UTC: int = Field(default=6, ge=0, le=23)
    NEWS_INSIGHT_HOUR: int | None = Field(default=None, ge=0, le=23)
    # The zone the weekday and hour above are wall-clock times in, as an IANA
    # name ("America/New_York", "Europe/London"). UTC by default, which is the
    # behaviour this setting replaced.
    #
    # A named zone exists for one reason: daylight saving moves twice a year.
    # "Friday 18:00 New York" is 23:00 UTC in winter and 22:00 UTC in summer,
    # and pinning the job to one of those means it runs an hour off — in a
    # different trading session — for half the year, until someone remembers
    # to edit it. The zone database does that edit for us.
    NEWS_INSIGHT_TIMEZONE: str = Field(default="UTC")
    # Legacy: the job used to sleep this many seconds between runs, and the
    # schedule above replaced it. Still read as an off switch, so a deployment
    # that set it to 0 to hand generation to an external cron stays off after
    # this change instead of quietly starting to spend again.
    NEWS_INSIGHT_INTERVAL: int = Field(default=86400)
    # How many days back each insight looks when measuring the move
    NEWS_WINDOW_DAYS: int = Field(default=7)
    # Seconds to wait on a single OpenAI call before giving up
    NEWS_OPENAI_TIMEOUT: int = Field(default=180)
    # On startup, reapply sql_fucntion/currency_change.sql when the version
    # deployed in the database is not the one the file declares. Alembic cannot
    # do this — it tracks whether a revision ran, not what the database holds —
    # so without it an edited function never reaches an existing database. Turn
    # it off where the app's role has no DDL rights: it then only warns.
    CURRENCY_FUNCTION_AUTO_APPLY: bool = Field(default=True)

    WRITE_FILE_ON_S3: int = Field(default=60)
    FETCH_API_DATA: int = Field(default=60)

    # Rate limiting (per client IP, sliding window)
    RATE_LIMIT_SOFT: int = Field(default=10)
    RATE_LIMIT_HARD: int = Field(default=20)
    RATE_LIMIT_WINDOW_SECONDS: int = Field(default=60)
    RATE_LIMIT_SOFT_DELAY_MS: int = Field(default=500)
    # Cap on distinct IPs tracked in memory; oldest are evicted past this.
    RATE_LIMIT_MAX_TRACKED_IPS: int = Field(default=10000)
    # Comma-separated IPs/CIDRs allowed to set X-Forwarded-For (e.g. your
    # reverse proxy). Empty = never trust XFF, always use the socket peer.
    TRUSTED_PROXIES: str = Field(default="")

    # Slack
    SLACK_WEBHOOK_URL: str | None = None

    # Interval for Jobs in minutes

    @model_validator(mode="after")
    def _validate_news_slot(self):
        """Fail at import on a slot that cannot mean what it says.

        Both of these are set once, in an environment nobody reads again, and
        a wrong answer shows up only as "the news is a few hours late" weeks
        later. Cheaper to refuse to start.
        """
        if (
            self.NEWS_INSIGHT_HOUR is not None
            and self.NEWS_INSIGHT_HOUR != self.NEWS_INSIGHT_HOUR_UTC
            and "NEWS_INSIGHT_HOUR_UTC" in os.environ
        ):
            raise ValueError(
                f"NEWS_INSIGHT_HOUR ({self.NEWS_INSIGHT_HOUR}) and "
                f"NEWS_INSIGHT_HOUR_UTC ({self.NEWS_INSIGHT_HOUR_UTC}) are two "
                "names for the same slot hour — set one of them, not both."
            )
        # Raises ValueError on a typo; see resolve_timezone().
        resolve_timezone(self.NEWS_INSIGHT_TIMEZONE)
        return self

    @property
    def news_slot_hour(self) -> int:
        """The configured slot hour, under whichever of the two names was set."""
        if self.NEWS_INSIGHT_HOUR is not None:
            return self.NEWS_INSIGHT_HOUR
        return self.NEWS_INSIGHT_HOUR_UTC

    @property
    def news_slot_timezone(self):
        """NEWS_INSIGHT_TIMEZONE as a tzinfo (UTC unless it was set)."""
        return resolve_timezone(self.NEWS_INSIGHT_TIMEZONE)

    @model_validator(mode="after")
    def _validate_rate_limits(self):
        if self.RATE_LIMIT_SOFT >= self.RATE_LIMIT_HARD:
            raise ValueError(
                f"RATE_LIMIT_SOFT ({self.RATE_LIMIT_SOFT}) must be < "
                f"RATE_LIMIT_HARD ({self.RATE_LIMIT_HARD}); otherwise the "
                "soft-throttle path is unreachable."
            )
        return self

    def __init__(self, **kwargs):
        # Load from environment variables
        env_values = {}
        for field_name in self.__fields__.keys():
            env_value = os.getenv(field_name)
            if env_value is not None:
                env_values[field_name] = env_value
                    
        # Merge with any passed kwargs
        env_values.update(kwargs)
        super().__init__(**env_values)


# Singleton instance
env_var = GeneralConfig()