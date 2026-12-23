"""Tests for Task U9-CALLER."""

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

from signboard import caller_agent, reset_demo
from signboard.hub.app import DASHBOARD_HTML, create_hub_app
from signboard.runtime.app import create_runtime_app
from signboard.runtime.store import IST


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _next_open_need() -> str:
    now = datetime.now(IST)
    tomorrow = (now + timedelta(days=1)).date()
    if tomorrow.weekday() == 1:
        target = (now + timedelta(days=2)).strftime("%A %d %b")
        return f"Men's haircut near Indiranagar on {target} at 6pm under ₹400"
    return "Men's haircut near Indiranagar tomorrow 6pm under ₹400"


def test_u9_item1_ask_caller_defaults_root_mcp_and_demo_contact(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SIGNBOARD_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SIGNBOARD_SHOPS_DIR", str(tmp_path / "shops"))
    monkeypatch.setenv("RUNTIME_TOKEN", "u9-tok")
    monkeypatch.setenv("SIGNBOARD_SEED_DEMO", "1")
    monkeypatch.delenv("WELLKNOWN_SUBMIT", raising=False)
    monkeypatch.delenv("DEPLOY", raising=False)

    hub_app = create_hub_app(runtime_url="http://127.0.0.1:8801", runtime_token="u9-tok")
    client = TestClient(hub_app)

    calls: list[dict[str, Any]] = []

    def fake_run_caller(**kw: Any) -> dict[str, Any]:
        calls.append(kw)
        cb = kw.get("event_cb")
        if cb:
            cb({"type": "done", "result": {"status": "confirmed", "booking_id": "bk_1"}})
        return {"status": "confirmed", "booking_id": "bk_1"}

    monkeypatch.setattr(caller_agent, "run_caller", fake_run_caller)

    # 1. Default request (exact payload sent by Hub UI button: only {need})
    r1 = client.post("/api/demo/ask-caller", json={"need": "Men's haircut tomorrow 6pm under ₹400"})
    assert r1.status_code == 200
    assert len(calls) == 1
    assert calls[0]["mcp_url"] == "http://127.0.0.1:8801/mcp"
    assert calls[0]["customer_name"] == "Rohan"
    assert calls[0]["customer_phone"] == "+910000000001"
    assert calls[0]["use_wellknown"] is False

    caller_log = client.get("/api/state").json()["caller_log"]
    demo_entries = [e for e in caller_log if e.get("type") == "demo_contact"]
    assert len(demo_entries) == 1
    assert "Rohan" in demo_entries[0]["detail"]
    assert "+910000000001" in demo_entries[0]["detail"]
    assert "demo" in demo_entries[0]["detail"].lower()

    # Hub UI control still posts { need: callerNeedInput.value } without extra phone inputs
    assert "askCallerAgent()" in DASHBOARD_HTML
    assert "JSON.stringify({ need: callerNeedInput.value })" in DASHBOARD_HTML

    # 2. Explicit customer_name, customer_phone, and per-shop mcp_url are forwarded verbatim
    r2 = client.post(
        "/api/demo/ask-caller",
        json={
            "need": "Haircut",
            "customer_name": "Asha",
            "customer_phone": "+919811122233",
            "mcp_url": "http://127.0.0.1:8801/s/shree-unisex-salon/mcp",
        },
    )
    assert r2.status_code == 200
    assert len(calls) == 2
    assert calls[1]["mcp_url"] == "http://127.0.0.1:8801/s/shree-unisex-salon/mcp"
    assert calls[1]["customer_name"] == "Asha"
    assert calls[1]["customer_phone"] == "+919811122233"
    caller_log_2 = client.get("/api/state").json()["caller_log"]
    assert not any(e.get("type") == "demo_contact" for e in caller_log_2)


def test_u9_item1_caller_root_mcp_find_shops_and_phone_injection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SIGNBOARD_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SIGNBOARD_SHOPS_DIR", str(tmp_path / "shops"))
    monkeypatch.setenv("RUNTIME_TOKEN", "u9-rt-tok")
    monkeypatch.delenv("HUB_URL", raising=False)

    reset_demo.reset_local_demo(db_path=tmp_path / "rt.db", shops_dir=tmp_path / "rt_shops")
    rt_app = create_runtime_app(db_path=tmp_path / "rt.db", shops_dir=tmp_path / "rt_shops")

    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(rt_app, host="127.0.0.1", port=port, log_level="warning"))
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
        # Force rule-based planner fallback so no Gemini key is needed; tests full root /mcp flow
        monkeypatch.setattr(
            caller_agent,
            "_cached_tool_step",
            lambda **kw: (_ for _ in ()).throw(caller_agent.LLMUnavailable("keyless test")),
        )

        events: list[dict[str, Any]] = []

        def _confirm_soon() -> None:
            with httpx.Client(timeout=5.0) as c:
                for _ in range(100):
                    try:
                        bks = c.get(
                            f"{base_url}/internal/bookings?status=pending",
                            headers={"X-Runtime-Token": "u9-rt-tok"},
                        ).json()["bookings"]
                        if bks:
                            c.post(
                                f"{base_url}/internal/bookings/{bks[0]['id']}/decision",
                                json={"decision": "confirm"},
                                headers={"X-Runtime-Token": "u9-rt-tok"},
                            ).raise_for_status()
                            return
                    except httpx.HTTPError:
                        return
                    time.sleep(0.1)

        t1 = threading.Thread(target=_confirm_soon, daemon=True)
        t1.start()

        final = caller_agent.run_caller(
            need=_next_open_need(),
            mcp_url=f"{base_url}/mcp",
            receipt=True,
            customer_name="Rohan",
            customer_phone="+910000000001",
            poll_interval_s=0.25,
            max_wait_s=15.0,
            event_cb=events.append,
            use_cache=False,
        )
        t1.join(timeout=2.0)
        assert final["status"] == "confirmed"
        assert final["quote_inr"] == 300
        assert final["receipt"]["localVerified"] == {"requester": True, "provider": True}
        tool_calls = [e for e in events if e.get("type") == "tool_call"]
        assert tool_calls[0]["name"] == "find_shops"
        req_call = next(e for e in tool_calls if e["name"] == "request_booking")
        assert req_call["args"]["customer_phone"] == "+910000000001"
        assert req_call["args"]["shop_slug"] == "shree-unisex-salon"

        # Also verify LLM prompt includes find_shops and customer_phone, and empty phone from LLM is overwritten
        seen_prompts: list[str] = []

        def llm_missing_phone(**kw: Any) -> dict[str, Any]:
            if kw["step_idx"] == 0:
                seen_prompts.append(kw["contents"][0].parts[0].text)
                return {
                    "calls": [
                        {
                            "name": "find_shops",
                            "args": {"area": "Indiranagar", "service": "haircut", "max_price": 400},
                        }
                    ],
                    "text": "",
                }
            if kw["step_idx"] == 1:
                now = datetime.now(IST)
                day = next((now + timedelta(days=d)).date() for d in range(1, 8) if (now + timedelta(days=d)).date().weekday() != 1)
                slot = datetime(day.year, day.month, day.day, 18, 0, tzinfo=IST).isoformat()
                return {
                    "calls": [
                        {
                            "name": "request_booking",
                            "args": {
                                "shop_slug": "shree-unisex-salon",
                                "service_id": "haircut-gents-ladies",
                                "variant": "Gents",
                                "start": slot,
                                "customer_name": "Rohan",
                                "customer_phone": "",
                            },
                        }
                    ],
                    "text": "",
                }
            return {"calls": [], "text": "Done"}

        monkeypatch.setattr(caller_agent, "_cached_tool_step", llm_missing_phone)
        t2 = threading.Thread(target=_confirm_soon, daemon=True)
        t2.start()
        final2 = caller_agent.run_caller(
            need=_next_open_need(),
            mcp_url=f"{base_url}/mcp",
            customer_name="Rohan",
            customer_phone="+910000000001",
            poll_interval_s=0.25,
            max_wait_s=15.0,
            use_cache=False,
        )
        t2.join(timeout=2.0)
        assert final2["status"] == "confirmed"
        assert "find_shops" in seen_prompts[0]
        assert "+910000000001" in seen_prompts[0]
    finally:
        server.should_exit = True
        thread.join(timeout=3.0)
