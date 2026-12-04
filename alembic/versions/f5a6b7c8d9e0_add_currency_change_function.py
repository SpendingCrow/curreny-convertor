"""Add the currency_change() SQL function.

Moves the news trend measurement into the database: one call returns one row
per asset — start rate, end rate, percent change and the slope of the window —
so the feed needs a single query instead of two per currency.

The SQL below is a verbatim copy of `sql_fucntion/currency_change.sql`, which
is the source of truth. It is duplicated rather than read from disk so this
migration stays self-contained and runs the same SQL forever, the way a
migration should. `tests/test_news_trend_sql.py` asserts the two are
byte-identical, so editing one without the other fails the suite instead of
quietly leaving a database behind.

What it does, and why it is shaped that way, is documented in the copy below —
including why the window filter has to precede the unpivot and why
`window_rows` is MATERIALIZED.

The script is idempotent and also upgrades a database that already has an
older currency_change(): it drops the function before creating it, because
CREATE OR REPLACE cannot change a function's return type and would fail once
the result columns change. The downgrade drops with IF EXISTS, so a redeploy or
a partial rollback cannot fail on something already gone.
"""

from typing import Sequence, Union

from alembic import op

revision: str = "f5a6b7c8d9e0"
down_revision: Union[str, Sequence[str], None] = "e4f5a6b7c8d9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


# Verbatim copy of sql_fucntion/currency_change.sql. Keep them identical: the
# test suite compares them character for character.
CURRENCY_CHANGE_SQL = r'''-- currency_change() — the news trend measurement.
--
-- currency_change version: 2
--
-- BUMP THAT NUMBER whenever the SQL below changes. It is the only thing that
-- makes a deploy update an existing database: the number is stored in the
-- function's COMMENT, `app/news/sql_function.py` compares the two on startup,
-- and it reapplies this file when they differ. An edit without a bump ships
-- nothing. Alembic cannot do this job on its own — it records that a revision
-- ran, not what the database ended up containing, so a migration that already
-- ran will never reapply a changed function.
--
--   1 — original: ten result columns. The stronger/weaker/flat label, a
--       points_used count and a used_fallback flag were all computed in SQL.
--   2 — current: seven columns. Labelling moved to performance.classify() in
--       Python, where the Trend constants live and `unknown` can be expressed;
--       points_used and used_fallback dropped as unused. USD is measured like
--       any other asset instead of being filtered out by the caller.
--
-- Deployed two ways, from one source: this file for a manual apply, and the
-- f5a6b7c8d9e0 Alembic migration, which carries a byte-identical copy that
-- tests/test_news_trend_sql.py keeps in step. Edit this file and the test will
-- fail until the migration is updated to match.
--
--   psql "$DATABASE_URL" -f sql_fucntion/currency_change.sql
--
-- Re-running it is safe, and it updates a database that already has an older
-- version of the function. The DROP below is why: CREATE OR REPLACE cannot
-- change a function's return type, so once the result columns change Postgres
-- refuses it outright --
--
--   ERROR: cannot change return type of existing function
--   DETAIL: Row type defined by OUT parameters is different.
--
-- and the deploy fails instead of updating. Dropping first makes this file
-- work whatever shape of currency_change() is already installed. Apply it in
-- one transaction (`psql --single-transaction -f`) so readers never catch the
-- moment between the DROP and the CREATE; Alembic already wraps it in one.
--
-- One call returns one row per asset — start rate, end rate, percent change
-- and the slope of the window — so the feed needs a single query instead of
-- two per currency. Both the weekly generation pass and GET /news-history call
-- it: the read path recomputes the percentage on every request, and a second
-- copy of the formula in Python would eventually disagree with this one.
--
-- WHAT THIS FUNCTION DOES NOT DO
--
-- It measures; it does not label. stronger/weaker/flat comes from
-- performance.classify() in Python, from the change_percent and slope below,
-- because that is where the Trend constants live and where `unknown` (no
-- usable data) has to be decided anyway. The function returns no row at all
-- for a code it could not measure, which is the only signal Python needs.
--
-- Two rules of the rate table are baked in here and must not drift:
--
--   * Rates are stored as "units per 1 USD", so the value is inverted first
--     (1 / value) and a positive percent always means the asset got stronger.
--   * The window's starting point is the last row BEFORE the window, not the
--     first row inside it — that is the asset's value as the window opened.
--     With no earlier history it falls back to the first in-window row, which
--     makes the first week of a new asset's history measurable instead of
--     blank.
--
-- Columns are read through jsonb rather than named, so adding a currency
-- column needs no change to this file.
--
-- USD is not special-cased. Its column is always 1.0, so it comes back like
-- any other asset: a 0.00% row with start_rate and end_rate both 1. The
-- dollar card is written from that row and the prompt tells the model to
-- ignore the figure, because USD cannot have a return against itself.
--
-- WHY IT IS SHAPED THE WAY IT IS
--
-- currency_rates is ~210 columns wide and grows a row per fetch — hourly in
-- production, so ~8.8k rows a year and climbing forever. The measurement only
-- ever needs the 13 tracked codes over a 7-day window: at that cadence, 168
-- rows. Everything below exists to keep the work proportional to *that* and
-- not to the table. Measured on a year of hourly rates, an earlier revision
-- that unpivoted first and filtered afterwards took 4,970ms for four codes;
-- this one takes 25ms for twelve over three years of history.
--
--   * The window filter runs BEFORE the unpivot. Converting a 210-column row
--     to jsonb is the expensive step, so it happens once per row inside the
--     window and never for the rest of the history. Filtering afterwards does
--     not work: a CTE read more than once is materialised, and the date
--     predicate can then no longer reach the scan.
--   * window_rows is MATERIALIZED on purpose. It is referenced once, so
--     Postgres would otherwise inline it and recompute to_jsonb(r) once per
--     (row, code) pair — 12x the work for the same answer.
--   * Only the requested codes are extracted (doc ->> code), not all ~210
--     keys per row.
--   * The baseline is one backwards index scan per code that stops at the
--     first usable row, rather than sorting every pre-window row to pick 12.
--     That is what ix_currency_rates_created_at below is for; without it this
--     degrades to a full scan and a sort.


-- Every access below is "the newest rows, descending". Without this the
-- baseline lookup sorts the whole history on each call. The table carried only
-- a primary key before this.
CREATE INDEX IF NOT EXISTS ix_currency_rates_created_at
    ON currency_rates (created_at DESC);


-- Not CASCADE: if anything ever does come to depend on this function, the
-- error is the useful outcome, not a silently dropped dependant.
DROP FUNCTION IF EXISTS currency_change(text[], timestamptz, timestamptz);

CREATE FUNCTION currency_change(
    p_codes        text[],
    p_window_start timestamptz,
    p_window_end   timestamptz
)
RETURNS TABLE (
    code              text,
    start_observed_at timestamptz,
    end_observed_at   timestamptz,
    start_rate        double precision,
    end_rate          double precision,
    change_percent    numeric,
    slope             double precision
)
LANGUAGE sql
STABLE
AS $$
WITH codes AS (
    -- DISTINCT so a repeated code cannot duplicate a card's row.
    SELECT DISTINCT unnest(p_codes) AS code
),
window_rows AS MATERIALIZED (
    -- The window filter comes first: this is the only place the rate table is
    -- scanned in bulk, and it is bounded by the window, not by history.
    -- MATERIALIZED is load-bearing — inlined, to_jsonb() would be recomputed
    -- once per (row, code) pair below instead of once per row.
    SELECT r.created_at, to_jsonb(r) AS doc
    FROM currency_rates r
    WHERE r.created_at >= p_window_start
      AND r.created_at <= p_window_end
),
series AS (
    -- Unpivot, but only into the codes actually asked for. Reading the value
    -- out of jsonb by name is what keeps a new currency from needing an edit
    -- here. Inverted once, to "USD per 1 unit", so a bigger number is a
    -- stronger asset for every type. `< 'Infinity'` also drops NaN, which in
    -- Postgres would otherwise pass a `> 0` test.
    SELECT w.created_at,
           c.code,
           1.0::float8 / v.units_per_usd AS strength
    FROM window_rows w
    CROSS JOIN codes c
    CROSS JOIN LATERAL (
        SELECT (w.doc ->> c.code)::float8 AS units_per_usd
    ) v
    WHERE v.units_per_usd > 0
      AND v.units_per_usd < 'Infinity'::float8
),
first_in_window AS (
    SELECT DISTINCT ON (code) code, created_at, strength
    FROM series
    ORDER BY code, created_at ASC
),
end_point AS (
    SELECT DISTINCT ON (code) code, created_at, strength
    FROM series
    ORDER BY code, created_at DESC
),
start_point AS (
    -- The value as the window opened: walk backwards from the window start and
    -- stop at the first usable row for this code. The ORDER BY inside rides
    -- ix_currency_rates_created_at and the LIMIT above it ends the scan, so
    -- this reads a row or two per code however long the history is.
    SELECT f.code,
           coalesce(b.created_at, f.created_at) AS created_at,
           coalesce(b.strength, f.strength)     AS strength
    FROM first_in_window f
    LEFT JOIN LATERAL (
        SELECT p.created_at,
               1.0::float8 / p.units_per_usd AS strength
        FROM (
            SELECT r.created_at,
                   (to_jsonb(r) ->> f.code)::float8 AS units_per_usd
            FROM currency_rates r
            WHERE r.created_at < p_window_start
            ORDER BY r.created_at DESC
        ) p
        WHERE p.units_per_usd > 0
          AND p.units_per_usd < 'Infinity'::float8
        LIMIT 1
    ) b ON true
),
shape AS (
    -- Sign only: Python uses it to confirm the move holds across the window
    -- instead of being one jump at either end. Seconds since the window
    -- opened, not raw epoch seconds — regr_slope sums the squares of x, and at
    -- ~1.8e9 that loses most of its significant digits to cancellation.
    -- NULL for a single observation, which classify() reads as "no trend".
    SELECT code,
           regr_slope(
               strength, extract(epoch FROM created_at - p_window_start)
           ) AS slope
    FROM series
    GROUP BY code
)
SELECT s.code,
       s.created_at AS start_observed_at,
       e.created_at AS end_observed_at,
       s.strength   AS start_rate,
       e.strength   AS end_rate,
       -- Rounded here because this is the figure that gets stored and shown.
       -- Python classifies from it rather than from the raw ratio, so the flat
       -- threshold is compared against a 2dp number.
       round((((e.strength - s.strength) / s.strength) * 100.0)::numeric, 2)
           AS change_percent,
       h.slope
FROM start_point s
JOIN end_point e ON e.code = s.code
JOIN shape     h ON h.code = s.code;
$$;


COMMENT ON FUNCTION currency_change(text[], timestamptz, timestamptz) IS
'currency_change version=2

One row per asset: its move against USD over the window. Rates are stored as
units per 1 USD and inverted here, so a positive change_percent always means
the asset got stronger. The start point is the last row before the window,
falling back to the first row inside it. p_codes is required; a code with no
usable row inside the window is simply absent from the result. USD is not
special-cased and comes back as a 0.00% row. The stronger/weaker/flat label is
not this function''s job — performance.classify() derives it in Python from
change_percent and slope.
Source of truth: sql_fucntion/currency_change.sql, copied into the
f5a6b7c8d9e0 Alembic migration.';
'''


def upgrade() -> None:
    # psycopg2 sends the whole script in one call. The function body is
    # dollar-quoted, so its semicolons are the server's problem, not ours.
    op.execute(CURRENCY_CHANGE_SQL)


def downgrade() -> None:
    op.execute(
        "DROP FUNCTION IF EXISTS "
        "currency_change(text[], timestamptz, timestamptz);"
    )
    op.execute("DROP INDEX IF EXISTS ix_currency_rates_created_at;")
