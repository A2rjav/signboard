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


def test_u4_item3_owner_message_format_and_settling_paths(
    tmp_path: Path,
    sample_spec: ShopSpec,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fastapi.testclient import TestClient
    from signboard import extract, rules_gen
    from signboard.demo_shops import build_rules_source
    from signboard.hub import pipeline as pipe_mod
    from signboard.hub.app import create_hub_app
    from signboard.models import CheckResult, ReadbackAnswer, ReadbackQuestion, StagingReport
    from signboard.runtime.app import create_runtime_app
    from tests.conftest import SAMPLE_RULES_SOURCE

    sat_6pm = readback._next_weekday_dt(5, 18, 0)
    sat_7pm = readback._next_weekday_dt(5, 19, 0)
    sun_11am = readback._next_weekday_dt(6, 11, 0)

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
            question=readback.render_booking_question("Haircut", "Gents", sat_7pm),
            service_id="haircut",
            variant="Gents",
            when_iso=sat_7pm.isoformat(),
        ),
        ReadbackQuestion(
            id="q3",
            question=readback.render_booking_question("Haircut", "Gents", sun_11am),
            service_id="haircut",
            variant="Gents",
            when_iso=sun_11am.isoformat(),
        ),
    ]
    raw_ans = [
        ReadbackAnswer(id="q1", question_id="q1", available=True, total_price_inr=450, reason="Card says 450")
        if False
        else ReadbackAnswer(question_id="q1", available=True, total_price_inr=450, reason="Card says 450", source="raw"),
        ReadbackAnswer(question_id="q2", available=True, total_price_inr=300, reason="No surcharge", source="raw"),
        ReadbackAnswer(question_id="q3", available=False, total_price_inr=None, reason="Closed Sunday", source="raw"),
    ]
    pub_ans = [
        ReadbackAnswer(question_id="q1", available=True, total_price_inr=500, reason="Haircut (Ladies): Rs 500", source="published", breakdown=["Haircut (Ladies): ₹500"]),
        ReadbackAnswer(question_id="q2", available=True, total_price_inr=350, reason="Haircut (Gents): ₹300; After 7 PM surcharge: ₹50", source="published", breakdown=["Haircut (Gents): ₹300", "After 7 PM surcharge: ₹50"]),
        ReadbackAnswer(question_id="q3", available=True, total_price_inr=300, reason="Haircut (Gents): ₹300", source="published", breakdown=["Haircut (Gents): ₹300"]),
    ]
    rep = readback.compare_readback_answers(qs, raw_ans, pub_ans)
    msg = readback.format_disagreements_message(rep)
    lines = msg.splitlines()
    assert lines[0] == "Checked 3 bookings against your card and voice note: 0 match, 3 to confirm."
    assert "1) Haircut (Ladies), Sat 6:00 pm" in msg
    assert "   Card + your words: Rs 450 · Published: Rs 500" in msg
    assert "   Reply 1=450 or 1=500, or explain in words." in msg
    assert "3) Haircut (Gents), Sun 11:00 am" in msg
    assert "   Card + your words: closed · Published: open, Rs 300" in msg
    assert "   Reply 3=closed or 3=open, or explain in words." in msg
    assert len(msg) < 1500

    # End-to-end settling in Hub ConversationEngine
    monkeypatch.setenv("SIGNBOARD_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SIGNBOARD_SHOPS_DIR", str(tmp_path / "shops"))
    monkeypatch.setenv("RUNTIME_TOKEN", "u4-s3-tok")

    rt_app = create_runtime_app(db_path=tmp_path / "rt.db", shops_dir=tmp_path / "rt_shops")
    rt_client = TestClient(rt_app)
    monkeypatch.setattr(
        pipe_mod.httpx,
        "put",
        lambda url, **kw: rt_client.put(url.replace("http://127.0.0.1:8801", ""), **kw),
    )
    monkeypatch.setattr(extract, "extract_shop_spec", lambda _img: sample_spec)

    # Dynamic rules generator that respects spec + rules_text (and can be toggled to simulate stubborn quote)
    gen_mode = {"stubborn_q2": False, "gen_calls": 0}

    def smart_rules_gen(spec: ShopSpec, owner_rules_text: str, failures: Any = None, fast: bool = False) -> str:
        gen_mode["gen_calls"] += 1
        if "after 7pm" in owner_rules_text.lower() or gen_mode["stubborn_q2"]:
            # Build rules from spec, with +50 after 7pm unless overridden unless stubborn_q2
            src = build_rules_source(spec)
            if gen_mode["stubborn_q2"]:
                return SAMPLE_RULES_SOURCE
            return src
        return build_rules_source(spec)

    monkeypatch.setattr(rules_gen, "generate_rules", smart_rules_gen)
    monkeypatch.setattr(readback, "generate_readback_questions", lambda *a, **kw: qs)
    monkeypatch.setattr(readback, "answer_from_raw", lambda *a, **kw: raw_ans)

    # First pass: publish with q2 having surcharge (+50 -> 350) and Sunday open (300)
    first_pub_calls = {"n": 0}
    orig_pub = readback.answer_from_published

    def controlled_pub(questions: list[ReadbackQuestion], spec: ShopSpec, **kw: Any) -> list[ReadbackAnswer]:
        first_pub_calls["n"] += 1
        if first_pub_calls["n"] == 1:
            return pub_ans
        return orig_pub(questions, spec, **kw)

    monkeypatch.setattr(readback, "answer_from_published", controlled_pub)

    hub_app = create_hub_app(
        runtime_url="http://127.0.0.1:8801",
        runtime_token="u4-s3-tok",
        staging_fn=lambda _s, _r: StagingReport(
            provider="local",
            checks=[CheckResult(name="exact_service_quotes", passed=True, detail="ok")],
            failures=[],
        ),
    )
    client = TestClient(hub_app)

    client.post("/api/mirror/send", data={"owner_id": "own-u4", "text": ""}, files={"file": ("c.png", b"png", "image/png")})
    client.post("/api/mirror/send", data={"owner_id": "own-u4", "text": "1"})
    r_rb = client.post("/api/mirror/send", data={"owner_id": "own-u4", "text": "Tuesday closed, after 7pm Rs 50 extra"})
    assert r_rb.json()["state"] == "answering_readback"
    assert gen_mode["gen_calls"] == 1

    # Invalid 1=abc and unknown item number 9=450 -> re-asks without regenerating
    r_bad = client.post("/api/mirror/send", data={"owner_id": "own-u4", "text": "1=abc, 9=450"})
    assert r_bad.json()["state"] == "answering_readback"
    assert gen_mode["gen_calls"] == 1

    # Now test: 1=450 (base price only -> corrects spec base price to 450, NO rule added),
    # 2=350 (owner picks published value -> settled, nothing changes),
    # 3=closed (owner picks closed -> adds Sunday closed rule & updates spec, re-quotes q3 -> closed!)
    r_settle = client.post("/api/mirror/send", data={"owner_id": "own-u4", "text": "1=450, 2=350, 3=closed"})
    assert r_settle.json()["state"] == "live"
    assert "3/3 checked, approved by owner on" in r_settle.json()["replies"][0]
    sess = hub_app.state.engine.get_session("own-u4")
    assert sess.spec is not None
    # Base price for Haircut Ladies was corrected in spec to 450 without adding a sentence for q1
    ladies_var = next(v for v in sess.spec.services[0].variants if v.name == "Ladies")
    assert ladies_var.price_inr == 450
    assert "Haircut (Ladies) on Saturday at 6:00 pm costs Rs 450" not in sess.owner_rules_text
    assert 6 in sess.spec.hours.closed_days
    assert gen_mode["gen_calls"] == 2

    # Separate test: if owner picks ONLY published values -> zero extra rules_gen calls
    first_pub_calls["n"] = 0
    gen_mode["gen_calls"] = 0
    client.post("/api/mirror/send", data={"owner_id": "own-pub", "text": ""}, files={"file": ("c.png", b"png", "image/png")})
    client.post("/api/mirror/send", data={"owner_id": "own-pub", "text": "1"})
    client.post("/api/mirror/send", data={"owner_id": "own-pub", "text": "Tuesday closed"})
    assert gen_mode["gen_calls"] == 1
    r_pick_pub = client.post("/api/mirror/send", data={"owner_id": "own-pub", "text": "1=500, 2=350, 3=open"})
    assert r_pick_pub.json()["state"] == "live"
    assert "3/3 checked, approved by owner on" in r_pick_pub.json()["replies"][0]
    assert gen_mode["gen_calls"] == 1  # No regeneration when picking published values!

    # Separate test: if re-quoted answer STILL differs after regeneration -> tell owner plainly and keep open
    first_pub_calls["n"] = 0
    gen_mode["gen_calls"] = 0
    gen_mode["stubborn_q2"] = True
    client.post("/api/mirror/send", data={"owner_id": "own-stub", "text": ""}, files={"file": ("c.png", b"png", "image/png")})
    client.post("/api/mirror/send", data={"owner_id": "own-stub", "text": "1"})
    client.post("/api/mirror/send", data={"owner_id": "own-stub", "text": "Tuesday closed"})
    r_still = client.post("/api/mirror/send", data={"owner_id": "own-stub", "text": "1=500, 2=300, 3=open"})
    assert r_still.json()["state"] == "answering_readback"
    assert "still" in r_still.json()["replies"][0].lower()
    assert "350" in r_still.json()["replies"][0]


def test_u4_item4_pre_readback_notice_twilio_and_simulator_and_saved_rules_prompt(
    tmp_path: Path,
    sample_spec: ShopSpec,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fastapi.testclient import TestClient
    from signboard import extract, rules_gen
    from signboard.hub import pipeline as pipe_mod
    from signboard.hub import whatsapp
    from signboard.hub.app import create_hub_app
    from signboard.models import CheckResult, ReadbackAnswer, ReadbackQuestion, StagingReport
    from signboard.runtime.app import create_runtime_app
    from tests.conftest import SAMPLE_RULES_SOURCE

    monkeypatch.setenv("SIGNBOARD_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SIGNBOARD_SHOPS_DIR", str(tmp_path / "shops"))
    monkeypatch.setenv("RUNTIME_TOKEN", "u4-s4-tok")

    rt_app = create_runtime_app(db_path=tmp_path / "rt.db", shops_dir=tmp_path / "rt_shops")
    rt_client = TestClient(rt_app)
    monkeypatch.setattr(
        pipe_mod.httpx,
        "put",
        lambda url, **kw: rt_client.put(url.replace("http://127.0.0.1:8801", ""), **kw),
    )
    monkeypatch.setattr(extract, "extract_shop_spec", lambda _img: sample_spec.model_copy(update={"owner_rules_text": ""}))
    monkeypatch.setattr(rules_gen, "generate_rules", lambda *a, **kw: SAMPLE_RULES_SOURCE)

    sent_log: list[tuple[str, str]] = []
    orig_send = whatsapp.send

    def spy_send(to: str, text: str, media_url: str | None = None, bus: Any = None) -> dict[str, Any]:
        sent_log.append((to, text))
        return orig_send(to, text, media_url=media_url, bus=bus)

    monkeypatch.setattr(whatsapp, "send", spy_send)

    seen_order: list[str] = []

    def tracking_rb(spec: ShopSpec, **kw: Any) -> Any:
        seen_order.append("readback_called")
        q = ReadbackQuestion(id="q1", question="Can I book Haircut (Gents) on Saturday at 6:00 pm, and what is the total price?")
        ans = ReadbackAnswer(question_id="q1", available=True, total_price_inr=300, reason="Rs 300")
        return readback.compare_readback_answers([q], [ans], [ans])

    hub_app = create_hub_app(
        runtime_url="http://127.0.0.1:8801",
        runtime_token="u4-s4-tok",
        staging_fn=lambda _s, _r: StagingReport(
            provider="local",
            checks=[CheckResult(name="exact_service_quotes", passed=True, detail="ok")],
            failures=[],
        ),
        readback_fn=tracking_rb,
    )
    client = TestClient(hub_app)

    # 1. Simulator path: typed rules saved BEFORE photo -> "I have your rules: ..." (NOT "Any rules? ... reply 0 for none")
    long_rules = "Shaam 6 baje ke baad har service pe 50 rupaye extra lagega. Sunday band rehta hai. Last booking raat 8:30 baje tak lenge bhai."
    client.post("/api/mirror/send", data={"owner_id": "sim-owner", "text": long_rules})
    client.post("/api/mirror/send", data={"owner_id": "sim-owner", "text": ""}, files={"file": ("c.png", b"png", "image/png")})
    r_approve = client.post("/api/mirror/send", data={"owner_id": "sim-owner", "text": "1"})
    reply_txt = r_approve.json()["replies"][0]
    assert reply_txt.startswith("I have your rules: ")
    assert "Reply 1 to keep them, or send more." in reply_txt
    assert "Any rules?" not in reply_txt
    assert len(long_rules[:120]) == 120
    assert long_rules[:120] in reply_txt

    # Reply "1" to keep them -> triggers read-back, sends waiting message BEFORE readback runs
    sent_log.clear()
    r_keep = client.post("/api/mirror/send", data={"owner_id": "sim-owner", "text": "1"})
    assert r_keep.json()["state"] == "live"
    assert seen_order == ["readback_called"]
    assert (
        "sim-owner",
        "Checking your prices and rules against the card and your voice note. This can take a minute.",
    ) in sent_log
    # Notice appears in mirror_log BEFORE "You're live"
    out_msgs = [m["text"] for m in hub_app.state.bus.snapshot()["mirror_log"] if m["owner_id"] == "sim-owner" and m["direction"] == "out"]
    notice_idx = next(i for i, t in enumerate(out_msgs) if "Checking your prices and rules" in t)
    live_idx = next(i for i, t in enumerate(out_msgs) if "You're live" in t)
    assert notice_idx < live_idx
    # "1" was NOT appended to rules
    assert "\n1" not in (hub_app.state.engine.get_session("sim-owner").owner_rules_text)

    # 2. Twilio path also sends the pre-readback notice via whatsapp.send
    sent_log.clear()
    client.post("/twilio/whatsapp", data={"From": "whatsapp:+919876543210", "Body": "Sunday closed", "NumMedia": "0"})
    client.post("/api/mirror/send", data={"owner_id": "whatsapp:+919876543210", "text": ""}, files={"file": ("c.png", b"png", "image/png")})
    r_tw_app = client.post("/twilio/whatsapp", data={"From": "whatsapp:+919876543210", "Body": "1", "NumMedia": "0"})
    assert r_tw_app.status_code == 200
    r_tw_keep = client.post("/twilio/whatsapp", data={"From": "whatsapp:+919876543210", "Body": "1", "NumMedia": "0"})
    assert r_tw_keep.status_code == 200
    assert any(
        to == "whatsapp:+919876543210"
        and text == "Checking your prices and rules against the card and your voice note. This can take a minute."
        for to, text in sent_log
    )
