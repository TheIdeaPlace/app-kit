"""check_model_prices: the weekly comparison of prices.json with the pricing pages.

Copies of the real pages are in tests/fixtures/pricing, so a parser change that breaks on the
real layout fails here, not only on a Monday."""
import sys
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent  # python/
sys.path.insert(0, str(ROOT / "tools"))

import check_model_prices as checker  # noqa: E402
from theideaplace_appkit.ai import prices  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "pricing"
D = Decimal


def _page(name):
    return (FIXTURES / name).read_text(encoding="utf-8")


ANTHROPIC_NOW = _page("anthropic-pricing-2026-12-21.md")
OPENAI_NOW = _page("openai-pricing-2026-12-14.md")
META_NOW = _page("meta-pricing-2027-01-02.md")


def test_meta_page_is_read():
    page = checker.parse_meta(META_NOW)
    assert (page["Muse Wonder"]["input"], page["Muse Wonder"]["output"]) == (D(4), D(20))
    assert (page["Muse Spark"]["input"], page["Muse Spark"]["output"]) == (D("1.25"), D("4.25"))
    ember11 = page["Muse Ember 1.1"]
    assert (ember11["input"], ember11["cached_input"], ember11["output"]) == \
        (D("0.07"), D("0.002"), D("0.35"))
    assert ember11["long_context"] is None
    ember10 = page["Muse Ember 1.0"]
    assert (ember10["input"], ember10["output"]) == (D("0.10"), D("0.50"))
    assert ember10["long_context"]["above_tokens"] == 200_000
    assert (ember10["long_context"]["input"], ember10["long_context"]["output"]) == \
        (D("0.30"), D("1.50"))
    assert checker.compare("meta", page) == []


# -- Reading the pages ----------------------------------------------------------------------

def test_anthropic_page_is_read_from_the_model_pricing_table():
    page = checker.parse_anthropic(ANTHROPIC_NOW)
    opus = page["Claude Opus 5.5"]
    assert (opus["input"], opus["cache_write"], opus["cached_input"], opus["output"]) == \
        (D(4), D(5), D("0.20"), D(20))
    assert page["Claude Sonnet 5"]["input"] == D(2)               # footnote marker ignored
    assert page["Claude Mythos 5.2"]["input"] == D(8)             # link text kept
    assert page["Claude Opus 4.1"]["retired"] is True
    assert page["Claude Opus 5.5"]["retired"] is False
    sonnet = page["Claude Sonnet 5.6"]                            # added 12/21/2026
    assert (sonnet["input"], sonnet["cached_input"], sonnet["output"]) == \
        (D(2), D("0.10"), D(10))
    haiku = page["Claude Haiku 5.5"]                              # the up-to-100K row
    assert (haiku["input"], haiku["output"]) == (D("0.10"), D("0.50"))
    assert haiku["long_context"] == {"above_tokens": 100_000, "input": D("0.50"),
                                     "cache_write": D("0.625"), "cached_input": D("0.05"),
                                     "output": D("2.50")}
    assert page["Claude Opus 5"]["long_context"] is None
    assert len(page) >= 15


def test_openai_page_is_read_from_the_standard_tables_only():
    page = checker.parse_openai(OPENAI_NOW)
    assert page["gpt-5.2"]["input"] == D("1.75")                  # not the batch $0.875
    assert page["gpt-5.2"]["cached_input"] == D("0.175")
    assert page["gpt-5.2"]["cache_write"] is None and page["gpt-5.2"]["long_context"] is None
    luna = page["gpt-6-luna"]
    assert (luna["input"], luna["cached_input"], luna["cache_write"], luna["output"]) == \
        (D("0.10"), D("0.01"), D("0.125"), D("0.50"))
    assert luna["long_context"]["input"] == D("0.20")
    assert luna["long_context"]["above_tokens"] == 272_000
    five_five = page["gpt-5.5"]                                   # "(<272K ...)" stripped
    assert five_five["cache_write"] is None                       # "-" on the page
    assert five_five["long_context"]["output"] == D(45)


def test_the_november_pages_parse_too():
    a = checker.parse_anthropic(_page("anthropic-pricing-2026-11-18.md"))
    o = checker.parse_openai(_page("openai-pricing-2026-11-18.md"))
    assert a["Claude Haiku 5.5"]["input"] == D("0.10")
    assert o["gpt-5.6-sol"]["input"] == D(4)                      # the promotional price
    assert o["gpt-5-nano"]["cached_input"] == D("0.005")


# -- The table against the real pages ---------------------------------------------------------

def test_every_anthropic_price_matches_the_page():
    assert checker.compare("anthropic", checker.parse_anthropic(ANTHROPIC_NOW)) == []


def test_every_openai_price_matches_the_page():
    assert checker.compare("openai", checker.parse_openai(OPENAI_NOW)) == []


def test_the_whole_check_says_ok(tmp_path):
    out = tmp_path / "report.md"
    code = checker.main(["--anthropic", str(FIXTURES / "anthropic-pricing-2026-12-21.md"),
                         "--openai", str(FIXTURES / "openai-pricing-2026-12-14.md"),
                         "--report", str(out)])
    assert code == 0
    assert out.read_text(encoding="utf-8").startswith("OK")


def test_promotional_price_is_compared_while_it_runs():
    """On 11/20/2026 the November page's $4 promotional price was the one in force."""
    page = checker.parse_openai(_page("openai-pricing-2026-11-18.md"))
    found = checker.compare("openai", page, as_of=datetime(2026, 11, 20, tzinfo=timezone.utc))
    assert not any("gpt-5.6-sol" in t for _, t in found)
    assert any("gpt-6.3-astra" in t for k, t in found if k == "gone")   # new since


# -- Finding differences ----------------------------------------------------------------------

def _fake_table(monkeypatch, provider, models):
    monkeypatch.setattr(prices, "table", lambda: {provider: {
        m: (p,) if not isinstance(p, tuple) else p for m, p in models.items()}})
    monkeypatch.setattr(prices, "rates_for", lambda model, as_of=None: next(
        (p for p in (models[model] if isinstance(models[model], tuple) else (models[model],))
         if p.expires is None or (as_of or datetime.now(timezone.utc)) < p.expires), None))


def _price(provider, model, page_name, i, o, c=None, w=None, **kw):
    return prices.Price(provider, model, page_name, D(i), D(o), None if c is None else D(c),
                        None if w is None else D(w), source="https://example.com", **kw)


def test_compare_finds_changed_new_and_gone(monkeypatch):
    _fake_table(monkeypatch, "anthropic", {
        "claude-opus-5-5": _price("anthropic", "claude-opus-5-5", "Claude Opus 5.5",
                                  "5", "25", "0.2", "5"),          # page: 4 / 20
        "claude-opus-5": _price("anthropic", "claude-opus-5", "Claude Opus 5",
                                "5", "25", "0.4", "6.25"),          # cached: page 0.50
        "claude-gone-1": _price("anthropic", "claude-gone-1", "Claude Gone 1", "1", "5"),
        "claude-old-1": _price("anthropic", "claude-old-1", "Claude Old 1", "1", "5",
                               kept_for_old_records=True),
    })
    found = checker.compare("anthropic", checker.parse_anthropic(ANTHROPIC_NOW))
    kinds = {}
    for kind, text in found:
        kinds.setdefault(kind, []).append(text)
    assert any("claude-opus-5-5" in t and "input $5 in the table, $4 on the page" in t
               for t in kinds["price"])
    assert any("claude-opus-5`" in t and "cached input $0.4 in the table, $0.5 on the page"
               in t for t in kinds["price"])
    assert any("Claude Haiku 5.5" in t for t in kinds["new"])
    assert not any("Mythos" in t for t in kinds["new"])           # ignored on purpose
    assert not any("Opus 4.1" in t for t in kinds["new"])         # retired rows aren't new
    assert any("claude-gone-1" in t for t in kinds["gone"])
    assert not any("claude-old-1" in t for t in found_texts(found))


def found_texts(found):
    return [t for _, t in found]


def test_compare_finds_long_context_differences(monkeypatch):
    lc = prices.LongContext(100_000, D("0.5"), D("2.5"), D("0.05"), D("0.6"))
    _fake_table(monkeypatch, "anthropic", {
        "claude-haiku-5-5": _price("anthropic", "claude-haiku-5-5", "Claude Haiku 5.5",
                                   "0.1", "0.5", "0.01", "0.125", long_context=lc),
        "claude-opus-5-5": _price("anthropic", "claude-opus-5-5", "Claude Opus 5.5",
                                  "4", "20", "0.2", "5", long_context=lc),
    })
    found = found_texts(checker.compare("anthropic", checker.parse_anthropic(ANTHROPIC_NOW)))
    assert any("claude-haiku-5-5" in t and "long-context cache write $0.6 in the table, "
               "$0.625 on the page" in t for t in found)
    assert any("claude-opus-5-5" in t and "long-context rates in the table, none on the page"
               in t for t in found)


def test_a_price_that_has_ended_with_nothing_after_it_is_reported(monkeypatch):
    ended = datetime(2026, 1, 1, tzinfo=timezone.utc)
    _fake_table(monkeypatch, "openai", {
        "gpt-6-luna": _price("openai", "gpt-6-luna", "gpt-6-luna", "0.1", "0.5", "0.01",
                             "0.125", expires=ended)})
    found = found_texts(checker.compare("openai", checker.parse_openai(OPENAI_NOW)))
    assert any("gpt-6-luna" in t and "last price has ended" in t for t in found)


def test_ignored_pro_models_are_not_reported(monkeypatch):
    _fake_table(monkeypatch, "openai", {
        "gpt-5.2": _price("openai", "gpt-5.2", "gpt-5.2", "1.75", "14", "0.175")})
    found = found_texts(checker.compare("openai", checker.parse_openai(OPENAI_NOW)))
    assert not any("-pro" in t for t in found)
    assert any("gpt-6-luna" in t for t in found)


# -- The report -----------------------------------------------------------------------------

def test_report_says_ok_when_everything_matches():
    assert checker.report({"anthropic": [], "openai": []}, []).startswith("OK")


def test_report_lists_findings_under_each_provider():
    text = checker.report({"anthropic": [("price", "`x`: input differs.")],
                           "openai": [("new", "gpt-9: $1 in / $2 out")]}, [])
    assert text.startswith("DIFFERS")
    assert "## Anthropic" in text and "## OpenAI" in text
    assert "**Price changed**" in text and "**On the pricing page, not in the table**" in text


def test_a_page_that_cant_be_read_is_reported_not_ignored(tmp_path):
    empty = tmp_path / "empty.md"
    empty.write_text("# nothing here", encoding="utf-8")
    out = tmp_path / "report.md"
    code = checker.main(["--anthropic", str(empty), "--openai", str(empty),
                         "--report", str(out)])
    text = out.read_text(encoding="utf-8")
    assert code == 1
    assert text.startswith("ERROR")
    assert "Couldn't check" in text and "layout" in text


def test_a_missing_page_file_is_an_error(tmp_path):
    code = checker.main(["--anthropic", str(tmp_path / "missing.md"),
                         "--openai", str(FIXTURES / "openai-pricing-2026-12-14.md"),
                         "--report", str(tmp_path / "r.md")])
    assert code == 1
