"""Smoke check for the Sandcovery Ephemeral Box adapter.

Usage:
    python -m signboard.check_sandcovery
"""

from __future__ import annotations

import os
import sys
import time

import httpx
from dotenv import load_dotenv

from signboard.staging import sandcovery


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    load_dotenv()
    timings: dict[str, float] = {}

    print("=== Sandcovery Public Route Preview (:fastest, 2x4 linux) ===")
    try:
        t0 = time.monotonic()
        rp = sandcovery.preview_route(os_name="linux", route="fastest", size="2x4")
        timings["route_preview_s"] = round(time.monotonic() - t0, 3)
        print(f"slug={rp.get('slug')} proof={rp.get('proof')} timing={timings['route_preview_s']}s")
        for c in rp.get("candidates", [])[:3]:
            print(
                f"  - {c.get('provider')} ({c.get('name')}): "
                f"latency_ms={c.get('latency_ms')} price_micros={c.get('price_micros')} uptime={c.get('uptime')}"
            )
    except sandcovery.SandcoveryError as exc:
        print(f"Route preview failed: {exc}")

    api_key = (os.environ.get("SANDCOVERY_API_KEY") or "").strip()
    if not api_key:
        print("\n=== Sandcovery Auth Missing ===")
        print("Needed: SANDCOVERY_API_KEY in .env (starts with ak_...)")
        print("Where to get it:")
        print("  1. Dashboard: https://www.sandcovery.com/app -> API Keys -> Create API Key")
        print("  2. Or accountless trial: POST https://www.sandcovery.com/api/v1/accountless (body '{}')")
        print("Skipping live sandbox create/exec/preview/destroy check.")
        return 1

    print("\n=== Sandcovery Live Sandbox Check ===")
    spec = {
        "slug": "sandcovery/2x4:fastest",
        "slugs": ["sandcovery/2x4:fastest", "sandcovery/2x4:cheapest"],
        "os": "linux",
        "ports": [18080],
        "ttl_seconds": 300,
    }
    sandbox_id: str | None = None
    try:
        t0 = time.monotonic()
        est = sandcovery.estimate_cost(api_key, spec)
        timings["estimate_s"] = round(time.monotonic() - t0, 3)
        print(f"estimate candidates={len(est.get('data', []))} ({timings['estimate_s']}s)")

        t0 = time.monotonic()
        sbx = sandcovery.create_sandbox(api_key, spec)
        sandbox_id = str(sbx["id"])
        sbx = sandcovery.wait_until_running(api_key, sbx)
        timings["create_s"] = round(time.monotonic() - t0, 3)
        print(
            f"created id={sandbox_id} provider={sbx.get('provider')} "
            f"slug={sbx.get('slug')} attempts={len(sbx.get('attempts') or [])} ({timings['create_s']}s)"
        )

        t0 = time.monotonic()
        ex = sandcovery.exec_command(api_key, sandbox_id, 'python3 -c "print(42)"')
        timings["exec_s"] = round(time.monotonic() - t0, 3)
        print(f"exec exit_code={ex.get('exit_code')} stdout={ex.get('stdout', '').strip()!r} ({timings['exec_s']}s)")

        t0 = time.monotonic()
        sandcovery.exec_detached(
            api_key,
            sandbox_id,
            "python3 -m http.server 18080 --bind 0.0.0.0 > /tmp/http.log 2>&1",
        )
        preview = sandcovery.get_port_preview(api_key, sandbox_id, 18080)
        preview_url = str(preview["url"])
        sandcovery._wait_preview_ready(preview_url, headers=preview.get("headers") or {})
        with httpx.Client(timeout=10.0) as client:
            resp = client.get(preview_url, headers=preview.get("headers") or {})
        timings["preview_s"] = round(time.monotonic() - t0, 3)
        print(f"preview_url={preview_url} status={resp.status_code} ({timings['preview_s']}s)")
        return 0
    except sandcovery.SandcoveryError as exc:
        print(f"Sandcovery live check failed: {exc}")
        return 1
    finally:
        if sandbox_id:
            t0 = time.monotonic()
            try:
                sandcovery.destroy_sandbox(api_key, sandbox_id)
                timings["destroy_s"] = round(time.monotonic() - t0, 3)
                print(f"destroyed {sandbox_id} ({timings['destroy_s']}s)")
            except sandcovery.SandcoveryError as exc:
                print(f"destroy failed for {sandbox_id}: {exc}")
        print(f"timings={timings}")


if __name__ == "__main__":
    raise SystemExit(main())
