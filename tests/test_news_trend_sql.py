"""Guards the SQL function against drifting away from the Python it feeds.

The news measurement lives in `currency_change()`, in
`sql_fucntion/currency_change.sql`. That file is the source of truth and the
f5a6b7c8d9e0 migration carries a verbatim copy, so the first test here is that
the two have not drifted: they are compared character for character.

The rest read the SQL as text. Its rounding cannot be imported — it is text in
a .sql file — and the failure mode is silent: a percentage rounded to a
different number of places than `app/utils/performance.py` expects, or a
measurement that stops being inverted and reverses every sign on the feed.

The last group guards the function's *shape* rather than its arithmetic. The
rate table is ~210 columns wide and grows forever, while a measurement needs 13
codes over 7 days. Lose any of those properties and the function still returns
the right answer, just slowly and more slowly every week — which no correctness
test would ever catch. An earlier revision unpivoted the whole table before
filtering by window and took 5s on one year of hourly rates.

They are deliberately cheap and need no database. Behaviour of the function
itself is verified against Postgres.
"""

import pathlib
import re

import pytest

from app.utils.performance import PERCENT_DECIMALS, Trend

FUNCTION_SQL = (
    pathlib.Path(__file__).resolve().parents[1]
    / "sql_fucntion"
    / "currency_change.sql"
)

MIGRATION = (
    pathlib.Path(__file__).resolve().parents[1]
    / "alembic"
    / "versions"
    / "f5a6b7c8d9e0_add_currency_change_function.py"
)


@pytest.fixture(scope="module")
def sql() -> str:
    assert FUNCTION_SQL.exists(), f"function SQL missing: {FUNCTION_SQL}"
    return FUNCTION_SQL.read_text()


# --- the migration must carry the same SQL ---------------------------------


def test_the_migration_copy_has_not_drifted(sql):
    """The migration embeds this file verbatim and nothing keeps them in step
    but this test. Edit one without the other and a database built by Alembic
    gets different SQL from a hand-applied one."""
    assert MIGRATION.exists(), f"migration missing: {MIGRATION}"
    source = MIGRATION.read_text()
    marker = "CURRENCY_CHANGE_SQL = r'''"
    assert marker in source, "the embedded copy is no longer recognisable"
    start = source.index(marker) + len(marker)
    embedded = source[start : source.index("'''", start)]
    assert embedded == sql, (
        "sql_fucntion/currency_change.sql and the migration's copy differ"
    )


# --- the arithmetic must match app/utils/performance.py ---------------------


def test_the_percent_is_rounded_to_the_same_number_of_places(sql):
    found = re.search(r"\)::numeric,\s*(\d+)\)\s*\n?\s*AS change_percent", sql)
    assert found, "the percent rounding is no longer recognisable"
    assert int(found.group(1)) == PERCENT_DECIMALS


def test_the_rate_is_inverted_before_anything_else(sql):
    """Stored values are units per 1 USD; forget this and every sign flips.

    Both read paths — the in-window series and the pre-window baseline — have
    to invert, so neither is allowed to go missing.
    """
    assert len(re.findall(r"1\.0::float8 / \w+\.units_per_usd", sql)) == 2


def test_unusable_rates_are_filtered_out(sql):
    """Zero, negative, NaN and infinity must never reach a division."""
    assert len(re.findall(r"units_per_usd > 0", sql)) == 2
    assert len(re.findall(r"units_per_usd < 'Infinity'::float8", sql)) == 2


def test_the_window_starts_before_the_window(sql):
    """The start point is the last row BEFORE the window, not the first in it,
    falling back to the first in-window row when there is no earlier history."""
    assert "created_at < p_window_start" in sql
    assert "coalesce(b.created_at, f.created_at)" in sql
    assert "coalesce(b.strength, f.strength)" in sql


# --- measuring is SQL's job; labelling is Python's -------------------------


def test_the_function_does_not_label_the_trend(sql):
    """stronger/weaker/flat is performance.classify()'s job, in Python, where
    `unknown` can also be expressed. A label here would be a second opinion."""
    body = sql[sql.index("CREATE FUNCTION currency_change(") :]
    for label in (Trend.STRONGER, Trend.WEAKER, Trend.FLAT, Trend.UNKNOWN):
        assert f"'{label}'" not in body

    returns = sql[sql.index("RETURNS TABLE") : sql.index("LANGUAGE sql")]
    for column in ("trend", "points_used", "used_fallback"):
        assert column not in returns, f"{column} is back in the result columns"


def test_the_slope_is_still_returned_for_python_to_classify_with(sql):
    """Drop this and classify() can no longer tell a trend from a spike."""
    returns = sql[sql.index("RETURNS TABLE") : sql.index("LANGUAGE sql")]
    assert "slope" in returns
    assert "regr_slope(" in sql


def test_usd_is_not_excluded(sql):
    """Its column is always 1.0, so it measures as a flat 0.00% like any other
    asset. Filtering it out here would make the dollar card unmeasurable."""
    body = sql[sql.index("CREATE FUNCTION currency_change(") :]
    assert "'USD'" not in body


# --- the shape must stay proportional to the window, not to the table ------


def test_the_window_filter_runs_before_the_unpivot(sql):
    """Converting a 210-column row to jsonb is the expensive step.

    It must happen inside a scan already bounded by the window. Filtering after
    the unpivot reads the whole history on every call.
    """
    unpivot = sql.index("to_jsonb(r) AS doc")
    bound = sql.index("r.created_at >= p_window_start")
    assert bound > unpivot, "the window predicate left the scanning CTE"
    assert "r.created_at <= p_window_end" in sql


def test_the_window_rows_cte_stays_materialized(sql):
    """It is referenced once, so Postgres would inline it by default.

    Inlined, `to_jsonb(r)` is recomputed once per (row, code) pair instead of
    once per row — 12x the work for the same answer.
    """
    assert "window_rows AS MATERIALIZED" in sql


def test_only_the_requested_codes_are_extracted(sql):
    """Not all ~210 keys per row: the key is read by name out of the document."""
    assert "w.doc ->> c.code" in sql
    assert "jsonb_each" not in sql, "jsonb_each expands every column of the row"


def test_the_baseline_lookup_stops_at_the_first_usable_row(sql):
    """One backwards index scan per code, not a sort of all pre-window rows."""
    baseline = sql[sql.index("LEFT JOIN LATERAL") : sql.index("shape AS")]
    assert "ORDER BY r.created_at DESC" in baseline
    assert "LIMIT 1" in baseline


def test_the_index_the_baseline_lookup_needs_is_created(sql):
    """Without it that scan degrades to a full scan and sort.

    It ships in the same file as the function because applying one without the
    other leaves the feed slow.
    """
    assert "CREATE INDEX IF NOT EXISTS ix_currency_rates_created_at" in sql


def test_the_slope_is_measured_from_the_window_start(sql):
    """regr_slope sums the squares of x; raw epoch seconds are ~1.8e9.

    At that magnitude the sum of squares loses most of its significant digits
    to cancellation, so x is recentred on the window instead.
    """
    assert "extract(epoch FROM created_at - p_window_start)" in sql


def test_a_repeated_code_cannot_duplicate_a_row(sql):
    assert "SELECT DISTINCT unnest(p_codes)" in sql


def test_the_function_is_dropped_before_it_is_created(sql):
    """CREATE OR REPLACE cannot change a function's return type.

    Postgres rejects it outright ("cannot change return type of existing
    function"), so without the DROP this file fails against any database
    holding an older set of result columns instead of updating it. Order
    matters: the DROP has to come first.
    """
    drop_stmt = "DROP FUNCTION IF EXISTS currency_change(text[], timestamptz, timestamptz);"
    assert drop_stmt in sql
    assert sql.index(drop_stmt) < sql.index("CREATE FUNCTION currency_change(")
    # A dependant should surface as an error, not be dropped along with it.
    assert "CASCADE" not in drop_stmt


def test_applying_the_file_twice_is_safe(sql):
    """It is deployed by hand as well as by Alembic, so it re-runs verbatim."""
    assert "DROP FUNCTION IF EXISTS" in sql
    assert "CREATE INDEX IF NOT EXISTS" in sql
