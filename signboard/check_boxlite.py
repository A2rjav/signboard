"""Smoke check for the BoxLite Cloud REST adapter.

Usage:
    python -m signboard.check_boxlite
"""

from __future__ import annotations

import os
import sys
import time

import httpx
from dotenv import load_dotenv

from signboard.config import configure_utf8_stdio, safe_print
from signboard.deploy import boxlite


def main() -> int:
    configure_utf8_stdio()

    load_dotenv()
    api_key = (os.environ.get("BOXLITE_API_KEY") or "").strip()
    if not api_key:
        safe_print("=== BoxLite Auth Missing ===")
        safe_print("Needed: BOXLITE_API_KEY in .env (starts with blk_live_...)")
        safe_print("Where to get it:")
        safe_print("  https://app.boxlite.ai -> API Keys -> Create Key")
        safe_print("  (REST base URL: https://api.boxlite.ai, optional override via BOXLITE_REST_URL)")
        safe_print("Skipping live box create/public-url check.")
        return 1

    name = f"signboard-check-{int(time.time())}"
    box_id: str | None = None
    try:
        info = boxlite.ensure_box(name, auto_stop_minutes=0)
        box_id = str(info.get("id") or info.get("box_id"))
        safe_print(f"box id={box_id} name={info.get('name', name)} auto_stop={info.get('auto_stop')}")

        boxlite.exec(
            box_id,
            "nohup python3 -m http.server 8080 --bind 0.0.0.0 > /tmp/check_http.log 2>&1 &",
            wait=False,
        )
        url = boxlite.public_url(box_id, 8080)
        safe_print(f"public_url={url}")

        # 1. Plain GET with NO X-BoxLite-Skip-Preview-Warning header
        last_err: str | None = None
        get_resp: httpx.Response | None = None
        for _ in range(15):
            try:
                resp = httpx.get(
                    url,
                    timeout=10.0,
                    follow_redirects=True,
                )
                if resp.status_code == 200:
                    get_resp = resp
                    break
                last_err = f"HTTP {resp.status_code}"
            except httpx.HTTPError as exc:
                last_err = str(exc)
            time.sleep(1.0)
        else:
            safe_print(f"PLAIN GET {url} failed: {last_err}")
            return 1

        get_body = get_resp.text
        get_server = get_resp.headers.get("server", "")
        is_get_our_content = "Directory listing for /" in get_body or "SimpleHTTP" in get_server
        is_get_interstitial = any(
            marker in get_body.lower()
            for marker in ("skip-preview-warning", "preview warning", "continue to preview")
        )
        safe_print(
            f"PLAIN GET (no skip header): status={get_resp.status_code} "
            f"server={get_server!r} "
            f"body_kind={'our_content' if is_get_our_content and not is_get_interstitial else 'preview_interstitial_or_other'}"
        )
        if not is_get_our_content or is_get_interstitial:
            safe_print(f"PLAIN GET unexpected body snippet: {get_body[:300]!r}")
            return 1

        # 2. Plain POST with Content-Type: application/json and NO X-BoxLite-Skip-Preview-Warning header
        post_resp = httpx.post(
            url,
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize"},
            headers={"Content-Type": "application/json"},
            timeout=10.0,
            follow_redirects=True,
        )
        post_body = post_resp.text
        post_server = post_resp.headers.get("server", "")
        is_post_our_backend = (
            "SimpleHTTP" in post_server
            or "Unsupported method ('POST')" in post_body
            or post_resp.status_code == 200
        )
        is_post_interstitial = any(
            marker in post_body.lower()
            for marker in ("skip-preview-warning", "preview warning", "continue to preview")
        )
        safe_print(
            f"PLAIN POST (Content-Type: application/json, no skip header): "
            f"status={post_resp.status_code} server={post_server!r} "
            f"body_kind={'our_backend_response' if is_post_our_backend and not is_post_interstitial else 'preview_interstitial_or_other'}"
        )
        if not is_post_our_backend or is_post_interstitial:
            safe_print(f"PLAIN POST unexpected body snippet: {post_body[:300]!r}")
            return 1

        try:
            auto_stop_res = boxlite.set_auto_stop(box_id, 0)
            safe_print(f"auto_stop_check={auto_stop_res}")
        except boxlite.BoxliteError as exc:
            safe_print(f"auto_stop_check={exc}")

        return 0
    except boxlite.BoxliteError as exc:
        safe_print(f"BoxLite check failed: {exc}")
        return 1
    finally:
        if box_id:
            try:
                boxlite.remove_box(box_id, force=True)
                safe_print(f"removed {box_id}")
            except boxlite.BoxliteError as exc:
                safe_print(f"cleanup failed for {box_id}: {exc}")


if __name__ == "__main__":
    raise SystemExit(main())
