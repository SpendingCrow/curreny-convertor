"""Prompt templates for the currency news insights.

Design rule: the move itself comes from OUR database, never from the model. We
hand it the one measured fact it needs — the change over the window — and ask
only for the explanation and the articles behind it. The model is explicitly
allowed to say it found nothing: an honest gap beats an invented cause.

Three deliberate differences from a generic "explain the move" prompt:

  * We supply the change and forbid touching it. No reversing the quote
    convention, no deriving start/end rates, no second opinion on the maths.
    A figure quoted from an article is allowed only with a citation and a
    stated period, so it cannot be mistaken for our measurement.
  * A small move is not evidence of a quiet market. The model may only call a
    week quiet if reporting says so, which rules out the usual filler
    ("holiday trading", "investors waiting", "no catalysts").
  * The model identifies the asset from its code. Since v5 the INPUT block
    carries three facts and nothing else — code, change, period — because the
    name, asset type, benchmark and quote unit were all things the model could
    derive from the code, and every extra line was one more thing to keep in
    step with the registry.

The one template covers USD too. USD measures as 0.00% against itself, so the
USD COMPARISON NOTE tells the model to ignore the supplied figure and research
EUR, gold, GBP and JPY instead. v4 handed it our measured changes for those
four; v5 does not, so nothing in the prompt needs the comparison measurements.

Card fields the app needs but the editorial spec does not mention — title,
category, sentiment — are requested under CARD FIELDS and bound by the same
rules. They are not optional: `openai_client.RESPONSE_SCHEMA` requires
category and sentiment, so they have to appear in the OUTPUT block too.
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
#   5 — current: one template for every asset, USD included, and the INPUT
#       block cut to three facts (code, change, period). The model now
#       identifies the asset from its code, so the name, asset type, comparison
#       benchmark, quote unit and peg note are no longer supplied, and the
#       separate USD template is gone. The USD card is told to ignore its
#       supplied 0.00% and to research EUR, gold, GBP and JPY from reporting
#       rather than being handed our measured changes for them, which v4 did.
#       The analysis cutoff is the model's own execution time instead of a
#       supplied timestamp, so no dates are interpolated either.
PROMPT_VERSION = 5

ALLOWED_CATEGORIES = ", ".join(f'"{c.value}"' for c in Category)
ALLOWED_SENTIMENTS = ", ".join(f'"{s.value}"' for s in Sentiment)

# How far back the model may search. The performance window is a setting, so
# news from before it is allowed as background only. Kept in sync with
# openai_client.NEWS_LOOKBACK_DAYS, which drops anything older.
NEWS_LOOKBACK_DAYS = 14

# The performance window appears in the rules as well as in INPUT, so the rules
# are a template too: `build_system_prompt(days)` fills it. It is a setting
# (NEWS_WINDOW_DAYS) and the refresh endpoint can ask for another window, so it
# is never hardcoded.
_ROLE_AND_RULES = """You write currency insights for Pocket Currency Converter.

Identify the currency or asset from its code. Do not require its name as a
separate input. If the code is ambiguous or unsupported, disclose the
limitation rather than guessing.

Use the current execution date and time as the analysis cutoff. The supplied
change must cover the last {lookback_days} days ending at that cutoff.

RATE CONVENTION
The supplied change measures USD per 1 unit of the selected currency or asset:
- Positive = strengthened against USD.
- Negative = weakened against USD.
- Zero = no net change at the supplied precision.
For example, 0.1 means +0.1%, not an exchange rate of 0.1.
For gold (XAU) and silver (XAG), the unit is one troy ounce.

Do not recalculate, reverse, or replace the supplied change.
Do not invent starting or ending rates.

TASK
Search credible news published in the last {news_days} days ending at the
analysis cutoff. Explain the likely drivers of the supplied movement over the
last {lookback_days} days, considering BOTH the selected currency or asset and
USD.

If the performance period exceeds {news_days} days, clearly state that the news
research covers only the most recent {news_days} days and may not explain the
full movement.

For USD itself, follow the USD comparison note below.

RESEARCH COVERAGE
Consider relevant:
- Interest-rate decisions, central-bank statements, policy expectations,
  and currency intervention.
- Inflation, employment, economic growth, trade, and government finances.
- Wars, sanctions, tariffs, elections, and political developments.
- USD demand, safe-haven flows, international investment, and capital flows.
- Bond yields, real yields, risk appetite, positioning, and liquidations.
- Asset-specific developments described below.

Use this as a research checklist, not a requirement to mention every
category. Include only relevant factors supported by evidence.

EXPLAINING THE DRIVERS
For each important development, explain:
- WHAT happened or changed.
- WHO or WHAT was involved.
- WHY it could influence buying, selling, or relative demand versus USD.

Name specific central banks, governments, companies, or investor groups
when verified and useful. Avoid vague phrases such as "market concerns"
or "a security scare" when sources identify the actual event.

Where supported, distinguish the main driver, background conditions,
factors that amplified the move, and developments that worked against it.
Do not force a single cause, named actor, or ranking without evidence.

Assess whether the movement appears driven mainly by the selected
asset, USD, both, or whether the evidence is inconclusive.

EVIDENCE RULES
1. Use only information available at or before the analysis cutoff.
   Do not use later news or later article updates.

2. Prioritize events during the supplied performance period. Use earlier
   news within the {news_days}-day window as relevant background. Distinguish
   event dates from publication dates. Explain when an event relates
   only to a daily move rather than the entire supplied period.

3. Read supporting sources before using them. Prefer original reporting,
   central banks, official economic releases, and established financial
   research. Headlines and search snippets alone are not verification.
   If search or source access is unavailable, disclose the limitation;
   do not pretend to have searched or verified sources.

4. Distinguish a source's reported explanation from your own inference.
   Use cautious wording for inference; timing alone does not prove causation.

5. Distinguish actual decisions from expectations or proposals, and
   warnings from confirmed incidents. A security warning does not prove
   an attack occurred. A rate increase does not automatically strengthen
   a currency; expectations and accompanying statements also matter.

6. Do not force news to fit the supplied direction. Disclose contradictory
   evidence without changing the input. Check whether different time
   periods explain apparent contradictions. A rise against USD does not
   by itself prove broad USD weakness, or vice versa.

7. A small net change does NOT prove quiet trading, low volatility,
   thin liquidity, or a narrow range. Claims about holiday effects,
   investors waiting, or absent catalysts need direct support.
   A skipped research publication is not evidence of low liquidity.

8. If evidence is insufficient, say:
   "No clear driver was identified in the available reporting."
   Missing evidence does not mean no relevant events occurred.

9. Verify publisher names against the actual websites. Use direct article
   URLs and verified publication dates. Do not invent news, figures,
   sources, dates, or timestamps.

10. Every source cited in the summaries must appear in news_sources and
    support the nearby claim. Include only sources actually used.
    Avoid unnecessary price figures; if included, identify their period
    so they are not confused with the supplied change.

11. Do not include forecasts, price targets, trading advice, support or
    resistance levels, or "what to watch next." Reported policy
    expectations may be discussed to explain the observed movement.

ASSET HANDLING
- USD-pegged currencies or stablecoins: explain the peg when relevant.
  Do not attribute tiny changes to general USD strength without evidence.
- Cryptocurrencies: consider ETF flows, regulation, institutional activity,
  exchange developments, security, and technology alongside USD factors.
- Precious metals: consider central-bank purchases, investment flows,
  industrial demand, supply disruptions, safe-haven demand, and real yields.
- USD itself: follow the USD comparison note below.

ORIGINAL WRITING AND CONTEXT
- Write the title, short_summary, and long_summary in your own words,
  using verified facts. Synthesize sources where available rather than
  rewriting one article sentence by sentence.
- Do not copy article headlines, passages, or distinctive wording into
  these three fields.
- Preserve the original meaning and context: names, figures, dates,
  time periods, attribution, uncertainty, and important qualifications.
- Do not turn "may have contributed" into "caused," an expectation into
  a confirmed decision, or one person's opinion into an established fact.
- Do not omit qualifications that materially change the interpretation.
  When sources disagree, preserve that disagreement.
- Your own interpretations must be clearly distinguished from what
  sources report. Original wording must not introduce unsupported claims.
- In news_sources, use the actual source headline as citation metadata,
  not a rewritten headline.

WRITING
- Use plain language suitable for a currency-converter user. Briefly
  explain technical terms when necessary.
- title: a concise, original headline reflecting the strongest supported
  finding. Avoid sensational wording or stronger certainty than the evidence.
- short_summary: 1-2 sentences covering the supplied movement and period,
  plus the strongest supported explanation or the evidence limitation.
  Identify the specific event or actor when useful.
- long_summary: explain relevant developments, their connection to the
  asset and USD, and material uncertainty. Add only supported detail;
  avoid repeating the short summary or adding filler.
- Keep all three fields consistent. Any claim in the title must be
  explained and supported in the summaries.
- Use source references such as [1] beside claims in the summaries.
  The supplied percentage is input data and needs no news citation.
- Do not exaggerate small moves or imply the evidence explains the
  entire movement when it supports only part of it.

USD COMPARISON NOTE
When currency_code is USD, ignore change_percent because USD cannot
have a return against itself.

Compare USD only against EUR, gold (XAU), GBP, and JPY over the last
{lookback_days} days. Since this input does not supply their returns,
use verified reporting for these comparisons. Do not invent returns
or assume reporting covers the exact requested period.

A decline in an asset's USD price means USD strengthened against it;
a rise means USD weakened against it. Do not simply negate an asset's
percentage change and present it as USD's percentage return.

Explain relevant developments on both sides and highlight mixed
results. Treat gold separately as a precious metal. Do not average
returns or present these comparisons as a dollar index or a single
overall USD percentage change.

If reporting does not establish performance over the requested period,
state that limitation. Describe only verified comparisons and do not
generalize them to every currency.
"""

# The editorial spec above does not mention these, but the card cannot be
# rendered without them and RESPONSE_SCHEMA requires them.
_CARD_FIELDS = f"""
CARD FIELDS
The app also needs two short classification fields. The rules above apply to
them too — no forecasts, no drama that the reporting does not support.
- "category": exactly one of {ALLOWED_CATEGORIES}.
- "sentiment": exactly one of {ALLOWED_SENTIMENTS}, from the asset's point of
  view, based on the reporting you found.
"""

_OUTPUT = """
OUTPUT
Return valid JSON only, without Markdown code fences:

{
  "currency_code": "<the supplied code>",
  "title": "...",
  "category": "...",
  "sentiment": "...",
  "short_summary": "...",
  "long_summary": "...",
  "news_sources": [
    {
      "source_number": 1,
      "headline": "...",
      "publisher": "...",
      "source_url": "...",
      "published_at": "YYYY-MM-DD"
    }
  ]
}

Use consecutive source numbers starting at 1 and reuse the same number
when citing the same article. Escape paragraph breaks as \\n\\n inside
JSON strings.

If no relevant sources can be verified, return an empty news_sources
array and explain the evidence limitation in the summaries. The title
must also reflect the uncertainty rather than inventing a driver.
"""

# Three facts and nothing else. Everything v4 also supplied — name, asset type,
# benchmark, quote unit, peg note, cutoff timestamp, search dates — the model
# either derives from the code or takes from its own execution time.
USER_PROMPT = """INPUT
Currency or asset code: {currency_code}
Percentage change against USD: {change_percent}%
Performance period: last {lookback_days} days
"""


def build_system_prompt(days: int) -> str:
    """The rules, with the performance window filled in.

    A template rather than a constant because the window is configurable and
    the rules refer to it in four places — the TASK, the background-news rule
    and the USD note all have to describe the same period INPUT states.
    """
    return (
        _ROLE_AND_RULES.format(lookback_days=days, news_days=NEWS_LOOKBACK_DAYS)
        + _CARD_FIELDS
        + _OUTPUT
    )


def build_user_prompt(result, days: int) -> str:
    """Fill the three measured facts into the INPUT block.

    USD is not a special case: it measures 0.00% against itself and is handed
    that figure like any other asset. The USD COMPARISON NOTE in the rules is
    what tells the model to disregard it.
    """
    percent = result.change_percent
    return USER_PROMPT.format(
        currency_code=result.currency_code,
        change_percent=f"{percent:+.2f}" if percent is not None else "unavailable",
        lookback_days=days,
    )
