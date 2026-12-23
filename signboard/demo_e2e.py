"""Scripted end-to-end demo for Signboard M1."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

import httpx

from signboard.caller_agent import run_caller
from signboard.config import PROJECT_ROOT, configure_utf8_stdio, safe_print
from signboard.runtime.store import IST


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_ready(url: str, timeout_s: float = 15.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            r = httpx.get(f"{url}/health", timeout=0.5)
            if r.status_code == 200:
                return
        except Exception:
            pass
        time.sleep(0.15)
    raise RuntimeError(f"Service at {url} did not become ready in {timeout_s}s")


def _next_open_need() -> str:
    now = datetime.now(IST)
    tomorrow = (now + timedelta(days=1)).date()
    # If tomorrow is Tuesday (closed), specify the next open day so the demo always books cleanly
    if tomorrow.weekday() == 1:
        target = (now + timedelta(days=2)).strftime("%A %d %b")
        return f"Men's haircut near Indiranagar on {target} at 6pm under ₹400"
    return "Men's haircut near Indiranagar tomorrow 6pm under ₹400"


def run_demo() -> None:
    rt_port = _free_port()
    hub_port = _free_port()
    rt_url = f"http://127.0.0.1:{rt_port}"
    hub_url = f"http://127.0.0.1:{hub_port}"
    token = "demo-e2e-token"
    png_path = PROJECT_ROOT / "demo" / "shree_salon.png"
    if not png_path.exists():
        raise FileNotFoundError(f"Demo price list PNG missing: {png_path}")

    with tempfile.TemporaryDirectory(prefix="signboard_e2e_") as tmpdir:
        tmp = Path(tmpdir)
        env = os.environ.copy()
        env["SIGNBOARD_DATA_DIR"] = str(tmp)
        env["SIGNBOARD_SHOPS_DIR"] = str(tmp / "shops")
        env["SIGNBOARD_DB_PATH"] = str(tmp / "e2e.db")
        # Preserve shared Gemini cache in project data/cache so demo runs repeat cleanly
        env["SIGNBOARD_CACHE_DIR"] = str(PROJECT_ROOT / "data" / "cache")
        env["RUNTIME_TOKEN"] = token
        env["RUNTIME_URL"] = rt_url
        env["PUBLIC_BASE_URL"] = rt_url
        env["HUB_URL"] = hub_url
        env.setdefault("PYTHONIOENCODING", "utf-8:replace")
        env.setdefault("PYTHONUTF8", "1")

        rt_proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "signboard.runtime.app:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(rt_port),
                "--log-level",
                "warning",
            ],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        hub_proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "signboard.hub.app:app",
                "--host",
                "127.0.0.1",
                "--port",
                str(hub_port),
                "--log-level",
                "warning",
            ],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

        try:
            _wait_ready(rt_url)
            _wait_ready(hub_url)
            safe_print(f"[E2E] Runtime live at {rt_url}, Hub live at {hub_url}")

            with httpx.Client(timeout=180.0) as client:
                # 1. Owner sends price list photo
                safe_print("[E2E] Step 1: Owner sends photo demo/shree_salon.png...")
                with png_path.open("rb") as f:
                    r1 = client.post(
                        f"{hub_url}/api/mirror/send",
                        data={"owner_id": "shree-owner", "text": "", "is_demo": "true"},
                        files={"file": ("shree_salon.png", f, "image/png")},
                    )
                r1.raise_for_status()
                d1 = r1.json()
                safe_print(f"[E2E] Reading (state={d1['state']}):\n{d1['replies'][0]}\n")
                if not d1["spec"].get("is_demo"):
                    raise RuntimeError("Expected demo shop spec to have is_demo=True")
                slug = d1["spec"]["slug"]

                # 2. Owner replies 1 to approve reading
                safe_print("[E2E] Step 2: Owner replies '1' to approve reading...")
                r2 = client.post(
                    f"{hub_url}/api/mirror/send",
                    data={"owner_id": "shree-owner", "text": "1"},
                )
                r2.raise_for_status()
                safe_print(f"[E2E] Hub reply: {r2.json()['replies'][0]}\n")

                # 3. Owner sends rules -> rules_gen -> staging -> (questions or live)
                rules_msg = "Tuesday closed, after 7pm ₹50 extra, 2 chairs"
                safe_print(f"[E2E] Step 3: Owner sends rules: {rules_msg!r}...")
                r3 = client.post(
                    f"{hub_url}/api/mirror/send",
                    data={"owner_id": "shree-owner", "text": rules_msg},
                )
                r3.raise_for_status()
                d3 = r3.json()
                safe_print(f"[E2E] Hub reply (state={d3['state']}):\n{d3['replies'][0]}\n")

                if d3["state"] == "answering_questions":
                    safe_print("[E2E] Step 3b: Owner skips/answers clarifying questions...")
                    r3b = client.post(
                        f"{hub_url}/api/mirror/send",
                        data={"owner_id": "shree-owner", "text": "0"},
                    )
                    r3b.raise_for_status()
                    d3 = r3b.json()
                    safe_print(f"[E2E] Hub reply (state={d3['state']}):\n{d3['replies'][0]}\n")

                if d3["state"] != "live":
                    raise RuntimeError(f"Expected state 'live', got {d3['state']}")

                # Verify demo notices across agent card, page, llms.txt, and MCP initialize
                card_json = client.get(f"{rt_url}/s/{slug}/.well-known/agent-card.json").json()
                if not card_json.get("description", "").startswith(
                    "DEMO (fictional shop, built with Signboard for the Agent Stack 48 hackathon) – "
                ):
                    raise RuntimeError(f"Agent card missing DEMO prefix: {card_json.get('description')!r}")
                page_html = client.get(f"{rt_url}/s/{slug}").text
                if "demo-banner" not in page_html or "DEMO" not in page_html:
                    raise RuntimeError("Booking page missing demo banner")
                llms_txt = client.get(f"{rt_url}/s/{slug}/llms.txt").text
                if "DEMO" not in llms_txt:
                    raise RuntimeError("llms.txt missing DEMO notice")
                init_json = client.post(
                    f"{rt_url}/s/{slug}/mcp",
                    json={
                        "jsonrpc": "2.0",
                        "id": 999,
                        "method": "initialize",
                        "params": {
                            "protocolVersion": "2025-06-18",
                            "capabilities": {},
                            "clientInfo": {"name": "e2e-check", "version": "0.1.0"},
                        },
                    },
                ).json()
                if "DEMO" not in (init_json.get("result", {}).get("instructions") or ""):
                    raise RuntimeError(f"MCP initialize instructions missing DEMO notice: {init_json}")

                # Verify staging report from pipeline state
                state_snap = client.get(f"{hub_url}/api/state").json()
                staging_info = state_snap["pipeline"]["stages"].get("staging", {})
                safe_print(
                    f"[E2E] Staging summary: provider={staging_info.get('provider')}, "
                    f"checks={len(staging_info.get('checks', []))}, "
                    f"failures={len(staging_info.get('failures', []))}"
                )

                # 4. Run caller agent in background while scripted owner confirms upon arrival
                mcp_url = f"{rt_url}/s/{slug}/mcp"
                caller_holder: dict[str, object] = {}

                def _run_caller_thread() -> None:
                    try:
                        caller_holder["result"] = run_caller(
                            need=_next_open_need(),
                            mcp_url=mcp_url,
                            customer_name="Rohan",
                            agent_name="Claude",
                            poll_interval_s=1.0,
                            max_wait_s=60.0,
                        )
                    except Exception as exc:
                        caller_holder["error"] = exc

                t = threading.Thread(target=_run_caller_thread, daemon=True)
                t.start()

                # Wait for pending booking to arrive at hub, then owner replies 1
                booking_arrived = False
                for _ in range(90):
                    snap = client.get(f"{hub_url}/api/state").json()
                    pending = [b for b in snap.get("bookings", []) if b.get("status") == "pending"]
                    if pending:
                        booking_arrived = True
                        break
                    if not t.is_alive():
                        break
                    time.sleep(0.5)

                if not booking_arrived:
                    raise RuntimeError(f"Caller agent did not produce a pending booking: {caller_holder}")

                safe_print("[E2E] Step 5: Owner replies '1' to confirm booking...")
                r4 = client.post(
                    f"{hub_url}/api/mirror/send",
                    data={"owner_id": "shree-owner", "text": "1"},
                )
                r4.raise_for_status()
                safe_print(f"[E2E] Hub reply: {r4.json()['replies'][0]}")

                t.join(timeout=15.0)
                if "error" in caller_holder:
                    raise RuntimeError(f"Caller failed: {caller_holder['error']}")

                final = caller_holder.get("result")
                if not isinstance(final, dict) or final.get("status") != "confirmed":
                    raise RuntimeError(f"Expected confirmed booking, got: {final}")

                safe_print(f"\n[E2E] SUCCESS ✅ Booking {final['booking_id']} confirmed at ₹{final['quote_inr']}!")
        finally:
            for p in (hub_proc, rt_proc):
                p.terminate()
                try:
                    p.wait(timeout=4.0)
                except subprocess.TimeoutExpired:
                    p.kill()


if __name__ == "__main__":
    configure_utf8_stdio()
    run_demo()
