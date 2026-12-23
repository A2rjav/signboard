"""Unit & integration tests for M2B wiring: Sandcovery, BoxLite, Hub polling, Wellknown, and Receipts."""

from __future__ import annotations

import json
import socket
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient

from signboard import caller_agent, extract, rules_gen, state, wellknown
from signboard.deploy import boxlite
from signboard.hub import pipeline
from signboard.hub.app import DASHBOARD_HTML, create_hub_app
from signboard.models import CheckResult, ShopSpec, StagingReport
from signboard.runtime.app import create_runtime_app
from signboard.runtime.store import IST
from signboard.staging import sandcovery
from tests.conftest import SAMPLE_RULES_SOURCE


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _next_open_iso() -> str:
    now = datetime.now(IST)
    for offset in range(1, 8):
        day = (now + timedelta(days=offset)).date()
        if day.weekday() != 1:
            return datetime(day.year, day.month, day.day, 18, 0, tzinfo=IST).isoformat()
    raise RuntimeError("No open day found")


def test_sandcovery_pipeline_wiring_and_dashboard_html(
    tmp_path: Path,
    sample_spec: ShopSpec,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SIGNBOARD_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SIGNBOARD_SHOPS_DIR", str(tmp_path / "shops"))
    monkeypatch.setenv("STAGING", "sandcovery")
    monkeypatch.setenv("READBACK_ENABLED", "0")
    monkeypatch.setattr(rules_gen, "generate_rules", lambda *a, **kw: SAMPLE_RULES_SOURCE)

    called: dict[str, Any] = {}

    def fake_sc_staging(spec: ShopSpec, rules_source: str, port: int = 8801) -> StagingReport:
        called["slug"] = spec.slug
        called["rules_len"] = len(rules_source)
        return StagingReport(
            provider="sandcovery (ec2)",
            route={"strategy": "fastest", "slug": "sandcovery/2x4:fastest"},
            estimate={"data": [{"provider": "ec2", "price_micros": 129200}]},
            attempts=[{"provider": "ec2", "duration_ms": 2100, "failure": None}],
            duration_s=12.4,
            checks=[CheckResult(name="mcp_handshake_and_tools", passed=True, detail="ok")],
            failures=[],
        )

    monkeypatch.setattr(sandcovery, "run_sandcovery_staging", fake_sc_staging)
    monkeypatch.setattr(extract, "extract_shop_spec", lambda _img: sample_spec)

    hub_app = create_hub_app()
    client = TestClient(hub_app)
    client.post(
        "/api/mirror/send",
        data={"owner_id": "owner-sc", "text": ""},
        files={"file": ("card.png", b"png", "image/png")},
    )
    client.post("/api/mirror/send", data={"owner_id": "owner-sc", "text": "1"})

    monkeypatch.setattr(
        pipeline,
        "promote_to_runtime",
        lambda spec, rules_source, **kw: {
            "ok": True,
            "slug": spec.slug,
            "live_url": f"http://127.0.0.1:8801/s/{spec.slug}",
            "mcp_url": f"http://127.0.0.1:8801/s/{spec.slug}/mcp",
        },
    )
    res = client.post("/api/mirror/send", data={"owner_id": "owner-sc", "text": "Tuesday closed, 2 chairs"})
    assert res.status_code == 200
    assert called["slug"] == sample_spec.slug

    snap = client.get("/api/state").json()
    stg = snap["pipeline"]["stages"]["staging"]
    assert stg["provider"] == "sandcovery (ec2)"
    assert stg["route"]["strategy"] == "fastest"
    assert stg["estimate"]["data"][0]["provider"] == "ec2"
    assert stg["duration_s"] == 12.4
    assert "Deploy Runtime (BoxLite)" in DASHBOARD_HTML
    assert "Register (Wellknown)" in DASHBOARD_HTML


def test_sandcovery_accountless_and_budget_fallback_always_destroys(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SIGNBOARD_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("SANDCOVERY_API_KEY", raising=False)

    monkeypatch.setattr(
        sandcovery,
        "preview_route",
        lambda **kw: {"slug": "sandcovery/2x4:fastest", "proof": {}, "refusal": None, "candidates": []},
    )

    calls: list[dict[str, Any]] = []
    destroyed: list[str] = []

    def fake_request(method: str, path: str, **kw: Any) -> dict[str, Any]:
        calls.append({"method": method, "path": path, "json": kw.get("json_body")})
        if method == "POST" and path == "/api/v1/accountless":
            return {
                "api_key": "ak_trial_secret",
                "organization_id": "org_trial",
                "expires_at": "2099-01-01T00:00:00Z",
                "claim_url": "https://www.sandcovery.com/app/claim#x",
            }
        if method == "POST" and path == "/api/v1/estimates":
            body = kw["json_body"]
            if "egress" in body:
                raise sandcovery.SandcoveryError("ec2 cannot apply allowlist egress", status_code=422)
            return {"data": [{"provider": "ec2", "price_micros": 64600}]}
        if method == "POST" and path == "/api/v1/sandboxes":
            body = kw["json_body"]
            if body.get("slug") != "sandcovery/1x2:cheapest":
                raise sandcovery.SandcoveryError(
                    "spend_limit_reached", status_code=402, code="spend_limit_reached"
                )
            return {
                "id": "sbx_test_1",
                "status": "running",
                "provider": "ec2",
                "attempts": [{"provider": "ec2", "duration_ms": 500}],
            }
        if method == "PUT" and "/files/content" in path:
            return {"ok": True}
        if method == "POST" and path.endswith("/exec"):
            cmd_str = (kw.get("json_body") or {}).get("command", "")
            out = "LOCAL_UP\n" if "LOCAL_UP" in cmd_str else ""
            return {"exit_code": 0, "stdout": out, "stderr": ""}
        if method == "POST" and path.endswith("/exec/detached"):
            return {"started_at": "2026-12-13T00:00:00Z"}
        if method == "GET" and "/ports/" in path:
            return {
                "url": "https://sbx-8801.sandcovery-preview.com/?sandcovery_preview=tok",
                "machine_token": "mtok_123",
                "headers": {},
            }
        if method == "DELETE" and path == "/api/v1/sandboxes/sbx_test_1":
            destroyed.append("sbx_test_1")
            return {"deleted": True}
        return {}

    monkeypatch.setattr(sandcovery, "_request", fake_request)
    monkeypatch.setattr(sandcovery, "_wait_preview_ready", lambda *a, **kw: None)

    key, info, created = sandcovery.get_or_provision_accountless_key()
    assert created is True
    assert key == "ak_trial_secret"
    assert info["organization_id"] == "org_trial"
    assert state.load_state()["sandcovery"]["api_key"] == "ak_trial_secret"

    # Second call reuses stored key
    key2, _, created2 = sandcovery.get_or_provision_accountless_key()
    assert created2 is False
    assert key2 == "ak_trial_secret"

    bundle = tmp_path / "bundle"
    bundle.mkdir()
    (bundle / "hello.txt").write_text("hi", encoding="utf-8")

    with pytest.raises(RuntimeError, match="boom"):
        sandcovery.run_in_sandbox(
            bundle_dir=bundle,
            start_cmd=["python3", "-m", "uvicorn"],
            port=8801,
            suite=lambda _url, _headers: (_ for _ in ()).throw(RuntimeError("boom")),
        )

    assert destroyed == ["sbx_test_1"]


def test_boxlite_deploy_wellknown_claim_and_hub_polling_fallback(
    tmp_path: Path,
    sample_spec: ShopSpec,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SIGNBOARD_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SIGNBOARD_SHOPS_DIR", str(tmp_path / "shops"))
    monkeypatch.setenv("RUNTIME_TOKEN", "m2b-tok")
    monkeypatch.setenv("DEPLOY", "boxlite")
    monkeypatch.setenv("WELLKNOWN_SUBMIT", "1")
    monkeypatch.setenv("HUB_URL", "http://127.0.0.1:8800")

    runtime_app = create_runtime_app(db_path=tmp_path / "rt.db", shops_dir=tmp_path / "rt_shops")
    rt_client = TestClient(runtime_app)

    monkeypatch.setattr(
        boxlite,
        "ensure_hub_box",
        lambda: {"skipped": True, "name": "signboard-hub", "auto_stop": 0},
    )
    monkeypatch.setattr(
        boxlite,
        "ensure_runtime_box",
        lambda runtime_token=None: (
            state.update_state({"RUNTIME_PUBLIC_URL": "https://8801-rtbox.boxlite.proxy"}),
            {
                "box_id": "box_rt_001",
                "name": "signboard-runtime",
                "auto_stop": 0,
                "public_url": "https://8801-rtbox.boxlite.proxy",
            },
        )[1],
    )
    monkeypatch.setattr(
        boxlite,
        "promote",
        lambda slug, bundle, runtime_url=None, runtime_token=None: rt_client.put(
            f"/internal/shops/{slug}",
            json=bundle,
            headers={"X-Runtime-Token": runtime_token or "m2b-tok"},
        ).json(),
    )

    # Route pipeline's Wellknown runtime calls (PUT verify, PATCH shop) to rt_client
    monkeypatch.setattr(
        pipeline.httpx,
        "put",
        lambda url, **kw: rt_client.put(
            url.replace("https://8801-rtbox.boxlite.proxy", ""),
            json=kw.get("json"),
            headers=kw.get("headers"),
        ),
    )
    monkeypatch.setattr(
        pipeline.httpx,
        "patch",
        lambda url, **kw: rt_client.patch(
            url.replace("https://8801-rtbox.boxlite.proxy", ""),
            json=kw.get("json"),
            headers=kw.get("headers"),
        ),
    )

    # Mock Wellknown endpoints & verify the runtime actually serves /.well-known/wellknown-verify.txt
    wk_seen: dict[str, Any] = {}

    def fake_submit(card_url: str | None = None, manifest: Any = None) -> dict[str, Any]:
        wk_seen["card_url"] = card_url
        return {"status": "submitted", "agent": {"id": "ag_test_123", "handle": "shree-salon-demo"}}

    def fake_start_claim(agent_id: str, method: str = "well_known_file", target: str | None = None) -> dict[str, Any]:
        wk_seen["claim_agent"] = agent_id
        wk_seen["claim_method"] = method
        return {
            "claim": {
                "id": "clm_999",
                "instructions": {"snippet": "wellknown-verify=tok_abc123"},
                "verify": {"authorization": "Bearer sec_verify_1"},
            }
        }

    def fake_verify_claim(claim_id: str, verify_secret: str | None = None) -> dict[str, Any]:
        wk_seen["verify_claim_id"] = claim_id
        wk_seen["verify_secret"] = verify_secret
        wk_seen["verify_txt_served"] = rt_client.get("/.well-known/wellknown-verify.txt").text
        return {"verified": True, "apiKey": {"plaintext": "wk_live_minted_owner_key"}}

    monkeypatch.setattr(wellknown, "submit", fake_submit)
    monkeypatch.setattr(wellknown, "start_claim", fake_start_claim)
    monkeypatch.setattr(wellknown, "verify_claim", fake_verify_claim)
    monkeypatch.setattr(wellknown, "status", lambda ref: {"status": "live"})

    hub_app = create_hub_app(runtime_token="m2b-tok")
    bus = hub_app.state.bus
    engine = hub_app.state.engine

    promoted = pipeline.promote_to_runtime(sample_spec, SAMPLE_RULES_SOURCE, bus=bus)
    assert promoted["ok"] is True
    assert promoted["live_url"] == "https://8801-rtbox.boxlite.proxy/s/shree-salon"
    assert wk_seen["card_url"] == "https://8801-rtbox.boxlite.proxy/s/shree-salon/.well-known/agent-card.json"
    assert wk_seen["claim_method"] == "well_known_file"
    assert wk_seen["verify_txt_served"].strip() == "wellknown-verify=tok_abc123"

    # Minted wk_live_ owner key persisted and reused by wellknown._api_key(), never printed
    saved = state.load_state()
    assert saved["RUNTIME_PUBLIC_URL"] == "https://8801-rtbox.boxlite.proxy"
    assert saved["wellknown"]["api_key"] == "wk_live_minted_owner_key"
    assert wellknown._api_key() == "wk_live_minted_owner_key"
    assert "shree-salon-demo" in saved["wellknown"]["handles"]
    assert "ag_test_123" in saved["wellknown"]["agent_ids"]

    # Booking page shows Wellknown badge
    page = rt_client.get("/s/shree-salon")
    assert "Listed on Wellknown" in page.text

    # Timeline captured BoxLite + Wellknown facts
    stages = bus.snapshot()["pipeline"]["stages"]
    assert stages["boxlite"]["box_id"] == "box_rt_001"
    assert stages["boxlite"]["auto_stop"] == 0
    assert stages["wellknown"]["agent_id"] == "ag_test_123"
    assert stages["wellknown"]["claimVerified"] is True

    # Simulate booking created on BoxLite runtime and hub polling fallback picking it up
    rt_client.post(
        "/s/shree-salon/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "request_booking",
                "arguments": {
                    "service_id": "haircut",
                    "variant": "Gents",
                    "start": _next_open_iso(),
                    "customer_name": "Meera",
                    "customer_phone": "+919900011122",
                    "agent_name": "Claude",
                },
            },
        },
    )

    import signboard.hub.conversation as conv_mod

    monkeypatch.setattr(
        conv_mod.httpx,
        "get",
        lambda url, **kw: rt_client.get(
            url.replace("https://8801-rtbox.boxlite.proxy", ""),
            params=kw.get("params"),
            headers=kw.get("headers"),
        ),
    )

    assert engine.poll_pending_bookings_once() == 1
    # Second poll deduplicates the already-alerted booking
    assert engine.poll_pending_bookings_once() == 0
    alerts = [m["text"] for m in bus.snapshot()["mirror_log"] if "Meera" in m["text"]]
    assert len(alerts) == 1


def test_caller_wellknown_filter_and_two_party_receipt(
    tmp_path: Path,
    sample_spec: ShopSpec,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("SIGNBOARD_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SIGNBOARD_SHOPS_DIR", str(tmp_path / "shops"))
    monkeypatch.setenv("RUNTIME_TOKEN", "wk-rcpt-tok")
    monkeypatch.delenv("HUB_URL", raising=False)

    app = create_runtime_app(db_path=tmp_path / "rcpt.db", shops_dir=tmp_path / "rt_shops")
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{port}"
    for _ in range(50):
        try:
            if httpx.get(f"{base_url}/health", timeout=0.5).status_code == 200:
                break
        except Exception:
            time.sleep(0.05)

    try:
        httpx.put(
            f"{base_url}/internal/shops/shree-salon",
            json={"spec": sample_spec.model_dump(), "rules_source": SAMPLE_RULES_SOURCE},
            headers={"X-Runtime-Token": "wk-rcpt-tok"},
            timeout=5.0,
        ).raise_for_status()

        mcp_url = f"{base_url}/s/shree-salon/mcp"
        state.record_wellknown_shop(
            "shree-salon",
            {
                "agent_id": "ag_shree_999",
                "handle": "shree-salon-local",
                "status": "live",
                "claimVerified": True,
                "mcp_url": mcp_url,
            },
        )

        monkeypatch.setattr(
            wellknown,
            "resolve",
            lambda need, **kw: {
                "candidates": [
                    {"id": "ag_other", "handle": "unrelated-salon", "status": "live", "primaryEndpointUrl": "https://other.example/mcp"},
                    {"id": "ag_shree_999", "handle": "shree-salon-local", "status": "live", "primaryEndpointUrl": mcp_url},
                ]
            },
        )
        monkeypatch.setattr(
            wellknown,
            "search",
            lambda q, **kw: {"results": [{"id": "ag_shree_999", "handle": "shree-salon-local", "status": "live"}]},
        )
        monkeypatch.setattr(
            wellknown,
            "verify_receipt",
            lambda body, **kw: {
                "hash": wellknown.canonical_receipt_hash(body),
                "provider": {"verified": False},
                "requester": {"verified": False},
            },
        )

        slot_iso = _next_open_iso()

        def fake_step(model, need, step_idx, history_summary, declarations, contents):
            if step_idx == 0:
                return {"calls": [{"name": "list_services", "args": {}}], "text": ""}
            if step_idx == 1:
                return {
                    "calls": [
                        {
                            "name": "request_booking",
                            "args": {
                                "service_id": "haircut",
                                "variant": "Gents",
                                "start": slot_iso,
                                "customer_name": "Rohan",
                                "customer_phone": "+919900011122",
                            },
                        }
                    ],
                    "text": "",
                }
            return {"calls": [], "text": "Booked"}

        monkeypatch.setattr(caller_agent, "_cached_tool_step", fake_step)

        def _confirm_soon() -> None:
            for _ in range(40):
                bks = httpx.get(
                    f"{base_url}/internal/bookings?shop_slug=shree-salon",
                    headers={"X-Runtime-Token": "wk-rcpt-tok"},
                    timeout=5.0,
                ).json()["bookings"]
                if bks:
                    httpx.post(
                        f"{base_url}/internal/bookings/{bks[0]['id']}/decision",
                        json={"decision": "confirm"},
                        headers={"X-Runtime-Token": "wk-rcpt-tok"},
                        timeout=5.0,
                    ).raise_for_status()
                    return
                time.sleep(0.1)

        threading.Thread(target=_confirm_soon, daemon=True).start()

        final = caller_agent.run_caller(
            need="Men's haircut tomorrow 6pm under ₹400",
            use_wellknown=True,
            receipt=True,
            poll_interval_s=0.15,
            max_wait_s=10.0,
        )
        out = capsys.readouterr().out
        assert "unrelated-salon" in out
        assert "shree-salon-local" in out
        assert "[OURS]" in out
        assert final["status"] == "confirmed"
        rcpt = final["receipt"]
        assert rcpt["localVerified"] == {"requester": True, "provider": True}
        assert rcpt["body"]["provider"]["agentId"] == "ag_shree_999"
        assert rcpt["body"]["outcome"] == "completed"
    finally:
        server.should_exit = True
        thread.join(timeout=3.0)


def test_boxlite_rest_shapes_exec_and_tunnel(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BOXLITE_API_KEY", "blk_live_test_dummy")
    seen: list[tuple[str, str, dict[str, Any] | None, dict[str, Any] | None]] = []

    def fake_request(
        method: str,
        path: str,
        *,
        api_key: str,
        json_body: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        timeout: float = 60.0,
    ) -> Any:
        seen.append((method, path, json_body, params))
        if method == "POST" and path == "/v1/boxes/box_123/exec":
            return {"execution_id": "exec_abc"}
        if method == "GET" and path == "/v1/boxes/box_123/executions/exec_abc":
            return {"execution_id": "exec_abc", "status": "completed", "exit_code": 0}
        if method == "POST" and path == "/v1/boxes/box_123/network/tunnel":
            return {"uri": "https://8801-d-test.proxy.boxlite.ai", "isPublic": True, "token": None}
        return {}

    monkeypatch.setattr(boxlite, "_request", fake_request)

    res = boxlite.exec("box_123", "echo ok", wait=True)
    assert res["execution_id"] == "exec_abc"
    assert res["exit_code"] == 0

    url = boxlite.public_url("box_123", 8801)
    assert url == "https://8801-d-test.proxy.boxlite.ai"
    assert ("POST", "/v1/boxes/box_123/network/tunnel", None, {"port": 8801}) in seen


def test_hub_confirm_polled_booking_without_prior_onboarding_and_tools_helper(
    tmp_path: Path,
    sample_spec: ShopSpec,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SIGNBOARD_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SIGNBOARD_SHOPS_DIR", str(tmp_path / "shops"))
    monkeypatch.setenv("RUNTIME_TOKEN", "poll-tok")
    monkeypatch.setenv("DEPLOY", "boxlite")
    monkeypatch.setenv("HUB_URL", "http://127.0.0.1:8800")

    runtime_app = create_runtime_app(db_path=tmp_path / "rt.db", shops_dir=tmp_path / "rt_shops")
    rt_client = TestClient(runtime_app)
    rt_client.put(
        "/internal/shops/shree-salon",
        json={"spec": sample_spec.model_dump(), "rules_source": SAMPLE_RULES_SOURCE},
        headers={"X-Runtime-Token": "poll-tok"},
    )
    rt_client.post(
        "/s/shree-salon/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "request_booking",
                "arguments": {
                    "service_id": "haircut",
                    "variant": "Gents",
                    "start": _next_open_iso(),
                    "customer_name": "Kiran",
                    "customer_phone": "+919900011122",
                },
            },
        },
    )

    state.update_state({"RUNTIME_PUBLIC_URL": "https://8801-rtbox.boxlite.proxy"})

    import signboard.hub.conversation as conv_mod

    monkeypatch.setattr(
        conv_mod.httpx,
        "get",
        lambda url, **kw: rt_client.get(
            url.replace("https://8801-rtbox.boxlite.proxy", ""),
            params=kw.get("params"),
            headers=kw.get("headers"),
        ),
    )
    monkeypatch.setattr(
        conv_mod.httpx,
        "post",
        lambda url, **kw: rt_client.post(
            url.replace("https://8801-rtbox.boxlite.proxy", ""),
            json=kw.get("json"),
            headers=kw.get("headers"),
        ),
    )

    hub_app = create_hub_app(runtime_token="poll-tok")
    hub_client = TestClient(hub_app)
    assert hub_app.state.engine.poll_pending_bookings_once() == 1

    res = hub_client.post("/api/mirror/send", data={"owner_id": "demo-owner", "text": "1"})
    assert res.status_code == 200
    assert "Confirmed ✅" in res.json()["replies"][0]

    seen_tools: list[tuple[str, str]] = []
    monkeypatch.setattr(
        wellknown,
        "_request",
        lambda method, path, **kw: (seen_tools.append((method, path)), {"id": "ag_1", "current": {"tools": []}})[1],
    )
    tools_res = wellknown.tools("ag_1")
    assert seen_tools == [("GET", "/agents/ag_1/tools")]
    assert tools_res["id"] == "ag_1"


def test_submit_to_wellknown_422_manifest_fallback(
    tmp_path: Path,
    sample_spec: ShopSpec,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SIGNBOARD_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SIGNBOARD_SHOPS_DIR", str(tmp_path / "shops"))
    monkeypatch.setenv("RUNTIME_TOKEN", "tok")

    demo_spec = sample_spec.model_copy(update={"slug": "demo-salon", "is_demo": True})
    rt_app = create_runtime_app(db_path=tmp_path / "rt.db", shops_dir=tmp_path / "rt_shops")
    rt_client = TestClient(rt_app)
    rt_client.put(
        "/internal/shops/demo-salon",
        json={"spec": demo_spec.model_dump(), "rules_source": SAMPLE_RULES_SOURCE},
        headers={"X-Runtime-Token": "tok"},
    )
    monkeypatch.setattr(
        pipeline.httpx,
        "put",
        lambda url, **kw: rt_client.put(
            url.replace("https://8801-rtbox.boxlite.proxy", ""),
            json=kw.get("json"),
            headers=kw.get("headers"),
        ),
    )
    monkeypatch.setattr(
        pipeline.httpx,
        "patch",
        lambda url, **kw: rt_client.patch(
            url.replace("https://8801-rtbox.boxlite.proxy", ""),
            json=kw.get("json"),
            headers=kw.get("headers"),
        ),
    )

    seen_manifests: list[dict[str, Any]] = []

    def fake_submit(card_url: str | None = None, manifest: dict[str, Any] | None = None) -> dict[str, Any]:
        if card_url:
            raise wellknown.WellknownError("invalid_card_url", status_code=422, code="invalid_card_url")
        assert manifest is not None
        seen_manifests.append(manifest)
        return {"status": "accepted", "agent": {"id": "ag_demo_1", "handle": "demo-salon"}}

    monkeypatch.setattr(wellknown, "submit", fake_submit)
    monkeypatch.setattr(
        wellknown,
        "start_claim",
        lambda ref, method="well_known_file": {
            "claim": {
                "id": "clm_demo",
                "instructions": {"snippet": "wellknown-verify=tok_demo"},
                "verify": {"authorization": "Bearer sec_demo"},
            }
        },
    )
    monkeypatch.setattr(wellknown, "verify_claim", lambda cid, verify_secret=None: {"verified": True})
    monkeypatch.setattr(wellknown, "status", lambda ref: {"status": "live"})

    res = pipeline.submit_to_wellknown(
        demo_spec,
        public_base="https://8801-rtbox.boxlite.proxy",
        runtime_url="https://8801-rtbox.boxlite.proxy",
        runtime_token="tok",
    )
    assert res["ok"] is True
    assert res["agent_id"] == "ag_demo_1"
    assert len(seen_manifests) == 1
    assert seen_manifests[0]["description"].startswith("DEMO (fictional shop")
    assert seen_manifests[0]["endpoints"][0]["url"] == "https://8801-rtbox.boxlite.proxy/s/demo-salon/mcp"
