"""Tests for Hub conversation state machine, auto-regen on staging failure, and runtime events."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from signboard import extract, readback, rules_gen
from signboard.hub.app import create_hub_app
from signboard.models import CheckResult, ReadbackAnswer, ReadbackQuestion, ShopSpec, StagingReport
from signboard.runtime.app import create_runtime_app
from tests.conftest import SAMPLE_RULES_SOURCE


def test_hub_onboarding_and_booking_flow(
    tmp_path: Path,
    sample_spec: ShopSpec,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SIGNBOARD_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SIGNBOARD_SHOPS_DIR", str(tmp_path / "shops"))
    monkeypatch.setenv("RUNTIME_TOKEN", "hub-test-tok")

    runtime_app = create_runtime_app(db_path=tmp_path / "rt.db", shops_dir=tmp_path / "rt_shops")
    rt_client = TestClient(runtime_app)

    # Mock httpx.put / httpx.post in hub pipeline/conversation to hit runtime TestClient
    import signboard.hub.conversation as conv_mod
    import signboard.hub.pipeline as pipe_mod

    monkeypatch.setattr(
        pipe_mod.httpx,
        "put",
        lambda url, **kw: rt_client.put(url.replace("http://127.0.0.1:8801", ""), **kw),
    )
    monkeypatch.setattr(
        conv_mod.httpx,
        "post",
        lambda url, **kw: rt_client.post(url.replace("http://127.0.0.1:8801", ""), **kw),
    )

    monkeypatch.setattr(extract, "extract_shop_spec", lambda img: sample_spec)

    gen_calls = {"n": 0}

    def fake_generate_rules(spec, owner_rules_text, failures=None, fast=False):
        gen_calls["n"] += 1
        return SAMPLE_RULES_SOURCE

    monkeypatch.setattr(rules_gen, "generate_rules", fake_generate_rules)

    stage_calls = {"n": 0}

    def fake_staging(spec, rules_source):
        stage_calls["n"] += 1
        if stage_calls["n"] == 1:
            return StagingReport(
                provider="local",
                checks=[CheckResult(name="exact_service_quotes", passed=False, detail="broken price")],
                failures=["exact_service_quotes: broken price"],
                owner_questions=[],
                demand_gaps=["bridal"],
            )
        return StagingReport(
            provider="local",
            checks=[CheckResult(name="exact_service_quotes", passed=True, detail="ok")],
            failures=[],
            owner_questions=["Is bridal makeup available by appointment?"],
            demand_gaps=["bridal"],
        )

    rb_calls = {"n": 0}

    def fake_readback(spec, **kw):
        rb_calls["n"] += 1
        q = ReadbackQuestion(id="q1", question="Haircut Gents price?", service_id="haircut", variant="Gents", category="pricing")
        ans = ReadbackAnswer(question_id="q1", reason="Rs 300", total_price_inr=300, available=True)
        return readback.compare_readback_answers([q], [ans], [ans])

    hub_app = create_hub_app(
        runtime_url="http://127.0.0.1:8801",
        runtime_token="hub-test-tok",
        staging_fn=fake_staging,
        readback_fn=fake_readback,
    )
    hub_client = TestClient(hub_app)

    # Dashboard renders
    dash = hub_client.get("/")
    assert dash.status_code == 200
    assert "Signboard Owner Hub" in dash.text

    # 1. Send photo
    r1 = hub_client.post(
        "/api/mirror/send",
        data={"owner_id": "owner1", "text": ""},
        files={"file": ("card.png", b"fake-png-bytes", "image/png")},
    )
    assert r1.status_code == 200
    assert r1.json()["state"] == "confirm_reading"
    assert "I read Shree Unisex Salon" in r1.json()["replies"][0]

    # 2. Fix a price (2=550)
    r2 = hub_client.post("/api/mirror/send", data={"owner_id": "owner1", "text": "2=550"})
    assert r2.status_code == 200
    assert r2.json()["state"] == "confirm_reading"
    assert "₹550" in r2.json()["replies"][0]

    # 3. Approve reading ("1")
    r3 = hub_client.post("/api/mirror/send", data={"owner_id": "owner1", "text": "1"})
    assert r3.status_code == 200
    assert r3.json()["state"] == "awaiting_rules"

    # 4. Send rules -> triggers auto-regen once -> asks owner_question
    r4 = hub_client.post(
        "/api/mirror/send",
        data={"owner_id": "owner1", "text": "Tuesday closed, after 7pm 50 extra, 2 chairs"},
    )
    assert r4.status_code == 200
    assert gen_calls["n"] == 2
    assert stage_calls["n"] == 2
    assert r4.json()["state"] == "answering_questions"
    assert "Is bridal makeup available" in r4.json()["replies"][0]

    # 5. Answer question -> runs read-back -> goes live
    r5 = hub_client.post("/api/mirror/send", data={"owner_id": "owner1", "text": "Bridal by appointment only"})
    assert r5.status_code == 200
    assert rb_calls["n"] == 1
    assert r5.json()["state"] == "live"
    assert "You're live" in r5.json()["replies"][0]
    assert "1/1 checked, approved by owner on" in r5.json()["replies"][0]

    # 6. Create booking in runtime & simulate runtime-event to hub
    from datetime import datetime, timedelta
    from signboard.runtime.store import IST

    now = datetime.now(IST)
    slot_day = next(
        (now + timedelta(days=d)).date()
        for d in range(1, 8)
        if (now + timedelta(days=d)).date().weekday() != 1
    )
    slot_iso = datetime(slot_day.year, slot_day.month, slot_day.day, 18, 0, tzinfo=IST).isoformat()

    mcp_res = rt_client.post(
        "/s/shree-salon/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 99,
            "method": "tools/call",
            "params": {
                "name": "request_booking",
                "arguments": {
                    "service_id": "haircut",
                    "variant": "Gents",
                    "start": slot_iso,
                    "customer_name": "Rohan",
                    "customer_phone": "+919900011122",
                    "agent_name": "Claude",
                },
            },
        },
    )
    assert mcp_res.status_code == 200
    bookings = rt_client.get(
        "/internal/bookings?shop_slug=shree-salon",
        headers={"X-Runtime-Token": "hub-test-tok"},
    ).json()["bookings"]
    assert len(bookings) == 1
    booking = bookings[0]

    evt = hub_client.post(
        "/api/runtime-event",
        json={"type": "booking_requested", "booking": booking},
        headers={"X-Runtime-Token": "hub-test-tok"},
    )
    assert evt.status_code == 200

    # Verify mirror log has the alert
    state = hub_client.get("/api/state").json()
    assert any("New booking request 🔔 Rohan (via Claude)" in m["text"] for m in state["mirror_log"])

    # 7. Owner replies "1" -> confirms booking
    r6 = hub_client.post("/api/mirror/send", data={"owner_id": "owner1", "text": "1"})
    assert r6.status_code == 200
    assert "Confirmed ✅" in r6.json()["replies"][0]

    # Check runtime booking status is confirmed
    status_res = rt_client.post(
        "/s/shree-salon/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 100,
            "method": "tools/call",
            "params": {
                "name": "get_booking_status",
                "arguments": {"booking_id": booking["id"]},
            },
        },
    )
    assert "confirmed" in status_res.text
