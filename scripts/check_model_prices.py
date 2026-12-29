"""Compares the prices in data/supported_models.json with a maintained public list and reports what differs.

    python scripts/check_model_prices.py                 # loads the list from GitHub
    python scripts/check_model_prices.py --file p.json   # uses a list that was downloaded before

The list is Langfuse's default-model-prices.json (github.com/langfuse/langfuse, MIT). The script only reads: it never
changes the catalog. Decide on a deviation with the provider's own pricing page, correct the entry by hand and set
`prices_checked_on` to that day. Exit code 0: all prices agree; 1: something differs, is missing in the list or was
checked too long ago; 2: a file could not be read.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.request
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.core import clock  # noqa: E402
from app.llm.client import bare_model_name  # noqa: E402

CATALOG = ROOT / "data" / "supported_models.json"
LIST_URL = "https://raw.githubusercontent.com/langfuse/langfuse/main/worker/src/constants/default-model-prices.json"
MAX_AGE_DAYS = 90
TIMEOUT_S = 30
# catalog field -> names of the same price in the list (USD per token there, per 1M tokens here)
FIELDS = {
    "input_cost_per_1m": ("input",),
    "output_cost_per_1m": ("output",),
    "cache_read_cost_per_1m": ("input_cache_read", "cache_read_input_tokens", "input_cached_tokens"),
    "cache_write_cost_per_1m": ("input_cache_creation", "cache_creation_input_tokens"),
}


@dataclass
class Comparison:
    agree: list[str] = field(default_factory=list)
    deviations: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)  # models the list does not know


def load_list(file: str | None) -> list[dict[str, Any]]:
    if file:
        return json.loads(Path(file).read_text(encoding="utf-8"))
    with urllib.request.urlopen(LIST_URL, timeout=TIMEOUT_S) as response:
        return json.loads(response.read().decode("utf-8"))


def find_entry(price_list: list[dict[str, Any]], model_id: str) -> dict[str, Any] | None:
    name = bare_model_name(model_id)
    exact = next((e for e in price_list if e.get("modelName") == name), None)
    if exact:
        return exact
    for entry in price_list:
        try:
            if re.search(entry.get("matchPattern") or r"(?!)", name):
                return entry
        except re.error:  # a pattern written for another regex dialect
            continue
    return None


def standard_prices(entry: dict[str, Any]) -> dict[str, float]:
    tiers = entry.get("pricingTiers") or []
    tier = next((t for t in tiers if t.get("isDefault")), tiers[0] if tiers else {})
    return tier.get("prices") or {}


def compare(models: list[dict[str, Any]], price_list: list[dict[str, Any]]) -> Comparison:
    result = Comparison()
    for model in models:
        model_id = model["model_id"]
        entry = find_entry(price_list, model_id)
        if entry is None:
            result.missing.append(model_id)
            continue
        prices, findings = standard_prices(entry), []
        for name, keys in FIELDS.items():
            listed = next((prices[k] for k in keys if prices.get(k) is not None), None)
            ours = model.get(name)
            if listed is None and ours is None:
                continue
            listed = None if listed is None else round(listed * 1_000_000, 6)
            if listed is None or ours is None or abs(listed - ours) > 1e-6:
                findings.append(f"{model_id}: {name} is {_usd(ours)} here, {_usd(listed)} in the list "
                                f"(entry of {str(entry.get('updatedAt') or 'unknown date')[:10]})")
        result.deviations.extend(findings)
        if not findings:
            result.agree.append(model_id)
    return result


def _usd(price: float | None) -> str:
    return "not given" if price is None else f"${price:g}"


def age_days(checked_on: Any, today: date) -> int | None:
    try:
        return (today - date.fromisoformat(str(checked_on))).days
    except ValueError:
        return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--file", help="a downloaded copy of the list instead of the address on GitHub")
    parser.add_argument("--catalog", default=str(CATALOG))
    args = parser.parse_args(argv)
    try:
        catalog = json.loads(Path(args.catalog).read_text(encoding="utf-8"))
        price_list = load_list(args.file)
        result = compare(catalog["models"], price_list)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        print(f"Not compared: {exc.__class__.__name__}: {exc}")
        return 2
    checked_on = catalog.get("prices_checked_on")
    age = age_days(checked_on, clock.today())
    print(f"Prices in the catalog were checked on {checked_on or 'an unknown day'}; compared on "
          f"{clock.today().isoformat()} with {args.file or LIST_URL}")
    print(f"{len(result.agree)} of {len(catalog['models'])} models agree.")
    for line in result.deviations:
        print(f"DEVIATION  {line}")
    for model_id in result.missing:
        print(f"NOT LISTED {model_id}: check it on the provider's pricing page")
    stale = age is None or age > MAX_AGE_DAYS
    if stale:
        print(f"TOO OLD    the check is missing or older than {MAX_AGE_DAYS} days")
    if result.deviations or result.missing or stale:
        print("Nothing was changed. Correct data/supported_models.json by hand and set prices_checked_on.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
