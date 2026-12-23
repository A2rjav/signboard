"""Unit test for caller_agent using mocked Gemini function calling against a local runtime."""

from __future__ import annotations

import socket
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest
import uvicorn

from signboard import caller_agent
from signboard.models import ShopSpec
from signboard.runtime.app import create_runtime_app
from signboard.runtime.store import IST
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


def test_caller_agent_books_and_polls_confirmed(
    tmp_path: Path,
    sample_spec: ShopSpec,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RUNTIME_TOKEN", "caller-test-tok")
    monkeypatch.delenv("HUB_URL", raising=False)
    app = create_runtime_app(db_path=tmp_path / "caller.db", shops_dir=tmp_path / "shops")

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
            headers={"X-Runtime-Token": "caller-test-tok"},
            timeout=5.0,
        ).raise_for_status()

        slot_iso = _next_open_iso()

        def fake_step(model, need, step_idx, history_summary, declarations, contents):
            if step_idx == 0:
                return {"calls": [{"name": "list_services", "args": {}}], "text": ""}
            if step_idx == 1:
                return {
                    "calls": [
                        {
                            "name": "get_price",
                            "args": {"service_id": "haircut", "variant": "Gents", "start": slot_iso},
                        }
                    ],
                    "text": "",
                }
            if step_idx == 2:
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
            return {"calls": [], "text": "Done"}

        monkeypatch.setattr(caller_agent, "_cached_tool_step", fake_step)

        def _confirm_soon() -> None:
            for _ in range(40):
                bks = httpx.get(
                    f"{base_url}/internal/bookings?shop_slug=shree-salon",
                    headers={"X-Runtime-Token": "caller-test-tok"},
                    timeout=5.0,
                ).json()["bookings"]
                if bks:
                    httpx.post(
                        f"{base_url}/internal/bookings/{bks[0]['id']}/decision",
                        json={"decision": "confirm"},
                        headers={"X-Runtime-Token": "caller-test-tok"},
                        timeout=5.0,
                    ).raise_for_status()
                    return
                time.sleep(0.1)

        confirm_thread = threading.Thread(target=_confirm_soon, daemon=True)
        confirm_thread.start()

        final = caller_agent.run_caller(
            need="Men's haircut tomorrow 6pm under ₹400",
            mcp_url=f"{base_url}/s/shree-salon/mcp",
            poll_interval_s=0.15,
            max_wait_s=10.0,
        )
        assert final["status"] == "confirmed"
        assert final["quote_inr"] == 300
    finally:
        server.should_exit = True
        thread.join(timeout=3.0)
