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
from signboard.models import ShopSpec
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


def test_u9_item2_cp1252_stdout_and_entry_point_utf8_reconfigure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import io
    import subprocess
    import sys

    from signboard.config import safe_print

    # 1. safe_print & caller_agent never crash on a strict cp1252 stdout/stderr even with ₹ (\u20b9) & emojis
    raw_out = io.BytesIO()
    raw_err = io.BytesIO()
    cp_out = io.TextIOWrapper(raw_out, encoding="cp1252", errors="strict")
    cp_err = io.TextIOWrapper(raw_err, encoding="cp1252", errors="strict")
    monkeypatch.setattr(sys, "stdout", cp_out)
    monkeypatch.setattr(sys, "stderr", cp_err)

    safe_print("Quote: ₹300 ✅")
    safe_print("Error: ₹420 ⚠️", file=sys.stderr)
    cp_out.flush()
    cp_err.flush()
    assert b"Quote: ?300 ?" in raw_out.getvalue()
    assert b"Error: ?420 ?" in raw_err.getvalue()

    # 2. caller_agent.run_caller printing a find_shops result with ₹ on cp1252 stdout does not crash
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
        monkeypatch.setattr(
            caller_agent,
            "_cached_tool_step",
            lambda **kw: (_ for _ in ()).throw(caller_agent.LLMUnavailable("keyless")),
        )

        def _confirm_soon() -> None:
            with httpx.Client(timeout=5.0) as c:
                for _ in range(80):
                    try:
                        bks = c.get(
                            f"{base_url}/internal/bookings?status=pending",
                            headers={"X-Runtime-Token": "signboard-dev-token"},
                        ).json()["bookings"]
                        if bks:
                            c.post(
                                f"{base_url}/internal/bookings/{bks[0]['id']}/decision",
                                json={"decision": "confirm"},
                                headers={"X-Runtime-Token": "signboard-dev-token"},
                            ).raise_for_status()
                            return
                    except httpx.HTTPError:
                        return
                    time.sleep(0.1)

        monkeypatch.setenv("RUNTIME_TOKEN", "signboard-dev-token")
        t = threading.Thread(target=_confirm_soon, daemon=True)
        t.start()
        res = caller_agent.run_caller(
            need=_next_open_need(),
            mcp_url=f"{base_url}/mcp",
            customer_name="Rohan",
            customer_phone="+910000000001",
            poll_interval_s=0.2,
            max_wait_s=15.0,
            use_cache=False,
        )
        t.join(timeout=2.0)
        assert res["status"] == "confirmed"
        cp_out.flush()
        assert b"find_shops" in raw_out.getvalue()
    finally:
        server.should_exit = True
        thread.join(timeout=3.0)

    # 3. Hub, Runtime, and run_local reconfigure stdout/stderr to UTF-8 at process start even if started with cp1252
    import os

    sub_env = os.environ.copy()
    sub_env["PYTHONIOENCODING"] = "cp1252:strict"
    sub_env["SIGNBOARD_SKIP_DOTENV"] = "1"
    sub_env["SIGNBOARD_DATA_DIR"] = str(tmp_path / "subdata")

    for mod in ("signboard.hub.app", "signboard.runtime.app"):
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                f"import sys, {mod}; print(sys.stdout.encoding, sys.stderr.encoding, '₹300'); print('₹400', file=sys.stderr)",
            ],
            env=sub_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15.0,
        )
        assert proc.returncode == 0, proc.stderr
        assert "utf-8 utf-8 ₹300" in proc.stdout.lower()
        assert "₹400" in proc.stderr

    # 4. scripts/run_local.py sets PYTHONIOENCODING/PYTHONUTF8 and reconfigures stdio
    run_local_src = (Path(__file__).resolve().parent.parent / "scripts" / "run_local.py").read_text(encoding="utf-8")
    assert "configure_utf8_stdio" in run_local_src
    assert "PYTHONIOENCODING" in run_local_src
    assert "PYTHONUTF8" in run_local_src


def test_u9_item3_reset_demo_token_resolution_401_hint_and_removes_non_seed_shops(
    tmp_path: Path,
    sample_spec: ShopSpec,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subprocess
    import sys

    from signboard import config, demo_shops
    from tests.conftest import SAMPLE_RULES_SOURCE

    # 1. Both run_local.py and reset_demo.py use get_settings() for RUNTIME_TOKEN resolution (same as .env)
    fake_root = tmp_path / "proj"
    fake_root.mkdir()
    (fake_root / ".env").write_text("RUNTIME_TOKEN=dotenv-shared-tok\n", encoding="utf-8")
    monkeypatch.setattr(config, "PROJECT_ROOT", fake_root)
    monkeypatch.delenv("SIGNBOARD_SKIP_DOTENV", raising=False)
    monkeypatch.delenv("RUNTIME_TOKEN", raising=False)
    assert config.get_settings().runtime_token == "dotenv-shared-tok"

    run_local_src = (Path(__file__).resolve().parent.parent / "scripts" / "run_local.py").read_text(encoding="utf-8")
    assert "get_settings()" in run_local_src
    assert "settings.runtime_token" in run_local_src

    # Restore test isolation before creating runtime
    monkeypatch.setenv("SIGNBOARD_SKIP_DOTENV", "1")
    monkeypatch.setenv("RUNTIME_TOKEN", "u9-reset-tok")
    monkeypatch.setenv("SIGNBOARD_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SIGNBOARD_SHOPS_DIR", str(tmp_path / "shops"))

    # 2. reset_local_demo removes non-seed shops from both DB and shops_dir
    rt_db = tmp_path / "local.db"
    rt_shops = tmp_path / "local_shops"
    extra_spec = sample_spec.model_copy(update={"slug": "leftover-salon", "name": "Leftover Salon"})
    from signboard.runtime.store import RuntimeStore

    store = RuntimeStore(db_path=rt_db, shops_dir=rt_shops)
    store.upsert_shop(spec=extra_spec, rules_source=SAMPLE_RULES_SOURCE)
    (rt_shops / "orphan-dir").mkdir(parents=True, exist_ok=True)
    local_res = reset_demo.reset_local_demo(db_path=rt_db, shops_dir=rt_shops)
    assert set(local_res["removed_shops"]) >= {"leftover-salon", "orphan-dir"}
    seed_slugs = {s.slug for s, _ in demo_shops.get_demo_shop_bundles()}
    assert {s["slug"] for s in store.list_shops()} == seed_slugs
    assert not (rt_shops / "leftover-salon").exists()
    assert not (rt_shops / "orphan-dir").exists()

    # 3. reset_remote_demo: wrong token gives 401 telling which env var to check; right token removes non-seed shops
    rt_app = create_runtime_app(db_path=tmp_path / "remote.db", shops_dir=tmp_path / "remote_shops")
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
        # Add an extra non-seed shop via internal API
        httpx.put(
            f"{base_url}/internal/shops/leftover-onboarded",
            json={
                "spec": sample_spec.model_copy(update={"slug": "leftover-onboarded"}).model_dump(),
                "rules_source": SAMPLE_RULES_SOURCE,
            },
            headers={"X-Runtime-Token": "u9-reset-tok"},
            timeout=5.0,
        ).raise_for_status()

        # Server 401 detail mentions RUNTIME_TOKEN
        bad_http = httpx.get(f"{base_url}/internal/shops", headers={"X-Runtime-Token": "wrong"}, timeout=5.0)
        assert bad_http.status_code == 401
        assert "RUNTIME_TOKEN" in bad_http.json()["detail"]

        # reset_remote_demo with wrong token raises RuntimeError mentioning RUNTIME_TOKEN
        with pytest.raises(RuntimeError, match="RUNTIME_TOKEN"):
            reset_demo.reset_remote_demo(runtime_url=base_url, runtime_token="wrong-tok")

        # CLI scripts/reset_demo.py --runtime-url with wrong token prints RUNTIME_TOKEN hint and exits 1
        import os

        cli_env = os.environ.copy()
        cli_env["SIGNBOARD_SKIP_DOTENV"] = "1"
        cli_env["RUNTIME_TOKEN"] = "wrong-tok"
        proc = subprocess.run(
            [sys.executable, "scripts/reset_demo.py", "--runtime-url", base_url],
            env=cli_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15.0,
        )
        assert proc.returncode == 1
        assert "RUNTIME_TOKEN" in proc.stderr

        # reset_remote_demo with matching token removes leftover-onboarded and leaves only the 5 seed shops
        rem_res = reset_demo.reset_remote_demo(runtime_url=base_url, runtime_token="u9-reset-tok")
        assert "leftover-onboarded" in rem_res["removed_shops"]
        assert set(rem_res["seeded_shops"]) == seed_slugs

        listed = httpx.get(
            f"{base_url}/internal/shops",
            headers={"X-Runtime-Token": "u9-reset-tok"},
            timeout=5.0,
        ).json()["shops"]
        assert {s["slug"] for s in listed} == seed_slugs
    finally:
        server.should_exit = True
        thread.join(timeout=3.0)


