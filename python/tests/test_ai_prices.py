"""ai.prices: the table, estimates and cost words.

The pinned amounts are what Image Description Toolkit (idt_core/pricing.py) and The Chat Place
(thechatplace/openai_prices.py) gave on 12/14/2026, so moving either app onto this module can't
change what it says a request cost.
"""
import json
import re
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from theideaplace_appkit.ai import prices
from theideaplace_appkit.ai.prices import FIGURES, WHOLE_CENTS, Unpriced

BEFORE_PROMO_ENDED = datetime(2026, 11, 20, tzinfo=timezone.utc)
PROMO_ENDS = datetime(2026, 11, 29, 10, tzinfo=timezone.utc)


# -- The table ------------------------------------------------------------------------------

def test_every_price_is_whole():
    table = prices.table()
    assert set(table) == {"anthropic", "openai", "meta"}
    for provider, models in table.items():
        assert models, provider
        for model, periods in models.items():
            assert periods, model
            for p in periods:
                assert p.provider == provider and p.model == model and p.page_name
                assert isinstance(p.input, Decimal) and isinstance(p.output, Decimal)
                assert p.input > 0 and p.output > 0
                assert p.source.startswith("https://")
                for rate in (p.cached_input, p.cache_write):
                    assert rate is None or isinstance(rate, Decimal)
                if p.long_context:
                    assert p.long_context.input > p.input
            # Only the last price of a model may run on with no end.
            assert all(p.expires for p in periods[:-1]), model


def test_checked_date():
    assert prices.checked() == "2027-01-02"


def test_claude_5_6_models():
    """Opus 5.6 and Sonnet 5.6 came out on 12/21/2026: (input, cached input, cache write,
    output), the rates the 5.5 models had then."""
    for model, name, rates in (
            ("claude-opus-5-6", "Claude Opus 5.6", ("4", "0.2", "5", "20")),
            ("claude-sonnet-5-6", "Claude Sonnet 5.6", ("2", "0.1", "2.5", "10"))):
        p = prices.rates_for(model)
        assert p.page_name == name
        assert (p.input, p.cached_input, p.cache_write, p.output) == \
            tuple(Decimal(x) for x in rates)
    assert prices.estimate("claude-opus-5-6", 1_000_000, 1_000_000) == Decimal(24)
    assert prices.estimate("claude-sonnet-5-6", 1_000_000, 1_000_000) == Decimal(12)
    assert prices.rates_for("claude-sonnet-5-6-20261221") == prices.rates_for("claude-sonnet-5-6")


def test_no_per_token_charge_is_image_description_toolkits():
    assert prices.NO_PER_TOKEN_CHARGE == {
        "ollama": "no charge", "ollama cloud": "Ollama plan", "windows-ai": "no charge",
        "apple": "no charge", "mlx": "no charge", "claude-code": "your plan"}


#: Image Description Toolkit's table on 12/14/2026, (input, output), for every model it prices.
IDT_PRICES = {
    "claude-fable-5-2": (8.0, 40.0), "claude-fable-5-1": (10.0, 50.0),
    "claude-fable-5": (10.0, 50.0), "claude-opus-5-5": (4.0, 20.0), "claude-opus-5": (5.0, 25.0),
    "claude-opus-4-8": (5.0, 25.0), "claude-opus-4-7": (5.0, 25.0),
    "claude-opus-4-6": (5.0, 25.0), "claude-opus-4-5-20251101": (5.0, 25.0),
    "claude-opus-4-1-20250805": (15.0, 75.0), "claude-sonnet-5-5": (2.0, 10.0),
    "claude-sonnet-5": (2.0, 10.0), "claude-sonnet-4-6": (3.0, 15.0),
    "claude-sonnet-4-5-20250929": (3.0, 15.0), "claude-haiku-5-5": (0.10, 0.50),
    "claude-haiku-4-5-20251001": (1.0, 5.0), "claude-haiku-3-5-20241022": (0.8, 4.0),
    "gpt-6.2-astra": (8.0, 40.0), "gpt-6.2-sol": (2.0, 10.0), "gpt-6.1-sol": (2.0, 10.0),
    "gpt-6.1-terra": (1.0, 5.0), "gpt-6-astra": (10.0, 50.0), "gpt-6-sol": (2.0, 10.0),
    "gpt-6-luna": (0.10, 0.50), "gpt-5.6-terra": (2.0, 12.0), "gpt-5.6-luna": (0.20, 1.20),
    "gpt-5.5": (5.0, 30.0), "gpt-5.4": (2.5, 15.0), "gpt-5.4-mini": (0.75, 4.50),
    "gpt-5.4-nano": (0.20, 1.25), "gpt-5.2": (1.75, 14.0), "gpt-5.1": (1.25, 10.0),
    "gpt-4.1": (2.0, 8.0), "gpt-4.1-mini": (0.40, 1.60), "gpt-4o": (2.5, 10.0),
    "gpt-4o-mini": (0.15, 0.60), "o4-mini": (1.10, 4.40), "o1": (15.0, 60.0),
    "gpt-4.1-nano": (0.10, 0.40), "gpt-5": (1.25, 10.0), "gpt-5-mini": (0.25, 2.0),
    "gpt-5-nano": (0.05, 0.40), "o3": (2.0, 8.0),
}
IDT_KEPT_FOR_OLD_WORKSPACES = {"claude-haiku-3-5-20241022", "o4-mini", "o1", "gpt-4.1-nano",
                               "gpt-5", "gpt-5-mini", "gpt-5-nano", "o3"}

#: The Chat Place's table on 12/14/2026: (input, cached input, output).
TCP_PRICES = {
    "gpt-5-nano": ("0.05", "0.005", "0.40"), "gpt-5.4-nano": ("0.20", "0.02", "1.25"),
    "gpt-5.4-mini": ("0.75", "0.075", "4.50"), "gpt-5.4": ("2.50", "0.25", "15"),
    "gpt-5.5": ("5", "0.5", "30"), "gpt-5.6-sol": ("4", "0.4", "20"),
    "gpt-5.6-terra": ("2", "0.2", "12"), "gpt-5.6-luna": ("0.2", "0.02", "1.2"),
    "gpt-6-astra": ("10", "1", "50"), "gpt-6-sol": ("2", "0.2", "10"),
    "gpt-6-luna": ("0.1", "0.01", "0.5"), "gpt-6.1-sol": ("2", "0.1", "10"),
    # Its exact dated snapshots.
    "gpt-5-nano-2025-08-07": ("0.05", "0.005", "0.40"),
    "gpt-5.4-nano-2026-03-17": ("0.20", "0.02", "1.25"),
    "gpt-5.4-mini-2026-03-17": ("0.75", "0.075", "4.50"),
    "gpt-5.4-2026-03-05": ("2.50", "0.25", "15"), "gpt-5.5-2026-04-23": ("5", "0.5", "30"),
}
TCP_LONG_CONTEXT = {"gpt-5.4", "gpt-5.5", "gpt-5.6-sol", "gpt-5.6-terra", "gpt-5.6-luna",
                    "gpt-6-astra", "gpt-6-sol", "gpt-6-luna", "gpt-6.1-sol"}


@pytest.mark.parametrize("model", sorted(IDT_PRICES))
def test_every_image_description_toolkit_price_is_here(model):
    p = prices.rates_for(model, BEFORE_PROMO_ENDED)
    assert (float(p.input), float(p.output)) == IDT_PRICES[model]
    assert p.kept_for_old_records == (model in IDT_KEPT_FOR_OLD_WORKSPACES)


def test_image_description_toolkits_promotional_gpt_5_6_sol():
    """IDT kept $4 / $20 with no end; here it ends with The Chat Place's cutoff."""
    p = prices.rates_for("gpt-5.6-sol", BEFORE_PROMO_ENDED)
    assert (p.input, p.output) == (Decimal(4), Decimal(20))


@pytest.mark.parametrize("model", sorted(TCP_PRICES))
def test_every_chat_place_price_is_here(model):
    p = prices.rates_for(model, BEFORE_PROMO_ENDED)
    assert (p.input, p.cached_input, p.output) == tuple(Decimal(x) for x in TCP_PRICES[model])
    base = re.sub(r"-\d{4}-\d{2}-\d{2}$", "", model)
    assert (p.long_context is not None) == (base in TCP_LONG_CONTEXT)


def test_chat_place_cache_write_rates_are_a_quarter_over_input():
    """The Chat Place's CACHE_WRITE_RATES: 1.25 x input for its long-context models other than
    gpt-5.4 and gpt-5.5, which have none."""
    for model in TCP_LONG_CONTEXT - {"gpt-5.4", "gpt-5.5"}:
        p = prices.rates_for(model, BEFORE_PROMO_ENDED)
        assert p.cache_write == p.input * Decimal("1.25"), model
    for model in ("gpt-5.4", "gpt-5.5", "gpt-5-nano", "gpt-5.4-mini"):
        assert prices.rates_for(model).cache_write is None


def test_chat_place_long_context_multipliers_match_the_page():
    """The Chat Place doubled input and cached input and took output times 1.5; the page's own
    long-context rates are the same numbers."""
    for model in TCP_LONG_CONTEXT:
        p = prices.rates_for(model, BEFORE_PROMO_ENDED)
        lc = p.long_context
        assert lc.above_tokens == 272_000
        assert (lc.input, lc.cached_input, lc.output) == (
            p.input * 2, p.cached_input * 2, p.output * Decimal("1.5")), model


# -- Snapshots and dates --------------------------------------------------------------------

def test_dated_snapshot_is_priced_as_its_model():
    assert prices.rates_for("gpt-5-mini-2025-08-07") == prices.rates_for("gpt-5-mini")
    assert prices.rates_for("claude-opus-5-5-20261201") == prices.rates_for("claude-opus-5-5")
    assert prices.rates_for("claude-haiku-4-5-20251001").page_name == "Claude Haiku 4.5"


def test_any_dated_snapshot_is_priced_unless_exact():
    """The Chat Place priced only the snapshots it listed; this, like IDT, prices any, and
    exact=True gives The Chat Place's rule."""
    assert prices.rates_for("gpt-5.4-2099-01-01") == prices.rates_for("gpt-5.4")
    assert prices.rates_for("gpt-5.4-2099-01-01", exact=True) is None
    assert not prices.is_priced("gpt-5.4-2099-01-01", exact=True)
    with pytest.raises(Unpriced):
        prices.estimate("gpt-5.4-2099-01-01", 1, 1, exact=True)
    for snapshot in ("gpt-5-nano-2025-08-07", "gpt-5.4-nano-2026-03-17",
                     "gpt-5.4-mini-2026-03-17", "gpt-5.4-2026-03-05", "gpt-5.5-2026-04-23"):
        assert prices.rates_for(snapshot, exact=True) is not None, snapshot


@pytest.mark.parametrize("alias, model", [
    ("claude-opus-4-5", "claude-opus-4-5-20251101"),
    ("claude-opus-4-1", "claude-opus-4-1-20250805"),
    ("claude-sonnet-4-5", "claude-sonnet-4-5-20250929"),
    ("claude-haiku-4-5", "claude-haiku-4-5-20251001"),
    # Anthropic's real IDs for Haiku 3.5; IDT's "claude-haiku-3-5-20241022" never was one.
    ("claude-3-5-haiku-20241022", "claude-haiku-3-5-20241022"),
    ("claude-3-5-haiku-latest", "claude-haiku-3-5-20241022"),
])
def test_anthropic_aliases_are_priced(alias, model):
    assert prices.rates_for(alias, exact=True) == prices.rates_for(model)


def _raw(models):
    return {"checked": "2026-12-14", "pages": {"openai": "https://example.com"},
            "models": {"openai": models}}


def test_aliases_that_clash_are_refused():
    one = {"input": "1", "output": "2"}
    assert prices._parse(_raw({"a": dict(one, aliases=["a-1"]), "b": one}))[2]["a-1"]
    with pytest.raises(ValueError, match="names both"):
        prices._parse(_raw({"a": dict(one, aliases=["b"]), "b": one}))      # another's ID
    with pytest.raises(ValueError, match="names both"):
        prices._parse(_raw({"a": dict(one, aliases=["x"]),
                            "b": dict(one, aliases=["x"])}))               # another's alias
    with pytest.raises(ValueError):
        prices._parse({"checked": "x", "pages": {"a": "u", "b": "u"},
                       "models": {"a": {"m": one}, "b": {"m": one}}})       # two providers


def test_a_model_listed_twice_in_the_file_is_refused():
    with pytest.raises(ValueError, match="twice"):
        json.loads('{"m": 1, "m": 2}', object_pairs_hook=prices._no_repeats)


@pytest.mark.parametrize("model", ["", None, 5, "claude-future-9", "gpt-5-turbo-ish"])
def test_unknown_models_have_no_price(model):
    assert prices.rates_for(model) is None
    assert not prices.is_priced(model)
    with pytest.raises(Unpriced):
        prices.require_price(model)


def test_promotional_price_ends_and_the_list_price_follows():
    just_before = PROMO_ENDS - timedelta(microseconds=1)
    promo = prices.rates_for("gpt-5.6-sol", just_before)
    assert (promo.input, promo.cached_input, promo.output) == (Decimal(4), Decimal("0.4"),
                                                               Decimal(20))
    assert promo.expires == PROMO_ENDS
    after = prices.rates_for("gpt-5.6-sol", PROMO_ENDS)
    assert (after.input, after.cached_input, after.cache_write, after.output) == (
        Decimal(5), Decimal("0.5"), Decimal("6.25"), Decimal(30))
    assert after.expires is None
    assert prices.rates_for("gpt-5.6-sol") == after              # today, 12/14/2026 on


def test_one_instant_has_one_price_in_any_timezone():
    central = PROMO_ENDS.astimezone(timezone(timedelta(hours=-6)))
    assert prices.rates_for("gpt-5.6-sol", central).input == Decimal(5)
    early = (PROMO_ENDS - timedelta(seconds=1)).astimezone(timezone(timedelta(hours=9)))
    assert prices.rates_for("gpt-5.6-sol", early).input == Decimal(4)


def test_naive_times_and_dates_are_utc():
    assert prices.rates_for("gpt-5.6-sol", datetime(2026, 11, 29, 9, 59)).input == Decimal(4)
    assert prices.rates_for("gpt-5.6-sol", datetime(2026, 11, 29, 10)).input == Decimal(5)
    assert prices.rates_for("gpt-5.6-sol", date(2026, 11, 29)).input == Decimal(4)
    with pytest.raises(TypeError):
        prices.rates_for("gpt-5.6-sol", "2026-11-29")


# -- Estimates: pinned to both apps ---------------------------------------------------------

@pytest.mark.parametrize("model, n, o, idt_cost, idt_words", [
    ("claude-haiku-5-5", 3925, 932, 0.0008585, "0.086 cents"),
    ("claude-opus-5-5", 2400, 600, 0.021599999999999998, "2.2 cents"),
    ("claude-sonnet-4-5-20250929", 1500, 300, 0.009000000000000001, "0.9 cents"),
    ("gpt-4o-mini", 3000, 250, 0.0006, "0.06 cents"),
    ("gpt-5.4-mini", 1200, 400, 0.0027, "0.27 cents"),
    ("gpt-6-luna", 5000, 800, 0.0009, "0.09 cents"),
    ("gpt-5-mini-2025-08-07", 1000, 100, 0.00045, "0.045 cents"),
])
def test_estimates_match_image_description_toolkit(model, n, o, idt_cost, idt_words):
    cost = prices.estimate(model, n, o)
    assert float(cost) == pytest.approx(idt_cost, rel=1e-12)
    assert prices.cost_words(cost, style=FIGURES) == idt_words
    assert prices.cost_words(idt_cost, style=FIGURES) == idt_words


def test_estimate_exact_amount():
    assert prices.estimate("claude-haiku-5-5", 3925, 932) == Decimal("0.0008585")


@pytest.mark.parametrize("model, counts, tcp_cost", [
    ("gpt-5.4", dict(n=50000, c=20000, o=3000), 0.2275),
    ("gpt-6-luna", dict(n=300000, c=10000, w=20000, o=1000), 0.05995),
    ("gpt-5-nano", dict(n=10000, c=4000, o=2000), 0.00112),
    ("gpt-5.6-sol", dict(n=1000, o=100), 0.011),
    ("gpt-5.4-2026-03-05", dict(n=1000, c=500, o=100), 0.005),
    ("gpt-6.1-sol", dict(n=200000, c=150000, w=10000, o=5000), 0.315),
])
def test_estimates_match_the_chat_place(model, counts, tcp_cost):
    """The Chat Place always charges long-context rates for its long-context models (its
    counters add up several requests), so it passes long_context=True. Dated 11/20/2026, before
    gpt-5.6-sol's promotional price ended."""
    cost = prices.estimate(model, counts["n"], counts["o"], counts.get("c", 0),
                           cache_write_tokens=counts.get("w", 0), long_context=True,
                           as_of=BEFORE_PROMO_ENDED)
    assert float(cost) == tcp_cost


def test_long_context_is_chosen_by_prompt_size_unless_said():
    short = prices.estimate("claude-haiku-5-5", 100_000, 0)
    long = prices.estimate("claude-haiku-5-5", 100_001, 0)
    assert short == Decimal("0.01")
    assert long == Decimal("100001") * Decimal("0.5") / 1_000_000
    assert prices.estimate("claude-haiku-5-5", 100_001, 0, long_context=False) == \
        Decimal("100001") * Decimal("0.1") / 1_000_000
    assert prices.estimate("claude-haiku-5-5", 10, 0, long_context=True) == \
        Decimal(10) * Decimal("0.5") / 1_000_000
    # No long-context rates: standard ones either way.
    assert prices.estimate("gpt-4o", 500_000, 0, long_context=True) == Decimal("1.25")


def test_cached_tokens_are_part_of_input_tokens():
    # gpt-4o: input 2.50, cached 1.25.
    cost = prices.estimate("gpt-4o", 1_000_000, 0, 400_000)
    assert cost == Decimal("1.5") + Decimal("0.5")


def test_no_rate_for_cached_or_written_tokens_is_unpriced():
    with pytest.raises(Unpriced):
        prices.estimate("o1", 1000, 10, 500)                       # no cached rate known
    with pytest.raises(Unpriced):
        prices.estimate("gpt-5.4", 1000, 10, cache_write_tokens=10)  # none on the page
    assert prices.estimate("o1", 1000, 10) > 0


@pytest.mark.parametrize("args, kwargs", [
    ((100, 10, 101), {}), ((100, 10, 50), {"cache_write_tokens": 51}), ((-1, 0), {}),
    ((1, -1), {}), ((True, 0), {}), ((1.5, 0), {}), ((None, 0), {}),
])
def test_impossible_counts_are_refused(args, kwargs):
    with pytest.raises(ValueError):
        prices.estimate("gpt-4o", *args, **kwargs)


def test_unknown_model_is_unpriced():
    with pytest.raises(Unpriced):
        prices.estimate("claude-future-9", 1, 1)


# -- Cost words --------------------------------------------------------------------------------

@pytest.mark.parametrize("amount, text", [
    # Image Description Toolkit's format_dollars table, unchanged.
    (12.5, "$12.50"), (1234.5, "$1,234.50"), (1.0, "$1.00"), (0.9951, "$1.00"),
    (0.36, "36 cents"), (0.62, "62 cents"), (0.0212, "2.1 cents"),
    (0.0011, "0.11 cents"), (0.00096, "0.096 cents"), (0.000005, "0.0005 cents"),
    (0.004999, "0.5 cents"), (0.01, "1 cent"), (0.009996, "1 cent"),
    (0.0996, "10 cents"), (0, "0 cents"),
    (0.995, "$1.00"), (0.99499, "99 cents"), (-5, "0 cents"),
    (1e-7, "less than 0.0001 cents"), (1e-6, "0.0001 cents"),
    # IDT said "6e-05 cents" and "9.5e-05 cents" for these: a fix, not a match.
    (0.0000006, "less than 0.0001 cents"), (0.00000095, "less than 0.0001 cents"),
    # Decimals, as estimate gives them.
    (Decimal("0.995"), "$1.00"), (Decimal("0.0008585"), "0.086 cents"),
])
def test_cost_words_figures_match_image_description_toolkit(amount, text):
    assert prices.cost_words(amount, style=FIGURES) == text


@pytest.mark.parametrize("amount, text", [
    # The Chat Place's billing.money table.
    (0, "nothing"), (0.0, "nothing"), (0.0043, "less than a cent"), (0.005, "1 cent"),
    (0.06, "6 cents"), (0.42, "42 cents"), (0.994, "99 cents"), (0.995, "$1.00"),
    (12.3, "$12.30"), (1234.5, "$1,234.50"),
    (Decimal("0.06"), "6 cents"), (Decimal("0.995"), "$1.00"),
])
def test_cost_words_whole_cents_match_the_chat_place(amount, text):
    assert prices.cost_words(amount) == text
    assert prices.cost_words(amount, style=WHOLE_CENTS) == text


@pytest.mark.parametrize("amount, complete, said", [
    # The Chat Place's billing.cost_words table.
    (0.06, True, "6 cents"), (0.0, True, "nothing"), (0.06, False, "at least 6 cents"),
    (0.001, False, "cost not known"), (0.0, False, "cost not known"),
    (None, True, "cost not known"), (None, False, "cost not known"),
    (float("inf"), True, "cost not known"), (float("nan"), True, "cost not known"),
    (-1.0, True, "cost not known"), (True, True, "cost not known"), ("5", True, "cost not known"),
])
def test_cost_words_say_when_the_cost_isnt_known(amount, complete, said):
    assert prices.cost_words(amount, complete=complete) == said


def test_figures_style_for_unknown_and_incomplete_costs():
    assert prices.cost_words(None, style=FIGURES) == prices.COST_NOT_KNOWN
    assert prices.cost_words(float("nan"), style=FIGURES) == prices.COST_NOT_KNOWN
    assert prices.cost_words(0.0212, complete=False, style=FIGURES) == "at least 2.1 cents"


def test_where_the_two_styles_differ():
    """Each app keeps its own wording; these are the differences, on purpose."""
    pairs = {0: ("nothing", "0 cents"), 0.0212: ("2 cents", "2.1 cents"),
             0.00096: ("less than a cent", "0.096 cents"), 0.099: ("10 cents", "9.9 cents"),
             -5: ("cost not known", "0 cents")}
    for amount, (whole, figures) in pairs.items():
        assert prices.cost_words(amount) == whole
        assert prices.cost_words(amount, style=FIGURES) == figures


def test_an_unknown_style_is_refused():
    with pytest.raises(ValueError):
        prices.cost_words(1, style="pennies")
