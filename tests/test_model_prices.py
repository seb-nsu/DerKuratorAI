"""scripts/check_model_prices.py: deviations from the maintained list are reported, never taken over."""
from __future__ import annotations

import json
from datetime import date

import pytest

from app.core import clock
from scripts import check_model_prices as prices


def _entry(name: str, pattern: str, standard: dict, updated: str = "2026-12-10T00:00:00.000Z") -> dict:
    return {"modelName": name, "matchPattern": pattern, "updatedAt": updated, "pricingTiers": [
        {"isDefault": False, "prices": {"input": 9e-6, "output": 9e-6}}, {"isDefault": True, "prices": standard}]}


LIST = [_entry("model-a", "(?i)^model-a$", {"input": 1e-7, "output": 5e-7, "input_cache_read": 1e-8,
                                            "input_cache_creation": 1.25e-7}),
        _entry("broken", "(?<bad", {"input": 1}),
        _entry("model-b family", "(?i)^(google/)?model-b(-preview)?$", {"input": 2e-6, "output": 1.2e-5})]
MODEL_A = {"model_id": "model-a", "input_cost_per_1m": 0.1, "output_cost_per_1m": 0.5,
           "cache_read_cost_per_1m": 0.01, "cache_write_cost_per_1m": 0.125}
MODEL_B = {"model_id": "gemini/model-b-preview", "input_cost_per_1m": 2.0, "output_cost_per_1m": 12.0}


@pytest.fixture
def run(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(clock, "today", lambda: date(2027, 1, 10))
    monkeypatch.setattr(prices.urllib.request, "urlopen", lambda *a, **k: pytest.fail("the test must stay offline"))

    def _run(models, checked_on="2026-12-29", price_list=LIST):
        catalog, listed = tmp_path / "catalog.json", tmp_path / "list.json"
        catalog.write_text(json.dumps({"prices_checked_on": checked_on, "models": models}), encoding="utf-8")
        listed.write_text(json.dumps(price_list), encoding="utf-8")
        before = catalog.read_bytes()
        code = prices.main(["--file", str(listed), "--catalog", str(catalog)])
        assert catalog.read_bytes() == before  # reported, never written
        return code, capsys.readouterr().out

    return _run


def test_equal_prices_in_the_standard_tier(run):
    code, out = run([MODEL_A, MODEL_B])
    assert code == 0 and "2 of 2 models agree" in out
    assert "checked on 2026-12-29; compared on 2027-01-10" in out


@pytest.mark.parametrize("change, text", [
    ({"output_cost_per_1m": 0.4}, "output_cost_per_1m is $0.4 here, $0.5 in the list (entry of 2026-12-10)"),
    ({"cache_read_cost_per_1m": None}, "cache_read_cost_per_1m is not given here, $0.01 in the list")])
def test_a_deviation_is_named_with_both_values(run, change, text):
    code, out = run([{**MODEL_A, **change}, MODEL_B])
    assert code == 1 and text in out and "1 of 2 models agree" in out and "Nothing was changed" in out


def test_unknown_model_and_old_check(run):
    code, out = run([{**MODEL_A, "model_id": "own-model"}], checked_on="2026-09-01")
    assert code == 1 and "NOT LISTED own-model" in out and "TOO OLD" in out
    assert run([MODEL_A], checked_on=None)[0] == 1


def test_an_unreadable_list_is_no_agreement(run):
    assert run([MODEL_A], price_list={"error": "x"})[0] == 2


def test_the_catalog_has_a_check_date():
    catalog = json.loads(prices.CATALOG.read_text(encoding="utf-8"))
    assert date.fromisoformat(catalog["prices_checked_on"]) >= date(2026, 12, 29)
