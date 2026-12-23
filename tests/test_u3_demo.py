"""Tests for Task U3-DEMO fixes."""

from __future__ import annotations

import types as pytypes
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from signboard import extract, llm, readback, rules_gen
from signboard.hub import pipeline as pipe_mod
from signboard.hub.app import create_hub_app
from signboard.models import (
    CheckResult,
    ReadbackAnswer,
    ReadbackQuestion,
    ShopSpec,
    StagingReport,
)
from signboard.runtime.app import create_runtime_app
from tests.conftest import SAMPLE_RULES_SOURCE


def test_llm_retry_backoff_and_fast_fallback(
    tmp_path: Path,
    sample_spec: ShopSpec,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SIGNBOARD_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SIGNBOARD_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("GEMINI_MODEL", "gemini-primary")
    monkeypatch.setenv("GEMINI_MODEL_FAST", "gemini-fast")

    sleeps: list[float] = []
    monkeypatch.setattr(llm.time, "sleep", lambda s: sleeps.append(float(s)))

    # 1. Image / json_call path: 4x 503 on primary -> fallback to gemini-fast succeeds
    calls: list[str] = []

    class _FakeModels:
        def generate_content(self, *, model: str, contents: Any, config: Any) -> Any:
            calls.append(model)
            if model == "gemini-primary":
                raise RuntimeError("503 UNAVAILABLE: high demand")
            return pytypes.SimpleNamespace(text=sample_spec.model_dump_json())

    monkeypatch.setattr(llm, "get_client", lambda: pytypes.SimpleNamespace(models=_FakeModels()))

    spec_out = extract.extract_shop_spec(b"\x89PNG\r\n\x1a\nfake")
    assert spec_out.name == sample_spec.name
    assert calls == [
        "gemini-primary",
        "gemini-primary",
        "gemini-primary",
        "gemini-primary",
        "gemini-fast",
    ]
    assert sleeps == [2.0, 5.0, 10.0]

    # 2. Audio / json_call_media path: TimeoutError + 429 on primary -> fallback to gemini-fast succeeds
    sleeps.clear()
    calls.clear()
    vn_json = extract.VoiceNoteRules(
        transcript="Tuesday closed",
        rules_text="Tuesday closed",
        open_questions=[],
    ).model_dump_json()

    class _FakeMediaModels:
        def generate_content(self, *, model: str, contents: Any, config: Any) -> Any:
            calls.append(model)
            if model == "gemini-primary":
                if len(calls) <= 2:
                    raise TimeoutError("Request timed out")
                raise RuntimeError("429 RESOURCE_EXHAUSTED")
            return pytypes.SimpleNamespace(text=vn_json)

    monkeypatch.setattr(llm, "get_client", lambda: pytypes.SimpleNamespace(models=_FakeMediaModels()))

    vn_out = extract.extract_voice_rules(b"OggS-audio", mime_type="audio/ogg")
    assert vn_out.transcript == "Tuesday closed"
    assert calls == [
        "gemini-primary",
        "gemini-primary",
        "gemini-primary",
        "gemini-primary",
        "gemini-fast",
    ]
    assert sleeps == [2.0, 5.0, 10.0]


def test_readback_outage_no_500_keeps_not_live_and_retry_recovers(
    tmp_path: Path,
    sample_spec: ShopSpec,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SIGNBOARD_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SIGNBOARD_SHOPS_DIR", str(tmp_path / "shops"))
    monkeypatch.setenv("RUNTIME_TOKEN", "u3-tok")

    rt_app = create_runtime_app(db_path=tmp_path / "rt.db", shops_dir=tmp_path / "rt_shops")
    rt_client = TestClient(rt_app)
    monkeypatch.setattr(
        pipe_mod.httpx,
        "put",
        lambda url, **kw: rt_client.put(url.replace("http://127.0.0.1:8801", ""), **kw),
    )
    monkeypatch.setattr(extract, "extract_shop_spec", lambda _img: sample_spec)
    monkeypatch.setattr(rules_gen, "generate_rules", lambda *a, **kw: SAMPLE_RULES_SOURCE)

    rb_state = {"fail": True, "calls": 0}

    def flaky_readback(spec: ShopSpec, **kw: Any) -> Any:
        rb_state["calls"] += 1
        if rb_state["fail"]:
            raise RuntimeError("503 UNAVAILABLE: model overloaded")
        q = ReadbackQuestion(id="q1", question="Haircut Gents?", service_id="haircut", variant="Gents", category="pricing")
        ans = ReadbackAnswer(question_id="q1", reason="Rs 300", total_price_inr=300, available=True)
        return readback.compare_readback_answers([q], [ans], [ans])

    hub_app = create_hub_app(
        runtime_url="http://127.0.0.1:8801",
        runtime_token="u3-tok",
        staging_fn=lambda _s, _r: StagingReport(
            provider="local",
            checks=[CheckResult(name="exact_service_quotes", passed=True, detail="ok")],
            failures=[],
        ),
        readback_fn=flaky_readback,
    )
    hub_client = TestClient(hub_app)

    hub_client.post(
        "/api/mirror/send",
        data={"owner_id": "owner-outage", "text": ""},
        files={"file": ("card.png", b"png", "image/png")},
    )
    hub_client.post("/api/mirror/send", data={"owner_id": "owner-outage", "text": "1"})

    # Trigger read-back during outage -> NO 500, state unchanged ('awaiting_rules'), shop NOT live!
    r_fail = hub_client.post(
        "/api/mirror/send",
        data={"owner_id": "owner-outage", "text": "Tuesday closed, after 7pm ₹50 extra"},
    )
    assert r_fail.status_code == 200
    body_fail = r_fail.json()
    assert body_fail["state"] == "awaiting_rules"
    assert body_fail["replies"] == ["The check could not finish just now. Reply RETRY in a minute."]
    assert rt_app.state.store.get_shop("shree-salon") is None

    # Model recovers -> RETRY reruns read-back from saved inputs and goes live!
    rb_state["fail"] = False
    r_retry = hub_client.post("/api/mirror/send", data={"owner_id": "owner-outage", "text": "RETRY"})
    assert r_retry.status_code == 200
    body_retry = r_retry.json()
    assert body_retry["state"] == "live"
    assert "You're live ✅" in body_retry["replies"][0]
    assert rt_app.state.store.get_shop("shree-salon") is not None

    # /api/demo/send-photo and /twilio/whatsapp also never 500 even if extract crashes
    monkeypatch.setattr(extract, "extract_shop_spec", lambda _img: (_ for _ in ()).throw(RuntimeError("503 UNAVAILABLE")))
    r_demo = hub_client.post("/api/demo/send-photo?owner_id=owner-demo-err")
    assert r_demo.status_code == 200
    assert r_demo.json()["state"] == "new"

    r_tw = hub_client.post(
        "/twilio/whatsapp",
        data={"From": "whatsapp:+919876543210", "Body": "hi", "NumMedia": "0"},
    )
    assert r_tw.status_code == 200


def test_readback_incremental_recheck_only_touched_questions(
    tmp_path: Path,
    sample_spec: ShopSpec,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SIGNBOARD_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SIGNBOARD_SHOPS_DIR", str(tmp_path / "shops"))
    monkeypatch.setenv("RUNTIME_TOKEN", "inc-tok")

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
        ReadbackQuestion(id="q3", question="How many chairs?", category="capacity"),
    ]
    gen_calls = {"n": 0}
    raw_calls: list[list[str]] = []
    pub_calls: list[list[str]] = []

    def fake_gen_qs(*a: Any, **kw: Any) -> list[ReadbackQuestion]:
        gen_calls["n"] += 1
        return qs

    def fake_raw(questions: list[ReadbackQuestion], **kw: Any) -> list[ReadbackAnswer]:
        raw_calls.append([q.id for q in questions])
        return [
            ReadbackAnswer(question_id="q1", reason="Rs 300", total_price_inr=300, available=True, source="raw"),
            ReadbackAnswer(question_id="q2", reason="Rs 150", total_price_inr=150, available=True, source="raw"),
            ReadbackAnswer(question_id="q3", reason="Rs 200", total_price_inr=200, available=True, source="raw"),
        ][: len(questions)] if [q.id for q in questions] == ["q1", "q2", "q3"] else [
            ReadbackAnswer(question_id=q.id, reason="Rs 300", total_price_inr=300, available=True, source="raw")
            for q in questions
        ]

    def fake_pub(questions: list[ReadbackQuestion], spec: ShopSpec, **kw: Any) -> list[ReadbackAnswer]:
        pub_calls.append([q.id for q in questions])
        if len(pub_calls) == 1:
            return [
                ReadbackAnswer(question_id="q1", reason="Rs 800", total_price_inr=800, available=True, source="published"),
                ReadbackAnswer(question_id="q2", reason="Rs 150", total_price_inr=150, available=True, source="published"),
                ReadbackAnswer(question_id="q3", reason="Rs 200", total_price_inr=200, available=True, source="published"),
            ]
        return [
            ReadbackAnswer(question_id=q.id, reason="Rs 300", total_price_inr=300, available=True, source="published")
            for q in questions
        ]

    monkeypatch.setattr(readback, "generate_readback_questions", fake_gen_qs)
    monkeypatch.setattr(readback, "answer_from_raw", fake_raw)
    monkeypatch.setattr(readback, "answer_from_published", fake_pub)

    hub_app = create_hub_app(
        runtime_url="http://127.0.0.1:8801",
        runtime_token="inc-tok",
        staging_fn=lambda _s, _r: StagingReport(
            provider="local",
            checks=[CheckResult(name="exact_service_quotes", passed=True, detail="ok")],
            failures=[],
        ),
    )
    hub_client = TestClient(hub_app)

    hub_client.post(
        "/api/mirror/send",
        data={"owner_id": "owner-inc", "text": ""},
        files={"file": ("card.png", b"png", "image/png")},
    )
    hub_client.post("/api/mirror/send", data={"owner_id": "owner-inc", "text": "1"})
    r1 = hub_client.post("/api/mirror/send", data={"owner_id": "owner-inc", "text": "Tuesday closed"})
    assert r1.json()["state"] == "answering_readback"
    assert gen_calls["n"] == 1
    assert raw_calls == [["q1", "q2", "q3"]]
    assert pub_calls == [["q1", "q2", "q3"]]

    # Owner answers only q1 -> regenerates rules and re-quotes ONLY q1 (no second raw LLM call, no q2/q3 re-quote)
    r2 = hub_client.post("/api/mirror/send", data={"owner_id": "owner-inc", "text": "1=300"})
    assert r2.json()["state"] == "live"
    assert "3/3 checked, approved by owner on" in r2.json()["replies"][0]
    assert gen_calls["n"] == 1
    assert raw_calls == [["q1", "q2", "q3"]]
    assert pub_calls == [["q1", "q2", "q3"], ["q1"]]


def test_seeded_demo_shops_owner_and_strict_checks(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from signboard import demo_shops, reset_demo
    from signboard.hub import conversation as conv_mod

    monkeypatch.setenv("SIGNBOARD_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SIGNBOARD_SHOPS_DIR", str(tmp_path / "shops"))
    monkeypatch.setenv("RUNTIME_TOKEN", "u3-own-tok")
    monkeypatch.delenv("OWNER_WHATSAPP_TO", raising=False)

    # Without OWNER_WHATSAPP_TO -> all 5 demo shops owned by "demo-owner"
    bundles_default = demo_shops.get_demo_shop_bundles()
    assert len(bundles_default) == 5
    for spec, _ in bundles_default:
        assert spec.owner_whatsapp == "demo-owner"
        assert spec.verification_label == "Demo owner (team member)"

    # With OWNER_WHATSAPP_TO -> all 5 demo shops owned by OWNER_WHATSAPP_TO
    monkeypatch.setenv("OWNER_WHATSAPP_TO", "whatsapp:+919988776655")
    bundles_env = demo_shops.get_demo_shop_bundles()
    for spec, _ in bundles_env:
        assert spec.owner_whatsapp == "whatsapp:+919988776655"
        assert spec.verification_label == "Demo owner (team member)"

    reset_demo.reset_local_demo(db_path=tmp_path / "rt.db", shops_dir=tmp_path / "rt_shops")
    rt_app = create_runtime_app(db_path=tmp_path / "rt.db", shops_dir=tmp_path / "rt_shops")
    rt_client = TestClient(rt_app)
    monkeypatch.setattr(
        conv_mod.httpx,
        "post",
        lambda url, **kw: rt_client.post(url.replace("http://127.0.0.1:8801", ""), **kw),
    )

    monkeypatch.setenv("SIGNBOARD_SEED_DEMO", "1")
    hub_app = create_hub_app(runtime_url="http://127.0.0.1:8801", runtime_token="u3-own-tok")
    hub_client = TestClient(hub_app)

    # Book on seeded salon kora-cuts-indiranagar (not shree-unisex-salon)
    from datetime import datetime, timedelta
    from signboard.runtime.store import IST

    now = datetime.now(IST)
    ahead = (5 - now.weekday()) % 7 or 7
    sat = (now + timedelta(days=ahead)).date()
    sat_6pm = datetime(sat.year, sat.month, sat.day, 18, 0, tzinfo=IST).isoformat()

    b1, _ = rt_app.state.store.create_booking_with_hold(
        shop_slug="kora-cuts-indiranagar",
        service_id="haircut",
        variant="Gents",
        start_iso=sat_6pm,
        duration_min=30,
        capacity_chairs=2,
        customer_name="Rohan",
        customer_phone="+919900011122",
        customer_note="",
        channel="agent",
        agent_name="Claude",
        quote_inr=420,
    )
    assert b1 is not None and b1.short_code == "A1"

    hub_client.post(
        "/api/runtime-event",
        json={"type": "booking_requested", "booking": b1.model_dump()},
        headers={"X-Runtime-Token": "u3-own-tok"},
    )

    # Stranger sending "A1 yes" or "1" is refused / cannot decide
    r_stranger_sc = hub_client.post(
        "/api/mirror/send",
        data={"owner_id": "whatsapp:+911234567890", "text": "A1 yes"},
    )
    assert "Refused" in r_stranger_sc.json()["replies"][0]
    assert rt_app.state.store.get_booking(b1.id).status == "pending"

    r_stranger_1 = hub_client.post(
        "/api/mirror/send",
        data={"owner_id": "whatsapp:+911234567890", "text": "1"},
    )
    assert "Welcome to Signboard" in r_stranger_1.json()["replies"][0]
    assert rt_app.state.store.get_booking(b1.id).status == "pending"

    # Even if an unowned shop has a pending booking on the bus, "1" from a number owning nothing must NOT decide it
    hub_app.state.bus.upsert_booking(
        {
            "id": "bk_unowned",
            "shop_slug": "unowned-shop",
            "service_id": "haircut",
            "start": sat_6pm,
            "customer_name": "Guest",
            "quote_inr": 200,
            "status": "pending",
            "short_code": "A9",
        }
    )
    r_nobody_1 = hub_client.post(
        "/api/mirror/send",
        data={"owner_id": "whatsapp:+910000009999", "text": "1"},
    )
    assert "Welcome to Signboard" in r_nobody_1.json()["replies"][0]

    # Seeded owner (OWNER_WHATSAPP_TO) confirms A1 yes!
    r_owner = hub_client.post(
        "/api/mirror/send",
        data={"owner_id": "whatsapp:+919988776655", "text": "A1 yes"},
    )
    assert "Confirmed ✅" in r_owner.json()["replies"][0]
    assert rt_app.state.store.get_booking(b1.id).status == "confirmed"


def test_photo_from_different_owner_gets_numeric_slug_suffix(
    tmp_path: Path,
    sample_spec: ShopSpec,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SIGNBOARD_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SIGNBOARD_SHOPS_DIR", str(tmp_path / "shops"))
    monkeypatch.setenv("RUNTIME_TOKEN", "u3-slug-tok")
    monkeypatch.setattr(extract, "extract_shop_spec", lambda _img: sample_spec)

    hub_app = create_hub_app(runtime_url="http://127.0.0.1:8801", runtime_token="u3-slug-tok")
    hub_client = TestClient(hub_app)

    r1 = hub_client.post(
        "/api/mirror/send",
        data={"owner_id": "whatsapp:+911111111111", "text": ""},
        files={"file": ("card.png", b"png1", "image/png")},
    )
    assert r1.json()["spec"]["slug"] == "shree-salon"

    # Different owner sending photo with same extracted slug gets numeric suffix, no takeover!
    r2 = hub_client.post(
        "/api/mirror/send",
        data={"owner_id": "whatsapp:+912222222222", "text": ""},
        files={"file": ("card.png", b"png2", "image/png")},
    )
    assert r2.json()["spec"]["slug"] == "shree-salon-2"

    r3 = hub_client.post(
        "/api/mirror/send",
        data={"owner_id": "whatsapp:+913333333333", "text": ""},
        files={"file": ("card.png", b"png3", "image/png")},
    )
    assert r3.json()["spec"]["slug"] == "shree-salon-3"

    # Original owner still owns shree-salon
    assert hub_app.state.engine.find_owner_for_shop("shree-salon") == "whatsapp:+911111111111"
    assert hub_app.state.engine.find_owner_for_shop("shree-salon-2") == "whatsapp:+912222222222"
    assert hub_app.state.engine.find_owner_for_shop("shree-salon-3") == "whatsapp:+913333333333"


def test_local_health_ignores_stale_boxlite_and_wellknown_and_reset_clears(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from signboard import reset_demo, state

    monkeypatch.setenv("SIGNBOARD_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SIGNBOARD_SHOPS_DIR", str(tmp_path / "shops"))
    monkeypatch.setenv("RUNTIME_TOKEN", "loc-tok")
    monkeypatch.setenv("ADMIN_TOKEN", "loc-adm")
    monkeypatch.setenv("DEPLOY", "local")
    monkeypatch.delenv("HUB_PUBLIC_URL", raising=False)
    monkeypatch.delenv("RUNTIME_PUBLIC_URL", raising=False)
    monkeypatch.delenv("PUBLIC_BASE_URL", raising=False)
    monkeypatch.delenv("HUB_URL", raising=False)
    monkeypatch.delenv("RUNTIME_URL", raising=False)
    monkeypatch.delenv("WELLKNOWN_SUBMIT", raising=False)

    # Write stale remote BoxLite + Wellknown state into state.json
    state.update_state(
        {
            "RUNTIME_PUBLIC_URL": "https://8801-stale.proxy.boxlite.ai",
            "HUB_PUBLIC_URL": "https://8800-stale.proxy.boxlite.ai",
            "boxlite": {"runtime_box_id": "box_stale_rt", "hub_box_id": "box_stale_hub", "auto_stop": 0},
            "wellknown": {
                "api_key": "wk_live_keep_or_clear",
                "shops": {
                    "shree-unisex-salon": {
                        "agent_id": "ag_stale_123",
                        "handle": "shree-unisex-salon",
                        "status": "live",
                        "claimVerified": True,
                    }
                },
                "handles": ["shree-unisex-salon"],
                "agent_ids": ["ag_stale_123"],
            },
        }
    )

    monkeypatch.setenv("SIGNBOARD_SEED_DEMO", "1")
    hub_app = create_hub_app()
    client = TestClient(hub_app)

    health = client.get("/api/health").json()
    assert health["deploy_mode"] == "local"
    assert health["runtime_url"] == "http://127.0.0.1:8801"
    assert health["hub_url"] == "http://127.0.0.1:8800"
    assert health["boxlite"] == {"runtime_box_id": None, "hub_box_id": None, "auto_stop": 0}
    assert health["wellknown"] == {
        "agent_id": None,
        "handle": None,
        "status": None,
        "claim_verified": False,
        "url": None,
    }
    assert "wellknown" not in client.get("/api/state").json()["pipeline"]["stages"]

    # Explicit public URLs override local host:port when set
    monkeypatch.setenv("HUB_PUBLIC_URL", "https://local-hub.ngrok.app")
    monkeypatch.setenv("RUNTIME_PUBLIC_URL", "https://local-rt.ngrok.app")
    health_pub = client.get("/api/health").json()
    assert health_pub["hub_url"] == "https://local-hub.ngrok.app"
    assert health_pub["runtime_url"] == "https://local-rt.ngrok.app"

    # reset_demo clears stale remote state from state.json
    reset_res = client.post("/api/demo/reset", headers={"X-Admin-Token": "loc-adm"})
    assert reset_res.status_code == 200
    after_state = state.load_state()
    assert "RUNTIME_PUBLIC_URL" not in after_state
    assert "HUB_PUBLIC_URL" not in after_state
    assert "boxlite" not in after_state
    assert not ((after_state.get("wellknown") or {}).get("shops"))

    # reset_local_demo also clears stale state
    state.update_state({"RUNTIME_PUBLIC_URL": "https://8801-stale.proxy.boxlite.ai", "boxlite": {"runtime_box_id": "x"}})
    reset_demo.reset_local_demo(db_path=tmp_path / "signboard.db", shops_dir=tmp_path / "shops")
    after_local = state.load_state()
    assert "RUNTIME_PUBLIC_URL" not in after_local
    assert "boxlite" not in after_local


def test_booking_page_badge_keeps_checked_summary_with_wellknown_status(sample_spec: ShopSpec) -> None:
    from signboard.runtime.pages import render_booking_page

    checked_spec = sample_spec.model_copy(
        update={
            "checked_count": 10,
            "checked_total": 10,
            "approved_by_owner_on": "2026-12-23",
            "verification_label": "Approved by owner on 2026-12-23",
        }
    )
    html_out = render_booking_page(
        checked_spec,
        base_url="http://127.0.0.1:8801",
        wellknown_status="live",
    )
    assert "10/10 checked, approved by owner on 2026-12-23" in html_out
    assert "Listed on Wellknown (live)" in html_out


def test_readback_no_voice_fallback_and_question_leak_guard(
    tmp_path: Path,
    sample_spec: ShopSpec,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SIGNBOARD_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SIGNBOARD_SHOPS_DIR", str(tmp_path / "shops"))
    monkeypatch.setenv("RUNTIME_TOKEN", "u3-ind-tok")

    # 1. No voice_transcript fallback when no voice note was sent
    spec_with_leak = sample_spec.model_copy(
        update={"voice_transcript": "LEAKED_FROM_SPEC", "owner_rules_text": "EXTRACTED_RULE_999"}
    )
    monkeypatch.setattr(extract, "extract_shop_spec", lambda _img: spec_with_leak)

    captured_prompts: list[str] = []

    def fake_json_call(prompt: str, schema: Any, image: Any = None, fast: bool = False) -> Any:
        captured_prompts.append(prompt)
        if schema.__name__ == "_PickedSlotBatch":
            return readback._PickedSlotBatch(
                picks=[
                    readback._PickedBookingSlot(
                        service_id="haircut",
                        variant="Ladies",
                        weekday="Saturday",
                        time="18:00",
                        why="Boundary at 6 pm",
                    ),
                    readback._PickedBookingSlot(
                        service_id="haircut",
                        variant="Ladies",
                        weekday="Saturday",
                        time="18:30",
                        why="After 6 pm",
                    ),
                    readback._PickedBookingSlot(
                        service_id="nonexistent-service",
                        variant=None,
                        weekday="Monday",
                        time="12:00",
                        why="Should be dropped by spec validation",
                    ),
                    readback._PickedBookingSlot(
                        service_id="hair-spa",
                        variant="Short",
                        weekday="Sunday",
                        time="11:00",
                        why="Sunday check",
                    ),
                ]
            )
        return readback._AnswerBatch(answers=[])

    monkeypatch.setattr(llm, "json_call", fake_json_call)

    qs = readback.generate_readback_questions(
        spec_with_leak,
        owner_rules_text="Shaam 6 baje ke baad 50 extra",
        voice_transcript="Sunday band rehta hai",
        open_questions=["Does the ₹50 evening charge apply to combos?"],
        count=10,
        use_llm=True,
    )
    # Prompt sees owner's own words + card hours + service names, NEVER prices or extracted spec.owner_rules_text
    assert "Shaam 6 baje ke baad 50 extra" in captured_prompts[0]
    assert "Sunday band rehta hai" in captured_prompts[0]
    assert "EXTRACTED_RULE_999" not in captured_prompts[0]
    assert "300" not in captured_prompts[0]
    assert "500" not in captured_prompts[0]
    assert "1200" not in captured_prompts[0]
    # All questions follow fixed concrete booking template, no rupee figures, invalid service dropped
    q_texts = [q.question for q in qs]
    assert len(qs) <= 10 and len(qs) >= 5
    assert all(t.startswith("Can I book ") and t.endswith(", and what is the total price?") for t in q_texts)
    assert not any("₹" in t or "Rs" in t or "nonexistent" in t for t in q_texts)
    assert any("Haircut (Ladies) on Saturday at 6:00 pm" in t for t in q_texts)
    assert any("Haircut (Ladies) on Saturday at 6:30 pm" in t for t in q_texts)
    # Deterministic anchors always included: closed day (Tuesday), opening (10:00 am), last half hour (7:30 pm)
    assert any("on Tuesday at" in t for t in q_texts)
    assert any("at 10:00 am" in t for t in q_texts)
    assert any("at 7:30 pm" in t for t in q_texts)

    # run_readback_test without voice_transcript does NOT fall back to spec.voice_transcript
    seen_raw_vt: list[str] = []
    monkeypatch.setattr(
        readback,
        "answer_from_raw",
        lambda questions, **kw: (seen_raw_vt.append(kw.get("voice_transcript", "")), [])[1],
    )
    monkeypatch.setattr(
        readback,
        "answer_from_published",
        lambda questions, spec, **kw: [],
    )
    readback.run_readback_test(spec_with_leak, image_bytes=b"png", voice_transcript="", owner_rules_text="")
    assert seen_raw_vt == [""]

    # ConversationEngine also clears/omits spec.voice_transcript when no voice note was sent
    hub_app = create_hub_app(runtime_url="http://127.0.0.1:8801", runtime_token="u3-ind-tok")
    res = hub_app.state.engine.handle_message("owner-novoice", image_bytes=b"png")
    assert res["spec"]["voice_transcript"] == ""


def test_typed_owner_rules_before_photo_preserved(
    tmp_path: Path,
    sample_spec: ShopSpec,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SIGNBOARD_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SIGNBOARD_SHOPS_DIR", str(tmp_path / "shops"))
    monkeypatch.setenv("RUNTIME_TOKEN", "u3-pre-tok")

    rt_app = create_runtime_app(db_path=tmp_path / "rt.db", shops_dir=tmp_path / "rt_shops")
    rt_client = TestClient(rt_app)
    monkeypatch.setattr(
        pipe_mod.httpx,
        "put",
        lambda url, **kw: rt_client.put(url.replace("http://127.0.0.1:8801", ""), **kw),
    )

    clean_spec = sample_spec.model_copy(update={"owner_rules_text": ""})
    monkeypatch.setattr(extract, "extract_shop_spec", lambda _img: clean_spec)

    seen_rules_gen: list[str] = []
    monkeypatch.setattr(
        rules_gen,
        "generate_rules",
        lambda spec, owner_rules_text, **kw: (seen_rules_gen.append(owner_rules_text), SAMPLE_RULES_SOURCE)[1],
    )
    seen_raw_rules: list[str] = []

    def fake_rb(spec: ShopSpec, **kw: Any) -> Any:
        seen_raw_rules.append(kw.get("owner_rules_text", ""))
        q = ReadbackQuestion(id="q1", question="Haircut Gents?", service_id="haircut", variant="Gents", category="pricing")
        ans = ReadbackAnswer(question_id="q1", reason="Rs 300", total_price_inr=300, available=True)
        return readback.compare_readback_answers([q], [ans], [ans])

    hub_app = create_hub_app(
        runtime_url="http://127.0.0.1:8801",
        runtime_token="u3-pre-tok",
        staging_fn=lambda _s, _r: StagingReport(
            provider="local",
            checks=[CheckResult(name="exact_service_quotes", passed=True, detail="ok")],
            failures=[],
        ),
        readback_fn=fake_rb,
    )
    client = TestClient(hub_app)

    # Typed owner rules BEFORE photo must be preserved!
    r_pre = client.post(
        "/api/mirror/send",
        data={"owner_id": "owner-pre-typed", "text": "Tuesday closed, after 7pm ₹50 extra"},
    )
    assert r_pre.json()["state"] == "awaiting_photo"
    assert "Saved your rules" in r_pre.json()["replies"][0]

    client.post(
        "/api/mirror/send",
        data={"owner_id": "owner-pre-typed", "text": ""},
        files={"file": ("card.png", b"png", "image/png")},
    )
    client.post("/api/mirror/send", data={"owner_id": "owner-pre-typed", "text": "1"})
    r_go = client.post("/api/mirror/send", data={"owner_id": "owner-pre-typed", "text": "0"})
    assert r_go.json()["state"] == "live"
    assert "Tuesday closed, after 7pm ₹50 extra" in seen_rules_gen[-1]
    assert "Tuesday closed, after 7pm ₹50 extra" in seen_raw_rules[-1]


def test_disagreement_batching_4_items_and_under_1500_chars(
    tmp_path: Path,
    sample_spec: ShopSpec,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from signboard.hub import whatsapp
    from signboard.models import ReadbackDisagreement

    monkeypatch.setenv("SIGNBOARD_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SIGNBOARD_SHOPS_DIR", str(tmp_path / "shops"))
    monkeypatch.setenv("RUNTIME_TOKEN", "u3-batch-tok")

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
        ReadbackQuestion(id=f"q{i}", question=f"Price of service {i}? " + ("x" * 160), category="pricing")
        for i in range(1, 7)
    ]
    raw_ans = [ReadbackAnswer(question_id=f"q{i}", reason="Rs 300 " + ("y" * 120), total_price_inr=300, available=True) for i in range(1, 7)]
    pub_bad = [ReadbackAnswer(question_id=f"q{i}", reason="Rs 800 " + ("z" * 120), total_price_inr=800, available=True) for i in range(1, 7)]
    rep_6_bad = readback.compare_readback_answers(qs, raw_ans, pub_bad)
    rep_all_ok = readback.compare_readback_answers(qs, raw_ans, raw_ans)

    formatted = readback.format_disagreements_message(rep_6_bad)
    assert len(formatted) < 1500
    assert "5)" not in formatted

    rb_calls = {"n": 0}

    def batch_rb(spec: ShopSpec, **kw: Any) -> Any:
        rb_calls["n"] += 1
        return rep_6_bad if rb_calls["n"] == 1 else rep_all_ok

    hub_app = create_hub_app(
        runtime_url="http://127.0.0.1:8801",
        runtime_token="u3-batch-tok",
        staging_fn=lambda _s, _r: StagingReport(
            provider="local",
            checks=[CheckResult(name="exact_service_quotes", passed=True, detail="ok")],
            failures=[],
        ),
        readback_fn=batch_rb,
    )
    client = TestClient(hub_app)

    client.post(
        "/api/mirror/send",
        data={"owner_id": "owner-batch", "text": ""},
        files={"file": ("card.png", b"png", "image/png")},
    )
    client.post("/api/mirror/send", data={"owner_id": "owner-batch", "text": "1"})
    r1 = client.post("/api/mirror/send", data={"owner_id": "owner-batch", "text": "Tuesday closed"})
    assert r1.json()["state"] == "answering_readback"
    msg1 = r1.json()["replies"][0]
    assert len(msg1) < 1500
    assert "1)" in msg1 and "5)" not in msg1

    batch_len_1 = len(hub_app.state.engine.get_session("owner-batch").pending_readback_batch)
    assert 1 <= batch_len_1 <= 4

    # Answering batch 1 sends the next batch WITHOUT calling readback yet
    ans_1 = ", ".join(f"{i}=300" for i in range(1, batch_len_1 + 1))
    r2 = client.post("/api/mirror/send", data={"owner_id": "owner-batch", "text": ans_1})
    assert r2.json()["state"] == "answering_readback"
    assert rb_calls["n"] == 1
    assert len(r2.json()["replies"][0]) < 1500

    # Finish remaining batch(es)
    while hub_app.state.engine.get_session("owner-batch").state == "answering_readback":
        blen = len(hub_app.state.engine.get_session("owner-batch").pending_readback_batch)
        ans = ", ".join(f"{i}=300" for i in range(1, blen + 1))
        client.post("/api/mirror/send", data={"owner_id": "owner-batch", "text": ans})
    assert hub_app.state.engine.get_session("owner-batch").state == "live"
    assert rb_calls["n"] == 2

    # whatsapp.send guarantees every outgoing message is < 1,500 chars
    huge = "\n".join(f"Line {i}: " + ("a" * 80) for i in range(40))
    whatsapp.send("whatsapp:+919876543210", huge, bus=hub_app.state.bus)
    for entry in hub_app.state.bus.snapshot()["mirror_log"]:
        if entry["direction"] == "out":
            assert len(entry["text"]) < 1500


def test_1_eq_abc_rejected_and_rule_answers_update_published_rule_not_price(
    tmp_path: Path,
    sample_spec: ShopSpec,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SIGNBOARD_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SIGNBOARD_SHOPS_DIR", str(tmp_path / "shops"))
    monkeypatch.setenv("RUNTIME_TOKEN", "u3-rule-tok")

    rt_app = create_runtime_app(db_path=tmp_path / "rt.db", shops_dir=tmp_path / "rt_shops")
    rt_client = TestClient(rt_app)
    monkeypatch.setattr(
        pipe_mod.httpx,
        "put",
        lambda url, **kw: rt_client.put(url.replace("http://127.0.0.1:8801", ""), **kw),
    )
    monkeypatch.setattr(extract, "extract_shop_spec", lambda _img: sample_spec)

    seen_rules_gen: list[str] = []
    monkeypatch.setattr(
        rules_gen,
        "generate_rules",
        lambda spec, owner_rules_text, **kw: (seen_rules_gen.append(owner_rules_text), SAMPLE_RULES_SOURCE)[1],
    )

    qs = [
        ReadbackQuestion(id="q1", question="What is the price of Haircut (Gents)?", service_id="haircut", variant="Gents", category="pricing"),
        ReadbackQuestion(id="q2", question="How much is Haircut (Gents) at 7:00 PM on Saturday?", service_id="haircut", variant="Gents", category="evening_rule"),
        ReadbackQuestion(id="q3", question="What is the last slot before closing at 20:00?", service_id="haircut", category="last_slot"),
    ]
    raw_ans = [
        ReadbackAnswer(question_id="q1", reason="Rs 300", total_price_inr=300, available=True, source="raw"),
        ReadbackAnswer(question_id="q2", reason="Not stated", total_price_inr=None, available=None, source="raw"),
        ReadbackAnswer(question_id="q3", reason="Not stated", available=None, source="raw"),
    ]
    pub_bad = [
        ReadbackAnswer(question_id="q1", reason="Rs 800", total_price_inr=800, available=True, source="published"),
        ReadbackAnswer(question_id="q2", reason="Rs 300", total_price_inr=300, available=True, source="published"),
        ReadbackAnswer(question_id="q3", reason="Open until 20:00", available=True, source="published"),
    ]
    rep_bad = readback.compare_readback_answers(qs, raw_ans, pub_bad)
    rep_ok = readback.compare_readback_answers(
        qs,
        [
            ReadbackAnswer(question_id="q1", reason="Rs 300", total_price_inr=300, available=True, source="raw"),
            ReadbackAnswer(question_id="q2", reason="Rs 350", total_price_inr=350, available=True, source="raw"),
            ReadbackAnswer(question_id="q3", reason="Open until 21:00", total_price_inr=300, available=True, source="raw"),
        ],
        [
            ReadbackAnswer(question_id="q1", reason="Rs 300", total_price_inr=300, available=True, source="published"),
            ReadbackAnswer(question_id="q2", reason="Rs 350", total_price_inr=350, available=True, source="published"),
            ReadbackAnswer(question_id="q3", reason="Open until 21:00", total_price_inr=300, available=True, source="published"),
        ],
    )

    rb_calls = {"n": 0}

    def fake_rb(spec: ShopSpec, **kw: Any) -> Any:
        rb_calls["n"] += 1
        return rep_bad if rb_calls["n"] == 1 else rep_ok

    hub_app = create_hub_app(
        runtime_url="http://127.0.0.1:8801",
        runtime_token="u3-rule-tok",
        staging_fn=lambda _s, _r: StagingReport(
            provider="local",
            checks=[CheckResult(name="exact_service_quotes", passed=True, detail="ok")],
            failures=[],
        ),
        readback_fn=fake_rb,
    )
    client = TestClient(hub_app)

    client.post(
        "/api/mirror/send",
        data={"owner_id": "owner-rule", "text": ""},
        files={"file": ("card.png", b"png", "image/png")},
    )
    client.post("/api/mirror/send", data={"owner_id": "owner-rule", "text": "1"})
    r_rb = client.post("/api/mirror/send", data={"owner_id": "owner-rule", "text": "Tuesday closed"})
    assert r_rb.json()["state"] == "answering_readback"

    # "1=abc" MUST NOT count as an answer to pricing question 1
    r_abc = client.post(
        "/api/mirror/send",
        data={"owner_id": "owner-rule", "text": "1=abc, 2=after 7pm add Rs 50, 3=close at 9pm"},
    )
    assert r_abc.json()["state"] == "answering_readback"
    assert "What is the price of Haircut (Gents)?" in r_abc.json()["replies"][0]
    assert rb_calls["n"] == 1

    # Free-text rule answer "after 7pm add Rs 50" must NOT overwrite Haircut price (₹300),
    # and closing rule answer "close at 9pm" must update spec.hours.close -> "21:00" & rules!
    sess = hub_app.state.engine.get_session("owner-rule")
    assert sess.spec.services[0].variants[0].price_inr == 300
    assert sess.spec.hours.close == "21:00"
    assert "after 7pm add Rs 50" in sess.owner_rules_text

    # Now supply valid price "300" (or "1=300") for remaining question 1 -> goes live!
    r_done = client.post("/api/mirror/send", data={"owner_id": "owner-rule", "text": "1=300"})
    assert r_done.json()["state"] == "live"
    assert "after 7pm add Rs 50" in seen_rules_gen[-1]
    assert "close at 9pm" in seen_rules_gen[-1]
    llms = rt_client.get("/s/shree-salon/llms.txt").text
    assert "Hours: 10:00 to 21:00 IST" in llms


def test_find_shops_when_weekday_abbrev_ambiguous_hour_and_past_today(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json
    from datetime import datetime
    from signboard import reset_demo
    from signboard.runtime import mcp_server
    from signboard.runtime.store import IST

    # Wed 2026-12-23 19:00 IST (so 'today 6pm' is in the past)
    ref_now = datetime(2026, 12, 23, 19, 0, tzinfo=IST)

    # Weekday abbreviations accepted
    assert mcp_server._resolve_when("sat 6pm", now=ref_now).isoformat() == "2026-12-26T18:00:00+05:30"
    assert mcp_server._resolve_when("mon 10am", now=ref_now).isoformat() == "2026-12-28T10:00:00+05:30"
    assert mcp_server._resolve_when("thu 18:30", now=ref_now).isoformat() == "2026-12-24T18:30:00+05:30"
    assert mcp_server._resolve_when("sun afternoon", now=ref_now).isoformat() == "2026-12-27T15:00:00+05:30"

    # Bare hour 1-11 after a weekday -> error asking for '6pm' or ISO datetime
    for bad in ("sat 6", "mon 9", "fri 11"):
        with pytest.raises(ValueError) as exc_info:
            mcp_server._resolve_when(bad, now=ref_now)
        msg = str(exc_info.value)
        assert "6pm" in msg and "ISO" in msg

    # 'today 6pm' in the past -> error rather than past time
    with pytest.raises(ValueError) as past_exc:
        mcp_server._resolve_when("today 6pm", now=ref_now)
    assert "past" in str(past_exc.value).lower()

    # End-to-end via MCP find_shops
    monkeypatch.setenv("RUNTIME_TOKEN", "when-u3-tok")
    monkeypatch.delenv("HUB_URL", raising=False)
    monkeypatch.setattr(mcp_server, "now_ist", lambda: ref_now)
    reset_demo.reset_local_demo(db_path=tmp_path / "demo.db", shops_dir=tmp_path / "shops")
    rt_app = create_runtime_app(db_path=tmp_path / "demo.db", shops_dir=tmp_path / "shops")
    client = TestClient(rt_app)

    res_ambig = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "find_shops", "arguments": {"area": "Indiranagar", "when": "sat 6"}},
        },
    ).json()
    p_ambig = json.loads(res_ambig["result"]["content"][0]["text"])
    assert p_ambig["ok"] is False
    assert "6pm" in p_ambig["error"] and "ISO" in p_ambig["error"]

    res_past = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "find_shops", "arguments": {"area": "Indiranagar", "when": "today 6pm"}},
        },
    ).json()
    p_past = json.loads(res_past["result"]["content"][0]["text"])
    assert p_past["ok"] is False
    assert "past" in p_past["error"].lower()

    res_ok = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "find_shops", "arguments": {"area": "Indiranagar", "service": "haircut", "max_price": 400, "when": "sat 6pm"}},
        },
    ).json()
    p_ok = json.loads(res_ok["result"]["content"][0]["text"])
    assert p_ok["ok"] is True
    assert p_ok["resolved_when"] == "2026-12-26T18:00:00+05:30"
