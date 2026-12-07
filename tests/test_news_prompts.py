"""Tests for what the generation prompt actually says.

The prompt is where the "OpenAI supplies words, the database supplies numbers"
rule is enforced, so the things worth testing are the figures we hand over and
the ones we refuse to.

The INPUT block is three facts — code, change, period — and there is one
template for every asset including USD. Most of these tests are therefore
about what is NOT in the prompt: a name, an asset type, a benchmark, a quote
unit or a date would each be a fact the model could derive or a fact we would
have to keep in step with the registry.

Since v6 the card has one body instead of two, and it is HTML, so the rules
have to ask for exactly the shape `openai_client` will accept.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from app.news.constants import Category, Sentiment
from app.news.prompts import (
    MAX_CITED_SOURCES,
    NEWS_SEARCH_DAYS,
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
    assert "Change against USD: +0.84%" in prompt


def test_a_negative_change_keeps_its_sign():
    assert "-1.20%" in build_user_prompt(_eur(change_percent=-1.2), 7)


def test_a_missing_change_is_stated_as_unavailable_not_as_zero():
    """A zero would read as a flat week; we have simply not measured it."""
    prompt = build_user_prompt(_eur(change_percent=None), 7)
    assert "unavailable" in prompt
    assert "0.00%" not in prompt


def test_the_period_in_the_prompt_is_the_window_asked_for():
    assert "Period: last 7 days" in build_user_prompt(_eur(), 7)
    assert "Period: last 30 days" in build_user_prompt(_eur(), 30)


def test_the_supplied_change_may_not_be_recalculated():
    prompt = build_user_prompt(_eur(), 7)
    assert "Preserve this supplied percentage" in prompt
    assert "do not" in prompt and "recalculate it or invent prices" in prompt


def test_no_start_or_end_rate_is_handed_over():
    """Rates are withheld so the model cannot re-derive a change we measured."""
    prompt = build_user_prompt(_eur(), 7).lower()
    assert "start rate" not in prompt
    assert "end rate" not in prompt


# --------------------------------------------------------------------------
# What the INPUT block does not carry
# --------------------------------------------------------------------------


def test_the_input_block_is_only_the_three_facts():
    """One line per fact. A fourth line means something crept back in."""
    block = build_user_prompt(_eur(), 7).split("\n\n")[0]
    lines = [line for line in block.strip().splitlines() if line]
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


# --------------------------------------------------------------------------
# The one summary (v6)
# --------------------------------------------------------------------------


def test_only_one_summary_is_requested():
    """short_summary is gone; asking for it again would store a field nothing reads."""
    assert "short_summary" not in RULES
    assert "long_summary" not in RULES
    assert '"summary": "<p>' in RULES


def test_the_summary_shape_matches_what_the_validator_will_accept():
    """`_clean_summary_html` keeps <p> and escapes the rest, so ask for only <p>."""
    assert "Wrap each paragraph in <p>...</p>" in RULES
    assert "Use only these HTML tags, without" in RULES
    assert "Do not use bullets, headings, Markdown, or other HTML tags." in RULES
    assert "not literal line breaks" in RULES


def test_the_summary_length_is_stated_as_a_maximum_and_a_paragraph_count():
    assert "maximum 300 words" in RULES
    assert "3-5 detailed paragraphs" in RULES
    assert "do not add filler merely to reach 300 words" in RULES


def test_the_title_rules_keep_the_day_count_out_of_the_headline():
    assert "Do not mention the number of days." in RULES


# --------------------------------------------------------------------------
# Sources
# --------------------------------------------------------------------------


def test_the_citation_budget_matches_the_validator():
    assert f"Use at most {MAX_CITED_SOURCES} verified sources" in RULES
    assert "Cite supporting claims using [1], [2], or [3]." in RULES


def test_an_unverifiable_card_ships_with_no_sources_rather_than_invented_ones():
    assert "Never invent sources" in RULES
    assert "return an empty news_sources array" in RULES


def test_the_search_window_is_stated_and_does_not_move_with_the_period():
    """It is the news window, not the performance window; both appear as 7 here."""
    for days in (7, 30):
        assert (
            f"Search and read credible news from the last {NEWS_SEARCH_DAYS}"
            in build_system_prompt(days)
        )


def test_a_longer_performance_period_must_be_disclosed():
    assert (
        f"If the performance period exceeds {NEWS_SEARCH_DAYS} days" in RULES
    )


# --------------------------------------------------------------------------
# The USD card
# --------------------------------------------------------------------------


def test_usd_goes_through_the_same_template_as_everything_else():
    """It measures 0.00% against itself and is handed that like any asset."""
    prompt = build_user_prompt(_Result("USD", change_percent=0.0), 7)
    assert "Currency or asset code: USD" in prompt
    assert "Change against USD: +0.00%" in prompt


def test_the_rules_tell_the_model_to_ignore_the_usd_percentage():
    assert "For USD, ignore change_percent" in RULES


def test_the_usd_comparison_set_is_named_and_may_not_be_averaged():
    assert "compare only against EUR, GBP, JPY," in RULES
    assert "and gold using verified reporting" in RULES
    assert "do not invent an overall USD return" in RULES


# --------------------------------------------------------------------------
# The standing rules
# --------------------------------------------------------------------------


def test_the_prompt_version_is_the_one_this_wording_was_written_for():
    """A bump without a changelog entry above the constant is the mistake."""
    assert PROMPT_VERSION == 6


def test_forecasts_and_trading_advice_stay_banned():
    assert "Do not include forecasts, trading advice" in RULES


def test_a_small_move_is_still_not_evidence_of_a_quiet_market():
    assert "Do not infer low volatility from a small net change." in RULES


def test_the_model_may_say_it_found_nothing():
    assert "If no clear driver is supported," in RULES
    assert "state that the cause could not be verified" in RULES


def test_reported_explanations_stay_separate_from_the_models_own_reading():
    assert "Distinguish reported explanations from your own cautious" in RULES
    assert "Distinguish event dates from publication dates." in RULES


def test_the_card_fields_the_response_schema_requires_are_asked_for():
    """RESPONSE_SCHEMA marks category and sentiment required; so must the text."""
    assert "category: exactly one of" in RULES
    assert "sentiment: exactly one of" in RULES
    assert '"category": "..."' in RULES
    assert '"sentiment": "..."' in RULES


def test_every_allowed_category_and_sentiment_is_listed():
    """The lists come from the enums, so a new one cannot be forgotten here."""
    for category in Category:
        assert f'"{category.value}"' in RULES
    for sentiment in Sentiment:
        assert f'"{sentiment.value}"' in RULES
