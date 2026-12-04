"""Keeps the deployed `currency_change()` in step with the file on disk.

The measurement lives in SQL (`sql_fucntion/currency_change.sql`), and the one
thing Alembic cannot do is update it. A migration records *that a revision
ran*, never *what the database ended up containing* — so once
`f5a6b7c8d9e0` has run, editing the function's SQL ships nothing. Every
database keeps whatever definition it got the first time, and the only way out
is a manual `downgrade`/`upgrade` or a `psql -f` on each environment, which is
exactly the kind of step that gets forgotten on one box.

So the file carries a version number and the function carries the same number
in its `COMMENT`. On startup we compare them and reapply the file when they
differ. The migration still installs it, so a fresh database is correct before
the app even boots; this is what makes an *existing* one converge.

Two things make reapplying safe rather than alarming:

  * It is a no-op in the normal case. One cheap `obj_description()` read, the
    numbers match, nothing is executed.
  * It drops and recreates, because `CREATE OR REPLACE` cannot change a
    function's return type. That happens inside one transaction, under an
    advisory lock, so concurrent replicas serialise and no reader ever observes
    the gap between the DROP and the CREATE.

Set `CURRENCY_FUNCTION_AUTO_APPLY=false` to turn it into a check that only
warns — useful where the application's database role has no DDL rights and a
DBA applies the file instead.
"""

import logging
import re
from pathlib import Path

from sqlalchemy import text

from app.core.config import env_var
from app.utils.database import engine

logger = logging.getLogger(__name__)

# app/news/sql_function.py -> repo root -> sql_fucntion/currency_change.sql
FUNCTION_SQL_PATH = (
    Path(__file__).resolve().parents[2] / "sql_fucntion" / "currency_change.sql"
)

# Any bigint will do; it only has to be the same in every replica. Derived from
# the name so it cannot collide with another feature's lock by coincidence.
_LOCK_KEY = 0x6375727265_6E6379 & 0x7FFFFFFFFFFFFFFF

_FILE_VERSION_RE = re.compile(r"^-- currency_change version:\s*(\d+)\s*$", re.M)
_COMMENT_VERSION_RE = re.compile(r"currency_change version=(\d+)")

# to_regprocedure() resolves the overload by argument TYPES and yields NULL
# instead of raising when the function is absent, so one row always comes back:
# a NULL comment means "missing, or installed before versions existed", and
# either way that is stale. Matching on
# pg_get_function_identity_arguments() instead would never match — it includes
# the parameter names.
_DEPLOYED_VERSION_SQL = text(
    """
    SELECT obj_description(
               to_regprocedure(
                   'currency_change(text[], timestamptz, timestamptz)'
               )::oid,
               'pg_proc'
           ) AS comment
    """
)


def read_function_sql() -> str:
    return FUNCTION_SQL_PATH.read_text()


def declared_version(sql: str | None = None) -> int:
    """The version the file on disk declares.

    Raises rather than guessing: a file with no marker would otherwise read as
    "nothing to do" and silently freeze every database on its old definition.
    """
    found = _FILE_VERSION_RE.search(sql if sql is not None else read_function_sql())
    if not found:
        raise ValueError(
            f"{FUNCTION_SQL_PATH} has no '-- currency_change version: N' line; "
            "add one so a deploy can tell whether the database is current."
        )
    return int(found.group(1))


def _version_from_comment(comment: str | None) -> int | None:
    """None means "installed, but from before versions existed"— so, stale."""
    if not comment:
        return None
    found = _COMMENT_VERSION_RE.search(comment)
    return int(found.group(1)) if found else None


async def ensure_installed() -> str:
    """Reapply the function if the database's copy is not the file's version.

    Returns a short description of what happened, for the startup log. Never
    raises: a failure here must not stop the app from serving the endpoints
    that do not touch this function.
    """
    try:
        sql = read_function_sql()
        wanted = declared_version(sql)
    except (OSError, ValueError) as exc:
        logger.error("currency_change(): cannot read the function SQL: %s", exc)
        return "unavailable"

    try:
        async with engine.begin() as conn:
            row = (await conn.execute(_DEPLOYED_VERSION_SQL)).one()
            deployed = _version_from_comment(row.comment)

            if deployed == wanted:
                logger.info("currency_change() is at v%s; nothing to do.", wanted)
                return "current"

            if not env_var.CURRENCY_FUNCTION_AUTO_APPLY:
                logger.error(
                    "currency_change() is %s but the code expects v%s, and "
                    "CURRENCY_FUNCTION_AUTO_APPLY is off. Apply "
                    "sql_fucntion/currency_change.sql by hand — until then the "
                    "news feed is running on the wrong measurement.",
                    f"v{deployed}" if deployed else "missing or unversioned",
                    wanted,
                )
                return "stale"

            # Serialise replicas booting together. Held to the end of this
            # transaction, so the DROP/CREATE pair is never half-applied.
            await conn.execute(
                text("SELECT pg_advisory_xact_lock(:key)"), {"key": _LOCK_KEY}
            )

            # Another replica may have applied it while we waited for the lock.
            row = (await conn.execute(_DEPLOYED_VERSION_SQL)).one()
            if _version_from_comment(row.comment) == wanted:
                logger.info(
                    "currency_change() was brought to v%s by another instance.",
                    wanted,
                )
                return "current"

            # asyncpg refuses several statements in one prepared statement, so
            # the script goes through the raw connection's simple-query path.
            raw = await conn.get_raw_connection()
            await raw.driver_connection.execute(sql)

            logger.warning(
                "currency_change() upgraded from %s to v%s.",
                f"v{deployed}" if deployed else "missing or unversioned",
                wanted,
            )
            return "upgraded"
    except Exception:
        logger.exception(
            "currency_change(): could not verify or apply the function. The "
            "news endpoints will fail until sql_fucntion/currency_change.sql "
            "is applied."
        )
        return "failed"
