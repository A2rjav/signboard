"""Tests for shop runtime: pages, MCP server, official MCP client, and 20-way slot race."""

from __future__ import annotations

import asyncio
import json
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from signboard.models import ShopSpec
from signboard.runtime.app import create_runtime_app
from signboard.runtime.store import IST
from tests.conftest import SAMPLE_RULES_SOURCE


def _next_open_slot_iso(hour: int = 18) -> str:
    now = datetime.now(IST)
    for offset in range(1, 8):
        day = (now + timedelta(days=offset)).date()
        if day.weekday() != 1:  # not Tuesday
            return datetime(day.year, day.month, day.day, hour, 0, tzinfo=IST).isoformat()
    raise RuntimeError("No open day found")


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_runtime_pages_and_mcp_jsonrpc(tmp_path: Path, sample_spec: ShopSpec, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RUNTIME_TOKEN", "test-tok")
    monkeypatch.delenv("HUB_URL", raising=False)
    app = create_runtime_app(db_path=tmp_path / "test.db", shops_dir=tmp_path / "shops")
    client = TestClient(app)

    res = client.put(
        "/internal/shops/shree-salon",
        json={"spec": sample_spec.model_dump(), "rules_source": SAMPLE_RULES_SOURCE},
        headers={"X-Runtime-Token": "test-tok"},
    )
    assert res.status_code == 200

    # HTML page & JSON-LD
    page = client.get("/s/shree-salon")
    assert page.status_code == 200
    assert "Shree Unisex Salon" in page.text
    assert "application/ld+json" in page.text
    assert "HairSalon" in page.text

    # llms.txt & agent-cards
    llms = client.get("/s/shree-salon/llms.txt")
    assert llms.status_code == 200
    assert "₹300" in llms.text

    card = client.get("/s/shree-salon/.well-known/agent-card.json")
    assert card.status_code == 200
    assert card.json()["skills"]

    dir_card = client.get("/.well-known/agent-card.json")
    assert dir_card.status_code == 200
    assert dir_card.json()["shops"][0]["slug"] == "shree-salon"

    # GET on MCP returns 405
    assert client.get("/s/shree-salon/mcp").status_code == 405

    # Non-demo shop MCP initialize omits demo instructions
    init_non_demo = client.post(
        "/s/shree-salon/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}},
        },
    ).json()
    assert "instructions" not in init_non_demo["result"]

    # Demo shop marks card, directory card, page, llms.txt, and MCP initialize
    demo_spec = sample_spec.model_copy(update={"slug": "demo-salon", "is_demo": True})
    res_demo = client.put(
        "/internal/shops/demo-salon",
        json={"spec": demo_spec.model_dump(), "rules_source": SAMPLE_RULES_SOURCE},
        headers={"X-Runtime-Token": "test-tok"},
    )
    assert res_demo.status_code == 200

    demo_card = client.get("/s/demo-salon/.well-known/agent-card.json").json()
    assert demo_card["description"].startswith(
        "DEMO (fictional shop, built with Signboard for the Agent Stack 48 hackathon) – "
    )
    demo_page = client.get("/s/demo-salon").text
    assert 'class="demo-banner"' in demo_page
    assert "Fictional shop" in demo_page
    demo_llms = client.get("/s/demo-salon/llms.txt").text
    assert "DEMO (fictional shop, built with Signboard for the Agent Stack 48 hackathon)" in demo_llms
    demo_init = client.post(
        "/s/demo-salon/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}},
        },
    ).json()
    assert "DEMO (fictional shop" in demo_init["result"]["instructions"]
    dir_card2 = client.get("/.well-known/agent-card.json").json()
    demo_skill = next(sk for sk in dir_card2["skills"] if sk["id"] == "shop-demo-salon")
    assert demo_skill["description"].startswith("DEMO (fictional shop")


@pytest.mark.asyncio
async def test_official_mcp_streamable_http_client_and_race(tmp_path: Path, sample_spec: ShopSpec, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RUNTIME_TOKEN", "test-tok")
    monkeypatch.delenv("HUB_URL", raising=False)
    app = create_runtime_app(db_path=tmp_path / "race.db", shops_dir=tmp_path / "shops")

    port = _free_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    base_url = f"http://127.0.0.1:{port}"
    for _ in range(50):
        try:
            r = httpx.get(f"{base_url}/health", timeout=0.5)
            if r.status_code == 200:
                break
        except Exception:
            time.sleep(0.05)

    try:
        async with httpx.AsyncClient() as hc:
            put_res = await hc.put(
                f"{base_url}/internal/shops/shree-salon",
                json={"spec": sample_spec.model_dump(), "rules_source": SAMPLE_RULES_SOURCE},
                headers={"X-Runtime-Token": "test-tok"},
            )
            assert put_res.status_code == 200

        # Test official mcp Python client
        mcp_url = f"{base_url}/s/shree-salon/mcp"
        async with streamable_http_client(mcp_url) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                init_res = await session.initialize()
                assert init_res.protocol_version == "2025-06-18"
                tools_res = await session.list_tools()
                names = [t.name for t in tools_res.tools]
                assert names == [
                    "list_services",
                    "get_price",
                    "check_slots",
                    "request_booking",
                    "get_booking_status",
                ]
                price_res = await session.call_tool(
                    "get_price",
                    {"service_id": "haircut", "variant": "Gents"},
                )
                price_data = json.loads(price_res.content[0].text)
                assert price_data["ok"] is True
                assert price_data["price_inr"] == 300

        # 20 parallel request_booking calls on a 2-chair shop -> exactly 2 holds
        slot_iso = _next_open_slot_iso(18)

        def _book_one(i: int) -> dict:
            payload = {
                "jsonrpc": "2.0",
                "id": i,
                "method": "tools/call",
                "params": {
                    "name": "request_booking",
                    "arguments": {
                        "service_id": "haircut",
                        "variant": "Gents",
                        "start": slot_iso,
                        "customer_name": f"Customer {i}",
                        "customer_phone": f"+9199000111{i:02d}",
                        "agent_name": "RaceTest",
                    },
                },
            }
            resp = httpx.post(mcp_url, json=payload, timeout=10.0)
            resp.raise_for_status()
            return json.loads(resp.json()["result"]["content"][0]["text"])

        with ThreadPoolExecutor(max_workers=20) as pool:
            results = list(pool.map(_book_one, range(20)))

        pending = [r for r in results if r.get("status") == "pending_owner_approval"]
        full = [r for r in results if r.get("status") == "slot_full"]
        assert len(pending) == 2
        assert len(full) == 18
    finally:
        server.should_exit = True
        thread.join(timeout=3.0)
