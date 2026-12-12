"""Tests for llm cache, extract, rules_gen AST safety, and rules_worker sandbox."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from signboard import extract, llm, rules_gen
from signboard.models import ShopSpec
from signboard.runtime import rules_worker
from tests.conftest import SAMPLE_RULES_SOURCE


def test_llm_disk_cache_hit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sample_spec: ShopSpec) -> None:
    monkeypatch.setenv("SIGNBOARD_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SIGNBOARD_CACHE_DIR", str(tmp_path / "cache"))

    calls = {"count": 0}

    def fake_call(model, prompt, schema, image_data):
        calls["count"] += 1
        return sample_spec.model_dump()

    monkeypatch.setattr(llm, "_call_gemini", fake_call)

    res1 = llm.json_call("extract test", ShopSpec, image=b"fake-png-bytes")
    res2 = llm.json_call("extract test", ShopSpec, image=b"fake-png-bytes")
    assert calls["count"] == 1
    assert res1.name == "Shree Unisex Salon"
    assert res2.slug == "shree-salon"


def test_reading_message_and_corrections(sample_spec: ShopSpec) -> None:
    msg = extract.reading_message(sample_spec)
    assert "I read Shree Unisex Salon" in msg
    assert "1) Haircut (Gents) ₹300" in msg
    assert "2) Haircut (Ladies) ₹500" in msg
    assert "3) Beard Trim & Styling ₹150" in msg
    assert "Reply 1 to approve" in msg

    updated = extract.apply_corrections(sample_spec, "2=550, 3=180")
    assert updated.spec_version == sample_spec.spec_version + 1
    assert updated.services[0].variants[1].price_inr == 550
    assert updated.services[1].price_inr == 180


def test_rules_ast_safety_rejects_violations() -> None:
    assert rules_gen.validate_rules_ast(SAMPLE_RULES_SOURCE) == []

    bad_import = "import os\n" + SAMPLE_RULES_SOURCE
    assert any("Forbidden import" in v for v in rules_gen.validate_rules_ast(bad_import))

    bad_eval = SAMPLE_RULES_SOURCE + "\ndef extra():\n    return eval('1+1')\n"
    assert any("Forbidden name: eval" in v for v in rules_gen.validate_rules_ast(bad_eval))

    bad_dunder = SAMPLE_RULES_SOURCE + "\ndef extra(x):\n    return x.__class__\n"
    assert any("Forbidden dunder" in v for v in rules_gen.validate_rules_ast(bad_dunder))

    missing_fn = "def quote(): pass\n"
    assert any("Missing required functions" in v for v in rules_gen.validate_rules_ast(missing_fn))


def test_rules_worker_subprocess_and_timeout(tmp_path: Path) -> None:
    rules_path = tmp_path / "rules.py"
    rules_path.write_text(SAMPLE_RULES_SOURCE, encoding="utf-8")

    # 2026-12-14 is Monday (open), 18:00 normal, 19:00 surcharge (+50)
    q1 = rules_worker.quote(rules_path, "haircut", "Gents", "2026-12-14T18:00:00+05:30")
    assert q1["ok"] is True
    assert q1["price_inr"] == 300

    q2 = rules_worker.quote(rules_path, "haircut", "Gents", "2026-12-14T19:00:00+05:30")
    assert q2["ok"] is True
    assert q2["price_inr"] == 350

    # 2026-12-15 is Tuesday (closed)
    o1 = rules_worker.is_open(rules_path, "2026-12-15T11:00:00+05:30", 30)
    assert o1["ok"] is False

    assert rules_worker.capacity(rules_path, "2026-12-14T11:00:00+05:30") == 2
    assert rules_worker.unknown_policies(rules_path) == []

    # Timeout check
    slow_rules = SAMPLE_RULES_SOURCE.replace(
        "return CHAIRS",
        "x = 0\n    while True:\n        x += 1\n    return CHAIRS",
    )
    slow_path = tmp_path / "slow_rules.py"
    slow_path.write_text(slow_rules, encoding="utf-8")
    with pytest.raises(rules_worker.RulesWorkerError, match="timed out"):
        rules_worker.call_rules(slow_path, "capacity", timeout_s=0.4, start_iso="2026-12-14T11:00:00+05:30")
