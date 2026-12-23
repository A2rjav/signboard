"""Smoke check for the Sandcovery Ephemeral Box adapter.

Usage:
    python -m signboard.check_sandcovery
    python -m signboard.check_sandcovery --accountless
"""

from __future__ import annotations

import argparse
import os
import sys
import time

import httpx
from dotenv import load_dotenv

from signboard.config import configure_utf8_stdio, safe_print
from signboard.staging import sandcovery


def main() -> int:
    configure_utf8_stdio()

    load_dotenv()
    parser = argparse.ArgumentParser(description="Smoke-check Sandcovery adapter")
    parser.add_argument(
        "--accountless",
        action="store_true",
        help="Obtain/reuse an accountless trial key in data/state.json and run live hello-world",
    )
    args = parser.parse_args()
    timings: dict[str, float] = {}

    safe_print("=== Sandcovery Public Route Preview (:fastest, 2x4 linux) ===")
    try:
        t0 = time.monotonic()
        rp = sandcovery.preview_route(os_name="linux", route="fastest", size="2x4")
        timings["route_preview_s"] = round(time.monotonic() - t0, 3)
        safe_print(f"slug={rp.get('slug')} proof={rp.get('proof')} timing={timings['route_preview_s']}s")
        for c in rp.get("candidates", [])[:3]:
            safe_print(
                f"  - {c.get('provider')} ({c.get('name')}): "
                f"latency_ms={c.get('latency_ms')} price_micros={c.get('price_micros')} uptime={c.get('uptime')}"
            )
    except sandcovery.SandcoveryError as exc:
        safe_print(f"Route preview failed: {exc}")

    api_key = (os.environ.get("SANDCOVERY_API_KEY") or "").strip()
    if not api_key and args.accountless:
        try:
            t0 = time.monotonic()
            api_key, trial_info, created = sandcovery.get_or_provision_accountless_key()
            timings["accountless_s"] = round(time.monotonic() - t0, 3)
            action = "Provisioned new" if created else "Reused stored"
            safe_print(
                f"\n=== Sandcovery Accountless Trial ===\n"
                f"{action} trial org={trial_info.get('organization_id')} "
                f"expires_at={trial_info.get('expires_at')} (stored in data/state.json, key redacted)"
            )
        except sandcovery.SandcoveryError as exc:
            safe_print(f"\nAccountless provisioning failed: {exc}")
            return 1
    elif not api_key:
        from signboard.state import load_state

        stored_key = ((load_state().get("sandcovery") or {}).get("api_key") or "").strip()
        if stored_key:
            api_key = stored_key

    if not api_key:
        safe_print("\n=== Sandcovery Auth Missing ===")
        safe_print("Needed: SANDCOVERY_API_KEY in .env (starts with ak_...) or run with --accountless")
        safe_print("Where to get it:")
        safe_print("  1. Dashboard: https://www.sandcovery.com/app -> API Keys -> Create API Key")
        safe_print("  2. Or accountless trial: python -m signboard.check_sandcovery --accountless")
        safe_print("Skipping live sandbox create/exec/preview/destroy check.")
        return 1

    safe_print("\n=== Sandcovery Live Sandbox Check ===")
    spec: dict[str, object] = {
        "slug": "sandcovery/2x4:fastest",
        "slugs": ["sandcovery/2x4:fastest", "sandcovery/2x4:cheapest", "sandcovery/1x2:cheapest"],
        "os": "linux",
        "ports": [18080],
        "ttl_seconds": 180 if args.accountless else 300,
    }
    sandbox_id: str | None = None
    try:
        t0 = time.monotonic()
        est = sandcovery.estimate_cost(api_key, spec)
        timings["estimate_s"] = round(time.monotonic() - t0, 3)
        safe_print(f"estimate candidates={len(est.get('data', []))} ({timings['estimate_s']}s)")

        t0 = time.monotonic()
        try:
            sbx = sandcovery.create_sandbox(api_key, spec)
        except sandcovery.SandcoveryError as exc:
            if exc.status_code == 402 or exc.code == "spend_limit_reached":
                spec["slug"] = "sandcovery/1x2:cheapest"
                spec["slugs"] = ["sandcovery/1x2:cheapest"]
                spec["ttl_seconds"] = 120
                est = sandcovery.estimate_cost(api_key, spec)
                sbx = sandcovery.create_sandbox(api_key, spec)
            else:
                raise
        sandbox_id = str(sbx["id"])
        sbx = sandcovery.wait_until_running(api_key, sbx)
        timings["create_s"] = round(time.monotonic() - t0, 3)
        safe_print(
            f"created id={sandbox_id} provider={sbx.get('provider')} "
            f"slug={sbx.get('slug')} attempts={len(sbx.get('attempts') or [])} ({timings['create_s']}s)"
        )

        t0 = time.monotonic()
        ex = sandcovery.exec_command(api_key, sandbox_id, 'python3 -c "print(42)"')
        timings["exec_s"] = round(time.monotonic() - t0, 3)
        safe_print(f"exec exit_code={ex.get('exit_code')} stdout={ex.get('stdout', '').strip()!r} ({timings['exec_s']}s)")

        t0 = time.monotonic()
        sandcovery.exec_detached(
            api_key,
            sandbox_id,
            "python3 -m http.server 18080 --bind 0.0.0.0 > /tmp/http.log 2>&1",
        )
        preview = sandcovery.get_port_preview(api_key, sandbox_id, 18080)
        preview_url = str(preview["url"])
        headers = dict(preview.get("headers") or {})
        machine_token = (preview.get("machine_token") or "").strip()
        if machine_token:
            from urllib.parse import urlparse

            parsed = urlparse(preview_url)
            target_url = f"{parsed.scheme}://{parsed.netloc}" if parsed.scheme and parsed.netloc else preview_url
            headers["Authorization"] = f"Bearer {machine_token}"
        else:
            target_url = preview_url
        sandcovery._wait_preview_ready(target_url, headers=headers)
        with httpx.Client(timeout=10.0, follow_redirects=True) as client:
            resp = client.get(target_url, headers=headers)
        timings["preview_s"] = round(time.monotonic() - t0, 3)
        safe_print(f"preview_url={preview_url} status={resp.status_code} ({timings['preview_s']}s)")
        return 0
    except sandcovery.SandcoveryError as exc:
        safe_print(f"Sandcovery live check failed: {exc}")
        return 1
    finally:
        if sandbox_id:
            t0 = time.monotonic()
            try:
                sandcovery.destroy_sandbox(api_key, sandbox_id)
                timings["destroy_s"] = round(time.monotonic() - t0, 3)
                safe_print(f"destroyed {sandbox_id} ({timings['destroy_s']}s)")
            except sandcovery.SandcoveryError as exc:
                safe_print(f"destroy failed for {sandbox_id}: {exc}")
        safe_print(f"timings={timings}")


if __name__ == "__main__":
    raise SystemExit(main())
