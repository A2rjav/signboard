"""Tests for M3: public hub wiring, /api/health, Twilio proxy validation, demo controls, rate limits, and staging report persistence."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from twilio.request_validator import RequestValidator

from signboard import caller_agent, extract, state
from signboard.deploy import boxlite
from signboard.hub import pipeline
from signboard.hub.app import DASHBOARD_HTML, create_hub_app
from signboard.models import CheckResult, ShopSpec, StagingReport
from signboard.runtime.app import create_runtime_app
from tests.conftest import SAMPLE_RULES_SOURCE


def test_staging_report_persisted_and_dashboard_renders(
    tmp_path: Path,
    sample_spec: ShopSpec,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SIGNBOARD_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SIGNBOARD_SHOPS_DIR", str(tmp_path / "shops"))
    monkeypatch.setenv("SIGNBOARD_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("RUNTIME_TOKEN", "m3-secret-tok")

    from signboard import rules_gen

    monkeypatch.setattr(rules_gen, "generate_rules", lambda *a, **kw: SAMPLE_RULES_SOURCE)

    rep = StagingReport(
        provider="sandcovery (ec2)",
        route={"strategy": "fastest", "slug": "sandcovery/1x2:cheapest"},
        estimate={"data": [{"provider": "ec2", "hourly_micro_usd": 64600, "ttl_micro_usd": 3230}]},
        attempts=[{"attempt": 1, "passed": True, "failures": [], "duration_s": 99.43}],
        duration_s=99.43,
        checks=[CheckResult(name="exact_service_quotes", passed=True, detail="Quoted 19 items")],
        failures=[],
        owner_questions=["Is bridal makeup available?"],
        demand_gaps=["bridal"],
    )
    _, saved_report = pipeline.run_rules_and_staging(
        sample_spec,
        "Tuesday closed",
        staging_fn=lambda _s, _r: rep,
    )
    loaded = state.load_staging_report(sample_spec.slug)
    assert loaded is not None
    assert loaded.provider == "sandcovery (ec2)"
    assert loaded.duration_s == 99.43
    assert loaded.demand_gaps == ["bridal"]
    assert saved_report.checks[0].name == "exact_service_quotes"

    assert "Sandcovery staging" in DASHBOARD_HTML
    assert "Live on BoxLite" in DASHBOARD_HTML
    assert "https://wellknown.network/agents/shree-unisex-salon" in DASHBOARD_HTML
    assert "Ask an AI agent to book" in DASHBOARD_HTML
    assert "Send demo price-list photo" in DASHBOARD_HTML
    assert "Reset demo" in DASHBOARD_HTML
    assert "Failures" in DASHBOARD_HTML
    assert "Owner questions" in DASHBOARD_HTML
    assert "Demand gaps" in DASHBOARD_HTML


def test_api_health_no_secrets_and_demo_reset(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SIGNBOARD_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SIGNBOARD_SHOPS_DIR", str(tmp_path / "shops"))
    monkeypatch.setenv("DEPLOY", "boxlite")
    monkeypatch.setenv("STAGING", "local")
    monkeypatch.setenv("RUNTIME_TOKEN", "rt_tok_secret_value")
    monkeypatch.setenv("ADMIN_TOKEN", "adm_tok_secret_value")
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaSyFakeGeminiSecret12345")
    monkeypatch.setenv("TWILIO_ACCOUNT_SID", "ACfakeaccountsid12345")
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", "fake_twilio_auth_token_98765")
    monkeypatch.setenv("TWILIO_WHATSAPP_FROM", "whatsapp:+14155238886")
    monkeypatch.setenv("HUB_PUBLIC_URL", "https://8800-hub.proxy.boxlite.ai")

    state.update_state(
        {
            "RUNTIME_PUBLIC_URL": "https://8801-rt.proxy.boxlite.ai",
            "HUB_PUBLIC_URL": "https://8800-hub.proxy.boxlite.ai",
            "sandcovery": {"api_key": "ak_secret_sandcovery_key"},
            "wellknown": {
                "api_key": "wk_live_secret_owner_key",
                "shops": {
                    "shree-unisex-salon": {
                        "agent_id": "ag_3aduuu33ppjz",
                        "handle": "shree-unisex-salon",
                        "status": "live",
                        "claimVerified": True,
                    }
                },
                "handles": ["shree-unisex-salon"],
                "agent_ids": ["ag_3aduuu33ppjz"],
            },
            "boxlite": {"runtime_box_id": "box_rt_1", "hub_box_id": "box_hub_1", "auto_stop": 0},
        }
    )

    rt_app = create_runtime_app(db_path=tmp_path / "rt.db", shops_dir=tmp_path / "rt_shops")
    rt_client = TestClient(rt_app)

    import signboard.hub.conversation as conv_mod

    monkeypatch.setattr(
        conv_mod.httpx,
        "put",
        lambda url, **kw: rt_client.put(
            url.replace("https://8801-rt.proxy.boxlite.ai", ""),
            json=kw.get("json"),
            headers=kw.get("headers"),
        ),
    )
    monkeypatch.setattr(
        conv_mod.httpx,
        "post",
        lambda url, **kw: rt_client.post(
            url.replace("https://8801-rt.proxy.boxlite.ai", ""),
            json=kw.get("json"),
            headers=kw.get("headers"),
        ),
    )

    monkeypatch.setenv("SIGNBOARD_SEED_DEMO", "1")
    hub_app = create_hub_app()
    client = TestClient(hub_app)

    health = client.get("/api/health")
    assert health.status_code == 200
    body = health.json()
    assert body["status"] == "ok"
    assert body["runtime_url"] == "https://8801-rt.proxy.boxlite.ai"
    assert body["hub_url"] == "https://8800-hub.proxy.boxlite.ai"
    assert body["wellknown"]["agent_id"] == "ag_3aduuu33ppjz"
    assert body["wellknown"]["status"] == "live"
    assert body["wellknown"]["claim_verified"] is True
    assert body["twilio_configured"] is True
    assert body["gemini_configured"] is True

    raw_health = health.text
    raw_state = client.get("/api/state").text
    raw_dash = client.get("/").text
    for secret_val in (
        "AIzaSyFakeGeminiSecret12345",
        "fake_twilio_auth_token_98765",
        "ACfakeaccountsid12345",
        "rt_tok_secret_value",
        "adm_tok_secret_value",
        "ak_secret_sandcovery_key",
        "wk_live_secret_owner_key",
    ):
        assert secret_val not in raw_health
        assert secret_val not in raw_state
        assert secret_val not in raw_dash

    # Reset demo requires valid admin token
    bad_reset = client.post("/api/demo/reset", headers={"X-Admin-Token": "wrong"})
    assert bad_reset.status_code == 401

    ok_reset = client.post("/api/demo/reset", headers={"X-Admin-Token": "adm_tok_secret_value"})
    assert ok_reset.status_code == 200
    assert ok_reset.json()["runtime_synced"] is True
    assert ok_reset.json()["slug"] == "shree-unisex-salon"


def test_demo_send_photo_and_twilio_proxy_signature(
    tmp_path: Path,
    sample_spec: ShopSpec,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SIGNBOARD_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SIGNBOARD_SHOPS_DIR", str(tmp_path / "shops"))
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", "twilio_test_token_123")
    monkeypatch.setenv("HUB_PUBLIC_URL", "https://8800-demo.proxy.boxlite.ai")
    monkeypatch.setattr(extract, "extract_shop_spec", lambda img: sample_spec.model_copy(update={"is_demo": True}))

    hub_app = create_hub_app()
    client = TestClient(hub_app)

    png_resp = client.get("/demo/shree_salon.png")
    assert png_resp.status_code == 200
    assert png_resp.headers["content-type"].startswith("image/png")

    demo_photo = client.post("/api/demo/send-photo")
    assert demo_photo.status_code == 200
    assert demo_photo.json()["state"] == "confirm_reading"
    assert demo_photo.json()["spec"]["is_demo"] is True

    # Twilio signature validated against HUB_PUBLIC_URL + path (not internal testserver URL)
    params = {"From": "whatsapp:+919900011223", "Body": "hello", "NumMedia": "0"}
    validator = RequestValidator("twilio_test_token_123")
    good_sig = validator.compute_signature("https://8800-demo.proxy.boxlite.ai/twilio/whatsapp", params)

    bad_resp = client.post("/twilio/whatsapp", data=params, headers={"X-Twilio-Signature": "bad_sig"})
    assert bad_resp.status_code == 403

    good_resp = client.post("/twilio/whatsapp", data=params, headers={"X-Twilio-Signature": good_sig})
    assert good_resp.status_code == 200
    snap = client.get("/api/state").json()
    assert any(m["owner_id"] == "whatsapp:+919900011223" and m["text"] == "hello" for m in snap["mirror_log"])


def test_ask_caller_streaming_and_rate_limits(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SIGNBOARD_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SIGNBOARD_SHOPS_DIR", str(tmp_path / "shops"))

    hub_app = create_hub_app()
    client = TestClient(hub_app)

    gate = threading.Event()
    started = threading.Event()

    def slow_caller(need, **kw):
        cb = kw.get("event_cb")
        if cb:
            cb({"type": "wellknown_candidates", "candidates": [{"handle": "shree-unisex-salon", "ours": True}], "selected_mcp_url": "https://rt/mcp"})
            cb({"type": "tool_call", "name": "list_services", "args": {}})
        started.set()
        gate.wait(timeout=5.0)
        if cb:
            cb({"type": "done", "result": {"status": "confirmed", "booking_id": "bk_1"}})
        return {"status": "confirmed", "booking_id": "bk_1"}

    monkeypatch.setattr(caller_agent, "run_caller", slow_caller)

    holder: dict[str, Any] = {}

    def _run_first() -> None:
        r = client.post("/api/demo/ask-caller", json={"need": "haircut"})
        holder["status"] = r.status_code
        holder["body"] = r.text

    t = threading.Thread(target=_run_first, daemon=True)
    t.start()
    assert started.wait(timeout=3.0)

    # Concurrent 2nd run is rejected (1 at a time)
    r2 = client.post("/api/demo/ask-caller", json={"need": "haircut"})
    assert r2.status_code == 429
    assert "already in progress" in r2.json()["detail"].lower()

    gate.set()
    t.join(timeout=5.0)
    assert holder["status"] == 200
    assert "wellknown_candidates" in holder["body"]
    assert "list_services" in holder["body"]

    # Fill remaining hourly quota up to 20, then 21st is rejected
    while len(hub_app.state.caller_timestamps) < 20:
        hub_app.state.caller_timestamps.append(time.monotonic())
    r21 = client.post("/api/demo/ask-caller", json={"need": "haircut"})
    assert r21.status_code == 429
    assert "20" in r21.json()["detail"]


def test_boxlite_ensure_box_accepts_secrets_and_placeholder_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BOXLITE_API_KEY", "blk_live_dummy")
    seen: list[dict[str, Any]] = []

    def fake_request(method: str, path: str, *, api_key: str, json_body=None, params=None, timeout=60.0):
        seen.append({"method": method, "path": path, "body": json_body})
        if method == "GET" and path == "/v1/boxes":
            return []
        if method == "POST" and path == "/v1/boxes":
            return {"box_id": "box_hub_test", "name": "signboard-hub", "auto_stop": 0}
        return {}

    monkeypatch.setattr(boxlite, "_request", fake_request)
    created = boxlite.ensure_box(
        "signboard-hub",
        env={"GEMINI_API_KEY": "<BOXLITE_SECRET:gemini>"},
        secrets=[
            {
                "name": "gemini",
                "value": "real-gemini-key",
                "hosts": ["generativelanguage.googleapis.com"],
                "headers": {"x-goog-api-key": "{value}"},
            }
        ],
    )
    assert created["box_id"] == "box_hub_test"
    post_body = next(x["body"] for x in seen if x["method"] == "POST")
    assert post_body["env"]["GEMINI_API_KEY"] == "<BOXLITE_SECRET:gemini>"
    assert post_body["secrets"][0]["hosts"] == ["generativelanguage.googleapis.com"]
    assert post_body["secrets"][0]["headers"] == {"x-goog-api-key": "{value}"}
