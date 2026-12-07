"""Collapse the two summaries on currency_insights into one.

Prompt v6 writes a single body: 3-5 paragraphs of `<p>` HTML, at most 300
words. The card no longer has a blurb and a write-up that have to agree with
each other, so:

  long_summary  -> renamed to `summary`. The text is kept — the wording of a
                   v5 long summary is still a usable card body, only written
                   as plain text rather than HTML. The read path serves it
                   as-is; it will be replaced by the next generation run for
                   that asset.
  short_summary -> dropped. Its content is a condensed restatement of the
                   long summary, so nothing is lost that the remaining column
                   does not already say.

Destructive and forward-only: `short_summary`'s contents are gone once this
runs. The downgrade puts the column back so the schema can roll back, but it
comes back empty (a NOT NULL column needs a value for the existing rows, and
an invented blurb is exactly what this codebase refuses to write).
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "a6b7c8d9e0f1"
down_revision: Union[str, Sequence[str], None] = "f5a6b7c8d9e0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # IF EXISTS on the drop: a redeploy or a partial rollback must not fail a
    # migration on a column that is already gone.
    op.execute("ALTER TABLE currency_insights DROP COLUMN IF EXISTS short_summary")
    # The rename is not guarded the same way — if `long_summary` is missing,
    # the table is not in a state this revision can reason about and stopping
    # is the right outcome.
    op.alter_column(
        "currency_insights", "long_summary", new_column_name="summary"
    )


def downgrade() -> None:
    op.alter_column(
        "currency_insights", "summary", new_column_name="long_summary"
    )
    # server_default backfills the existing rows in one statement, then it is
    # removed so new inserts have to supply a value, which is how the column
    # behaved before.
    op.add_column(
        "currency_insights",
        sa.Column(
            "short_summary", sa.Text(), nullable=False, server_default=""
        ),
    )
    op.alter_column("currency_insights", "short_summary", server_default=None)
