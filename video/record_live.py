"""Record live Playwright sessions for S4 (onboarding), S5 (salon + Wellknown), and S6 (agent books)."""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
BUILD_DIR = ROOT / "video" / "build"
RAW_DIR = BUILD_DIR / "raw_recordings"

HUB_URL = "https://8800-d-6745747a59303069336d7931.proxy.boxlite.ai/"
SALON_URL = "https://8801-d-77766c666a6d725741447271.proxy.boxlite.ai/s/shree-unisex-salon"
WELLKNOWN_URL = "https://wellknown.network/agents/shree-unisex-salon"

OVERLAY_JS = """
(() => {
  document.documentElement.style.scrollBehavior = 'auto';
  if (document.getElementById('sb-demo-overlay')) return;

  const style = document.createElement('style');
  style.textContent = `
    #sb-demo-overlay {
      position: fixed;
      inset: 0;
      pointer-events: none;
      z-index: 999999;
      font-family: "Geist", "Segoe UI", system-ui, sans-serif;
    }
    #sb-caption-chip {
      position: fixed;
      bottom: 146px;
      left: 28px;
      max-width: 720px;
      padding: 9px 16px;
      border-radius: 10px;
      background: linear-gradient(180deg, #3A2318 0%, #2B1912 100%);
      border: 2px solid #261711;
      box-shadow: 4px 4px 0 #F5A511;
      color: #FCEFE3;
      font-size: 18px;
      font-weight: 600;
      line-height: 1.3;
      opacity: 0;
      transform: translateY(8px);
      transition: opacity 220ms ease, transform 220ms ease;
    }
    #sb-caption-chip.visible {
      opacity: 1;
      transform: translateY(0);
    }
    #sb-caption-chip .sb-kicker {
      display: inline-block;
      margin-right: 10px;
      padding: 2px 8px;
      border-radius: 5px;
      background: #F5B316;
      color: #261711;
      font-size: 13px;
      font-weight: 800;
      letter-spacing: 0.06em;
      text-transform: uppercase;
      vertical-align: 1px;
    }
    #sb-highlight-ring {
      position: fixed;
      border-radius: 14px;
      border: 3px solid #F5A511;
      box-shadow: 0 0 0 4px rgba(245, 165, 17, 0.28), 0 0 28px rgba(245, 165, 17, 0.45);
      opacity: 0;
      transition: left 280ms cubic-bezier(.22,1,.36,1), top 280ms cubic-bezier(.22,1,.36,1),
                  width 280ms cubic-bezier(.22,1,.36,1), height 280ms cubic-bezier(.22,1,.36,1),
                  opacity 200ms ease;
    }
    #sb-highlight-ring.visible {
      opacity: 1;
    }
    #sb-cursor-dot {
      position: fixed;
      width: 24px;
      height: 24px;
      margin-left: -12px;
      margin-top: -12px;
      border-radius: 50%;
      background: #F5B316;
      border: 3px solid #261711;
      box-shadow: 0 3px 10px rgba(38, 23, 17, 0.45);
      left: 960px;
      top: 540px;
      opacity: 0;
      transition: transform 120ms ease, opacity 200ms ease;
    }
    #sb-cursor-dot.visible { opacity: 1; }
    #sb-cursor-dot.clicking {
      transform: scale(0.72);
      background: #C2410C;
    }
    #sb-click-pulse {
      position: fixed;
      width: 44px;
      height: 44px;
      margin-left: -22px;
      margin-top: -22px;
      border-radius: 50%;
      border: 3px solid #C2410C;
      opacity: 0;
      transform: scale(0.5);
    }
    #sb-click-pulse.animate {
      animation: sbPulse 450ms ease-out forwards;
    }
    @keyframes sbPulse {
      0% { opacity: 0.95; transform: scale(0.5); }
      100% { opacity: 0; transform: scale(1.65); }
    }
  `;
  document.head.appendChild(style);

  const root = document.createElement('div');
  root.id = 'sb-demo-overlay';
  root.innerHTML = `
    <div id="sb-highlight-ring"></div>
    <div id="sb-caption-chip"><span class="sb-kicker" id="sb-cap-kicker">LIVE</span><span id="sb-cap-text"></span></div>
    <div id="sb-click-pulse"></div>
    <div id="sb-cursor-dot"></div>
  `;
  document.body.appendChild(root);

  let curX = 960, curY = 540;

  window.__sbSetCaption = (kicker, text) => {
    const chip = document.getElementById('sb-caption-chip');
    if (!text) {
      chip.classList.remove('visible');
      return;
    }
    document.getElementById('sb-cap-kicker').textContent = kicker || 'LIVE';
    document.getElementById('sb-cap-text').textContent = text;
    chip.classList.add('visible');
  };

  window.__sbHighlightSelector = (sel, pad = 6) => {
    const ring = document.getElementById('sb-highlight-ring');
    if (!sel) {
      ring.classList.remove('visible');
      return;
    }
    const el = document.querySelector(sel);
    if (!el) {
      ring.classList.remove('visible');
      return;
    }
    const r = el.getBoundingClientRect();
    ring.style.left = (r.left - pad) + 'px';
    ring.style.top = (r.top - pad) + 'px';
    ring.style.width = (r.width + pad * 2) + 'px';
    ring.style.height = (r.height + pad * 2) + 'px';
    ring.classList.add('visible');
  };

  window.__sbHighlightLastChild = (parentSel, childSel, pad = 4) => {
    const ring = document.getElementById('sb-highlight-ring');
    const p = document.querySelector(parentSel);
    if (!p) return;
    const kids = p.querySelectorAll(childSel);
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
  };

  window.__sbMoveCursor = (tx, ty, steps = 24) => new Promise(resolve => {
    const dot = document.getElementById('sb-cursor-dot');
    dot.classList.add('visible');
    const sx = curX, sy = curY;
    let i = 0;
    function step() {
      i++;
      const t = i / steps;
      const e = 1 - Math.pow(1 - t, 3);
      curX = sx + (tx - sx) * e;
      curY = sy + (ty - sy) * e;
      dot.style.left = curX + 'px';
      dot.style.top = curY + 'px';
      if (i < steps) requestAnimationFrame(step);
      else resolve();
    }
    requestAnimationFrame(step);
  });

  window.__sbPulseClick = () => {
    const dot = document.getElementById('sb-cursor-dot');
    const pulse = document.getElementById('sb-click-pulse');
    dot.classList.add('clicking');
    pulse.style.left = curX + 'px';
    pulse.style.top = curY + 'px';
    pulse.classList.remove('animate');
    void pulse.offsetWidth;
    pulse.classList.add('animate');
    setTimeout(() => dot.classList.remove('clicking'), 180);
  };
})();
"""


def fetch_api_state() -> dict:
    req = urllib.request.Request(
        HUB_URL + "api/state",
        headers={"X-BoxLite-Skip-Preview-Warning": "true"},
    )
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode("utf-8"))


def inject_overlay(page) -> None:
    page.evaluate(OVERLAY_JS)


def set_caption(page, kicker: str, text: str) -> None:
    page.evaluate("([k, t]) => window.__sbSetCaption(k, t)", [kicker, text])


def highlight(page, selector: str | None, pad: int = 6) -> None:
    page.evaluate("([s, p]) => window.__sbHighlightSelector(s, p)", [selector, pad])


def highlight_last(page, parent_sel: str, child_sel: str, pad: int = 4) -> None:
    page.evaluate("([ps, cs, p]) => window.__sbHighlightLastChild(ps, cs, p)", [parent_sel, child_sel, pad])


def smooth_click(page, selector: str, log: list, label: str, t0: float) -> float:
    el = page.locator(selector).first
    box = el.bounding_box()
    if not box:
        raise RuntimeError(f"Element {selector} has no bounding box")
    cx = box["x"] + box["width"] / 2.0
    cy = box["y"] + box["height"] / 2.0
    highlight(page, selector, 6)
    page.evaluate("([x, y]) => window.__sbMoveCursor(x, y, 22)", [cx, cy])
    page.wait_for_timeout(420)
    page.evaluate("() => window.__sbPulseClick()")
    ts = round(time.monotonic() - t0, 3)
    el.click()
    log.append({"event": label, "t": ts})
    page.wait_for_timeout(250)
    return ts


def smooth_scroll_to(page, y: int, duration_ms: int = 900) -> None:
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


def record_s5() -> None:
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    s5a_dir = RAW_DIR / "s5a"
    s5b_dir = RAW_DIR / "s5b"
    s5a_dir.mkdir(parents=True, exist_ok=True)
    s5b_dir.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True)

        # Part A: BoxLite Salon Page
        ctx_a = browser.new_context(
            viewport={"width": 1920, "height": 1080},
            record_video_dir=str(s5a_dir),
            record_video_size={"width": 1920, "height": 1080},
        )
        pg_a = ctx_a.new_page()
        t0 = time.monotonic()
        pg_a.goto(SALON_URL, wait_until="networkidle", timeout=45000)
        pg_a.evaluate("() => document.fonts.ready")
        inject_overlay(pg_a)
        load_a = round(time.monotonic() - t0, 3)
        set_caption(pg_a, "BOXLITE", "Live shop page · Machine-readable prices & MCP")
        pg_a.wait_for_timeout(1600)

        max_y = pg_a.evaluate("document.body.scrollHeight - 1080")
        smooth_scroll_to(pg_a, int(max_y * 0.35), 1800)
        pg_a.wait_for_timeout(1300)
        smooth_scroll_to(pg_a, int(max_y * 0.72), 1600)
        set_caption(pg_a, "BOXLITE", "Booking form · Never auto-confirms")
        pg_a.wait_for_timeout(1200)
        smooth_scroll_to(pg_a, int(max_y), 1500)
        set_caption(pg_a, "FOR AI AGENTS", "agent-card.json · llms.txt · /mcp endpoint")
        pg_a.wait_for_timeout(1800)

        vid_a = pg_a.video.path()
        ctx_a.close()

        # Part B: Wellknown Listing (pre-dismiss cookie banner in same storage or decline quickly)
        ctx_b = browser.new_context(
            viewport={"width": 1920, "height": 1080},
            record_video_dir=str(s5b_dir),
            record_video_size={"width": 1920, "height": 1080},
        )
        pg_b = ctx_b.new_page()
        t0b = time.monotonic()
        pg_b.goto(WELLKNOWN_URL, wait_until="domcontentloaded", timeout=45000)
        pg_b.wait_for_timeout(2500)
        # Try declining analytics cookie banner if present so listing is clean
        try:
            decline_btn = pg_b.get_by_role("button", name="Decline")
            if decline_btn.count() > 0:
                decline_btn.first.click()
                pg_b.wait_for_timeout(400)
        except Exception:
            pass
        pg_b.evaluate("window.scrollTo(0, 0)")
        inject_overlay(pg_b)
        ready_b = round(time.monotonic() - t0b, 3)
        set_caption(pg_b, "WELLKNOWN", "Listed & claim-verified in the AI agent directory")
        pg_b.wait_for_timeout(5200)
        smooth_scroll_to(pg_b, 260, 1400)
        pg_b.wait_for_timeout(1800)

        vid_b = pg_b.video.path()
        ctx_b.close()
        browser.close()

    meta = {
        "s5a_video": str(vid_a),
        "s5a_ready_t": load_a,
        "s5b_video": str(vid_b),
        "s5b_ready_t": ready_b,
    }
    (RAW_DIR / "s5_timings.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    print("S5 recorded:", meta)


def record_s4() -> None:
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    s4_dir = RAW_DIR / "s4"
    s4_dir.mkdir(parents=True, exist_ok=True)
    log: list[dict] = []

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True)
        ctx = browser.new_context(
            viewport={"width": 1920, "height": 1080},
            record_video_dir=str(s4_dir),
            record_video_size={"width": 1920, "height": 1080},
        )
        pg = ctx.new_page()
        t0 = time.monotonic()
        pg.goto(HUB_URL, wait_until="domcontentloaded", timeout=45000)
        pg.locator("#send-demo-photo-btn").wait_for(state="visible", timeout=20000)
        pg.evaluate("() => document.fonts.ready")
        pg.wait_for_timeout(1500)
        inject_overlay(pg)
        log.append({"event": "ready", "t": round(time.monotonic() - t0, 3)})

        set_caption(pg, "OWNER SETUP", "Send one photo of the printed rate card")
        pg.wait_for_timeout(700)

        # Step 1: Click "Send demo price-list photo"
        smooth_click(pg, "#send-demo-photo-btn", log, "click_send_demo_photo", t0)

        # Scroll gently so Phone Mirror and top pipeline are both in view
        smooth_scroll_to(pg, 420, 800)
        highlight(pg, "#panel-mirror", 6)
        set_caption(pg, "GEMINI VISION", "Extracting all 19 services & prices...")

        # Wait for reply listing services ("Reply 1 to approve")
        deadline = time.monotonic() + 60.0
        while time.monotonic() < deadline:
            txt = pg.locator("#chat-log").inner_text()
            if "Reply 1 to approve" in txt:
                break
            pg.wait_for_timeout(300)
        log.append({"event": "gemini_reply_received", "t": round(time.monotonic() - t0, 3)})
        highlight_last(pg, "#chat-log", ".msg.out", 5)
        set_caption(pg, "GEMINI VISION", "19 services extracted — Reply 1 to approve")
        pg.wait_for_timeout(1400)

        # Step 2: Click #quick-1
        smooth_click(pg, "#quick-1", log, "click_quick_1_approve", t0)

        # Wait for "Any rules?"
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            txt = pg.locator("#chat-log").inner_text()
            if "Any rules?" in txt:
                break
            pg.wait_for_timeout(250)
        log.append({"event": "rules_prompt_received", "t": round(time.monotonic() - t0, 3)})
        highlight_last(pg, "#chat-log", ".msg.out", 5)
        set_caption(pg, "WHATSAPP SETUP", "Owner confirms reading · Choosing default rules (0)")
        pg.wait_for_timeout(1100)

        # Step 3: Click #quick-0
        smooth_click(pg, "#quick-0", log, "click_quick_0_skip_rules", t0)

        # Scroll up to watch pipeline stages advance, then down to Sandcovery panel
        pg.wait_for_timeout(700)
        smooth_scroll_to(pg, 140, 800)
        highlight(pg, "#hero-pipeline-track", 10)
        set_caption(pg, "SANDCOVERY", "Generating rules code & booting isolated sandbox...")
        log.append({"event": "staging_wait_start", "t": round(time.monotonic() - t0, 3)})

        scrolled_to_report = False
        deadline = time.monotonic() + 150.0
        while time.monotonic() < deadline:
            try:
                st = fetch_api_state()
                pipe = st.get("pipeline") or {}
                stage = pipe.get("stage", "")
                stages = pipe.get("stages") or {}
                if stages.get("staging_progress") and not scrolled_to_report:
                    # Wait briefly on hero track then scroll down to live Sandcovery progress/report
                    if time.monotonic() - t0 > log[-1]["t"] + 3.0:
                        smooth_scroll_to(pg, 920, 900)
                        highlight(pg, ".sandcovery-panel", 6)
                        set_caption(pg, "SANDCOVERY STAGING", "Running 7 security & concurrency checks...")
                        scrolled_to_report = True
                if stage in ("promoted", "wellknown"):
                    break
            except Exception:
                pass
            pg.wait_for_timeout(1000)

        log.append({"event": "pipeline_live", "t": round(time.monotonic() - t0, 3)})
        pg.wait_for_timeout(1000)
        smooth_scroll_to(pg, 940, 800)
        highlight(pg, ".sandcovery-panel", 6)
        set_caption(pg, "SANDCOVERY 7/7 PASSED", "All 7 checks verified · Live on BoxLite & Wellknown")
        pg.wait_for_timeout(3200)

        # Also glance at hero board top showing all 6 ticks
        smooth_scroll_to(pg, 120, 900)
        highlight(pg, "#hero-board", 6)
        set_caption(pg, "LIVE", "6/6 pipeline stages complete")
        pg.wait_for_timeout(2000)

        log.append({"event": "end", "t": round(time.monotonic() - t0, 3)})
        vid_path = pg.video.path()
        ctx.close()
        browser.close()

    meta = {"video": str(vid_path), "events": log}
    (RAW_DIR / "s4_timings.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    print("S4 recorded:", meta)


def record_s6() -> None:
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    s6_dir = RAW_DIR / "s6"
    s6_dir.mkdir(parents=True, exist_ok=True)
    log: list[dict] = []

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True)
        ctx = browser.new_context(
            viewport={"width": 1920, "height": 1080},
            record_video_dir=str(s6_dir),
            record_video_size={"width": 1920, "height": 1080},
        )
        pg = ctx.new_page()
        t0 = time.monotonic()
        pg.goto(HUB_URL, wait_until="domcontentloaded", timeout=45000)
        pg.locator("#ask-caller-btn").wait_for(state="visible", timeout=20000)
        pg.evaluate("() => document.fonts.ready")
        pg.wait_for_timeout(1500)
        inject_overlay(pg)
        log.append({"event": "ready", "t": round(time.monotonic() - t0, 3)})

        smooth_scroll_to(pg, 220, 700)
        highlight(pg, "#caller-need", 6)
        set_caption(pg, "CALLER AGENT", "Customer asks: Men's haircut near Indiranagar tomorrow 6pm under ₹400")
        pg.wait_for_timeout(1800)

        # Click "Ask an AI agent to book"
        smooth_click(pg, "#ask-caller-btn", log, "click_ask_caller", t0)

        # Scroll to Workbench (Agent Activity Stream + Phone Mirror)
        pg.wait_for_timeout(450)
        smooth_scroll_to(pg, 480, 850)
        highlight(pg, ".stream-shell", 6)
        set_caption(pg, "WELLKNOWN + MCP", "Searching Wellknown directory & connecting via MCP...")
        log.append({"event": "stream_wait_start", "t": round(time.monotonic() - t0, 3)})

        seen_mcp = False
        deadline = time.monotonic() + 120.0
        while time.monotonic() < deadline:
            stream_txt = pg.locator("#caller-stream").inner_text()
            if not seen_mcp and "Handshake OK" in stream_txt:
                seen_mcp = True
                log.append({"event": "mcp_connected", "t": round(time.monotonic() - t0, 3)})
                set_caption(pg, "MCP TOOLS", "Calling list_services → get_price → check_slots → request_booking")
            if "held at ₹" in stream_txt:
                break
            pg.wait_for_timeout(400)

        log.append({"event": "booking_held", "t": round(time.monotonic() - t0, 3)})
        highlight_last(pg, "#caller-stream", ".c-line", 4)
        set_caption(pg, "HOLD CREATED", "Booking held at ₹300 · Never auto-confirms")
        pg.wait_for_timeout(1600)

        # Wait briefly for WhatsApp booking alert bubble in Phone Mirror
        deadline_msg = time.monotonic() + 15.0
        while time.monotonic() < deadline_msg:
            chat_txt = pg.locator("#chat-log").inner_text()
            if "New booking request" in chat_txt:
                break
            pg.wait_for_timeout(300)

        highlight_last(pg, "#chat-log", ".msg.out", 5)
        set_caption(pg, "OWNER WHATSAPP", "One WhatsApp alert arrives · Owner taps 1")
        pg.wait_for_timeout(1700)

        # Click #quick-1 to confirm
        smooth_click(pg, "#quick-1", log, "click_quick_1_confirm", t0)
        set_caption(pg, "CONFIRMING", "Issuing chair confirmation & signed Ed25519 receipts...")

        # Wait for Receipt row in #caller-stream AND confirmed pill in #bookings-body
        deadline_conf = time.monotonic() + 30.0
        while time.monotonic() < deadline_conf:
            s_txt = pg.locator("#caller-stream").inner_text()
            b_txt = pg.locator("#bookings-body").inner_text()
            if "Ed25519 hash" in s_txt and "CONFIRMED" in b_txt.upper():
                break
            pg.wait_for_timeout(350)

        log.append({"event": "confirmed_and_receipt", "t": round(time.monotonic() - t0, 3)})
        highlight_last(pg, "#caller-stream", ".c-line", 4)
        set_caption(pg, "SIGNED RECEIPT", "Two-party Ed25519 receipt logged on Wellknown")
        pg.wait_for_timeout(1800)

        # Scroll down to show CONFIRMED in Live Bookings ledger
        smooth_scroll_to(pg, 920, 800)
        pg.wait_for_timeout(150)
        highlight(pg, "#bookings-body .booking-row", 8)
        set_caption(pg, "CONFIRMED · ₹300", "No phone call · No made-up price")
        pg.wait_for_timeout(2400)

        log.append({"event": "end", "t": round(time.monotonic() - t0, 3)})
        vid_path = pg.video.path()
        ctx.close()
        browser.close()

    meta = {"video": str(vid_path), "events": log}
    (RAW_DIR / "s6_timings.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    print("S6 recorded:", meta)


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "all"
    if mode in ("all", "s5"):
        record_s5()
    if mode in ("all", "s4"):
        record_s4()
    if mode in ("all", "s6"):
        record_s6()
