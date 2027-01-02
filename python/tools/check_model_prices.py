"""Compare app-kit's price table with Anthropic's and OpenAI's pricing pages.

Providers don't report prices through their APIs, so
``theideaplace_appkit/ai/prices.json`` is copied by hand from their pricing pages, and it goes
stale. This reads both pages (their Markdown versions) and reports:

* a rate that differs from the page: input, cached input, cache write, output, or a
  long-context rate;
* a priced model the page no longer lists (often retired);
* a model on the page with no price in the table (usually a new model).

Each model is compared at the price in force today, so a promotional price that has ended is
compared by the price after it.

Run weekly by ``.github/workflows/model-prices.yml``, which files or updates an issue when
there's anything to report. The report's first line says "OK" or "DIFFERS"; a page that can't
be read gives "ERROR" and exit code 1.

    python tools/check_model_prices.py [--report out.md] [--anthropic file] [--openai file]
"""
from __future__ import annotations

import argparse
import re
import sys
import urllib.request
from decimal import Decimal
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parents[1]  # python/
sys.path.insert(0, str(ROOT))

from theideaplace_appkit.ai import prices  # noqa: E402

ANTHROPIC_URL = "https://platform.claude.com/docs/en/about-claude/pricing.md"
OPENAI_URL = "https://developers.openai.com/api/docs/pricing.md"
META_URL = "https://dev.meta.ai/docs/pricing-rate-limits.md"
TABLE = "python/theideaplace_appkit/ai/prices.json"

#: Models on the pages the table deliberately doesn't price. Edit this, with a reason, to stop
#: a model being reported as missing.
IGNORE = {
    "anthropic": [
        (re.compile(r"Mythos", re.I), "verified organizations only"),
    ],
    "openai": [
        (re.compile(r"-pro$"), "pro models: priced far above what the apps use"),
    ],
}

#: OpenAI's long-context rates start above this many input tokens ("<272K context length").
OPENAI_LONG_CONTEXT = 272_000

_PRICE = re.compile(r"\$\s*([\d,]*\.?\d+)")
FIELDS = ("input", "cached_input", "cache_write", "output")
_WORDS = {"input": "input", "cached_input": "cached input", "cache_write": "cache write",
          "output": "output"}


def _cells(line: str) -> list:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def _dollars(cell: str) -> Optional[Decimal]:
    m = _PRICE.search(cell or "")
    return Decimal(m.group(1).replace(",", "")) if m else None


def _section(text: str, heading: str, level: str) -> str:
    """Text from ``heading`` to the next heading of the same level."""
    start = text.find(heading)
    if start < 0:
        return ""
    rest = text[start + len(heading):]
    nxt = re.search(rf"^{re.escape(level)} ", rest, re.M)
    return rest[: nxt.start()] if nxt else rest


def _is_rule(cells: list) -> bool:
    return set("".join(cells)) <= set("-: ")


def parse_anthropic(text: str) -> dict:
    """{page name: row} from the "Model pricing" table, where a row is a dict of ``FIELDS``
    (Decimal or None), ``retired`` and ``long_context`` (a dict with ``above_tokens``, or
    None).

    Haiku 5.5 has two rows: "for prompts up to 100,000 tokens" is its row, and "for prompts
    over 100,000 tokens" its long-context rates."""
    out: dict = {}
    for line in _section(text, "## Model pricing", "##").splitlines():
        if not line.startswith("|"):
            continue
        cells = _cells(line)
        if len(cells) < 6 or cells[0].lower() == "model" or _is_rule(cells):
            continue
        raw = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", cells[0])
        name = re.sub(r"\s*\(.*$", "", raw).strip()
        rates = {"input": _dollars(cells[1]), "cache_write": _dollars(cells[2]),
                 "cached_input": _dollars(cells[4]), "output": _dollars(cells[5])}
        if not name or rates["input"] is None or rates["output"] is None:
            continue
        over = re.search(r"over ([\d,]+) tokens", raw)
        if over:
            if name in out:
                out[name]["long_context"] = dict(rates, above_tokens=int(over.group(1)
                                                                         .replace(",", "")))
            continue
        if name not in out:
            out[name] = dict(rates, retired="retired" in raw.lower(), long_context=None)
    return out


def _openai_columns(header: list) -> dict:
    """{field or "long_" + field: column} from a table's header row."""
    columns = {}
    for i, title in enumerate(header):
        t = title.lower()
        prefix = "long_" if t.startswith("long context") else ""
        if "cached input" in t:
            field = "cached_input"
        elif "30m write" in t:
            field = "cache_write"
        elif t.endswith("input"):
            field = "input"
        elif t.endswith("output"):
            field = "output"
        else:
            continue
        columns.setdefault(prefix + field, i)
    return columns


def parse_openai(text: str) -> dict:
    """{model id: row} from the "Standard pricing" tables, rows shaped as ``parse_anthropic``
    gives them. The page has two layouts: one with short- and long-context columns, one with
    input, output and cached input."""
    out: dict = {}
    columns: dict = {}
    for line in _section(text, "### Standard pricing data", "###").splitlines():
        if not line.startswith("|"):
            continue
        cells = _cells(line)
        if _is_rule(cells):
            continue
        if cells[0].lower() == "model":
            columns = _openai_columns(cells)
            continue
        if "input" not in columns or "output" not in columns:
            continue

        def cell(key):
            i = columns.get(key)
            return _dollars(cells[i]) if i is not None and i < len(cells) else None

        model = re.sub(r"\s*\(.*$", "", cells[0]).strip()
        rates = {f: cell(f) for f in FIELDS}
        if not model or rates["input"] is None or rates["output"] is None or model in out:
            continue
        long = {f: cell("long_" + f) for f in FIELDS}
        has_long = long["input"] is not None and long["output"] is not None
        out[model] = dict(rates, retired=False, long_context=dict(
            long, above_tokens=OPENAI_LONG_CONTEXT) if has_long else None)
    return out


def _meta_rates(chunk: str, tiered: bool) -> Optional[dict]:
    """One Muse model's row from its pricing chunk, or None.

    Simple chunks have ``Usage | Standard mode``; Ember 1.0's has a second,
    long-context column, charged in full past 200K input tokens."""
    rates = {f: None for f in FIELDS}
    long = {f: None for f in FIELDS}
    for line in chunk.splitlines():
        if not line.startswith("|"):
            continue
        cells = _cells(line)
        if len(cells) < 2 or _is_rule(cells) or cells[0].lower() == "usage":
            continue
        label = cells[0].lower()
        field = {"input": "input", "output": "output",
                 "cached input": "cached_input"}.get(label)
        if field is None:
            continue
        rates[field] = _dollars(cells[1])
        if tiered and len(cells) > 2:
            long[field] = _dollars(cells[2])
    if rates["input"] is None or rates["output"] is None:
        return None
    has_long = tiered and long["input"] is not None and long["output"] is not None
    return dict(rates, retired=False, long_context=dict(
        long, above_tokens=200_000) if has_long else None)


def parse_meta(text: str) -> dict:
    """{page name: row} from Meta's pricing page, shaped as the other parsers give.

    Wonder and Spark each have one table (Spark's covers all three versions, so
    its page name is the family name); Ember versions have a table each, and
    only 1.0's is tiered."""
    out: dict = {}
    for heading, name in (("### Muse Wonder", "Muse Wonder"),
                          ("### Muse Spark", "Muse Spark")):
        row = _meta_rates(_section(text, heading, "###"), tiered=False)
        if row:
            out[name] = row
    ember = _section(text, "### Muse Ember", "###")
    chunks = re.split(r"(?=Muse Ember 1\.[01]`? \()", ember)
    for chunk in chunks:
        match = re.search(r"Muse Ember (1\.[01])", chunk)
        if not match:
            continue
        row = _meta_rates(chunk, tiered="Over 200K" in chunk)
        if row:
            out[f"Muse Ember {match.group(1)}"] = row
    return out


def _ignored(provider: str, name: str) -> str:
    for pattern, reason in IGNORE.get(provider, []):
        if pattern.search(name):
            return reason
    return ""


def _money(value: Optional[Decimal]) -> str:
    return "none" if value is None else f"${value.normalize():f}"


def _differences(theirs: dict, ours, prefix: str = "") -> list:
    out = []
    for field in FIELDS:
        a, b = getattr(ours, field, None) if ours is not None else None, theirs.get(field)
        if a != b:
            out.append(f"{prefix}{_WORDS[field]} {_money(a)} in the table, {_money(b)} "
                       "on the page")
    return out


def compare(provider: str, page: dict, as_of=None) -> list:
    """Findings for one provider, as (kind, text) pairs: "price", "new" or "gone"."""
    findings = []
    models = prices.table().get(provider, {})
    current = {model: prices.rates_for(model, as_of) for model in models}
    by_page_name = {}
    for model, periods in models.items():
        price = current[model] or periods[-1]
        by_page_name.setdefault(price.page_name, model)
        row = page.get(price.page_name)
        if row is None:
            if not price.kept_for_old_records:
                findings.append(("gone", f"`{model}` ({price.page_name}) isn't on the pricing "
                                         "page any more."))
            continue
        if current[model] is None:
            findings.append(("price", f"`{model}`: its last price has ended, and the page "
                                      f"lists it at {_money(row['input'])} in / "
                                      f"{_money(row['output'])} out."))
            continue
        problems = _differences(row, price)
        theirs_long, ours_long = row.get("long_context"), price.long_context
        if theirs_long or ours_long:
            if theirs_long is None:
                problems.append("long-context rates in the table, none on the page")
            elif ours_long is None:
                problems.append("long-context rates on the page, none in the table")
            else:
                problems += _differences(theirs_long, ours_long, "long-context ")
                if theirs_long["above_tokens"] != ours_long.above_tokens:
                    problems.append(f"long context from {ours_long.above_tokens:,} tokens in "
                                    f"the table, {theirs_long['above_tokens']:,} on the page")
        if problems:
            findings.append(("price", f"`{model}`: " + "; ".join(problems) + "."))
    for name, row in sorted(page.items()):
        if name in by_page_name or row["retired"] or _ignored(provider, name):
            continue
        findings.append(("new", f"{name}: {_money(row['input'])} in / {_money(row['output'])} "
                                "out on the page, no price in the table."))
    return findings


_TITLES = {"anthropic": "Anthropic", "openai": "OpenAI", "meta": "Meta"}


def report(results: dict, errors: list) -> str:
    any_finding = errors or any(results.values())
    # A page that couldn't be read is ERROR, not DIFFERS: the workflow fails the run (GitHub
    # sends its own notice) and leaves any open issue alone, so a download hiccup never
    # replaces the real findings.
    status = "ERROR" if errors else ("DIFFERS" if any_finding else "OK")
    lines = [status, ""]
    if not any_finding:
        lines.append(f"Every price in `{TABLE}` matches the providers' pricing pages.")
        return "\n".join(lines) + "\n"
    lines += [f"app-kit's price table (`{TABLE}`) and the providers' pricing pages don't "
              "agree. Apps on `theideaplace_appkit.ai.prices` cost their requests with it.", ""]
    for err in errors:
        lines.append(f"- **Couldn't check:** {err}")
    titles = {"price": "Price changed", "new": "On the pricing page, not in the table",
              "gone": "No longer on the pricing page"}
    for provider, findings in results.items():
        if not findings:
            continue
        lines += ["", f"## {_TITLES.get(provider, provider)}"]
        for kind in ("price", "new", "gone"):
            items = [t for k, t in findings if k == kind]
            if items:
                lines += ["", f"**{titles[kind]}**", ""] + [f"- {t}" for t in items]
    lines += ["", "Pages checked:", f"- {ANTHROPIC_URL}", f"- {OPENAI_URL}",
              f"- {META_URL}", "",
              f"To fix: update `{TABLE}` and its `checked` date. A price that is ending gets "
              "`expires`, with the price after it following in a list. A model no longer on "
              "the page that old records still need gets `kept_for_old_records`. To stop a "
              "model being reported, add it to `IGNORE` in "
              "`python/tools/check_model_prices.py` with a reason."]
    return "\n".join(lines) + "\n"


def _fetch(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "app-kit-price-check"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return resp.read().decode("utf-8", errors="replace")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--report", help="write the report here as well as printing it")
    ap.add_argument("--anthropic", help="read Anthropic's page from this file (testing)")
    ap.add_argument("--openai", help="read OpenAI's page from this file (testing)")
    ap.add_argument("--meta", help="read Meta's page from this file (testing)")
    args = ap.parse_args(argv)

    results, errors = {}, []
    for provider, url, path, parse in (
            ("anthropic", ANTHROPIC_URL, args.anthropic, parse_anthropic),
            ("openai", OPENAI_URL, args.openai, parse_openai),
            ("meta", META_URL, args.meta, parse_meta)):
        try:
            text = Path(path).read_text(encoding="utf-8") if path else _fetch(url)
            page = parse(text)
        except Exception as exc:  # noqa: BLE001 - reported, not raised
            errors.append(f"{url}: {type(exc).__name__}: {exc}")
            continue
        if len(page) < 3:
            errors.append(f"{url}: found only {len(page)} priced models; the page's layout "
                          "may have changed, so this check needs updating.")
            continue
        results[provider] = compare(provider, page)
    text = report(results, errors)
    print(text)
    if args.report:
        Path(args.report).write_text(text, encoding="utf-8")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
