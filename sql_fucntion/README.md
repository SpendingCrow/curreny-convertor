# sql_fucntion/

`currency_change.sql` is the **source of truth** for the news measurement: the
`currency_change()` function and the `ix_currency_rates_created_at` index it
needs. The index is in the same file on purpose — applying the function without
it silently gives back the slow version.

## Changing the function

**Bump `-- currency_change version: N` at the top of the file.** That number is
what ships your edit. It is stored in the function's `COMMENT`, and on startup
`app/news/sql_function.py` compares the two and reapplies the file when they
differ. An edit without a bump reaches a fresh database and no existing one.

Then paste the file into migration `f5a6b7c8d9e0` as well —
`tests/test_news_trend_sql.py` compares the two character for character, so
editing one without the other fails the suite. Add a changelog line for the new
version in the header while you are there; a test checks for that too.

## How it reaches a database

- **On startup**, automatically. The app compares the deployed version with the
  file's and reapplies it if they differ — one `obj_description()` read and
  nothing else in the normal case. This is what updates an **existing**
  database, because Alembic cannot: it records that a revision ran, not what
  the database ended up containing, so a migration that already ran will never
  reapply a changed function.
- **Alembic.** Migration `f5a6b7c8d9e0` carries a verbatim copy, so a **fresh**
  database is correct before the app boots.
- **By hand** (below), for a database the app cannot alter.

Set `CURRENCY_FUNCTION_AUTO_APPLY=false` where the app's database role has no
DDL rights. Startup then only logs an error when the version is wrong, and
somebody applies the file by hand.

Check what a database is actually running:

```sql
SELECT substring(
    obj_description(
        to_regprocedure('currency_change(text[], timestamptz, timestamptz)')::oid,
        'pg_proc')
    FROM 'currency_change version=\d+');
```

## Applying it by hand

Always with `--single-transaction`. The script **drops the function before
creating it**, because `CREATE OR REPLACE` cannot change a function's return
type — Postgres rejects it with *"cannot change return type of existing
function"* — so a plain replace fails against any database holding an older set
of result columns. One transaction means readers never catch the moment between
the drop and the create, and a failure leaves the old function in place.

```bash
# local
docker compose -f docker-compose.local.yml exec -T db \
  psql -U "$POSTGRES_USER" "$POSTGRES_NAME" --single-transaction \
  -f - < sql_fucntion/currency_change.sql

# anywhere else
psql "$DATABASE_URL" --single-transaction -f sql_fucntion/currency_change.sql
```

Re-running it is safe, and it updates a database that already has an older
version of the function.

Check it landed:

```sql
SELECT pg_get_function_result(oid) FROM pg_proc WHERE proname = 'currency_change';
SELECT indexdef FROM pg_indexes WHERE indexname = 'ix_currency_rates_created_at';

SELECT * FROM currency_change(ARRAY['EUR','JPY','XAU','BTC','USD']::text[],
                              now() - interval '7 days', now())
ORDER BY code;
```

The `::text[]` cast is required; without it Postgres cannot resolve the
argument type.

## What reads it

`app/news/trend.py` (`compute_trends`) is the only caller, and it is the only
implementation of the news percentage — `GET /news-history` recomputes every
card's numbers through it on each request, and the weekly generation pass
measures the same thing before calling OpenAI. There is no Python fallback, by
design, because a second copy of the formula would eventually disagree with
this one.

The division of labour: **SQL measures, Python labels.** The function returns
the change and the slope; `performance.classify()` turns those into
stronger / weaker / flat, and `unknown` is what Python reports when the
function returns no row for a code at all. USD is not special-cased — its
column is always 1.0, so it measures as a flat 0.00%.
