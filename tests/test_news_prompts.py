"""Tests for what the generation prompt actually says.

The prompt is where the "OpenAI supplies words, the database supplies numbers"
rule is enforced, so the things worth testing are the figures we hand over and
the ones we refuse to: the supplied change is never reversed or recomputed
here, and the USD card is given our measured comparisons rather than a
yardstick of the model's choosing.
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from app.news.constants import USD_COMPARISONS, AssetType, get_asset
from app.news.prompts import (
    PROMPT_VERSION,
    SYSTEM_PROMPT,
    build_user_prompt,
)

WINDOW_END = datetime(2026, 12, 4, 6, 0, tzinfo=timezone.utc)
WINDOW_START = WINDOW_END - timedelta(days=7)


@dataclass
class _Result:
    """The fields of TrendResult that the prompt reads, without a database."""

    currency_code: str
    currency_name: str
    asset_type: AssetType
    change_percent: float | None = None
    trend: str = "stronger"
    window_start: datetime = WINDOW_START
    window_end: datetime = WINDOW_END
    comparisons: dict[str, float | None] = field(default_factory=dict)


def _eur(**overrides):
    base = {
        "currency_code": "EUR",
        "currency_name": "Euro",
        "asset_type": AssetType.FIAT,
        "change_percent": 0.84,
    }
    base.update(overrides)
    return _Result(**base)


def _usd(comparisons=None):
    return _Result(
        currency_code="USD",
        currency_name="US Dollar",
        asset_type=AssetType.FIAT,
        comparisons=comparisons if comparisons is not None else {},
    )


# --------------------------------------------------------------------------
# The measured change
# --------------------------------------------------------------------------


def test_the_supplied_change_is_signed_and_rounded_to_two_places():
    assert "Change over the last 7 days: +0.84%" in build_user_prompt(_eur(), 7)


def test_a_negative_change_keeps_its_sign():
    assert "-1.20%" in build_user_prompt(_eur(change_percent=-1.2), 7)


def test_a_missing_change_is_stated_as_unavailable_not_as_zero():
    """A zero would read as a flat week; we have simply not measured it."""
    prompt = build_user_prompt(_eur(change_percent=None), 7)
    assert "unavailable" in prompt
    assert "0.00%" not in prompt


def test_no_start_or_end_rate_is_handed_over():
    """Rates are withheld so the model cannot re-derive a change we measured."""
    prompt = build_user_prompt(_eur(), 7)
    assert "start" not in prompt.lower()
    assert "end rate" not in prompt.lower()


def test_the_window_in_the_prompt_is_the_window_asked_for():
    prompt = build_user_prompt(_eur(), 7)
    assert "2026-11-27 to 2026-12-04" in prompt   # performance window
    assert "2026-11-20 and 2026-12-04" in prompt  # 14-day search window


def test_a_metal_states_its_quote_unit():
    gold = _Result("XAU", "Gold", AssetType.METAL, change_percent=2.0)
    assert "Quoted as: USD per troy ounce" in build_user_prompt(gold, 7)


def test_a_currency_states_no_quote_unit():
    assert "Quoted as" not in build_user_prompt(_eur(), 7)


# --------------------------------------------------------------------------
# The USD card
# --------------------------------------------------------------------------


def test_usd_is_not_compared_with_itself():
    prompt = build_user_prompt(_usd(), 7)
    assert "no percentage change is measured for USD itself" in prompt
    assert "Change over the last" not in prompt


def test_usd_is_given_every_measured_comparison():
    prompt = build_user_prompt(
        _usd({"EUR": 0.84, "XAU": -1.2, "GBP": 0.11, "JPY": 2.31}), 7
    )
    assert "- EUR (Euro): +0.84%" in prompt
    assert "- XAU (Gold): -1.20%" in prompt
    assert "- GBP (British Pound): +0.11%" in prompt
    assert "- JPY (Japanese Yen): +2.31%" in prompt


def test_an_unmeasurable_comparison_is_disclosed_rather_than_dropped():
    """A silently missing line would read as though we never tracked the asset."""
    prompt = build_user_prompt(_usd({"EUR": 0.84, "XAU": None}), 7)
    assert "- XAU (Gold): unavailable" in prompt
    assert "- GBP (British Pound): unavailable" in prompt
    assert "- JPY (Japanese Yen): unavailable" in prompt


def test_every_comparison_asset_appears_in_the_usd_prompt():
    prompt = build_user_prompt(_usd(), 7)
    for code in USD_COMPARISONS:
        assert code in prompt
        assert get_asset(code) is not None, f"{code} is not in the asset registry"


def test_the_usd_prompt_forbids_an_index_or_an_average():
    prompt = build_user_prompt(_usd(), 7)
    assert "do not average them" in prompt.lower()
    assert "dollar index" in prompt.lower()


# --------------------------------------------------------------------------
# The standing rules
# --------------------------------------------------------------------------


def test_the_prompt_version_is_the_one_this_wording_was_written_for():
    """A bump without a changelog entry above the constant is the mistake."""
    assert PROMPT_VERSION == 4


def test_forecasts_and_invented_figures_stay_banned():
    lowered = SYSTEM_PROMPT.lower()
    assert "do not include forecasts" in lowered
    assert "what to watch next" in lowered
    assert "do not invent starting or ending rates" in lowered
    assert "never state an alternative rate or percentage" in lowered


def test_a_quiet_market_still_needs_evidence():
    assert "does NOT prove quiet trading" in SYSTEM_PROMPT


def test_the_honest_gap_sentence_is_the_one_the_card_falls_back_to():
    assert (
        "No clear driver was identified in the available reporting." in SYSTEM_PROMPT
    )


def test_no_day_count_is_hardcoded_in_the_standing_rules():
    """The window is configurable, so only the INPUT block may state its length."""
    assert "7 days" not in SYSTEM_PROMPT
    assert "7-day" not in SYSTEM_PROMPT
