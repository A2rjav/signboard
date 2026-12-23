"""Tests for Task U4-READBACK."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import pytest

from signboard import llm, readback
from signboard.models import Hours, Service, ShopSpec, Variant
from signboard.runtime.store import IST


def test_u4_item1_concrete_booking_questions_and_deterministic_fallback(
    sample_spec: ShopSpec,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. LLM failure -> deterministic questions alone (>= 5), including closed day, opening, last half hour
    monkeypatch.setattr(
        llm,
        "json_call",
        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("503 UNAVAILABLE")),
    )
    det_qs = readback.generate_readback_questions(
        sample_spec,
        owner_rules_text="Shaam 6 baje ke baad 50 extra",
        voice_transcript="Sunday band rehta hai",
        count=10,
        use_llm=True,
    )
    assert 5 <= len(det_qs) <= 10
    for q in det_qs:
        assert q.service_id
        assert q.when_iso
        dt = datetime.fromisoformat(q.when_iso)
        assert dt.utcoffset() == IST.utcoffset(None)
        assert q.question.startswith("Can I book ")
        assert q.question.endswith(", and what is the total price?")
        assert "₹" not in q.question and "Rs" not in q.question

    det_texts = [q.question for q in det_qs]
    assert any("on Tuesday at" in t for t in det_texts)
    assert any("at 10:00 am" in t for t in det_texts)
    assert any("at 7:30 pm" in t for t in det_texts)

    # 2. Spec with multiple closed days & combo service + LLM deduplication + cap at 10
    combo_spec = sample_spec.model_copy(
        update={
            "hours": Hours(open="09:30", close="20:00", closed_days=[1, 6]),
            "services": [
                *sample_spec.services,
                Service(id="haircut-beard-combo", name="Haircut + Beard Combo", price_inr=400, duration_min=45),
            ],
        }
    )
    dup_pick = readback._PickedBookingSlot(
        service_id="haircut",
        variant="Gents",
        weekday="Tuesday",
        time="11:00",
        why="Duplicate of closed day anchor",
    )
    picks = [dup_pick] + [
        readback._PickedBookingSlot(
            service_id="haircut-beard-combo",
            variant=None,
            weekday="Saturday",
            time=f"{10 + i}:00",
            why=f"Slot {i}",
        )
        for i in range(10)
    ]
    monkeypatch.setattr(llm, "json_call", lambda *a, **kw: readback._PickedSlotBatch(picks=picks))

    qs = readback.generate_readback_questions(combo_spec, count=10, use_llm=True)
    assert len(qs) == 10
    # Deduplicated: no two questions share (service_id, variant, when_iso)
    keys = [(q.service_id, q.variant or "", q.when_iso) for q in qs]
    assert len(set(keys)) == len(keys)
    # Anchors present: both closed days (Tue, Sun), opening (9:30 am), last half hour (7:30 pm)
    texts = [q.question for q in qs]
    assert any("on Tuesday at" in t for t in texts)
    assert any("on Sunday at" in t for t in texts)
    assert any("at 9:30 am" in t for t in texts)
    assert any("at 7:30 pm" in t for t in texts)
    assert any("Haircut + Beard Combo on Saturday" in t for t in texts)
