"""Tests for M4: Sandcovery hub staging, fallback, progress events, staging history, favicon, and shop delete."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from signboard import extract, rules_gen, state
from signboard.deploy import boxlite
from signboard.hub import pipeline
from signboard.hub.app import DASHBOARD_HTML, create_hub_app
from signboard.hub.whatsapp import HubEventBus
from signboard.models import CheckResult, ShopSpec, StagingReport
from signboard.runtime.app import create_runtime_app
from signboard.staging import sandcovery
from tests.conftest import SAMPLE_RULES_SOURCE


def test_sandcovery_fallback_and_progress_events(
    tmp_path: Path,
    sample_spec: ShopSpec,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SIGNBOARD_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SIGNBOARD_SHOPS_DIR", str(tmp_path / "shops"))
    monkeypatch.setenv("STAGING", "sandcovery")
    monkeypatch.setattr(rules_gen, "generate_rules", lambda *a, **kw: SAMPLE_RULES_SOURCE)

    def failing_sandcovery(spec: ShopSpec, rules_source: str, port: int = 8801, *, progress_cb=None) -> StagingReport:
        if progress_cb:
            progress_cb({"step": "creating_sandbox", "message": "Creating Sandcovery sandbox..."})
        raise sandcovery.SandcoveryError("402 spend_limit_reached", status_code=402)

    monkeypatch.setattr(sandcovery, "run_sandcovery_staging", failing_sandcovery)

    bus = HubEventBus()
    seen_steps: list[str] = []
    orig_emit = bus.emit

    def _capture_emit(event_type: str, data: Any) -> None:
        if event_type == "staging_progress" and isinstance(data, dict):
            seen_steps.append(str(data.get("step") or ""))
        orig_emit(event_type, data)

    monkeypatch.setattr(bus, "emit", _capture_emit)

    _, report = pipeline.run_rules_and_staging(sample_spec, "Tuesday closed, 2 chairs", bus=bus)
    assert report.fallback_reason == "402 spend_limit_reached"
    assert report.provider.startswith("fallback: local (")
    assert len(report.checks) == 7
    assert all(c.passed for c in report.checks)
    assert "creating_sandbox" in seen_steps
    assert "fallback" in seen_steps
    assert seen_steps.count("check") == 7

    snap = bus.snapshot()
    assert snap["pipeline"]["stages"]["staging"]["fallback_reason"] == "402 spend_limit_reached"


def test_staging_history_persists_across_attempts_and_runs(
    tmp_path: Path,
    sample_spec: ShopSpec,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SIGNBOARD_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SIGNBOARD_SHOPS_DIR", str(tmp_path / "shops"))
    monkeypatch.setattr(rules_gen, "generate_rules", lambda *a, **kw: SAMPLE_RULES_SOURCE)

    calls = {"n": 0}

    def staged_with_one_failure(spec: ShopSpec, rules_source: str) -> StagingReport:
        calls["n"] += 1
        if calls["n"] == 1:
            return StagingReport(
                provider="sandcovery (ec2)",
                duration_s=15.2,
                checks=[CheckResult(name="exact_service_quotes", passed=False, detail="wrong price")],
                failures=["exact_service_quotes: wrong price"],
                demand_gaps=["bridal"],
            )
        return StagingReport(
            provider="sandcovery (ec2)",
            duration_s=18.4,
            checks=[CheckResult(name="exact_service_quotes", passed=True, detail="ok")],
            failures=[],
            owner_questions=["Is bridal makeup available?"],
            demand_gaps=["bridal"],
        )

    _, rep1 = pipeline.run_rules_and_staging(sample_spec, "Tuesday closed", staging_fn=staged_with_one_failure)
    assert len(rep1.attempts) == 2
    assert rep1.attempts[0]["attempt"] == 1
    assert rep1.attempts[0]["passed"] is False
    assert rep1.attempts[0]["failures"] == ["exact_service_quotes: wrong price"]
    assert rep1.attempts[1]["attempt"] == 2
    assert rep1.attempts[1]["passed"] is True
    assert rep1.attempts[1]["regenerated"] is True
    assert rep1.attempts[1]["regenerated_from_failures"] == ["exact_service_quotes: wrong price"]
    assert rep1.attempts[1]["rules_file"].startswith("rules_v")

    # Second run appends Attempt 3 instead of overwriting Attempt 1 & 2
    _, rep2 = pipeline.run_rules_and_staging(sample_spec, "Tuesday closed", staging_fn=staged_with_one_failure)
    assert len(rep2.attempts) == 3
    assert [a["attempt"] for a in rep2.attempts] == [1, 2, 3]

    loaded = state.load_staging_report(sample_spec.slug)
    assert loaded is not None
    assert len(loaded.attempts) == 3
    assert "formatAttemptsTimeline" in DASHBOARD_HTML
    assert "fallback: local" in DASHBOARD_HTML


def test_favicon_and_shop_slug_override_and_delete(
    tmp_path: Path,
    sample_spec: ShopSpec,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SIGNBOARD_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SIGNBOARD_SHOPS_DIR", str(tmp_path / "shops"))
    monkeypatch.setenv("RUNTIME_TOKEN", "m4-tok")
    monkeypatch.setenv("ADMIN_TOKEN", "m4-adm")
    monkeypatch.setenv("READBACK_ENABLED", "0")

    rt_app = create_runtime_app(db_path=tmp_path / "rt.db", shops_dir=tmp_path / "rt_shops")
    rt_client = TestClient(rt_app)

    import signboard.hub.conversation as conv_mod
    import signboard.hub.pipeline as pipe_mod

    monkeypatch.setattr(
        pipe_mod.httpx,
        "put",
        lambda url, **kw: rt_client.put(url.replace("http://127.0.0.1:8801", ""), **kw),
    )
    monkeypatch.setattr(
        conv_mod.httpx,
        "delete",
        lambda url, **kw: rt_client.delete(
            url.replace("http://127.0.0.1:8801", ""),
            headers=kw.get("headers"),
        ),
    )
    monkeypatch.setattr(extract, "extract_shop_spec", lambda _img: sample_spec)
    monkeypatch.setattr(rules_gen, "generate_rules", lambda *a, **kw: SAMPLE_RULES_SOURCE)

    hub_app = create_hub_app(
        runtime_url="http://127.0.0.1:8801",
        runtime_token="m4-tok",
        staging_fn=lambda s, r: StagingReport(
            provider="local",
            checks=[CheckResult(name="mcp_handshake_and_tools", passed=True, detail="ok")],
            failures=[],
        ),
    )
    hub_client = TestClient(hub_app)

    # Favicon works on both hub and runtime
    for client in (hub_client, rt_client):
        for path in ("/favicon.svg", "/favicon.ico"):
            resp = client.get(path)
            assert resp.status_code == 200
            assert "image/svg+xml" in resp.headers["content-type"]
            assert "<svg" in resp.text

    # Upload with shop_slug override -> goes live as shree-unisex-salon-2 -> delete cleans both
    r1 = hub_client.post(
        "/api/mirror/send",
        data={"owner_id": "test-2", "text": "", "shop_slug": "shree-unisex-salon-2"},
        files={"file": ("card.png", b"png", "image/png")},
    )
    assert r1.status_code == 200
    assert r1.json()["spec"]["slug"] == "shree-unisex-salon-2"

    hub_client.post("/api/mirror/send", data={"owner_id": "test-2", "text": "1"})
    r3 = hub_client.post("/api/mirror/send", data={"owner_id": "test-2", "text": "Tuesday closed, 2 chairs"})
    assert r3.status_code == 200
    assert r3.json()["state"] == "live"
    assert rt_client.get("/s/shree-unisex-salon-2").status_code == 200

    # Delete requires admin token
    bad_del = hub_client.delete("/api/shops/shree-unisex-salon-2", headers={"X-Admin-Token": "wrong"})
    assert bad_del.status_code == 401

    ok_del = hub_client.delete("/api/shops/shree-unisex-salon-2", headers={"X-Admin-Token": "m4-adm"})
    assert ok_del.status_code == 200
    assert ok_del.json()["runtime_deleted"] is True
    assert rt_client.get("/s/shree-unisex-salon-2").status_code == 404


def test_boxlite_hub_defaults_to_sandcovery_with_secret(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SIGNBOARD_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SIGNBOARD_SHOPS_DIR", str(tmp_path / "shops"))
    monkeypatch.setenv("BOXLITE_API_KEY", "bl_test_dummy")
    monkeypatch.setenv("GEMINI_API_KEY", "gem_dummy")
    monkeypatch.setenv("SANDCOVERY_API_KEY", "sc_test_sandcovery")
    monkeypatch.delenv("HUB_STAGING", raising=False)

    created_bodies: list[dict[str, Any]] = []
    monkeypatch.setattr(boxlite, "_list_boxes", lambda _k: [])

    def fake_req(method: str, path: str, *, api_key: str, json_body=None, params=None, timeout=60.0):
        if method == "POST" and path == "/v1/boxes":
            created_bodies.append(json_body)
            return {"box_id": "box_hub_sc", "name": "signboard-hub", "auto_stop": 0}
        if method == "POST" and path.endswith("/network/tunnel"):
            return {"uri": "https://8800-test.proxy.boxlite.ai"}
        if method == "POST" and path.endswith("/exec"):
            return {"execution_id": "ex1"}
        if method == "GET" and "/executions/" in path:
            return {"state": "completed", "exit_code": 0}
        return {}

    monkeypatch.setattr(boxlite, "_request", fake_req)
    monkeypatch.setattr(boxlite, "upload_dir", lambda *a, **kw: {"ok": True})

    class _FakeResp:
        status_code = 200

    monkeypatch.setattr(boxlite.httpx, "get", lambda *a, **kw: _FakeResp())

    res = boxlite.ensure_hub_box(
        create=True,
        runtime_url="https://8801-rt.proxy.boxlite.ai",
        force_update=True,
    )
    assert res["sandcovery_secret_mode"] == "boxlite_placeholder"
    assert len(created_bodies) == 1
    body = created_bodies[0]
    assert body["env"]["STAGING"] == "sandcovery"
    assert body["env"]["SANDCOVERY_API_KEY"] == "<BOXLITE_SECRET:sandcovery>"
    sc_sec = next(s for s in body["secrets"] if s["name"] == "sandcovery")
    assert sc_sec["hosts"] == ["www.sandcovery.com"]
    assert sc_sec["headers"] == {"Authorization": "Bearer {value}"}
