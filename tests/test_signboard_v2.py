"""Tests for Signboard 2.0 (UNTHOUGHT Round 2):
- Independent read-back test (catches Rs 300 -> Rs 800 mismatch, gates go-live, stamps checked/date)
- Hinglish voice-note rules (single multimodal call + open questions)
- Booking fixes: customer_phone, short codes (A1 yes / A1 no), hold expiry, per-shop owner mapping
- Customer WhatsApp messages: confirmed & expired ONLY, allowlist-gated
- Non-blocking Twilio webhook (returns 200 before background processing finishes)
- Unified /mcp connector with find_shops(area, service, max_price, when) skipping evening-surcharge shop
- Provenance ("approved by owner on <date>", "Demo owner (team member)") across HTML, JSON-LD, llms.txt, card, MCP
- 5 demo shops & one-command reset_demo
- Evaluation harness scoring logic
"""

from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from signboard import extract, readback, reset_demo, rules_gen
from signboard.config import get_settings
from signboard.demo_shops import get_demo_shop_bundles
from signboard.hub import conversation as conv_mod
from signboard.hub import pipeline as pipe_mod
from signboard.hub import whatsapp
from signboard.hub.app import DASHBOARD_HTML, create_hub_app
from signboard.models import (
    CheckResult,
    ReadbackAnswer,
    ReadbackQuestion,
    ShopSpec,
    StagingReport,
)
from signboard.runtime.app import create_runtime_app
from signboard.runtime.store import IST
from tests.conftest import SAMPLE_RULES_SOURCE


def _next_saturday_iso(hour: int = 18, minute: int = 0) -> str:
    now = datetime.now(IST)
    ahead = (5 - now.weekday()) % 7 or 7
    day = (now + timedelta(days=ahead)).date()
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=IST).isoformat()


def test_readback_catches_mismatch_and_gates_golive(
    tmp_path: Path,
    sample_spec: ShopSpec,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Raw reader says ₹300, published says ₹800 -> MUST flag disagreement (no self-grading!)
    qs = [
        ReadbackQuestion(
            id="q1",
            question="What is Haircut (Gents) on Saturday 6pm?",
            service_id="haircut",
            variant="Gents",
            when_iso=_next_saturday_iso(18),
            category="pricing",
        ),
        ReadbackQuestion(
            id="q2",
            question="Is shop open Tuesday?",
            when_iso="2026-12-29T12:00:00+05:30",
            category="hours",
        ),
    ]
    raw_ans = [
        ReadbackAnswer(question_id="q1", answer="₹300", price_inr=300, available=True, source="raw"),
        ReadbackAnswer(question_id="q2", answer="Closed Tuesday", available=False, source="raw"),
    ]
    pub_bad = [
        ReadbackAnswer(question_id="q1", answer="₹800", price_inr=800, available=True, source="published"),
        ReadbackAnswer(question_id="q2", answer="Closed Tuesday", available=False, source="published"),
    ]
    rep_bad = readback.compare_readback_answers(qs, raw_ans, pub_bad)
    assert rep_bad.passed is False
    assert rep_bad.checked_count == 1
    assert rep_bad.checked_total == 2
    assert len(rep_bad.disagreements) == 1
    assert "300" in rep_bad.disagreements[0].reason and "800" in rep_bad.disagreements[0].reason
    msg = readback.format_disagreements_message(rep_bad)
    assert "1)" in msg and "₹800" in msg

    # Now wire into Hub onboarding: first pass disagrees -> answering_readback; owner settles -> live!
    monkeypatch.setenv("SIGNBOARD_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SIGNBOARD_SHOPS_DIR", str(tmp_path / "shops"))
    monkeypatch.setenv("RUNTIME_TOKEN", "rb-tok")

    rt_app = create_runtime_app(db_path=tmp_path / "rt.db", shops_dir=tmp_path / "rt_shops")
    rt_client = TestClient(rt_app)
    monkeypatch.setattr(
        pipe_mod.httpx,
        "put",
        lambda url, **kw: rt_client.put(url.replace("http://127.0.0.1:8801", ""), **kw),
    )
    monkeypatch.setattr(extract, "extract_shop_spec", lambda _img: sample_spec)
    monkeypatch.setattr(rules_gen, "generate_rules", lambda *a, **kw: SAMPLE_RULES_SOURCE)

    rb_calls = {"n": 0}

    def fake_readback(spec, **kw):
        rb_calls["n"] += 1
        if rb_calls["n"] == 1:
            return rep_bad
        pub_ok = [
            ReadbackAnswer(question_id="q1", answer="₹300", price_inr=300, available=True, source="published"),
            ReadbackAnswer(question_id="q2", answer="Closed Tuesday", available=False, source="published"),
        ]
        return readback.compare_readback_answers(qs, raw_ans, pub_ok)

    hub_app = create_hub_app(
        runtime_url="http://127.0.0.1:8801",
        runtime_token="rb-tok",
        staging_fn=lambda _s, _r: StagingReport(
            provider="local",
            checks=[CheckResult(name="exact_service_quotes", passed=True, detail="ok")],
            failures=[],
        ),
        readback_fn=fake_readback,
    )
    hub_client = TestClient(hub_app)

    hub_client.post(
        "/api/mirror/send",
        data={"owner_id": "owner-rb", "text": ""},
        files={"file": ("card.png", b"img", "image/png")},
    )
    hub_client.post("/api/mirror/send", data={"owner_id": "owner-rb", "text": "1"})
    r_rules = hub_client.post("/api/mirror/send", data={"owner_id": "owner-rb", "text": "Tuesday closed"})
    assert r_rules.json()["state"] == "answering_readback"
    assert "double-check found 1 item" in r_rules.json()["replies"][0]

    r_fix = hub_client.post("/api/mirror/send", data={"owner_id": "owner-rb", "text": "1=300"})
    assert r_fix.json()["state"] == "live"
    assert "2/2 checked, approved by owner on" in r_fix.json()["replies"][0]

    # Verify provenance appears across HTML, JSON-LD, llms.txt, agent card
    html = rt_client.get("/s/shree-salon").text
    assert "2/2 checked, approved by owner on" in html
    assert "approvedByOwnerOn" in html
    llms = rt_client.get("/s/shree-salon/llms.txt").text
    assert "Checked: 2/2 checked, approved by owner on" in llms
    card = rt_client.get("/s/shree-salon/.well-known/agent-card.json").json()
    assert card["signboardProvenance"]["checkedCount"] == 2
    assert card["signboardProvenance"]["approvedByOwnerOn"] is not None


def test_hinglish_voice_note_rules(
    tmp_path: Path,
    sample_spec: ShopSpec,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SIGNBOARD_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SIGNBOARD_SHOPS_DIR", str(tmp_path / "shops"))
    monkeypatch.setenv("RUNTIME_TOKEN", "vn-tok")

    from signboard import llm

    captured: dict[str, Any] = {}

    def fake_media_call(prompt, schema, media_bytes, mime_type, fast=False):
        captured["mime"] = mime_type
        captured["size"] = len(media_bytes)
        return extract.VoiceNoteRules(
            transcript="Mangalwar band rehta hai, 7 baje ke baad 50 rupaye extra, 2 chair hai.",
            rules_text="Tuesday closed, after 7pm ₹50 extra, 2 chairs",
            open_questions=["Does the ₹50 evening charge apply to combos too?"],
        )

    monkeypatch.setattr(llm, "json_call_media", fake_media_call)
    monkeypatch.setattr(extract, "extract_shop_spec", lambda _img: sample_spec)
    monkeypatch.setattr(rules_gen, "generate_rules", lambda *a, **kw: SAMPLE_RULES_SOURCE)

    seen_open_qs: list[str] = []

    def capture_rb(spec, **kw):
        seen_open_qs.extend(kw.get("open_questions") or [])
        return readback.compare_readback_answers([], [], [])

    rt_app = create_runtime_app(db_path=tmp_path / "rt.db", shops_dir=tmp_path / "rt_shops")
    rt_client = TestClient(rt_app)
    monkeypatch.setattr(
        pipe_mod.httpx,
        "put",
        lambda url, **kw: rt_client.put(url.replace("http://127.0.0.1:8801", ""), **kw),
    )

    hub_app = create_hub_app(
        runtime_url="http://127.0.0.1:8801",
        runtime_token="vn-tok",
        staging_fn=lambda _s, _r: StagingReport(
            provider="local",
            checks=[CheckResult(name="exact_service_quotes", passed=True, detail="ok")],
            failures=[],
        ),
        readback_fn=capture_rb,
    )
    hub_client = TestClient(hub_app)

    hub_client.post(
        "/api/mirror/send",
        data={"owner_id": "owner-vn", "text": ""},
        files={"file": ("card.png", b"png", "image/png")},
    )
    hub_client.post("/api/mirror/send", data={"owner_id": "owner-vn", "text": "1"})
    r_vn = hub_client.post(
        "/api/mirror/send",
        data={"owner_id": "owner-vn", "text": ""},
        files={"file": ("note.ogg", b"OggS-fake-voice-note", "audio/ogg")},
    )
    assert r_vn.status_code == 200
    assert captured["mime"] == "audio/ogg"
    assert "Does the ₹50 evening charge apply to combos too?" in seen_open_qs


def test_unified_root_mcp_find_shops_skips_evening_surcharge(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RUNTIME_TOKEN", "fs-tok")
    monkeypatch.delenv("HUB_URL", raising=False)

    reset_res = reset_demo.reset_local_demo(db_path=tmp_path / "demo.db", shops_dir=tmp_path / "shops")
    assert len(reset_res["seeded_shops"]) == 5

    # Ensure AST safety and honest provenance (no invented read-back proof) on all 5 demo shops
    for spec, rules_src in get_demo_shop_bundles():
        assert rules_gen.validate_rules_ast(rules_src) == []
        assert spec.is_demo is True
        assert spec.approved_by_owner_on is None
        assert spec.checked_count == 0
        assert spec.checked_total == 0
        assert spec.checked_summary() == "Seeded demo data: read-back test not run"
        assert spec.display_trust_label() == "Demo owner (team member)"

    rt_app = create_runtime_app(db_path=tmp_path / "demo.db", shops_dir=tmp_path / "shops")
    client = TestClient(rt_app)

    # Root GET /mcp -> 405
    assert client.get("/mcp").status_code == 405

    # Root tools/list includes find_shops + per-shop tools
    tools_res = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).json()
    tool_names = [t["name"] for t in tools_res["result"]["tools"]]
    assert "find_shops" in tool_names
    assert "request_booking" in tool_names

    sat_6pm = _next_saturday_iso(18, 0)
    find_res = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "find_shops",
                "arguments": {
                    "area": "Indiranagar",
                    "service": "haircut",
                    "max_price": 400,
                    "when": sat_6pm,
                },
            },
        },
    ).json()
    payload = json.loads(find_res["result"]["content"][0]["text"])
    assert payload["ok"] is True

    matched_slugs = [s["slug"] for s in payload["matching_shops"]]
    skipped_map = {s["slug"]: s["reason"] for s in payload["skipped_shops"]}

    # Shree (₹300) and Metro Trim (₹380) fit under ₹400; Kora Cuts (₹320 + ₹100 peak = ₹420) MUST be skipped!
    assert "shree-unisex-salon" in matched_slugs
    assert "metro-trim-indiranagar" in matched_slugs
    assert "kora-cuts-indiranagar" not in matched_slugs
    assert "420" in skipped_map["kora-cuts-indiranagar"]
    # Clinic & tuition don't offer haircut
    assert "indiranagar-care-clinic" in skipped_map
    assert "indiranagar-study-hub" in skipped_map

    # Booking via unified /mcp returns short_code A1 & expires_at & provenance
    book_res = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "request_booking",
                "arguments": {
                    "shop_slug": "shree-unisex-salon",
                    "service_id": "haircut-gents-ladies",
                    "variant": "Gents",
                    "start": sat_6pm,
                    "customer_name": "Rohan",
                    "customer_phone": "+919900011122",
                    "agent_name": "Claude",
                },
            },
        },
    ).json()
    booked = json.loads(book_res["result"]["content"][0]["text"])
    assert booked["status"] == "pending_owner_approval"
    assert booked["short_code"] == "A1"
    assert booked["expires_at"]
    assert booked["checked_summary"] == "Seeded demo data: read-back test not run"
    assert booked["approved_by_owner_on"] is None
    assert booked["verification_label"] == "Demo owner (team member)"

    # All surfaces cope cleanly with a seeded shop that has no approval date
    demo_page = client.get("/s/shree-unisex-salon").text
    assert "Seeded demo data: read-back test not run" in demo_page
    assert "Demo owner (team member)" in demo_page
    assert "approvedByOwnerOn" not in demo_page
    assert "None" not in demo_page
    demo_llms = client.get("/s/shree-unisex-salon/llms.txt").text
    assert "Checked: Seeded demo data: read-back test not run" in demo_llms
    assert "Owner status: Demo owner (team member)" in demo_llms
    demo_card = client.get("/s/shree-unisex-salon/.well-known/agent-card.json").json()
    assert demo_card["signboardProvenance"]["approvedByOwnerOn"] is None
    assert demo_card["signboardProvenance"]["checkedSummary"] == "Seeded demo data: read-back test not run"
    assert demo_card["signboardProvenance"]["verificationLabel"] == "Demo owner (team member)"
    dir_card = client.get("/.well-known/agent-card.json").json()
    assert dir_card["shops"][0]["approved_by_owner_on"] is None
    assert dir_card["shops"][0]["checked_summary"] == "Seeded demo data: read-back test not run"


def test_short_codes_allowlist_expiry_and_owner_routing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SIGNBOARD_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SIGNBOARD_SHOPS_DIR", str(tmp_path / "shops"))
    monkeypatch.setenv("RUNTIME_TOKEN", "sc-tok")
    monkeypatch.setenv("BOOKING_HOLD_TTL_SECONDS", "45")
    monkeypatch.setenv("WHATSAPP_CUSTOMER_ALLOWLIST", "+919900011122")

    reset_demo.reset_local_demo(db_path=tmp_path / "rt.db", shops_dir=tmp_path / "rt_shops")
    rt_app = create_runtime_app(db_path=tmp_path / "rt.db", shops_dir=tmp_path / "rt_shops")
    rt_client = TestClient(rt_app)

    monkeypatch.setattr(
        conv_mod.httpx,
        "post",
        lambda url, **kw: rt_client.post(url.replace("http://127.0.0.1:8801", ""), **kw),
    )

    hub_app = create_hub_app(runtime_url="http://127.0.0.1:8801", runtime_token="sc-tok")
    hub_client = TestClient(hub_app)
    hub_app.state.engine.register_shop_owner("shree-unisex-salon", "whatsapp:+918800000001")
    hub_app.state.engine.register_shop_owner("kora-cuts-indiranagar", "whatsapp:+918800000002")

    # 1. Create allowlisted booking A1 on shree-unisex-salon
    sat_6pm = _next_saturday_iso(18, 0)
    b1, _ = rt_app.state.store.create_booking_with_hold(
        shop_slug="shree-unisex-salon",
        service_id="haircut-gents-ladies",
        variant="Gents",
        start_iso=sat_6pm,
        duration_min=30,
        capacity_chairs=2,
        customer_name="Rohan",
        customer_phone="+919900011122",
        customer_note="",
        channel="agent",
        agent_name="Claude",
        quote_inr=300,
    )
    assert b1 is not None and b1.short_code == "A1"

    hub_client.post(
        "/api/runtime-event",
        json={"type": "booking_requested", "booking": b1.model_dump()},
        headers={"X-Runtime-Token": "sc-tok"},
    )
    # Routed to Shree's owner, NOT Kora's; no customer 'requested' message sent
    log1 = hub_client.get("/api/state").json()["mirror_log"]
    assert any(m["owner_id"] == "whatsapp:+918800000001" and "A1:" in m["text"] for m in log1)
    assert not any(m["owner_id"] == "whatsapp:+919900011122" for m in log1)

    # Owner replies 'A1 yes' -> confirms & sends customer 'confirmed' message to allowlisted number
    r_yes = hub_client.post("/api/mirror/send", data={"owner_id": "whatsapp:+918800000001", "text": "A1 yes"})
    assert r_yes.status_code == 200
    assert "Confirmed ✅" in r_yes.json()["replies"][0]
    log2 = hub_client.get("/api/state").json()["mirror_log"]
    assert any(m["owner_id"] == "whatsapp:+919900011122" and "Confirmed ✅" in m["text"] for m in log2)

    # 2. Non-allowlisted customer does NOT receive WhatsApp updates
    res_block = whatsapp.send_customer_update(
        {"id": "bk_x", "short_code": "A9", "customer_phone": "+919999988888", "shop_slug": "shree-unisex-salon"},
        "confirmed",
        bus=hub_app.state.bus,
    )
    assert res_block["sent"] is False
    # 'declined' never notifies customers even if allowlisted
    res_decl = whatsapp.send_customer_update(
        {"id": "bk_y", "short_code": "A10", "customer_phone": "+919900011122", "shop_slug": "shree-unisex-salon"},
        "declined",
        bus=hub_app.state.bus,
    )
    assert res_decl["sent"] is False

    # 3. Hold expiry releases slot & notifies owner + allowlisted customer
    b2, _ = rt_app.state.store.create_booking_with_hold(
        shop_slug="kora-cuts-indiranagar",
        service_id="haircut",
        variant="Gents",
        start_iso=sat_6pm,
        duration_min=30,
        capacity_chairs=1,
        customer_name="Meera",
        customer_phone="+919900011122",
        customer_note="",
        channel="agent",
        agent_name="Claude",
        quote_inr=420,
        hold_ttl_seconds=5,
    )
    assert b2 is not None and b2.short_code == "A2"
    future_cutoff = (datetime.now(IST) + timedelta(seconds=60)).isoformat()
    expired = rt_app.state.store.expire_stale_bookings(now_iso=future_cutoff)
    assert len(expired) == 1 and expired[0].id == b2.id and expired[0].status == "expired"
    # Slot is now free again!
    assert rt_app.state.store.count_active_holds("kora-cuts-indiranagar", sat_6pm, (datetime.fromisoformat(sat_6pm) + timedelta(minutes=30)).isoformat()) == 0

    hub_client.post(
        "/api/runtime-event",
        json={"type": "booking_expired", "booking": expired[0].model_dump()},
        headers={"X-Runtime-Token": "sc-tok"},
    )
    log3 = hub_client.get("/api/state").json()["mirror_log"]
    assert any(m["owner_id"] == "whatsapp:+918800000002" and "Hold expired" in m["text"] for m in log3)
    assert any(m["owner_id"] == "whatsapp:+919900011122" and "Expired ⏰" in m["text"] for m in log3)

    # Simulator label check
    assert "WhatsApp simulator" in DASHBOARD_HTML


def test_eval_cards_scoring_logic() -> None:
    import importlib.util
    import sys

    script_path = Path(__file__).resolve().parent.parent / "scripts" / "eval_cards.py"
    spec = importlib.util.spec_from_file_location("eval_cards", script_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules["eval_cards"] = mod
    spec.loader.exec_module(mod)

    ans_ok = ReadbackAnswer(question_id="q1", answer="₹300", price_inr=300, available=True)
    ans_bad = ReadbackAnswer(question_id="q1", answer="₹800", price_inr=800, available=True)
    exp = {"expected_price_inr": 300, "expected_available": True}
    assert mod.score_answer(ans_ok, exp) is True
    assert mod.score_answer(ans_bad, exp) is False

    summary = mod.summarize_results(
        [
            mod.CardEvalResult(
                card_id="card_01",
                total_questions=10,
                raw_ai_correct=7,
                signboard_correct=9,
                readback_disagreements=2,
                readback_caught_errors=1,
                failures=["q4: Saturday evening surcharge missed"],
            )
        ]
    )
    assert summary["signboard_accuracy"] == 0.9
    md = mod.render_markdown_table(summary)
    assert "card_01" in md
    assert "Saturday evening surcharge missed" in md


def test_readback_default_on_no_skip_and_all_paths_gated(
    tmp_path: Path,
    sample_spec: ShopSpec,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("READBACK_ENABLED", raising=False)
    assert get_settings().readback_enabled is True
    monkeypatch.setenv("READBACK_ENABLED", "0")
    assert get_settings().readback_enabled is False
    monkeypatch.delenv("READBACK_ENABLED", raising=False)

    monkeypatch.setenv("SIGNBOARD_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SIGNBOARD_SHOPS_DIR", str(tmp_path / "shops"))
    monkeypatch.setenv("RUNTIME_TOKEN", "rb1-tok")

    rt_app = create_runtime_app(db_path=tmp_path / "rt.db", shops_dir=tmp_path / "rt_shops")
    rt_client = TestClient(rt_app)
    monkeypatch.setattr(
        pipe_mod.httpx,
        "put",
        lambda url, **kw: rt_client.put(url.replace("http://127.0.0.1:8801", ""), **kw),
    )
    monkeypatch.setattr(extract, "extract_shop_spec", lambda _img: sample_spec)
    monkeypatch.setattr(rules_gen, "generate_rules", lambda *a, **kw: SAMPLE_RULES_SOURCE)

    qs = [
        ReadbackQuestion(id="q1", question="What is Haircut (Gents)?", service_id="haircut", variant="Gents", category="pricing"),
        ReadbackQuestion(id="q2", question="What is Beard Trim?", service_id="beard-trim", category="pricing"),
    ]
    raw_ans = [
        ReadbackAnswer(question_id="q1", answer="₹300", price_inr=300, available=True, source="raw"),
        ReadbackAnswer(question_id="q2", answer="₹150", price_inr=150, available=True, source="raw"),
    ]
    pub_bad = [
        ReadbackAnswer(question_id="q1", answer="₹800", price_inr=800, available=True, source="published"),
        ReadbackAnswer(question_id="q2", answer="₹250", price_inr=250, available=True, source="published"),
    ]
    rep_two_bad = readback.compare_readback_answers(qs, raw_ans, pub_bad)
    rep_all_ok = readback.compare_readback_answers(qs, raw_ans, raw_ans)

    rb_calls = {"n": 0}

    def fake_readback(spec, **kw):
        rb_calls["n"] += 1
        # Call 1 (after staging question) and Call 3 (after price update) disagree; Call 2 and Call 4 pass
        if rb_calls["n"] in (1, 3):
            return rep_two_bad
        return rep_all_ok

    hub_app = create_hub_app(
        runtime_url="http://127.0.0.1:8801",
        runtime_token="rb1-tok",
        staging_fn=lambda _s, _r: StagingReport(
            provider="local",
            checks=[CheckResult(name="exact_service_quotes", passed=True, detail="ok")],
            failures=[],
            owner_questions=["Is bridal makeup available?", "Is parking free?"],
        ),
        readback_fn=fake_readback,
    )
    hub_client = TestClient(hub_app)

    hub_client.post(
        "/api/mirror/send",
        data={"owner_id": "owner-noskip", "text": ""},
        files={"file": ("card.png", b"img", "image/png")},
    )
    hub_client.post("/api/mirror/send", data={"owner_id": "owner-noskip", "text": "1"})
    r_rules = hub_client.post("/api/mirror/send", data={"owner_id": "owner-noskip", "text": "Tuesday closed"})
    assert r_rules.json()["state"] == "answering_questions"

    # Cannot skip staging questions with "0" or "skip"
    for bad in ("0", "skip", "?"):
        r_bad = hub_client.post("/api/mirror/send", data={"owner_id": "owner-noskip", "text": bad})
        assert r_bad.json()["state"] == "answering_questions"
        assert "Is bridal makeup available?" in r_bad.json()["replies"][0]
        assert "Is parking free?" in r_bad.json()["replies"][0]

    # Partial answer leaves remaining question 2
    r_part = hub_client.post("/api/mirror/send", data={"owner_id": "owner-noskip", "text": "1=By appointment"})
    assert r_part.json()["state"] == "answering_questions"
    assert "Is parking free?" in r_part.json()["replies"][0]
    assert "Is bridal makeup available?" not in r_part.json()["replies"][0]

    # Answering remaining question triggers read-back (not live yet because read-back has 2 disagreements)
    r_q2 = hub_client.post("/api/mirror/send", data={"owner_id": "owner-noskip", "text": "Yes, free parking"})
    assert rb_calls["n"] == 1
    assert r_q2.json()["state"] == "answering_readback"
    assert "1) What is Haircut (Gents)?" in r_q2.json()["replies"][0]
    assert "2) What is Beard Trim?" in r_q2.json()["replies"][0]

    # Cannot skip read-back with "0" or "skip" or "ok"
    for bad in ("0", "skip", "ok"):
        r_bad_rb = hub_client.post("/api/mirror/send", data={"owner_id": "owner-noskip", "text": bad})
        assert r_bad_rb.json()["state"] == "answering_readback"
        assert "1) What is Haircut (Gents)?" in r_bad_rb.json()["replies"][0]

    # Partial answer "1=300" re-sends remaining question #2 without calling read-back yet
    r_rb1 = hub_client.post("/api/mirror/send", data={"owner_id": "owner-noskip", "text": "1=300"})
    assert r_rb1.json()["state"] == "answering_readback"
    assert rb_calls["n"] == 1
    assert "What is Beard Trim?" in r_rb1.json()["replies"][0]
    assert "What is Haircut (Gents)?" not in r_rb1.json()["replies"][0]

    # Answering remaining question settles read-back and goes live
    r_rb2 = hub_client.post("/api/mirror/send", data={"owner_id": "owner-noskip", "text": "150"})
    assert rb_calls["n"] == 2
    assert r_rb2.json()["state"] == "live"
    assert "2/2 checked, approved by owner on" in r_rb2.json()["replies"][0]

    # Price update in live state runs readback before re-publishing
    r_price = hub_client.post("/api/mirror/send", data={"owner_id": "owner-noskip", "text": "price haircut 350"})
    assert rb_calls["n"] == 3
    assert r_price.json()["state"] == "answering_readback"
    # Runtime still has old price until settled
    rt_card_before = rt_client.get("/s/shree-salon/.well-known/agent-card.json").json()
    assert rt_card_before["signboardProvenance"]["checkedCount"] == 2

    # Settle both items -> re-publishes live
    r_settle = hub_client.post("/api/mirror/send", data={"owner_id": "owner-noskip", "text": "1=350, 2=150"})
    assert rb_calls["n"] == 4
    assert r_settle.json()["state"] == "live"
    assert "2/2 checked, approved by owner on" in r_settle.json()["replies"][0]


def test_readback_time_not_price_both_unknown_and_1_eq_300_updates_spec(
    tmp_path: Path,
    sample_spec: ShopSpec,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Clock times must never parse as prices; currency-marked amounts must
    assert readback._extract_int_inr("Open from 8:00 AM to 20:00") is None
    assert readback._extract_int_inr("Last slot at 19:30") is None
    assert readback._extract_int_inr("2 chairs available") is None
    assert readback._extract_int_inr("₹300") == 300
    assert readback._extract_int_inr("Rs. 450") == 450
    assert readback._extract_int_inr("INR 500") == 500
    assert readback._extract_int_inr("350 rupees") == 350

    q_hours = ReadbackQuestion(id="qh", question="When does it open?", category="hours")
    rep_time = readback.compare_readback_answers(
        [q_hours],
        [ReadbackAnswer(question_id="qh", answer="Open at 8:00 AM", available=True, source="raw")],
        [ReadbackAnswer(question_id="qh", answer="Open at 08:00", available=True, source="published")],
    )
    assert rep_time.passed is True

    # 2. Both unknown -> flagged as disagreement, NOT counted as agreement
    q_price = ReadbackQuestion(id="qp", question="What is Haircut price?", service_id="haircut", variant="Gents", category="pricing")
    rep_unk_price = readback.compare_readback_answers(
        [q_price],
        [ReadbackAnswer(question_id="qp", answer="Not clearly stated", price_inr=None, available=None, source="raw")],
        [ReadbackAnswer(question_id="qp", answer="Not found in published data", price_inr=None, available=None, source="published")],
    )
    assert rep_unk_price.passed is False
    assert len(rep_unk_price.disagreements) == 1

    rep_unk_hours = readback.compare_readback_answers(
        [q_hours],
        [ReadbackAnswer(question_id="qh", answer="unknown", available=None, source="raw")],
        [ReadbackAnswer(question_id="qh", answer="unknown", available=None, source="published")],
    )
    assert rep_unk_hours.passed is False
    assert len(rep_unk_hours.disagreements) == 1

    # 3. "1=300" updates published ShopSpec price and re-checks against corrected spec
    bad_spec = sample_spec.model_copy(
        update={
            "services": [
                sample_spec.services[0].model_copy(
                    update={
                        "variants": [
                            sample_spec.services[0].variants[0].model_copy(update={"price_inr": 800}),
                            sample_spec.services[0].variants[1],
                        ]
                    }
                ),
                *sample_spec.services[1:],
            ]
        }
    )
    monkeypatch.setenv("SIGNBOARD_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SIGNBOARD_SHOPS_DIR", str(tmp_path / "shops"))
    monkeypatch.setenv("RUNTIME_TOKEN", "rb2-tok")

    rt_app = create_runtime_app(db_path=tmp_path / "rt.db", shops_dir=tmp_path / "rt_shops")
    rt_client = TestClient(rt_app)
    monkeypatch.setattr(
        pipe_mod.httpx,
        "put",
        lambda url, **kw: rt_client.put(url.replace("http://127.0.0.1:8801", ""), **kw),
    )
    monkeypatch.setattr(extract, "extract_shop_spec", lambda _img: bad_spec)

    # Generate rules dynamically from spec so corrected spec price propagates to rules.py
    from signboard.demo_shops import build_rules_source

    monkeypatch.setattr(rules_gen, "generate_rules", lambda spec, *a, **kw: build_rules_source(spec))

    sat_6pm = _next_saturday_iso(18, 0)
    q1 = ReadbackQuestion(
        id="q1",
        question="What is the price of Haircut (Gents) on Saturday at 6:00 PM?",
        service_id="haircut",
        variant="Gents",
        when_iso=sat_6pm,
        category="pricing",
    )

    def real_published_readback(spec, **kw):
        rules_files = sorted(get_settings().shop_dir(spec.slug).glob("rules_v*.py"))
        rpath = rules_files[-1]
        raw_ans = [ReadbackAnswer(question_id="q1", answer="₹300", price_inr=300, available=True, source="raw")]
        pub_ans = readback.answer_from_published([q1], spec, rules_path=rpath, use_llm=False)
        return readback.compare_readback_answers([q1], raw_ans, pub_ans)

    hub_app = create_hub_app(
        runtime_url="http://127.0.0.1:8801",
        runtime_token="rb2-tok",
        staging_fn=lambda _s, _r: StagingReport(
            provider="local",
            checks=[CheckResult(name="exact_service_quotes", passed=True, detail="ok")],
            failures=[],
        ),
        readback_fn=real_published_readback,
    )
    hub_client = TestClient(hub_app)

    hub_client.post(
        "/api/mirror/send",
        data={"owner_id": "owner-fix", "text": ""},
        files={"file": ("card.png", b"img", "image/png")},
    )
    hub_client.post("/api/mirror/send", data={"owner_id": "owner-fix", "text": "1"})
    r_rules = hub_client.post("/api/mirror/send", data={"owner_id": "owner-fix", "text": "Tuesday closed"})
    assert r_rules.json()["state"] == "answering_readback"
    assert "₹800" in r_rules.json()["replies"][0]

    r_fix = hub_client.post("/api/mirror/send", data={"owner_id": "owner-fix", "text": "1=300"})
    assert r_fix.json()["state"] == "live"
    assert "1/1 checked, approved by owner on" in r_fix.json()["replies"][0]

    # Published llms.txt and HTML page must now have ₹300, NOT ₹800!
    llms = rt_client.get("/s/shree-salon/llms.txt").text
    assert "Haircut (Gents) [id=haircut, variant=Gents]: ₹300" in llms
    assert "Haircut (Gents) [id=haircut, variant=Gents]: ₹800" not in llms


def test_independent_read_no_leak_voice_before_photo_and_session_lock(
    tmp_path: Path,
    sample_spec: ShopSpec,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SIGNBOARD_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SIGNBOARD_SHOPS_DIR", str(tmp_path / "shops"))
    monkeypatch.setenv("RUNTIME_TOKEN", "rb3-tok")

    from signboard import llm

    # 1. Pre-photo voice note must survive photo arrival; extracted rules must NOT leak to answer_from_raw
    leaky_spec = sample_spec.model_copy(update={"owner_rules_text": "EXTRACTED_SPEC_RULE_LEAK"})
    monkeypatch.setattr(extract, "extract_shop_spec", lambda _img: leaky_spec)
    monkeypatch.setattr(
        extract,
        "extract_voice_rules",
        lambda _aud, mime_type=None: extract.VoiceNoteRules(
            transcript="RAW_VOICE_TRANSCRIPT_TEXT",
            rules_text="EXTRACTED_VOICE_RULE_LEAK",
            open_questions=[],
        ),
    )

    seen_rules_for_gen: list[str] = []

    def fake_gen(spec, owner_rules_text, failures=None, fast=False):
        seen_rules_for_gen.append(owner_rules_text)
        return SAMPLE_RULES_SOURCE

    monkeypatch.setattr(rules_gen, "generate_rules", fake_gen)

    raw_prompts: list[str] = []

    def fake_json_call(prompt, schema, image=None, fast=False):
        if image is not None:
            raw_prompts.append(prompt)
            return readback._AnswerBatch(
                answers=[
                    readback.ReadbackAnswer(question_id="q1", answer="₹300", price_inr=300, available=True)
                ]
            )
        return readback._QuestionBatch(
            questions=[
                readback.ReadbackQuestion(
                    id="q1",
                    question="What is Haircut (Gents)?",
                    service_id="haircut",
                    variant="Gents",
                    when_iso=_next_saturday_iso(18, 0),
                    category="pricing",
                )
            ]
        )

    monkeypatch.setattr(llm, "json_call", fake_json_call)

    rt_app = create_runtime_app(db_path=tmp_path / "rt.db", shops_dir=tmp_path / "rt_shops")
    rt_client = TestClient(rt_app)
    monkeypatch.setattr(
        pipe_mod.httpx,
        "put",
        lambda url, **kw: rt_client.put(url.replace("http://127.0.0.1:8801", ""), **kw),
    )

    # Patch answer_from_published and generate_readback_questions so real answer_from_raw runs with 1 question
    monkeypatch.setattr(
        readback,
        "generate_readback_questions",
        lambda spec, **kw: [
            readback.ReadbackQuestion(
                id="q1",
                question="What is Haircut (Gents)?",
                service_id="haircut",
                variant="Gents",
                when_iso=_next_saturday_iso(18, 0),
                category="pricing",
            )
        ],
    )
    monkeypatch.setattr(
        readback,
        "answer_from_published",
        lambda qs, spec, rules_path=None, **kw: [
            readback.ReadbackAnswer(question_id=q.id, answer="₹300", price_inr=300, available=True, source="published")
            for q in qs
        ],
    )

    hub_app = create_hub_app(
        runtime_url="http://127.0.0.1:8801",
        runtime_token="rb3-tok",
        staging_fn=lambda _s, _r: StagingReport(
            provider="local",
            checks=[CheckResult(name="exact_service_quotes", passed=True, detail="ok")],
            failures=[],
        ),
    )
    engine = hub_app.state.engine

    # Voice note BEFORE photo
    r_v = engine.handle_message("owner-vfirst", audio_bytes=b"OggS-voice", audio_mime="audio/ogg")
    assert "Now send one photo" in r_v["replies"][0]

    # Photo arrives -> must NOT overwrite voice rules
    r_p = engine.handle_message("owner-vfirst", image_bytes=b"fake-png")
    assert r_p["state"] == "confirm_reading"
    sess = engine.get_session("owner-vfirst")
    assert "EXTRACTED_VOICE_RULE_LEAK" in sess.owner_rules_text
    assert "EXTRACTED_SPEC_RULE_LEAK" in sess.owner_rules_text
    assert sess.voice_transcript == "RAW_VOICE_TRANSCRIPT_TEXT"

    engine.handle_message("owner-vfirst", text="1")
    r_live = engine.handle_message("owner-vfirst", text="TYPED_OWNER_RULE")
    assert r_live["state"] == "live"
    assert "EXTRACTED_VOICE_RULE_LEAK" in seen_rules_for_gen[-1]
    assert "TYPED_OWNER_RULE" in seen_rules_for_gen[-1]

    # Raw prompt received voice transcript + typed owner text, NEVER extracted rules
    assert len(raw_prompts) == 1
    assert "RAW_VOICE_TRANSCRIPT_TEXT" in raw_prompts[0]
    assert "TYPED_OWNER_RULE" in raw_prompts[0]
    assert "EXTRACTED_SPEC_RULE_LEAK" not in raw_prompts[0]
    assert "EXTRACTED_VOICE_RULE_LEAK" not in raw_prompts[0]

    # 2. Concurrent photo + voice note serialized by per-session lock (never overlap or lose data)
    overlap_guard = {"active": 0, "max_active": 0}
    guard_lock = threading.Lock()

    def slow_extract_spec(_img):
        with guard_lock:
            overlap_guard["active"] += 1
            overlap_guard["max_active"] = max(overlap_guard["max_active"], overlap_guard["active"])
        time.sleep(0.08)
        with guard_lock:
            overlap_guard["active"] -= 1
        return leaky_spec

    def slow_extract_voice(_aud, mime_type=None):
        with guard_lock:
            overlap_guard["active"] += 1
            overlap_guard["max_active"] = max(overlap_guard["max_active"], overlap_guard["active"])
        time.sleep(0.08)
        with guard_lock:
            overlap_guard["active"] -= 1
        return extract.VoiceNoteRules(
            transcript="CONCURRENT_VOICE",
            rules_text="CONCURRENT_RULE",
            open_questions=[],
        )

    monkeypatch.setattr(extract, "extract_shop_spec", slow_extract_spec)
    monkeypatch.setattr(extract, "extract_voice_rules", slow_extract_voice)

    t1 = threading.Thread(target=engine.handle_message, args=("owner-race",), kwargs={"image_bytes": b"png"})
    t2 = threading.Thread(target=engine.handle_message, args=("owner-race",), kwargs={"audio_bytes": b"OggS"})
    t1.start()
    t2.start()
    t1.join(timeout=5.0)
    t2.join(timeout=5.0)

    assert overlap_guard["max_active"] == 1
    race_sess = engine.get_session("owner-race")
    assert race_sess.spec is not None
    assert race_sess.voice_transcript == "CONCURRENT_VOICE"
    assert "CONCURRENT_RULE" in race_sess.owner_rules_text
    assert race_sess.state == "confirm_reading"


def test_booking_safety_owner_check_expiry_and_required_phone(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SIGNBOARD_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SIGNBOARD_SHOPS_DIR", str(tmp_path / "shops"))
    monkeypatch.setenv("RUNTIME_TOKEN", "safe-tok")

    reset_demo.reset_local_demo(db_path=tmp_path / "rt.db", shops_dir=tmp_path / "rt_shops")
    rt_app = create_runtime_app(db_path=tmp_path / "rt.db", shops_dir=tmp_path / "rt_shops")
    rt_client = TestClient(rt_app)

    monkeypatch.setattr(
        conv_mod.httpx,
        "post",
        lambda url, **kw: rt_client.post(url.replace("http://127.0.0.1:8801", ""), **kw),
    )

    hub_app = create_hub_app(runtime_url="http://127.0.0.1:8801", runtime_token="safe-tok")
    hub_client = TestClient(hub_app)
    engine = hub_app.state.engine
    engine.register_shop_owner("shree-unisex-salon", "whatsapp:+918800000001")
    engine.get_session("whatsapp:+918800000001")

    # 1. Unknown shop does NOT fall back to first session
    assert engine.find_owner_for_shop("unknown-shop-slug") is None

    sat_6pm = _next_saturday_iso(18, 0)

    # 2. Missing customer_phone rejected on MCP and web form
    mcp_no_phone = rt_client.post(
        "/s/shree-unisex-salon/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "request_booking",
                "arguments": {
                    "service_id": "haircut-gents-ladies",
                    "variant": "Gents",
                    "start": sat_6pm,
                    "customer_name": "Rohan",
                },
            },
        },
    ).json()
    err_payload = json.loads(mcp_no_phone["result"]["content"][0]["text"])
    assert err_payload["status"] == "error"
    assert "customer_phone" in err_payload["message"]
    assert "ask the customer" in err_payload["message"].lower()

    web_no_phone = rt_client.post(
        "/s/shree-unisex-salon/book",
        data={
            "service_choice": "haircut-gents-ladies::Gents",
            "start": sat_6pm,
            "customer_name": "Rohan",
            "customer_phone": "",
        },
    )
    assert web_no_phone.status_code == 400
    assert "phone number is required" in web_no_phone.text.lower()

    # 3. Wrong WhatsApp number sending "A1 yes" gets refused and booking stays pending
    b1, _ = rt_app.state.store.create_booking_with_hold(
        shop_slug="shree-unisex-salon",
        service_id="haircut-gents-ladies",
        variant="Gents",
        start_iso=sat_6pm,
        duration_min=30,
        capacity_chairs=2,
        customer_name="Rohan",
        customer_phone="+919900011122",
        customer_note="",
        channel="agent",
        agent_name="Claude",
        quote_inr=300,
    )
    assert b1 is not None and b1.short_code == "A1"
    hub_client.post(
        "/api/runtime-event",
        json={"type": "booking_requested", "booking": b1.model_dump()},
        headers={"X-Runtime-Token": "safe-tok"},
    )

    r_stranger = hub_client.post(
        "/api/mirror/send",
        data={"owner_id": "whatsapp:+919999999999", "text": "A1 yes"},
    )
    assert r_stranger.status_code == 200
    assert "Refused" in r_stranger.json()["replies"][0]
    assert rt_app.state.store.get_booking(b1.id).status == "pending"

    # Real owner confirms -> succeeds; repeating "A1 no" after confirmed is rejected as already confirmed
    r_owner = hub_client.post(
        "/api/mirror/send",
        data={"owner_id": "whatsapp:+918800000001", "text": "A1 yes"},
    )
    assert "Confirmed ✅" in r_owner.json()["replies"][0]
    r_repeat = hub_client.post(
        "/api/mirror/send",
        data={"owner_id": "whatsapp:+918800000001", "text": "A1 no"},
    )
    assert "A1 already confirmed" in r_repeat.json()["replies"][0]
    assert rt_app.state.store.get_booking(b1.id).status == "confirmed"

    # 4. Expired hold cannot be confirmed or declined
    b2, _ = rt_app.state.store.create_booking_with_hold(
        shop_slug="shree-unisex-salon",
        service_id="haircut-gents-ladies",
        variant="Gents",
        start_iso=sat_6pm,
        duration_min=30,
        capacity_chairs=2,
        customer_name="Meera",
        customer_phone="+919900011123",
        customer_note="",
        channel="agent",
        agent_name="Claude",
        quote_inr=300,
        hold_ttl_seconds=5,
    )
    assert b2 is not None and b2.short_code == "A2"
    hub_client.post(
        "/api/runtime-event",
        json={"type": "booking_requested", "booking": b2.model_dump()},
        headers={"X-Runtime-Token": "safe-tok"},
    )
    # Simulate clock past hold expiry directly in store
    future_iso = (datetime.now(IST) + timedelta(seconds=60)).isoformat()
    dec_exp = rt_app.state.store.decide_booking(b2.id, "confirm", now_iso=future_iso)
    assert dec_exp is not None and dec_exp.status == "expired"

    # Hub reply for A2 also reports already expired
    r_exp = hub_client.post(
        "/api/mirror/send",
        data={"owner_id": "whatsapp:+918800000001", "text": "A2 yes"},
    )
    assert "A2 already expired" in r_exp.json()["replies"][0]


def test_find_shops_accepts_plain_when_phrases(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from signboard.runtime.mcp_server import _resolve_when

    # Wednesday 2026-12-23 15:45 IST
    ref_now = datetime(2026, 12, 23, 15, 45, tzinfo=IST)
    assert _resolve_when("Saturday 6pm", now=ref_now).isoformat() == "2026-12-26T18:00:00+05:30"
    assert _resolve_when("tomorrow morning", now=ref_now).isoformat() == "2026-12-24T10:00:00+05:30"
    assert _resolve_when("today evening", now=ref_now).isoformat() == "2026-12-23T18:00:00+05:30"
    assert _resolve_when("afternoon", now=ref_now).isoformat() == "2026-12-24T15:00:00+05:30"  # 15:00 passed at 15:45
    assert _resolve_when("18:30", now=ref_now).isoformat() == "2026-12-23T18:30:00+05:30"
    assert _resolve_when("6pm", now=ref_now).isoformat() == "2026-12-23T18:00:00+05:30"
    assert _resolve_when("2026-12-26T18:00:00+05:30", now=ref_now).isoformat() == "2026-12-26T18:00:00+05:30"

    monkeypatch.setenv("RUNTIME_TOKEN", "when-tok")
    monkeypatch.delenv("HUB_URL", raising=False)
    reset_demo.reset_local_demo(db_path=tmp_path / "demo.db", shops_dir=tmp_path / "shops")
    rt_app = create_runtime_app(db_path=tmp_path / "demo.db", shops_dir=tmp_path / "shops")
    client = TestClient(rt_app)

    # Tool description mentions plain phrases and resolved_when
    tools_res = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).json()
    fs_tool = next(t for t in tools_res["result"]["tools"] if t["name"] == "find_shops")
    assert "Saturday 6pm" in fs_tool["description"]
    assert "resolved_when" in fs_tool["description"]

    # Calling find_shops(when="Saturday 6pm", max_price=400) skips Kora Cuts (₹420 at 6pm) and returns resolved_when
    res = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "find_shops",
                "arguments": {
                    "area": "Indiranagar",
                    "service": "haircut",
                    "max_price": 400,
                    "when": "Saturday 6pm",
                },
            },
        },
    ).json()
    payload = json.loads(res["result"]["content"][0]["text"])
    assert payload["ok"] is True
    assert payload["resolved_when"] is not None
    dt_res = datetime.fromisoformat(payload["resolved_when"])
    assert dt_res.weekday() == 5 and dt_res.hour == 18 and dt_res.minute == 0
    matched_slugs = [s["slug"] for s in payload["matching_shops"]]
    assert "shree-unisex-salon" in matched_slugs
    assert "kora-cuts-indiranagar" not in matched_slugs

    # Unusable when phrase still returns clean error
    bad_res = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "find_shops", "arguments": {"when": "someday maybe"}},
        },
    ).json()
    bad_payload = json.loads(bad_res["result"]["content"][0]["text"])
    assert bad_payload["ok"] is False
    assert "Invalid 'when'" in bad_payload["error"]
