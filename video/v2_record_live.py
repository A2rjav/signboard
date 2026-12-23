"""Record live Playwright sessions for Signboard 2.0: S3 (onboarding) and S4 (booking + expiry)."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from pathlib import Path

import httpx
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from signboard.runtime.store import RuntimeStore

BUILD_DIR = ROOT / "video" / "build"
RAW_DIR = BUILD_DIR / "v2_raw"

HUB_URL = "http://127.0.0.1:8800"
RUNTIME_URL = "http://127.0.0.1:8801"
MCP_ROOT_URL = f"{RUNTIME_URL}/mcp"
ADMIN_TOKEN = "signboard-dev-token"

OVERLAY_JS = """
(() => {
  document.documentElement.style.scrollBehavior = 'auto';
  if (document.getElementById('sb-demo-overlay')) return;
  const style = document.createElement('style');
  style.textContent = `
    #sb-demo-overlay { position: fixed; inset: 0; pointer-events: none; z-index: 999999; }
    #sb-highlight-ring {
      position: fixed; border-radius: 14px; border: 3px solid #F5A511;
      box-shadow: 0 0 0 4px rgba(245, 165, 17, 0.25), 0 0 24px rgba(245, 165, 17, 0.4);
      opacity: 0; transition: left 260ms ease, top 260ms ease, width 260ms ease, height 260ms ease, opacity 180ms ease;
    }
    #sb-highlight-ring.visible { opacity: 1; }
    #sb-cursor-dot {
      position: fixed; width: 22px; height: 22px; margin-left: -11px; margin-top: -11px;
      border-radius: 50%; background: #F5B316; border: 3px solid #261711;
      box-shadow: 0 3px 10px rgba(38, 23, 17, 0.45); left: 960px; top: 540px; opacity: 0;
      transition: transform 120ms ease, opacity 180ms ease;
    }
    #sb-cursor-dot.visible { opacity: 1; }
    #sb-cursor-dot.clicking { transform: scale(0.72); background: #C2410C; }
  `;
  document.head.appendChild(style);
  const root = document.createElement('div');
  root.id = 'sb-demo-overlay';
  root.innerHTML = '<div id="sb-highlight-ring"></div><div id="sb-cursor-dot"></div>';
  document.body.appendChild(root);
})();
"""


def reset_demo_clean(*, delete_video_shop: bool = False) -> None:
    if delete_video_shop:
        store = RuntimeStore()
        store.delete_shop("shree-salon-video")
        store.delete_shop("live-test-salon-5")
    subprocess.run([sys.executable, str(ROOT / "scripts" / "reset_demo.py")], cwd=str(ROOT), check=True)
    r = httpx.post(
        f"{HUB_URL}/api/demo/reset",
        headers={"X-Admin-Token": ADMIN_TOKEN},
        timeout=15.0,
    )
    r.raise_for_status()


def fetch_state() -> dict:
    return httpx.get(f"{HUB_URL}/api/state", timeout=15.0).json()


def mirror_send(
    *,
    owner_id: str,
    text: str = "",
    shop_slug: str = "",
    is_demo: bool = True,
    photo_path: Path | None = None,
) -> dict:
    data = {
        "owner_id": owner_id,
        "text": text,
        "is_demo": "true" if is_demo else "false",
        "shop_slug": shop_slug,
    }
    files = None
    if photo_path is not None:
        files = {"file": (photo_path.name, photo_path.read_bytes(), "image/png")}
    resp = httpx.post(f"{HUB_URL}/api/mirror/send", data=data, files=files, timeout=120.0)
    resp.raise_for_status()
    return resp.json()


def smooth_scroll_to(page, y: int, duration_ms: int = 750) -> None:
    page.evaluate(
        """([targetY, dur]) => new Promise(resolve => {
            const startY = window.scrollY;
            const t0 = performance.now();
            function tick(now) {
                const p = Math.min(1, (now - t0) / dur);
                const e = p < 0.5 ? 4*p*p*p : 1 - Math.pow(-2*p + 2, 3)/2;
                window.scrollTo(0, startY + (targetY - startY) * e);
                if (p < 1) requestAnimationFrame(tick);
                else resolve();
            }
            requestAnimationFrame(tick);
        })""",
        [y, duration_ms],
    )


def highlight_el(page, selector: str | None, pad: int = 6) -> None:
    page.evaluate(
        """([sel, pad]) => {
            const ring = document.getElementById('sb-highlight-ring');
            if (!ring) return;
            if (!sel) { ring.classList.remove('visible'); return; }
            const el = document.querySelector(sel);
            if (!el) { ring.classList.remove('visible'); return; }
            const r = el.getBoundingClientRect();
            ring.style.left = (r.left - pad) + 'px';
            ring.style.top = (r.top - pad) + 'px';
            ring.style.width = (r.width + pad * 2) + 'px';
            ring.style.height = (r.height + pad * 2) + 'px';
            ring.classList.add('visible');
        }""",
        [selector, pad],
    )


def highlight_last_msg(page, direction: str = "out", pad: int = 4) -> None:
    page.evaluate(
        """([dir, pad]) => {
            const ring = document.getElementById('sb-highlight-ring');
            const p = document.querySelector('#chat-log');
            if (!ring || !p) return;
            const kids = p.querySelectorAll('.msg.' + dir);
            if (!kids.length) return;
            const el = kids[kids.length - 1];
            const r = el.getBoundingClientRect();
            const pr = p.getBoundingClientRect();
            const top = Math.max(r.top - pad, pr.top - 2);
            const bottom = Math.min(r.bottom + pad, pr.bottom + 2);
            const left = Math.max(r.left - pad, pr.left - 2);
            const right = Math.min(r.right + pad, pr.right + 2);
            ring.style.left = left + 'px';
            ring.style.top = top + 'px';
            ring.style.width = Math.max(20, right - left) + 'px';
            ring.style.height = Math.max(20, bottom - top) + 'px';
            ring.classList.add('visible');
        }""",
        [direction, pad],
    )


def parse_readback_answers_from_message(msg_text: str) -> str:
    """Pick the published value for every numbered disagreement in the read-back prompt."""
    answers: list[str] = []
    # Blocks look like:
    # 1) Haircut (Gents / Ladies) (Gents), Mon 6:00 pm
    #    Card + your words: Rs 300 · Published: Rs 350
    #    Reply 1=300 or 1=350, or explain in words.
    lines = msg_text.splitlines()
    cur_num: str | None = None
    for line in lines:
        m_num = re.match(r"^\s*(\d+)\)\s+", line)
        if m_num:
            cur_num = m_num.group(1)
            continue
        if cur_num and "Published:" in line:
            pub_part = line.split("Published:", 1)[1].strip()
            low = pub_part.lower()
            if "closed" in low:
                answers.append(f"{cur_num}=closed")
            else:
                m_rs = re.search(r"Rs\.?\s*(\d+)", pub_part, re.IGNORECASE)
                if m_rs:
                    if "open" in low:
                        answers.append(f"{cur_num}=open")
                    else:
                        answers.append(f"{cur_num}={m_rs.group(1)}")
                elif "open" in low:
                    answers.append(f"{cur_num}=open")
            cur_num = None
    return "\n".join(answers)


def record_s3() -> dict:
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    s3_dir = RAW_DIR / "s3"
    s3_dir.mkdir(parents=True, exist_ok=True)
    for old in s3_dir.glob("*.webm"):
        old.unlink()

    reset_demo_clean(delete_video_shop=True)

    owner_id = "video-owner"
    shop_slug = "shree-salon-video"
    hinglish_rules = (
        "Shaam 6 baje ke baad har service pe 50 rupaye extra lagega. "
        "Sunday band rehta hai. Last booking raat 8:30 baje tak."
    )
    events: list[dict] = []
    retry_count = 0

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True)
        ctx = browser.new_context(
            viewport={"width": 1920, "height": 1080},
            record_video_dir=str(s3_dir),
            record_video_size={"width": 1920, "height": 1080},
        )
        pg = ctx.new_page()
        t0 = time.monotonic()

        def mark(name: str, extra: dict | None = None) -> float:
            t = round(time.monotonic() - t0, 3)
            ev = {"event": name, "t": t}
            if extra:
                ev.update(extra)
            events.append(ev)
            print(f"[S3 {t:6.2f}s] {name} {extra or ''}")
            return t

        pg.goto(HUB_URL, wait_until="domcontentloaded", timeout=30000)
        pg.locator("#chat-log").wait_for(state="visible", timeout=15000)
        pg.evaluate("() => document.fonts.ready")
        pg.wait_for_timeout(1200)
        pg.evaluate(OVERLAY_JS)

        # Scroll so the phone mirror (including "WhatsApp simulator (in-browser)" header) is framed nicely
        smooth_scroll_to(pg, 450, 700)
        pg.wait_for_timeout(500)
        box = pg.locator("#panel-mirror").bounding_box()
        mark("ready", {"mirror_box": box})

        # 1) Hinglish rules message
        highlight_el(pg, "#panel-mirror", 6)
        mirror_send(owner_id=owner_id, shop_slug=shop_slug, is_demo=True, text=hinglish_rules)
        pg.wait_for_timeout(900)
        highlight_last_msg(pg, "in", 4)
        mark("hinglish_sent")
        pg.wait_for_timeout(1600)

        # 2) Rate card photo
        highlight_el(pg, "#panel-mirror", 6)
        mark("photo_sending")
        res_photo = mirror_send(
            owner_id=owner_id,
            shop_slug=shop_slug,
            is_demo=True,
            photo_path=ROOT / "demo" / "shree_salon.png",
        )
        pg.wait_for_timeout(800)
        highlight_last_msg(pg, "out", 4)
        mark("prices_extracted", {"state": res_photo.get("state")})
        pg.wait_for_timeout(1800)

        # 3) Owner replies "1" to approve 19 prices
        res_1a = mirror_send(owner_id=owner_id, shop_slug=shop_slug, is_demo=True, text="1")
        pg.wait_for_timeout(700)
        highlight_last_msg(pg, "out", 4)
        mark("prices_approved", {"state": res_1a.get("state")})
        pg.wait_for_timeout(1400)

        # 4) Owner replies "1" to keep rules -> starts staging + readback
        mark("rules_confirm_sending")
        res_1b = mirror_send(owner_id=owner_id, shop_slug=shop_slug, is_demo=True, text="1")
        pg.wait_for_timeout(500)
        mark("readback_wait_start", {"state": res_1b.get("state"), "replies": res_1b.get("replies")})

        # 5) Check if RETRY was requested, or readback finished
        last_replies = res_1b.get("replies") or []
        while any("Reply RETRY" in r for r in last_replies) or any(
            "Reply RETRY" in m.get("text", "")
            for m in (fetch_state().get("mirror_log") or [])[-2:]
        ):
            retry_count += 1
            mark("retry_prompted", {"retry_count": retry_count})
            pg.wait_for_timeout(3000)
            res_retry = mirror_send(owner_id=owner_id, shop_slug=shop_slug, is_demo=True, text="RETRY")
            last_replies = res_retry.get("replies") or []
            mark("retry_sent", {"state": res_retry.get("state")})
            if res_retry.get("state") in ("answering_readback", "live"):
                break

        pg.wait_for_timeout(900)
        highlight_last_msg(pg, "out", 4)
        mark("readback_result_shown")
        pg.wait_for_timeout(2000)

        # 6) Answer each readback disagreement choosing the published value
        for step_i in range(6):
            st = fetch_state()
            msgs = [m for m in (st.get("mirror_log") or []) if m.get("owner_id") == owner_id]
            last_out = next((m["text"] for m in reversed(msgs) if m.get("direction") == "out"), "")
            if "You're live" in last_out:
                break
            if "Reply RETRY" in last_out:
                retry_count += 1
                mark("retry_prompted", {"retry_count": retry_count})
                pg.wait_for_timeout(3000)
                mirror_send(owner_id=owner_id, shop_slug=shop_slug, is_demo=True, text="RETRY")
                pg.wait_for_timeout(800)
                continue
            ans_str = parse_readback_answers_from_message(last_out)
            if not ans_str:
                break
            # Answer items one by one if multiple, just like the reference run
            for single_ans in ans_str.splitlines():
                mark("answering_item", {"answer": single_ans})
                res_ans = mirror_send(owner_id=owner_id, shop_slug=shop_slug, is_demo=True, text=single_ans)
                pg.wait_for_timeout(900)
                highlight_last_msg(pg, "out", 4)
                if res_ans.get("state") == "live":
                    break
            break

        # 7) Wait for "You're live" message to render
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline:
            txt = pg.locator("#chat-log").inner_text()
            if "You're live" in txt:
                break
            pg.wait_for_timeout(300)

        highlight_last_msg(pg, "out", 4)
        mark("youre_live_shown")
        pg.wait_for_timeout(2800)

        # Also glance at hero pipeline track
        smooth_scroll_to(pg, 120, 700)
        highlight_el(pg, "#hero-pipeline-track", 6)
        mark("pipeline_track_shown")
        pg.wait_for_timeout(1600)

        mark("end")
        vid_path = pg.video.path()
        ctx.close()
        browser.close()

    final_state = fetch_state()
    (RAW_DIR / "s3_state.json").write_text(json.dumps(final_state, indent=2, ensure_ascii=False), encoding="utf-8")
    meta = {"video": str(vid_path), "events": events, "retry_count": retry_count}
    (RAW_DIR / "s3_timings.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    print("S3 recorded ->", meta["video"])
    return meta


def mcp_call(tool_name: str, arguments: dict, req_id: int) -> dict:
    payload = {
        "jsonrpc": "2.0",
        "id": req_id,
        "method": "tools/call",
        "params": {"name": tool_name, "arguments": arguments},
    }
    r = httpx.post(MCP_ROOT_URL, json=payload, timeout=20.0)
    r.raise_for_status()
    resp_json = r.json()
    text = resp_json["result"]["content"][0]["text"]
    return {"request": payload, "response_raw": resp_json, "parsed": json.loads(text)}


def record_s4() -> dict:
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    s4_dir = RAW_DIR / "s4"
    s4_dir.mkdir(parents=True, exist_ok=True)
    for old in s4_dir.glob("*.webm"):
        old.unlink()

    reset_demo_clean(delete_video_shop=True)

    mcp_trace: list[dict] = []
    events: list[dict] = []

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True)
        ctx = browser.new_context(
            viewport={"width": 1920, "height": 1080},
            record_video_dir=str(s4_dir),
            record_video_size={"width": 1920, "height": 1080},
        )
        pg = ctx.new_page()
        t0 = time.monotonic()

        def mark(name: str, extra: dict | None = None) -> float:
            t = round(time.monotonic() - t0, 3)
            ev = {"event": name, "t": t}
            if extra:
                ev.update(extra)
            events.append(ev)
            print(f"[S4 {t:6.2f}s] {name} {extra or ''}")
            return t

        pg.goto(HUB_URL, wait_until="domcontentloaded", timeout=30000)
        pg.locator("#chat-log").wait_for(state="visible", timeout=15000)
        pg.evaluate("() => document.fonts.ready")
        pg.wait_for_timeout(900)
        pg.evaluate(OVERLAY_JS)

        # Frame the Phone Mirror ("WhatsApp simulator (in-browser)") + Live bookings below
        smooth_scroll_to(pg, 450, 600)
        pg.wait_for_timeout(500)
        mark("ready")

        # 1) Call find_shops via root /mcp
        t_fs = mcp_call(
            "find_shops",
            {
                "area": "Indiranagar",
                "service": "gents haircut",
                "max_price": 400,
                "when": "Saturday 6 pm",
            },
            req_id=1,
        )
        mcp_trace.append({"step": "find_shops", **t_fs})
        mark("find_shops_done", {"matching": len(t_fs["parsed"].get("matching_shops", []))})

        # 2) Call request_booking for Shree Unisex Salon (A1)
        t_b1 = mcp_call(
            "request_booking",
            {
                "shop_slug": "shree-unisex-salon",
                "service_id": "haircut-gents-ladies",
                "variant": "Gents",
                "start": "2026-12-26T18:00:00+05:30",
                "customer_name": "Rohan",
                "customer_phone": "+910000000001",
                "agent_name": "SignboardCaller",
            },
            req_id=2,
        )
        mcp_trace.append({"step": "request_booking_1", **t_b1})
        mark("booking_1_requested", {"short_code": t_b1["parsed"].get("short_code")})

        # Wait for A1: New booking request in #chat-log
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            if "A1: New booking request" in pg.locator("#chat-log").inner_text():
                break
            pg.wait_for_timeout(200)
        highlight_last_msg(pg, "out", 4)
        mark("a1_alert_shown")
        pg.wait_for_timeout(1600)

        # Owner types "A1 yes" in the WhatsApp simulator form and clicks Send
        pg.locator("#chat-input").fill("A1 yes")
        pg.wait_for_timeout(350)
        pg.locator("#mirror-form button[type='submit']").click()
        mark("a1_yes_sent")

        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            if "Confirmed" in pg.locator("#chat-log").inner_text() and "A1" in pg.locator("#chat-log").inner_text():
                break
            pg.wait_for_timeout(200)
        highlight_last_msg(pg, "out", 4)
        mark("a1_confirmed_shown")
        pg.wait_for_timeout(1800)

        # 3) Second booking request (A2) — let it expire after 45s
        t_b2 = mcp_call(
            "request_booking",
            {
                "shop_slug": "shree-unisex-salon",
                "service_id": "haircut-gents-ladies",
                "variant": "Gents",
                "start": "2026-12-26T18:30:00+05:30",
                "customer_name": "Meera",
                "customer_phone": "+910000000002",
                "agent_name": "SignboardCaller",
            },
            req_id=3,
        )
        mcp_trace.append({"step": "request_booking_2", **t_b2})
        mark("booking_2_requested", {"short_code": t_b2["parsed"].get("short_code")})

        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            if "A2: New booking request" in pg.locator("#chat-log").inner_text():
                break
            pg.wait_for_timeout(200)
        highlight_last_msg(pg, "out", 4)
        mark("a2_alert_shown")

        # Wait up to 65s for Hold expired
        deadline = time.monotonic() + 65.0
        while time.monotonic() < deadline:
            txt = pg.locator("#chat-log").inner_text()
            if "Hold expired" in txt or "Slot released" in txt:
                break
            pg.wait_for_timeout(300)
        highlight_last_msg(pg, "out", 4)
        mark("a2_expired_shown")
        pg.wait_for_timeout(2200)

        # Briefly scroll down to show Live bookings ledger (A1 confirmed, A2 expired)
        smooth_scroll_to(pg, 880, 650)
        highlight_el(pg, "#panel-bookings", 6)
        mark("bookings_ledger_shown")
        pg.wait_for_timeout(1600)

        mark("end")
        vid_path = pg.video.path()
        ctx.close()
        browser.close()

    final_state = fetch_state()
    (RAW_DIR / "s4_state.json").write_text(json.dumps(final_state, indent=2, ensure_ascii=False), encoding="utf-8")
    (RAW_DIR / "s4_mcp_trace.json").write_text(json.dumps(mcp_trace, indent=2, ensure_ascii=False), encoding="utf-8")
    meta = {"video": str(vid_path), "events": events}
    (RAW_DIR / "s4_timings.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    print("S4 recorded ->", meta["video"])
    return meta


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "all"
    if mode in ("all", "s3"):
        record_s3()
    if mode in ("all", "s4"):
        record_s4()
