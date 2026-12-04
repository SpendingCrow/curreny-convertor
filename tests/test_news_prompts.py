"""Tests for what the generation prompt actually says.

The prompt is where the "OpenAI supplies words, the database supplies numbers"
rule is enforced, so the things worth testing are the figures we hand over and
the ones we refuse to.

Since v5 the INPUT block is three facts — code, change, period — and there is
one template for every asset including USD. Most of these tests are therefore
about what is NOT in the prompt: a name, an asset type, a benchmark, a quote
unit or a date would each be a fact the model could derive or a fact we would
have to keep in step with the registry.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from app.news.prompts import (
    PROMPT_VERSION,
    build_system_prompt,
    build_user_prompt,
)

WINDOW_END = datetime(2026, 12, 4, 6, 0, tzinfo=timezone.utc)
WINDOW_START = WINDOW_END - timedelta(days=7)

RULES = build_system_prompt(7)


@dataclass
class _Result:
    """The fields of TrendResult that the prompt reads, without a database."""

    currency_code: str
    change_percent: float | None = None


def _eur(**overrides):
    base = {"currency_code": "EUR", "change_percent": 0.84}
    base.update(overrides)
    return _Result(**base)


# --------------------------------------------------------------------------
# The measured change
# --------------------------------------------------------------------------


def test_the_supplied_change_is_signed_and_rounded_to_two_places():
    prompt = build_user_prompt(_eur(), 7)
    assert "Percentage change against USD: +0.84%" in prompt


def test_a_negative_change_keeps_its_sign():
    assert "-1.20%" in build_user_prompt(_eur(change_percent=-1.2), 7)


def test_a_missing_change_is_stated_as_unavailable_not_as_zero():
    """A zero would read as a flat week; we have simply not measured it."""
    prompt = build_user_prompt(_eur(change_percent=None), 7)
    assert "unavailable" in prompt
    assert "0.00%" not in prompt


def test_the_period_in_the_prompt_is_the_window_asked_for():
    assert "Performance period: last 7 days" in build_user_prompt(_eur(), 7)
    assert "Performance period: last 30 days" in build_user_prompt(_eur(), 30)


def test_no_start_or_end_rate_is_handed_over():
    """Rates are withheld so the model cannot re-derive a change we measured."""
    prompt = build_user_prompt(_eur(), 7).lower()
    assert "start" not in prompt
    assert "end rate" not in prompt


# --------------------------------------------------------------------------
# What v5 stopped sending
# --------------------------------------------------------------------------


def test_the_input_block_is_only_the_three_facts():
    """One line per fact. A fourth line means something crept back in."""
    lines = [ln for ln in build_user_prompt(_eur(), 7).strip().splitlines() if ln]
    assert lines[0] == "INPUT"
    assert len(lines) == 4, lines


def test_the_asset_name_and_type_are_not_supplied():
    """The model identifies the asset from its code."""
    prompt = build_user_prompt(_eur(), 7)
    assert "Euro" not in prompt
    assert "fiat" not in prompt


def test_no_benchmark_or_quote_unit_is_supplied():
    gold = _Result("XAU", change_percent=2.0)
    prompt = build_user_prompt(gold, 7)
    assert "Quoted as" not in prompt
    assert "troy ounce" not in prompt
    assert "Comparison currency" not in prompt


def test_no_dates_are_interpolated():
    """The cutoff is the model's own execution time, so we state no timestamp."""
    prompt = build_user_prompt(_eur(), 7)
    assert "2026" not in prompt
    assert "cutoff" not in prompt.lower()


def test_the_troy_ounce_convention_moved_into_the_standing_rules():
    """Dropping the per-asset line must not lose the fact itself."""
    assert "the unit is one troy ounce" in RULES


# --------------------------------------------------------------------------
# The USD card
# --------------------------------------------------------------------------


def test_usd_goes_through_the_same_template_as_everything_else():
    """It measures 0.00% against itself and is handed that like any asset."""
    prompt = build_user_prompt(_Result("USD", change_percent=0.0), 7)
    assert "Currency or asset code: USD" in prompt
    assert "Percentage change against USD: +0.00%" in prompt


def test_the_rules_tell_the_model_to_ignore_the_usd_percentage():
    assert "ignore change_percent because USD cannot" in RULES


def test_usd_researches_its_own_comparisons_now():
    """v4 supplied our measured changes; v5 says to use reporting instead."""
    assert "this input does not supply their returns" in RULES
    assert "use verified reporting for these comparisons" in RULES


def test_the_usd_comparison_set_is_still_named():
    for name in ("EUR", "gold (XAU)", "GBP", "JPY"):
        assert name in RULES


def test_the_usd_rules_forbid_an_index_or_an_average():
    lowered = RULES.lower()
    assert "do not average" in lowered
    assert "dollar index" in lowered


# --------------------------------------------------------------------------
# The standing rules
# --------------------------------------------------------------------------


def test_the_prompt_version_is_the_one_this_wording_was_written_for():
    """A bump without a changelog entry above the constant is the mistake."""
    assert PROMPT_VERSION == 5


def test_forecasts_and_invented_figures_stay_banned():
    lowered = RULES.lower()
    assert "do not include forecasts" in lowered
    assert "what to watch next" in lowered
    assert "do not invent starting or ending rates" in lowered
    assert "do not invent news, figures" in lowered


def test_a_quiet_market_still_needs_evidence():
    assert "does NOT prove quiet trading" in RULES


def test_the_honest_gap_sentence_is_the_one_the_card_falls_back_to():
    assert "No clear driver was identified in the available reporting." in RULES


def test_the_performance_window_in_the_rules_is_the_one_asked_for():
    """The rules name the window in several places; none may be hardcoded."""
    assert "last 7 days" in build_system_prompt(7)
    assert "last 30 days" in build_system_prompt(30)
    assert "7 days" not in build_system_prompt(30)


def test_the_search_window_stays_at_fourteen_days():
    """It is not the performance window and must not move with it."""
    for days in (7, 30):
        assert "published in the last 14 days" in build_system_prompt(days)


def test_the_card_fields_the_response_schema_requires_are_asked_for():
    """RESPONSE_SCHEMA marks category and sentiment required; so must the text."""
    assert '"category": exactly one of' in RULES
    assert '"sentiment": exactly one of' in RULES
    assert '"category": "..."' in RULES
    assert '"sentiment": "..."' in RULES
