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


def test_u4_item2_structured_answers_real_quote_engine_and_comparison(
    tmp_path: Path,
    sample_spec: ShopSpec,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pathlib import Path
    from signboard.models import ReadbackAnswer, ReadbackQuestion
    from tests.conftest import SAMPLE_RULES_SOURCE

    assert not hasattr(readback, "_extract_int_inr")

    rules_file = tmp_path / "rules_v1.py"
    rules_file.write_text(SAMPLE_RULES_SOURCE, encoding="utf-8")

    # Concrete booking questions (Saturday 6 pm, Saturday 7 pm surcharge, Tuesday closed)
    sat_6pm = readback._next_weekday_dt(5, 18, 0)
    sat_7pm = readback._next_weekday_dt(5, 19, 0)
    tue_11am = readback._next_weekday_dt(1, 11, 0)
    qs = [
        ReadbackQuestion(
            id="q1",
            question=readback.render_booking_question("Haircut", "Ladies", sat_6pm),
            service_id="haircut",
            variant="Ladies",
            when_iso=sat_6pm.isoformat(),
        ),
        ReadbackQuestion(
            id="q2",
            question=readback.render_booking_question("Haircut", "Ladies", sat_7pm),
            service_id="haircut",
            variant="Ladies",
            when_iso=sat_7pm.isoformat(),
        ),
        ReadbackQuestion(
            id="q3",
            question=readback.render_booking_question("Haircut", "Gents", tue_11am),
            service_id="haircut",
            variant="Gents",
            when_iso=tue_11am.isoformat(),
        ),
    ]

    # Published answer MUST NOT call any LLM and MUST use the real quote engine
    llm_calls = {"n": 0}

    def fail_if_llm(*a: Any, **kw: Any) -> Any:
        llm_calls["n"] += 1
        raise AssertionError("answer_from_published must never call an LLM")

    monkeypatch.setattr(llm, "json_call", fail_if_llm)

    pub = readback.answer_from_published(qs, sample_spec, rules_path=rules_file)
    assert llm_calls["n"] == 0
    assert pub[0].available is True and pub[0].total_price_inr == 500
    assert "Haircut (Ladies)" in pub[0].reason
    assert pub[1].available is True and pub[1].total_price_inr == 550
    assert "After 7 PM surcharge" in pub[1].reason
    assert pub[2].available is False and pub[2].total_price_inr is None

    # In-process evaluation from rules_source without rules_path on disk also works
    pub_inproc = readback.answer_from_published(qs, sample_spec, rules_source=SAMPLE_RULES_SOURCE)
    assert [(a.available, a.total_price_inr) for a in pub_inproc] == [(a.available, a.total_price_inr) for a in pub]

    # Raw reader: one call, prompt mentions total_price_inr (never surcharge/difference), null on closed
    seen_prompt: list[str] = []

    def fake_raw_llm(prompt: str, schema: Any, image: Any = None, fast: bool = False) -> Any:
        seen_prompt.append(prompt)
        return readback._AnswerBatch(
            answers=[
                readback._RawAnswerItem(question_id="q1", available=True, total_price_inr=500, reason="Card says 500."),
                readback._RawAnswerItem(question_id="q2", available=None, total_price_inr=None, reason="Surcharge time unclear."),
                readback._RawAnswerItem(question_id="q3", available=False, total_price_inr=300, reason="Closed Tuesday."),
            ]
        )

    monkeypatch.setattr(llm, "json_call", fake_raw_llm)
    raw = readback.answer_from_raw(qs, image_bytes=b"png", voice_transcript="Shaam 7 baje extra")
    assert len(seen_prompt) == 1
    assert "total_price_inr" in seen_prompt[0]
    assert "never put just a surcharge" in seen_prompt[0].lower()
    assert raw[2].available is False and raw[2].total_price_inr is None  # sanitized to None when closed

    # Comparison rules: q1 match, q2 gap (raw unknown), q3 match (both unavailable)
    rep = readback.compare_readback_answers(qs, raw, pub)
    assert rep.checked_count == 2
    assert rep.checked_total == 3
    assert rep.passed is False
    assert len(rep.disagreements) == 1
    assert rep.disagreements[0].question_id == "q2"
    assert [it.verdict for it in rep.items] == ["match", "gap", "match"]

    # Availability mismatch -> disagreement; settled_ids adds to checked_count
    raw_avail_diff = [
        raw[0],
        ReadbackAnswer(question_id="q2", available=True, total_price_inr=550, reason="ok"),
        ReadbackAnswer(question_id="q3", available=True, total_price_inr=300, reason="Open Tuesday"),
    ]
    rep_diff = readback.compare_readback_answers(qs, raw_avail_diff, pub)
    assert rep_diff.checked_count == 2
    assert [it.verdict for it in rep_diff.items] == ["match", "match", "disagreement"]

    rep_settled = readback.compare_readback_answers(qs, raw_avail_diff, pub, settled_ids={"q3"})
    assert rep_settled.checked_count == 3
    assert rep_settled.passed is True
    assert rep_settled.items[2].verdict == "settled"
