"""Calls OpenAI for a currency insight, then distrusts what comes back.

Three layers keep the output honest:
  1. Web search is on, and the system prompt forbids citing anything not
     retrieved in the call.
  2. A strict JSON schema, so there is no prose to parse.
  3. This module validates every field before it reaches the database — bad URLs
     and out-of-window articles are dropped, not cleaned up or guessed at.

If nothing survives validation we save the insight with zero sources. We never
invent a link to make a card look complete.

The summary carries [1]-style markers, so source order matters: we keep the
model's own `source_number` ordering and store it, rather than re-sorting by
date. A marker pointing at a source we dropped is left dangling — a wrong link
is worse than a missing one.

Since prompt v6 the summary is HTML — paragraphs wrapped in <p>, nothing else —
because the app renders it directly. That makes it the one field here that
reaches a browser as markup, so `_clean_summary_html()` escapes every tag but
<p> instead of trusting the prompt to have been obeyed.
"""

import asyncio
import html
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from app.core.config import env_var

from .constants import DEFAULT_CATEGORY, Category, Sentiment
from .prompts import MAX_CITED_SOURCES, build_system_prompt, build_user_prompt

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
BACKOFF_SECONDS = (2, 8)

# The hard boundary for a citation: anything published more than this long
# before the window is about something else and gets dropped.
#
# Deliberately looser than prompts.NEWS_SEARCH_DAYS (7), which is what the
# model is *told* to search. The prompt is the instruction, this is the
# backstop: an article a few days older than we asked for, cited in support of
# a real claim, is worth keeping — one from last quarter is not.
NEWS_LOOKBACK_DAYS = timedelta(days=14)

# Published-after-the-cutoff tolerance. Publishers date articles in their own
# timezone, so a few hours of overhang is normal; a day of it is not.
PUBLISH_DATE_SLACK = timedelta(days=1)

# Matches prompts.MAX_CITED_SOURCES, which asks for at most three.
MAX_SOURCES = MAX_CITED_SOURCES

_ALLOWED_CATEGORIES = {c.value for c in Category}
_ALLOWED_SENTIMENTS = {s.value for s in Sentiment}

RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {
        # Echoed back only so a mixed-up response is detectable; we store our
        # own code, never this one.
        "currency_code": {
            "type": "string",
            "description": "The code supplied in the prompt, echoed back",
        },
        "title": {"type": "string", "description": "News-style headline, 6-12 words"},
        "category": {"type": "string", "enum": sorted(_ALLOWED_CATEGORIES)},
        "sentiment": {"type": "string", "enum": sorted(_ALLOWED_SENTIMENTS)},
        "summary": {
            "type": "string",
            "description": (
                "3-5 paragraphs, max 300 words, each wrapped in <p>...</p>. "
                "No other HTML, no Markdown."
            ),
        },
        "news_sources": {
            "type": "array",
            "description": (
                "Only articles actually retrieved via web search, and only "
                "those actually cited in the summary. May be empty."
            ),
            "items": {
                "type": "object",
                "properties": {
                    "source_number": {
                        "type": "integer",
                        "description": "1-based; matches the [n] markers in the summary",
                    },
                    "headline": {"type": "string"},
                    "publisher": {"type": "string"},
                    "source_url": {"type": "string"},
                    "published_at": {
                        "type": "string",
                        "description": "ISO 8601 date or datetime",
                    },
                },
                "required": [
                    "source_number",
                    "headline",
                    "publisher",
                    "source_url",
                    "published_at",
                ],
                "additionalProperties": False,
            },
        },
    },
    "required": [
        "currency_code",
        "title",
        "category",
        "sentiment",
        "summary",
        "news_sources",
    ],
    "additionalProperties": False,
}


class InsightGenerationError(RuntimeError):
    """Raised when we could not get a usable insight out of OpenAI."""


@dataclass
class SourceDraft:
    source_number: int
    headline: str
    publisher: str | None
    source_url: str
    published_at: datetime | None


@dataclass
class InsightDraft:
    title: str
    category: str
    sentiment: str
    summary: str
    sources: list[SourceDraft] = field(default_factory=list)
    dropped_sources: int = 0


def _client():
    """Build an async OpenAI client, failing loudly if the key is missing."""
    if not env_var.OPENAI_API_KEY:
        raise InsightGenerationError(
            "OPENAI_API_KEY is not set; cannot generate news insights."
        )
    try:
        from openai import AsyncOpenAI
    except ImportError as exc:  # pragma: no cover - dependency guard
        raise InsightGenerationError(
            "The `openai` package is not installed. Run: pip install openai"
        ) from exc
    return AsyncOpenAI(
        api_key=env_var.OPENAI_API_KEY,
        timeout=env_var.NEWS_OPENAI_TIMEOUT,
    )


def _parse_published_at(raw) -> datetime | None:
    """Parse an ISO date/datetime from the model. Returns None if unparseable."""
    if not raw or not isinstance(raw, str):
        return None
    text = raw.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        # Fall back to a bare date, which is what most publishers expose.
        try:
            parsed = datetime.strptime(text[:10], "%Y-%m-%d")
        except (ValueError, IndexError):
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


# Paragraphs are the only markup the card renders. Everything else the model
# might emit — a link, a <script>, an attribute on <p> — is escaped into
# visible text rather than stripped: we show what it wrote, we just never let
# it become markup.
_OPEN_P = re.compile(r"<\s*p(?:\s[^>]*)?/?>", re.IGNORECASE)
_CLOSE_P = re.compile(r"<\s*/\s*p\s*>", re.IGNORECASE)
_OPEN_MARK = "\x00p\x00"
_CLOSE_MARK = "\x00/p\x00"

# The prompt asks for at most 300 words. A longer answer is still usable, so it
# is logged rather than truncated — cutting a summary mid-sentence would be a
# worse card than a wordy one.
SUMMARY_WORD_BUDGET = 300


def _clean_summary_html(raw) -> str:
    """Normalise the model's summary into `<p>…</p>` paragraphs and nothing else.

    Prompt v6 asks for HTML because the app renders the summary directly, which
    makes this the one field that reaches a browser as markup. "Validate at the
    boundary" therefore means assuming the prompt was ignored: <p> is restored,
    every other tag is escaped, and paragraph breaks sent as blank lines are
    turned into paragraphs so an older-style answer still renders.
    """
    if not isinstance(raw, str) or not raw.strip():
        return ""

    text = _OPEN_P.sub(_OPEN_MARK, raw.strip())
    text = _CLOSE_P.sub(_CLOSE_MARK, text)
    # Unescape first so an entity the model already escaped is not escaped
    # twice and shown as "&amp;amp;".
    text = html.escape(html.unescape(text), quote=False)

    boundary = re.compile(
        re.escape(_CLOSE_MARK) + "|" + re.escape(_OPEN_MARK) + r"|\n\s*\n"
    )
    paragraphs = [" ".join(part.split()) for part in boundary.split(text)]
    return "".join(f"<p>{part}</p>" for part in paragraphs if part)


def _validate_sources(
    raw_sources,
    window_start: datetime,
    window_end: datetime,
) -> tuple[list[SourceDraft], int]:
    """Keep only sources with a real URL and a plausible publication date."""
    kept: list[SourceDraft] = []
    seen_urls: set[str] = set()
    dropped = 0

    if not isinstance(raw_sources, list):
        return [], 0

    # window_start is only the performance window; the model is allowed to cite
    # background reporting from the week before it.
    earliest = min(window_start, window_end - NEWS_LOOKBACK_DAYS)
    latest = window_end + PUBLISH_DATE_SLACK

    for position, item in enumerate(raw_sources, start=1):
        if not isinstance(item, dict):
            dropped += 1
            continue

        url = (item.get("source_url") or "").strip()
        headline = (item.get("headline") or "").strip()

        # A citation without a working link is not a citation.
        if not url.lower().startswith(("http://", "https://")) or not headline:
            dropped += 1
            continue

        normalised = url.rstrip("/").lower()
        if normalised in seen_urls:
            dropped += 1
            continue

        published_at = _parse_published_at(item.get("published_at"))
        # An unparseable date is tolerated; a date clearly outside the window
        # means the article is about something else.
        if published_at is not None and not (earliest <= published_at <= latest):
            dropped += 1
            continue

        seen_urls.add(normalised)
        publisher = (item.get("publisher") or "").strip() or None
        number = item.get("source_number")
        if not isinstance(number, int) or number < 1:
            # The [n] markers in the text are what matter; fall back to the
            # position in the array, which is the order they were written in.
            number = position
        kept.append(
            SourceDraft(
                source_number=number,
                headline=headline[:500],
                publisher=publisher[:255] if publisher else None,
                source_url=url,
                published_at=published_at,
            )
        )
        if len(kept) >= MAX_SOURCES:
            break

    # Keep the model's numbering order so [1] is the first source shown.
    kept.sort(key=lambda s: s.source_number)
    return kept, dropped


def _validate_payload(payload: dict, result, window_start, window_end) -> InsightDraft:
    """Coerce the model's JSON into something safe to store."""
    echoed = (payload.get("currency_code") or "").strip().upper()
    if echoed and echoed != result.currency_code.upper():
        # Not fatal — we file it under the code we asked about either way — but
        # it means the model drifted off the subject, so it is worth seeing.
        logger.warning(
            "Asked about %s but the model echoed %s",
            result.currency_code, echoed,
        )

    title = (payload.get("title") or "").strip()
    # `long_summary` is accepted as a fallback so a response from a model still
    # answering the v5 shape is not thrown away; its short_summary is dropped.
    summary = _clean_summary_html(
        payload.get("summary") or payload.get("long_summary")
    )

    if not title or not summary:
        raise InsightGenerationError("Model returned an empty title or summary.")

    words = len(re.findall(r"\w+", summary))
    if words > SUMMARY_WORD_BUDGET:
        logger.info(
            "%s: summary is %s words, over the %s-word budget; keeping it",
            result.currency_code, words, SUMMARY_WORD_BUDGET,
        )

    # Anything outside our allowed list falls back to the asset-type default
    # rather than creating a new category by accident.
    category = (payload.get("category") or "").strip()
    if category not in _ALLOWED_CATEGORIES:
        category = DEFAULT_CATEGORY.get(result.asset_type, Category.FOREX).value

    sentiment = (payload.get("sentiment") or "").strip()
    if sentiment not in _ALLOWED_SENTIMENTS:
        # Fall back to what we measured ourselves.
        sentiment = result.sentiment.value

    # `sources` is accepted as a fallback for rows written by the older prompt.
    raw_sources = payload.get("news_sources")
    if raw_sources is None:
        raw_sources = payload.get("sources")
    sources, dropped = _validate_sources(raw_sources, window_start, window_end)
    if dropped:
        logger.info(
            "Dropped %s unusable source(s) for %s", dropped, result.currency_code
        )

    return InsightDraft(
        title=title[:300],
        category=category,
        sentiment=sentiment,
        summary=summary,
        sources=sources,
        dropped_sources=dropped,
    )


async def _call_openai(
    client, system_prompt: str, user_prompt: str, tool_type: str
) -> str:
    """One Responses API call with web search and a strict JSON schema."""
    response = await client.responses.create(
        model=env_var.OPENAI_MODEL,
        instructions=system_prompt,
        input=user_prompt,
        tools=[{"type": tool_type}],
        text={
            "format": {
                "type": "json_schema",
                "name": "currency_insight",
                "schema": RESPONSE_SCHEMA,
                "strict": True,
            }
        },
    )
    return response.output_text


async def generate_insight(result, days: int) -> InsightDraft:
    """Ask OpenAI why an asset moved, and return only what survives validation.

    Retries transient failures; raises InsightGenerationError when every attempt
    fails, so the caller can skip this currency without losing the others.
    """
    client = _client()
    # Both halves name the performance window, so both are built from the
    # same `days` the measurement used.
    system_prompt = build_system_prompt(days)
    user_prompt = build_user_prompt(result, days)

    # The tool was named `web_search_preview` before it was promoted; try the
    # current name first and fall back so either SDK version works.
    tool_types = ["web_search", "web_search_preview"]
    last_error: Exception | None = None

    for attempt in range(MAX_ATTEMPTS):
        tool_type = tool_types[min(attempt, len(tool_types) - 1)]
        try:
            raw = await _call_openai(client, system_prompt, user_prompt, tool_type)
            payload = json.loads(raw)
            draft = _validate_payload(
                payload, result, result.window_start, result.window_end
            )
            if not draft.sources:
                logger.warning(
                    "%s: no verifiable sources survived validation; saving the "
                    "insight without citations.",
                    result.currency_code,
                )
            return draft

        except json.JSONDecodeError as exc:
            last_error = exc
            logger.warning(
                "%s: OpenAI returned unparseable JSON (attempt %s/%s)",
                result.currency_code, attempt + 1, MAX_ATTEMPTS,
            )
        except InsightGenerationError as exc:
            last_error = exc
            logger.warning(
                "%s: invalid insight payload (attempt %s/%s): %s",
                result.currency_code, attempt + 1, MAX_ATTEMPTS, exc,
            )
        except Exception as exc:
            last_error = exc
            logger.warning(
                "%s: OpenAI call failed (attempt %s/%s): %s",
                result.currency_code, attempt + 1, MAX_ATTEMPTS, exc,
            )

        if attempt < MAX_ATTEMPTS - 1:
            await asyncio.sleep(BACKOFF_SECONDS[min(attempt, len(BACKOFF_SECONDS) - 1)])

    raise InsightGenerationError(
        f"Could not generate an insight for {result.currency_code}: {last_error}"
    )
