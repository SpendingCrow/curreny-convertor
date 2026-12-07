"""What the weekly pass decides to pay for.

An OpenAI call per asset is the expensive part of this feature, so the pass
has one rule beyond "generate everything": an asset that did not move at all
has nothing to explain, and asking anyway produces exactly the filler the
prompt spends most of its rules forbidding.

USD is the exception and the reason the rule is written against the measured
percentage rather than the `flat` label: its rate column is always 1.0, so it
reads 0.00% by construction, not because the dollar stood still.
"""

import asyncio

import pytest

from app.news import service
from app.news.constants import ALL_SUBJECTS, BASE_CURRENCY


class _Measured:
    """Just the field `_unchanged_assets` reads off a TrendResult."""

    def __init__(self, change_percent):
        self.change_percent = change_percent


class _DB:
    """The pass only ever rolls this back; the real work is monkeypatched."""

    async def rollback(self):
        return None


@pytest.fixture
def generated(monkeypatch):
    """Record which codes reached generate_and_store instead of calling OpenAI."""
    calls = []

    async def _fake_generate(db, code, days=None, force=False):
        calls.append(code)
        return object(), True

    monkeypatch.setattr(service, "generate_and_store", _fake_generate)
    return calls


def _with_changes(monkeypatch, changes: dict[str, float | None]):
    async def _fake_compute(db, codes, window_start, window_end):
        return {code: _Measured(changes.get(code, 1.5)) for code in codes}

    monkeypatch.setattr(service, "compute_trends", _fake_compute)


def _run_pass():
    return asyncio.run(service.run_generation_pass(_DB(), days=7))


def test_an_asset_that_did_not_move_is_not_sent_to_openai(monkeypatch, generated):
    _with_changes(monkeypatch, {"EUR": 0.0})
    summary = _run_pass()
    assert "EUR" not in generated
    assert summary["unchanged"] == ["EUR"]
    assert summary["created"] == len(ALL_SUBJECTS) - 1


def test_usd_is_generated_even_though_it_always_measures_zero(monkeypatch, generated):
    """0.00% is how USD is defined, not evidence that nothing happened."""
    _with_changes(monkeypatch, {code: 0.0 for code in ALL_SUBJECTS})
    summary = _run_pass()
    assert generated == [BASE_CURRENCY]
    assert BASE_CURRENCY not in summary["unchanged"]
    assert len(summary["unchanged"]) == len(ALL_SUBJECTS) - 1


def test_a_move_too_small_to_call_a_trend_is_still_explained(monkeypatch, generated):
    """`flat` covers real moves under the threshold; only an exact 0.00 skips."""
    _with_changes(monkeypatch, {"EUR": 0.01, "GBP": -0.04})
    summary = _run_pass()
    assert "EUR" in generated and "GBP" in generated
    assert summary["unchanged"] == []


def test_an_unmeasurable_asset_is_not_treated_as_unchanged(monkeypatch, generated):
    """No data is not a flat week: let generate_and_store report the failure."""
    _with_changes(monkeypatch, {"CHF": None})
    summary = _run_pass()
    assert "CHF" in generated
    assert summary["unchanged"] == []


def test_a_failed_measurement_does_not_stop_the_run(monkeypatch, generated):
    """The skip is an optimisation; losing it must not lose the whole pass."""

    async def _boom(db, codes, window_start, window_end):
        raise RuntimeError("no database")

    monkeypatch.setattr(service, "compute_trends", _boom)
    summary = _run_pass()
    assert generated == list(ALL_SUBJECTS)
    assert summary["unchanged"] == []
