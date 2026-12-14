"""What models cost, from the one price table in ``prices.json``, and costs as words.

Providers don't report prices through their APIs, so the table is copied by hand from
Anthropic's and OpenAI's pricing pages, in US dollars per million tokens: input, cached input,
output, and where the page has them a cache write rate and long-context rates. Every rate is a
``Decimal``, read from a string, so an amount never picks up a float's error.

The table goes stale whenever a provider changes a price or releases a model, so app-kit's
**Model prices** workflow (``python/tools/check_model_prices.py``) compares it with the pages
every week and keeps an issue open while they differ.

- ``rates_for(model)`` gives a model's ``Price``, or None. A dated snapshot such as
  ``"gpt-5-mini-2025-08-07"`` is priced as its model, as Image Description Toolkit does.
- A price can end: a promotional price has ``expires``, and the price after it follows in the
  table. ``rates_for(model, as_of=...)`` picks the one in force then.
- ``estimate(...)`` gives a cost in dollars, or raises ``Unpriced``.
- ``cost_words(amount)`` says a cost the way a person would.
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
from functools import lru_cache
from pathlib import Path
from typing import Dict, Optional, Tuple

__all__ = [
    "Price",
    "LongContext",
    "Unpriced",
    "NO_PER_TOKEN_CHARGE",
    "COST_NOT_KNOWN",
    "WHOLE_CENTS",
    "FIGURES",
    "checked",
    "table",
    "rates_for",
    "is_priced",
    "require_price",
    "estimate",
    "cost_words",
]

#: Providers that don't charge per token, and what's said instead of a price, by Image
#: Description Toolkit's names for them. "ollama cloud" is Ollama's cloud models run through
#: Ollama on this computer, on an Ollama plan; it isn't ``keys``' "ollama-cloud", the API at
#: ollama.com that takes a key.
NO_PER_TOKEN_CHARGE = {
    "ollama": "no charge",
    "ollama cloud": "Ollama plan",
    "windows-ai": "no charge",
    "apple": "no charge",
    "mlx": "no charge",
    "claude-code": "your plan",
}

#: What ``cost_words`` says when a cost isn't known.
COST_NOT_KNOWN = "cost not known"
#: ``cost_words`` styles: The Chat Place's whole cents ("6 cents", "less than a cent",
#: "nothing"), and Image Description Toolkit's two figures under ten cents ("2.1 cents",
#: "0.096 cents", "0 cents").
WHOLE_CENTS = "whole cents"
FIGURES = "figures"

_DATED_SNAPSHOT = re.compile(r"-(\d{4}-\d{2}-\d{2}|\d{8})$")
_MILLION = Decimal(1_000_000)


class Unpriced(ValueError):
    """No price is known for this model (or for the kind of tokens asked about) at that time."""


@dataclass(frozen=True)
class LongContext:
    """Rates for a prompt longer than ``above_tokens``."""
    above_tokens: int
    input: Decimal
    output: Decimal
    cached_input: Optional[Decimal] = None
    cache_write: Optional[Decimal] = None


@dataclass(frozen=True)
class Price:
    """One model's rates, US dollars per million tokens.

    ``cached_input`` is reading from the prompt cache. ``cache_write`` is writing to it, at the
    shortest cache time the page lists (Anthropic's 5 minutes, OpenAI's 30). Either is None
    when the page gives none. ``expires`` is when this price stops (aware, UTC), or None.
    ``source`` is the page the price was copied from, and ``page_name`` the model's name there.
    ``kept_for_old_records`` marks a model the provider no longer lists, priced so old records
    can still be costed.
    """
    provider: str
    model: str
    page_name: str
    input: Decimal
    output: Decimal
    cached_input: Optional[Decimal] = None
    cache_write: Optional[Decimal] = None
    expires: Optional[datetime] = None
    source: str = ""
    long_context: Optional[LongContext] = None
    kept_for_old_records: bool = False


def _dec(value) -> Optional[Decimal]:
    return None if value is None else Decimal(str(value))


def _when(text) -> Optional[datetime]:
    if not text:
        return None
    moment = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _price(provider: str, model: str, raw: dict, page: str) -> Price:
    long = raw.get("long_context")
    return Price(
        provider=provider, model=model, page_name=raw.get("page_name", model),
        input=_dec(raw["input"]), output=_dec(raw["output"]),
        cached_input=_dec(raw.get("cached_input")), cache_write=_dec(raw.get("cache_write")),
        expires=_when(raw.get("expires")), source=raw.get("source") or page,
        long_context=None if not long else LongContext(
            int(long["above_tokens"]), _dec(long["input"]), _dec(long["output"]),
            _dec(long.get("cached_input")), _dec(long.get("cache_write"))),
        kept_for_old_records=bool(raw.get("kept_for_old_records")))


def _parse(raw: dict):
    """(checked, {provider: {model: (Price, ...)}}, {id or alias: (Price, ...)}) from
    prices.json's content. Raises ValueError when one ID would name two prices: a model listed
    twice, or an alias that is another model's ID or another model's alias."""
    out: Dict[str, Dict[str, Tuple[Price, ...]]] = {}
    flat: Dict[str, Tuple[Price, ...]] = {}
    owner: Dict[str, str] = {}

    def claim(name: str, model: str, periods) -> None:
        if name in owner and owner[name] != model:
            raise ValueError(f"prices.json: {name!r} names both {owner[name]!r} and "
                             f"{model!r}.")
        if name in owner and name == model:
            raise ValueError(f"prices.json: {model!r} is listed twice.")
        owner[name] = model
        flat[name] = periods

    for provider, models in raw["models"].items():
        page = raw["pages"][provider]
        out[provider] = {}
        for model, entry in models.items():
            entries = entry if isinstance(entry, list) else [entry]
            periods = tuple(_price(provider, model, p, page) for p in entries)
            out[provider][model] = periods
            claim(model, model, periods)
        for model, entry in models.items():
            entries = entry if isinstance(entry, list) else [entry]
            for alias in sorted({a for p in entries for a in p.get("aliases", ())}):
                claim(alias, model, flat[model])
    return raw["checked"], out, flat


def _no_repeats(pairs):
    keys = [k for k, _ in pairs]
    repeated = sorted({k for k in keys if keys.count(k) > 1})
    if repeated:
        raise ValueError(f"prices.json lists {', '.join(map(repr, repeated))} twice.")
    return dict(pairs)


@lru_cache(maxsize=None)
def _load():
    return _parse(json.loads(Path(__file__).with_name("prices.json").read_text(encoding="utf-8"),
                             object_pairs_hook=_no_repeats))


def checked() -> str:
    """The day the table was last checked against the pricing pages (ISO, "2026-12-14")."""
    return _load()[0]


def table() -> Dict[str, Dict[str, Tuple[Price, ...]]]:
    """{provider: {model: (Price, ...)}}: every price, each model's in the order they apply
    (a price with ``expires`` first, then the one after it). Aliases aren't listed."""
    return {provider: dict(models) for provider, models in _load()[1].items()}


def _flat() -> Dict[str, Tuple[Price, ...]]:
    """{model ID or alias: (Price, ...)}. An alias is another ID a provider takes for a model
    in the table ("claude-haiku-4-5" for "claude-haiku-4-5-20251001")."""
    return _load()[2]


def _moment(as_of) -> datetime:
    if as_of is None:
        return datetime.now(timezone.utc)
    if isinstance(as_of, datetime):
        return as_of if as_of.tzinfo else as_of.replace(tzinfo=timezone.utc)
    if isinstance(as_of, date):
        return datetime(as_of.year, as_of.month, as_of.day, tzinfo=timezone.utc)
    raise TypeError("as_of is a datetime or a date.")


def rates_for(model, as_of=None, *, exact: bool = False) -> Optional[Price]:
    """The ``Price`` for ``model`` in force at ``as_of`` (now when None; a naive datetime or a
    date is taken as UTC), or None. A model's aliases in the table ("claude-haiku-4-5") are
    priced as it.

    A dated snapshot ("gpt-5-mini-2025-08-07") with no entry of its own is priced as its
    model, as Image Description Toolkit does. That's a guess: providers have priced some
    snapshots differently (gpt-4o-2024-05-13 was $5 / $15 when gpt-4o was $2.50 / $10).
    ``exact=True`` prices only IDs the table has, as The Chat Place did."""
    if not isinstance(model, str) or not model:
        return None
    flat = _flat()
    periods = flat.get(model)
    if periods is None and not exact:
        periods = flat.get(_DATED_SNAPSHOT.sub("", model))
    if not periods:
        return None
    moment = _moment(as_of)
    for price in periods:
        if price.expires is None or moment < price.expires:
            return price
    return None


def is_priced(model, as_of=None, *, exact: bool = False) -> bool:
    return rates_for(model, as_of, exact=exact) is not None


def require_price(model, as_of=None, *, exact: bool = False) -> Price:
    """``rates_for``, raising ``Unpriced`` instead of giving None."""
    price = rates_for(model, as_of, exact=exact)
    if price is None:
        raise Unpriced(f"No price is known for model {model!r}.")
    return price


def _count(name: str, value) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a whole number, 0 or more.")
    return value


def estimate(model, input_tokens: int, output_tokens: int, cached_input_tokens: int = 0, *,
             cache_write_tokens: int = 0, long_context: Optional[bool] = None,
             as_of=None, exact: bool = False) -> Decimal:
    """What this many tokens cost, in US dollars, at standard (not batch or priority) rates.

    ``input_tokens`` counts every input token, cached and cache-written ones included, as
    OpenAI's usage does. With Anthropic's usage, add ``cache_read_input_tokens`` and
    ``cache_creation_input_tokens`` to its ``input_tokens``. Reasoning tokens are part of
    ``output_tokens``.

    ``long_context``: True charges a model's long-context rates, False its standard ones, and
    None (the default) decides from ``input_tokens``, which is right for one request. For
    counts added up over several requests, pass True to be safe or False to match a table
    without long-context rates. A model with no long-context rates is charged its standard
    ones either way.

    ``exact`` is ``rates_for``'s.

    Raises ``Unpriced`` for a model with no price, or cached or cache-written tokens the model
    has no rate for, and ``ValueError`` for counts that can't be (more cached than input).
    """
    price = require_price(model, as_of, exact=exact)
    n = _count("input_tokens", input_tokens)
    o = _count("output_tokens", output_tokens)
    c = _count("cached_input_tokens", cached_input_tokens)
    w = _count("cache_write_tokens", cache_write_tokens)
    if c + w > n:
        raise ValueError("Cached and cache-written tokens are counted in input_tokens, so "
                         "they can't be more than it.")
    rates = price.long_context
    if rates is None or long_context is False or (long_context is None
                                                  and n <= rates.above_tokens):
        rates = price
    if c and rates.cached_input is None:
        raise Unpriced(f"No cached-input price is known for model {model!r}.")
    if w and rates.cache_write is None:
        raise Unpriced(f"No cache-write price is known for model {model!r}.")
    total = (Decimal(n - c - w) * rates.input + Decimal(o) * rates.output)
    if c:
        total += Decimal(c) * rates.cached_input
    if w:
        total += Decimal(w) * rates.cache_write
    return total / _MILLION


# -- Costs as words ---------------------------------------------------------------------------

def _amount(amount) -> Optional[float]:
    if isinstance(amount, bool) or not isinstance(amount, (int, float, Decimal)):
        return None
    value = float(amount)
    return value if math.isfinite(value) else None


def _whole_cents(amount: float) -> str:
    """The Chat Place's ``billing.money``."""
    if amount <= 0:
        return "nothing"
    if amount < 0.005:
        return "less than a cent"
    # Half a cent up, as people round, with a hair more for floats such as 0.995 that are
    # stored just under.
    cents = int(amount * 100 + 0.5 + 1e-9)
    if cents < 100:
        return f"{cents} cent" + ("" if cents == 1 else "s")
    return f"${cents // 100:,}.{cents % 100:02d}"


def _figures(amount, value: float) -> str:
    """Image Description Toolkit's ``pricing.format_dollars``."""
    value = max(value, 0.0)
    if value == 0:
        return "0 cents"
    # Rounded half up on the figure as written: 0.995 is stored as 0.99499..., which float
    # rounding would make "$0.99".
    written = str(amount) if isinstance(amount, Decimal) else repr(value)
    dollars = Decimal(written).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if dollars >= 1:
        return f"${dollars:,.2f}"
    cents = value * 100
    text = f"{cents:.0f}" if cents >= 9.95 else f"{cents:.2g}"
    # :.2g switches to exponents ("6e-05") below 0.0001. Image Description Toolkit's
    # format_dollars tested cents < 0.00005, so it said "6e-05 cents" for $0.0000006.
    if "e" in text:
        return "less than 0.0001 cents"
    return "1 cent" if text == "1" else f"{text} cents"


def cost_words(amount, *, complete: bool = True, style: str = WHOLE_CENTS) -> str:
    """A cost in US dollars, said plainly.

    ``style=WHOLE_CENTS`` (The Chat Place): "nothing", "less than a cent", "6 cents",
    "$1.24", "$1,234.50". ``style=FIGURES`` (Image Description Toolkit): under ten cents two
    significant figures, so a real cost is never rounded away ("0.096 cents", "2.1 cents"),
    "0 cents" for none, and a negative amount as "0 cents".

    Either way: "cost not known" (``COST_NOT_KNOWN``) for None, a number that isn't finite, or
    anything that isn't a number; in whole cents a negative amount too. ``complete=False``
    means more was spent than ``amount`` counts: "at least 6 cents", or "cost not known" when
    that would be under half a cent.
    """
    if style not in (WHOLE_CENTS, FIGURES):
        raise ValueError(f"style is WHOLE_CENTS or FIGURES, not {style!r}.")
    value = _amount(amount)
    if value is None or (style == WHOLE_CENTS and value < 0):
        return COST_NOT_KNOWN
    words = _whole_cents(value) if style == WHOLE_CENTS else _figures(amount, value)
    if not complete:
        return f"at least {words}" if value >= 0.005 else COST_NOT_KNOWN
    return words
