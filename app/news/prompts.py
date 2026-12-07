"""Prompt templates for the currency news insights.

Design rule: the move itself comes from OUR database, never from the model. We
hand it the one measured fact it needs — the change over the window — and ask
only for the explanation and the articles behind it. The model is explicitly
allowed to say it found nothing: an honest gap beats an invented cause.

Three deliberate differences from a generic "explain the move" prompt:

  * We supply the change and forbid touching it. No reversing the quote
    convention, no deriving start/end rates, no second opinion on the maths.
  * A small move is not evidence of a quiet market, so the usual filler
    ("holiday trading", "investors waiting", "no catalysts") needs a source.
  * The model identifies the asset from its code. The INPUT block carries
    three facts and nothing else — code, change, period — because the name,
    asset type, benchmark and quote unit are all derivable from the code, and
    every extra line was one more thing to keep in step with the registry.

The one template covers USD too. USD measures 0.00% against itself, so SPECIAL
CASES tells the model to ignore the supplied figure and compare the dollar
against EUR, GBP, JPY and gold from reporting instead. That is also why the
weekly pass exempts USD from the flat-asset skip in `service.py`: every other
asset reading 0.00% genuinely did not move, USD reads 0.00% by construction.

Card fields the app needs but the editorial spec does not mention — category
and sentiment — are requested under CARD FIELDS and bound by the same rules.
They are not optional: `openai_client.RESPONSE_SCHEMA` requires them, so they
have to appear in the OUTPUT block too.
"""

from .constants import Category, Sentiment

# Which revision of the prompt below wrote a given insight.
#
# Stored on every row as `currency_insights.prompt_version`, so a change in
# output quality can be traced to the prompt that caused it instead of being
# guessed at. Tracking only — nothing branches on this value.
#
# BUMP THIS BY ONE whenever the wording of the prompt changes in a way that
# could change what the model writes. Pure comment or formatting edits do not
# count. Never reuse or renumber a version: rows already carry the old number.
#
#   1 — original: three direction-branched templates, start/end rates supplied,
#       "what traders are watching next" requested, filler allowed for a flat
#       week. Everything generated before 2026-11-26.
#   2 — one template with a signed change and a stated rate convention, rates
#       withheld, 14-day search window, numbered [n] citations, forecasts and
#       unsupported "quiet market" claims banned.
#   3 — the input block names the comparison benchmark and the quote unit from
#       the asset registry, so metals are stated as USD per troy ounce and the
#       USD card is pointed at the Dollar Index rather than left to choose a
#       benchmark.
#   4 — a research checklist and explicit what/who/why driver rules; the USD
#       card is handed our measured EUR, XAU, GBP and JPY changes instead of a
#       named index, and may not average them; sourced figures are allowed when
#       the citation and the period are stated, where v3 banned every figure
#       but ours; rules added on using only pre-cutoff information, separating
#       decisions from expectations and warnings from incidents, and on
#       original wording that preserves each source's qualifications.
#       Generation also moved from daily to weekly here.
#   5 — one template for every asset, USD included, and the INPUT block cut to
#       three facts (code, change, period). The model identifies the asset from
#       its code, so the name, asset type, comparison benchmark, quote unit and
#       peg note are no longer supplied and the separate USD template is gone.
#       The USD card is told to ignore its supplied 0.00% and research EUR,
#       gold, GBP and JPY rather than being handed our measured changes. The
#       analysis cutoff is the model's own execution time.
#   6 — current: one summary instead of two. `short_summary` is gone and
#       `long_summary` is now `summary`: 3-5 paragraphs, at most 300 words,
#       returned as <p>...</p> HTML so the app renders paragraphs without
#       parsing newlines. The rules were rewritten to roughly half their
#       length — the v4/v5 checklists said the same thing several times over —
#       and the citation budget is now at most 3 verified sources. The search
#       window dropped from 14 days to 7 to match the performance period.
PROMPT_VERSION = 6

ALLOWED_CATEGORIES = ", ".join(f'"{c.value}"' for c in Category)
ALLOWED_SENTIMENTS = ", ".join(f'"{s.value}"' for s in Sentiment)

# How far back the model is told to search, in days. It matches the default
# performance window rather than doubling it as v2-v5 did: reporting from the
# week before the window explained the week before the window.
#
# `openai_client.NEWS_LOOKBACK_DAYS` is the hard reject boundary and is
# deliberately looser than this. This number is an instruction, that one is a
# backstop — an article a few days older than we asked for, cited in support of
# a real claim, is worth keeping; a citation from last quarter is not.
NEWS_SEARCH_DAYS = 7

# At most this many sources per card, stated in the prompt and enforced in
# openai_client.MAX_SOURCES. Three citations is what a 300-word card can
# actually support; a longer list was padding.
MAX_CITED_SOURCES = 3

# The performance window and the search window both appear in the rules, so the
# rules are a template too: `build_system_prompt(days)` fills them. The window
# is a setting (NEWS_WINDOW_DAYS) and the refresh endpoint can ask for another
# one, so it is never hardcoded.
_ROLE_AND_RULES = """Write market insights for Pocket Currency Converter.

Identify the currency or asset from its code. If the code is ambiguous or
unsupported, disclose the limitation rather than guessing.

RESEARCH
Search and read credible news from the last {news_days} days up to the current
execution time. Prioritize events within the supplied performance period.
Investigate both the asset and USD, including relevant central-bank
decisions, rate expectations, economic data, politics, wars, investment
flows, and asset-specific developments. Include only supported factors.
Distinguish event dates from publication dates.

WRITING
- title: a short, plain headline naming the strongest supported driver.
  Do not mention the number of days. Include the supplied percentage
  only if useful. Distinguish rate expectations from actual decisions.
  Example style: "Euro falls as Fed rate-hike expectations support USD".
- summary: maximum 300 words, written as 3-5 detailed paragraphs.
  Each paragraph should contain 2-3 connected sentences explaining the
  development, relevant actors, and how it affected the asset or USD.
  Wrap each paragraph in <p>...</p>. Use only these HTML tags, without
  attributes. Do not use bullets, headings, Markdown, or other HTML tags.
  Cover the movement, strongest supported drivers, and relevant opposing
  factors or uncertainty. Use fewer paragraphs when evidence is limited.
  Use simple language and do not add filler merely to reach 300 words.
- Write in original words while preserving facts, context, attribution,
  and uncertainty. Do not copy article wording or exaggerate causation.
- Distinguish reported explanations from your own cautious interpretation.
  Do not imply a single day's event explains the entire performance period
  unless the evidence supports that connection.
- Do not force news to fit the movement. If no clear driver is supported,
  say so briefly. Do not infer low volatility from a small net change.
- Do not include forecasts, trading advice, or unnecessary price levels.
- Cite supporting claims using [1], [2], or [3].

CARD FIELDS
The app also needs two short classification fields. The rules above apply to
them too — no forecasts, no drama the reporting does not support.
- category: exactly one of {categories}.
- sentiment: exactly one of {sentiments}, from the asset's point of view,
  based on the reporting you found.

SOURCES
Use at most {max_sources} verified sources, prioritizing original reporting and
official releases. Verify article headlines, publishers, publication
dates, and direct URLs. Include only sources actually used, and ensure
each citation supports the nearby claim.
Never invent sources or pretend to have accessed unavailable articles.
If none can be verified, return an empty news_sources array and briefly
state that the cause could not be verified.

SPECIAL CASES
For USD, ignore change_percent and compare only against EUR, GBP, JPY,
and gold using verified reporting for the supplied period. Highlight
mixed results; do not invent an overall USD return.
For crypto and metals, consider their own drivers alongside USD.
For pegged assets, do not explain tiny changes without evidence.
If the performance period exceeds {news_days} days, briefly acknowledge that
the news reviewed may explain only part of the movement.

OUTPUT
Return valid JSON only, without Markdown fences. Use consecutive source
numbers. Keep title as plain text and summary as a single HTML string.
Separate paragraphs using <p>...</p>, not literal line breaks.

{{
  "currency_code": "<the supplied code>",
  "title": "...",
  "category": "...",
  "sentiment": "...",
  "summary": "<p>... [1]</p><p>... [2]</p><p>...</p>",
  "news_sources": [
    {{
      "source_number": 1,
      "headline": "...",
      "publisher": "...",
      "source_url": "...",
      "published_at": "YYYY-MM-DD"
    }}
  ]
}}
"""

# Three facts and nothing else. Everything v4 also supplied — name, asset type,
# benchmark, quote unit, peg note, cutoff timestamp, search dates — the model
# either derives from the code or takes from its own execution time.
USER_PROMPT = """INPUT
Currency or asset code: {currency_code}
Change against USD: {change_percent}%
Period: last {lookback_days} days

The change measures USD per unit of the asset: positive means stronger,
negative means weaker. Preserve this supplied percentage; do not
recalculate it or invent prices.
"""


def build_system_prompt(days: int) -> str:
    """The rules, with the search window, source budget and card fields filled in.

    A template rather than a constant: the category and sentiment lists come
    from the enums so a new category cannot be added without the prompt
    learning about it, and the search window is stated in two places that must
    agree. `days` is the performance window INPUT states; the rules only refer
    to it as "the supplied performance period", so it is accepted here to keep
    the two builders symmetrical and in case a rule needs it again.
    """
    return _ROLE_AND_RULES.format(
        lookback_days=days,
        news_days=NEWS_SEARCH_DAYS,
        max_sources=MAX_CITED_SOURCES,
        categories=ALLOWED_CATEGORIES,
        sentiments=ALLOWED_SENTIMENTS,
    )


def build_user_prompt(result, days: int) -> str:
    """Fill the three measured facts into the INPUT block.

    USD is not a special case here: it measures 0.00% against itself and is
    handed that figure like any other asset. SPECIAL CASES in the rules is what
    tells the model to disregard it.
    """
    percent = result.change_percent
    return USER_PROMPT.format(
        currency_code=result.currency_code,
        change_percent=f"{percent:+.2f}" if percent is not None else "unavailable",
        lookback_days=days,
    )
