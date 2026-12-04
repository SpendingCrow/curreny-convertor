# sql_fucntion/

`currency_change.sql` is the **source of truth** for the news measurement: the
`currency_change()` function and the `ix_currency_rates_created_at` index it
needs. The index is in the same file on purpose — applying the function without
it silently gives back the slow version.

It reaches a database two ways:

- **Alembic.** Migration `f5a6b7c8d9e0` carries a verbatim copy of this file.
  `alembic upgrade head` is all a normal deploy needs.
- **By hand**, when you want the function updated without a migration.

`tests/test_news_trend_sql.py` compares this file with the migration's copy
character for character, so **editing one without the other fails the suite**
instead of quietly leaving a database behind. If you change the SQL here,
paste it into the migration too.

## Applying it by hand

It is idempotent — `CREATE INDEX IF NOT EXISTS`, `CREATE OR REPLACE FUNCTION` —
so re-running it is safe and is the same statement on a fresh database as on a
redeploy.

```bash
# local
docker compose -f docker-compose.local.yml exec -T db \
  psql -U "$POSTGRES_USER" "$POSTGRES_NAME" -f - < sql_fucntion/currency_change.sql

# anywhere else
psql "$DATABASE_URL" -f sql_fucntion/currency_change.sql
```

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
