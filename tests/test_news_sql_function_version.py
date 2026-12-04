"""The version handshake that makes a deploy update an existing database.

Alembic records that a revision ran, not what the database ended up holding, so
an edited `currency_change()` never reaches a database whose migration already
ran. `app/news/sql_function.py` closes that gap by comparing the version the
.sql file declares with the one stored in the deployed function's COMMENT.

Both numbers live in the same file, so the thing that breaks silently is them
disagreeing — the file says v3, the COMMENT it installs still says v2, and
every startup from then on reapplies the function forever, or never. These
tests need no database.
"""

import re

import pytest

from app.news.sql_function import (
    _COMMENT_VERSION_RE,
    FUNCTION_SQL_PATH,
    _version_from_comment,
    declared_version,
    read_function_sql,
)


@pytest.fixture(scope="module")
def sql() -> str:
    return read_function_sql()


def test_the_file_declares_a_version(sql):
    assert declared_version(sql) >= 1


def test_the_version_the_file_installs_matches_the_version_it_declares(sql):
    """The COMMENT is what a running database reports about itself.

    If it lags the declared number, every boot sees a stale function and
    reapplies it; if it leads, a changed function is never applied at all.
    """
    installed = _COMMENT_VERSION_RE.search(sql)
    assert installed, "the COMMENT no longer stamps a version into the database"
    assert int(installed.group(1)) == declared_version(sql)


def test_the_version_is_stamped_inside_the_comment_statement(sql):
    """It has to be in the COMMENT, not merely somewhere in the file."""
    comment = sql[sql.index("COMMENT ON FUNCTION") :]
    assert _COMMENT_VERSION_RE.search(comment)


def test_a_file_without_a_marker_is_an_error_not_a_silent_no_op():
    """Returning 0 or None here would freeze every database on its old copy."""
    with pytest.raises(ValueError, match="currency_change version"):
        declared_version("-- a file with no version line\nSELECT 1;\n")


def test_an_unversioned_deployment_reads_as_stale():
    """Databases that got the function before versions existed must upgrade."""
    assert _version_from_comment(None) is None
    assert _version_from_comment("old unversioned definition") is None


def test_a_versioned_deployment_is_read_back():
    assert _version_from_comment("currency_change version=7\n\nOne row...") == 7


def test_the_bump_instruction_is_next_to_the_number(sql):
    """Whoever edits the SQL has to be told that a bump is what ships it."""
    assert "BUMP THAT NUMBER" in sql


def test_the_changelog_has_an_entry_for_the_current_version(sql):
    """Same rule as PROMPT_VERSION: a bump without a line is the mistake."""
    version = declared_version(sql)
    header = sql[: sql.index("CREATE INDEX")]
    assert re.search(rf"^--\s+{version} — ", header, re.M), (
        f"no changelog entry for version {version} in {FUNCTION_SQL_PATH.name}"
    )
