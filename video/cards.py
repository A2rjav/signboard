"""Render animated HTML motion cards (S1, S2, S3, S7, S8) at 1920x1080 30fps."""

from __future__ import annotations

import base64
import json
import subprocess
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
BUILD_DIR = ROOT / "video" / "build"
AUDIO_META = BUILD_DIR / "audio" / "narration_meta.json"
CLIPS_DIR = BUILD_DIR / "clips"
HTML_DIR = BUILD_DIR / "cards_html"
PREVIEW_DIR = BUILD_DIR / "cards_preview"

COMMON_CSS = """
:root {
  --bg: #FBF4EA;
  --bg-2: #F6E9D8;
  --surface: #FFFFFF;
  --surface-2: #FFF3E2;
  --line: #EBD8C1;
  --line-strong: #D8B892;
  --ink: #261711;
  --body: #563F31;
  --muted: #75604F;
  --saffron: #F5A511;
  --saffron-bright: #F5B316;
  --vermilion: #C2410C;
  --vermilion-dark: #9A3412;
  --board: #2B1912;
  --board-2: #3A2318;
  --board-line: #4D3022;
  --board-text: #FCEFE3;
  --board-muted: #CDB3A1;
  --success: #2E7D4F;
  --success-tint: #E3F3E8;
  --shadow-saffron: 8px 8px 0 #F5A511;
  --shadow-saffron-sm: 5px 5px 0 #F5A511;
}
* { box-sizing: border-box; margin: 0; padding: 0; }
html, body {
  width: 1920px;
  height: 1080px;
  overflow: hidden;
  background: var(--bg);
  color: var(--ink);
  font-family: "Geist", "Segoe UI", system-ui, sans-serif;
  -webkit-font-smoothing: antialiased;
}
.canvas {
  width: 1920px;
  height: 1080px;
  position: relative;
  background:
    radial-gradient(circle at 14% 18%, rgba(245, 165, 17, 0.08), transparent 42%),
    radial-gradient(circle at 86% 80%, rgba(194, 65, 12, 0.06), transparent 46%),
    var(--bg);
  padding: 90px 56px 220px 56px;
  display: flex;
  flex-direction: column;
  justify-content: center;
  align-items: center;
}
.canvas::before {
  content: "";
  position: absolute;
  top: 0; left: 0; right: 0;
  height: 12px;
  background: var(--vermilion);
}
.canvas::after {
  content: "";
  position: absolute;
  top: 12px; left: 0; right: 0;
  height: 4px;
  background: var(--saffron);
}
.screw {
  position: absolute;
  width: 12px;
  height: 12px;
  border-radius: 50%;
  background: var(--saffron-bright);
  border: 2px solid var(--ink);
}
.screw.tl { top: 14px; left: 14px; }
.screw.tr { top: 14px; right: 14px; }
.screw.bl { bottom: 14px; left: 14px; }
.screw.br { bottom: 14px; right: 14px; }
.sign-card {
  background: linear-gradient(180deg, var(--board-2) 0%, var(--board) 100%);
  border: 2px solid var(--ink);
  border-radius: 18px;
  box-shadow: var(--shadow-saffron);
  position: relative;
}
.paper-card {
  background: var(--surface);
  border: 2px solid var(--ink);
  border-radius: 16px;
  box-shadow: var(--shadow-saffron);
  position: relative;
}
.font-title { font-family: "Rozha One", Georgia, serif; font-weight: 400; }
.font-mono { font-family: "Geist Mono", monospace; }
.kicker {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  padding: 7px 16px;
  border-radius: 8px;
  border: 2px solid var(--ink);
  background: var(--saffron-bright);
  color: var(--ink);
  font-size: 22px;
  font-weight: 800;
  letter-spacing: 0.05em;
  text-transform: uppercase;
}
"""

HTML_HEAD = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<link rel="preconnect" href="https://fonts.googleapis.com" />
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />
<link href="https://fonts.googleapis.com/css2?family=Geist+Mono:wght@400;500;600;700&family=Geist:wght@400;500;600;700;800&family=Rozha+One&display=swap" rel="stylesheet" />
<style>{css}</style>
</head>
<body>
"""


def _ease_helpers_js() -> str:
    return """
function clamp01(x) { return Math.max(0, Math.min(1, x)); }
function easeOutCubic(x) { const t = clamp01(x); return 1 - Math.pow(1 - t, 3); }
function easeOutBack(x) {
  const t = clamp01(x);
  const c1 = 1.70158, c3 = c1 + 1;
  return 1 + c3 * Math.pow(t - 1, 3) + c1 * Math.pow(t - 1, 2);
}
function prog(t, start, dur) { return clamp01((t - start) / dur); }
"""


def build_s1_html() -> str:
    css = COMMON_CSS + """
.s1-grid {
  width: 100%;
  max-width: 1808px;
  display: grid;
  grid-template-columns: 1150px 1fr;
  gap: 44px;
  align-items: center;
}
.fascia-board {
  width: 100%;
  padding: 58px 54px 52px;
  opacity: 0;
  transform: translateX(-70px);
}
.fascia-sub-top {
  font-size: 26px;
  letter-spacing: 0.12em;
  text-transform: uppercase;
  color: var(--board-muted);
  margin-bottom: 18px;
  font-weight: 600;
}
.fascia-name {
  font-size: 98px;
  line-height: 1.02;
  color: var(--saffron-bright);
  padding-bottom: 24px;
  border-bottom: 5px solid var(--vermilion);
  text-shadow: 0 3px 0 rgba(0, 0, 0, 0.35);
}
.fascia-loc {
  margin-top: 24px;
  font-size: 33px;
  color: var(--board-text);
  font-weight: 500;
  display: flex;
  align-items: center;
  gap: 14px;
}
.facts-row {
  margin-top: 32px;
  display: flex;
  flex-wrap: nowrap;
  gap: 18px;
}
.fact-pill {
  padding: 18px 26px;
  background: var(--surface);
  border: 2px solid var(--ink);
  border-radius: 14px;
  box-shadow: 6px 6px 0 var(--saffron);
  font-size: 31px;
  font-weight: 600;
  color: var(--ink);
  white-space: nowrap;
  opacity: 0;
  transform: translateY(18px);
}
.fact-pill b { color: var(--vermilion); }
.scissors-badge {
  margin-top: 30px;
  display: inline-flex;
  align-items: center;
  gap: 22px;
  padding: 22px 32px;
  background: var(--surface-2);
  border: 2px solid var(--ink);
  border-radius: 16px;
  box-shadow: 7px 7px 0 var(--vermilion);
  opacity: 0;
  transform: translateY(16px);
}
.scissors-text {
  font-size: 35px;
  font-weight: 700;
  color: var(--ink);
}
.scissors-sub {
  font-size: 27px;
  color: var(--body);
  font-weight: 500;
  margin-top: 4px;
}
.phone-stage {
  position: relative;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
}
.ring-wrap {
  position: relative;
  width: 210px;
  height: 210px;
  display: flex;
  align-items: center;
  justify-content: center;
  margin-bottom: 14px;
  opacity: 0;
}
.ripple {
  position: absolute;
  inset: 0;
  border-radius: 50%;
  border: 4px solid var(--vermilion);
  opacity: 0;
}
.phone-circle {
  width: 146px;
  height: 146px;
  border-radius: 50%;
  background: var(--vermilion);
  border: 3px solid var(--ink);
  box-shadow: 6px 6px 0 var(--ink);
  display: flex;
  align-items: center;
  justify-content: center;
  color: #FFF;
  z-index: 2;
}
.call-status-label {
  font-size: 28px;
  font-weight: 800;
  color: var(--vermilion);
  letter-spacing: 0.04em;
  text-transform: uppercase;
  margin-bottom: 20px;
  opacity: 0;
}
.toasts-stack {
  width: 100%;
  max-width: 614px;
  display: flex;
  flex-direction: column;
  gap: 18px;
}
.call-toast {
  background: var(--surface);
  border: 2px solid var(--ink);
  border-radius: 14px;
  padding: 20px 26px;
  box-shadow: 6px 6px 0 var(--saffron);
  display: flex;
  flex-direction: column;
  gap: 10px;
  opacity: 0;
  transform: translateX(48px) scale(0.95);
}
.call-toast-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}
.ai-tag {
  padding: 5px 14px;
  border-radius: 7px;
  background: var(--board);
  color: var(--saffron-bright);
  border: 2px solid var(--ink);
  font-family: "Geist Mono", monospace;
  font-size: 23px;
  font-weight: 700;
  white-space: nowrap;
}
.call-q {
  font-size: 31px;
  line-height: 1.24;
  font-weight: 700;
  color: var(--ink);
}
.ringing-pill {
  font-size: 23px;
  font-weight: 800;
  color: var(--vermilion);
  letter-spacing: 0.04em;
  white-space: nowrap;
}
.honest-tag {
  position: absolute;
  bottom: 36px;
  left: 56px;
  padding: 8px 18px;
  border-radius: 10px;
  border: 2px solid var(--ink);
  background: var(--bg-2);
  color: var(--body);
  font-size: 22px;
  font-weight: 600;
}
"""
    body = f"""
<div class="canvas">
  <div class="s1-grid">
    <div>
      <div class="sign-card fascia-board" id="board">
        <span class="screw tl"></span><span class="screw tr"></span>
        <span class="screw bl"></span><span class="screw br"></span>
        <div class="fascia-sub-top">EST. INDIRANAGAR · BENGALURU</div>
        <div class="font-title fascia-name">SHREE UNISEX SALON</div>
        <div class="fascia-loc">
          <svg width="28" height="28" viewBox="0 0 24 24" fill="none" stroke="#F5B316" stroke-width="2.4"><path d="M21 10c0 7-9 13-9 13s-9-6-9-13a9 9 0 0 1 18 0z"/><circle cx="12" cy="10" r="3"/></svg>
          <span>100 Feet Road, Indiranagar &middot; Walk-ins &amp; Bookings</span>
        </div>
      </div>

      <div class="facts-row">
        <div class="fact-pill" id="fact1"><b>2</b> Styling Chairs</div>
        <div class="fact-pill" id="fact2"><b>1</b> Shop Owner</div>
        <div class="fact-pill" id="fact3"><b>19</b> Printed Services</div>
      </div>

      <div class="scissors-badge" id="scissors">
        <svg width="54" height="54" viewBox="0 0 24 24" fill="none" stroke="#C2410C" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
          <circle cx="6" cy="6" r="3"/><circle cx="6" cy="18" r="3"/>
          <line x1="20" y1="4" x2="8.12" y2="15.88"/><line x1="14.47" y1="14.48" x2="20" y2="20"/>
          <line x1="8.12" y1="8.12" x2="12" y2="12"/>
        </svg>
        <div>
          <div class="scissors-text">Scissors in hand &mdash; mid-haircut</div>
          <div class="scissors-sub">Cannot stop to answer the phone</div>
        </div>
      </div>
    </div>

    <div class="phone-stage">
      <div class="ring-wrap" id="ringWrap">
        <div class="ripple" id="rip1"></div>
        <div class="ripple" id="rip2"></div>
        <div class="phone-circle" id="phoneCircle">
          <svg width="64" height="64" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round">
            <path d="M22 16.92v3a2 2 0 0 1-2.18 2 19.79 19.79 0 0 1-8.63-3.07 19.5 19.5 0 0 1-6-6 19.79 19.79 0 0 1-3.07-8.67A2 2 0 0 1 4.11 2h3a2 2 0 0 1 2 1.72 12.84 12.84 0 0 0 .7 2.81 2 2 0 0 1-.45 2.11L8.09 9.91a16 16 0 0 0 6 6l1.27-1.27a2 2 0 0 1 2.11-.45 12.84 12.84 0 0 0 2.81.7A2 2 0 0 1 22 16.92z"/>
          </svg>
        </div>
      </div>
      <div class="call-status-label" id="callLabel">Phone Ringing Nonstop</div>

      <div class="toasts-stack">
        <div class="call-toast" id="toast1">
          <div class="call-toast-top">
            <span class="ai-tag">AI agent</span>
            <span class="ringing-pill">CALLING...</span>
          </div>
          <div class="call-q">"What is the men's haircut price?"</div>
        </div>
        <div class="call-toast" id="toast2">
          <div class="call-toast-top">
            <span class="ai-tag">AI agent</span>
            <span class="ringing-pill">CALLING...</span>
          </div>
          <div class="call-q">"Any slot free tomorrow at 6 PM?"</div>
        </div>
        <div class="call-toast" id="toast3">
          <div class="call-toast-top">
            <span class="ai-tag">AI agent</span>
            <span class="ringing-pill">CALLING...</span>
          </div>
          <div class="call-q">"Are you open on Tuesday evening?"</div>
        </div>
      </div>
    </div>
  </div>
  <div class="honest-tag">Demo shop is fictional</div>
</div>
<script>
{_ease_helpers_js()}
window.__setVideoTime = function(t) {{
  // Audio starts at 0.3s
  // S1-1 (0.3 -> 3.46): Sign slides in
  const pBoard = easeOutCubic(prog(t, 0.25, 0.9));
  const board = document.getElementById('board');
  board.style.opacity = pBoard;
  board.style.transform = `translateX(${{-70 * (1 - pBoard)}}px)`;

  // S1-2 (3.46 -> 8.46): Facts + ringing phone
  ['fact1', 'fact2', 'fact3'].forEach((id, i) => {{
    const p = easeOutCubic(prog(t, 3.4 + i * 0.45, 0.5));
    const el = document.getElementById(id);
    el.style.opacity = p;
    el.style.transform = `translateY(${{18 * (1 - p)}}px)`;
  }});

  const pRing = easeOutCubic(prog(t, 5.2, 0.6));
  const rw = document.getElementById('ringWrap');
  const cl = document.getElementById('callLabel');
  rw.style.opacity = pRing;
  cl.style.opacity = pRing;

  if (t >= 5.2) {{
    const cyc1 = ((t - 5.2) * 1.1) % 1;
    const cyc2 = ((t - 5.2 + 0.45) * 1.1) % 1;
    const r1 = document.getElementById('rip1');
    const r2 = document.getElementById('rip2');
    r1.style.transform = `scale(${{0.85 + cyc1 * 0.75}})`;
    r1.style.opacity = (1 - cyc1) * 0.85;
    r2.style.transform = `scale(${{0.85 + cyc2 * 0.75}})`;
    r2.style.opacity = (1 - cyc2) * 0.85;
    const shake = Math.sin(t * 28) * 6;
    document.getElementById('phoneCircle').style.transform = `rotate(${{shake}}deg)`;
  }}

  // S1-3 & S1-4 (8.46 -> 19.72): Incoming AI agent call toasts + scissors badge
  const toastStarts = [8.6, 11.9, 13.8];
  toastStarts.forEach((st, idx) => {{
    const p = easeOutBack(prog(t, st, 0.55));
    const el = document.getElementById('toast' + (idx + 1));
    el.style.opacity = clamp01(p);
    el.style.transform = `translateX(${{48 * (1 - p)}}px) scale(${{0.95 + 0.05 * clamp01(p)}})`;
  }});

  const pSc = easeOutCubic(prog(t, 15.8, 0.65));
  const sc = document.getElementById('scissors');
  sc.style.opacity = pSc;
  sc.style.transform = `translateY(${{16 * (1 - pSc)}}px)`;
}};
</script>
</body></html>
"""
    return HTML_HEAD.format(css=css) + body


def build_s2_html() -> str:
    css = COMMON_CSS + """
.s2-wrap {
  width: 100%;
  max-width: 1780px;
}
.s2-head {
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  padding-bottom: 14px;
  border-bottom: 4px solid var(--vermilion);
  margin-bottom: 26px;
  opacity: 0;
  transform: translateY(-16px);
}
.s2-head h1 {
  font-size: 58px;
  line-height: 1.05;
  color: var(--ink);
}
.quotes-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 48px;
  align-items: stretch;
}
.q-card {
  padding: 36px 42px 30px;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  min-height: 440px;
  opacity: 0;
  transform: translateY(34px);
}
.q-card.alert-card {
  background: #FFFDF9;
  box-shadow: 8px 8px 0 var(--vermilion);
}
.q-tag {
  display: inline-block;
  padding: 7px 16px;
  border-radius: 8px;
  font-size: 24px;
  font-weight: 800;
  letter-spacing: 0.05em;
  text-transform: uppercase;
  border: 2px solid var(--ink);
  background: var(--bg-2);
  color: var(--ink);
  margin-bottom: 20px;
}
.q-tag.red {
  background: #FDE7E4;
  color: #9A1E15;
  border-color: #9A1E15;
}
.q-text {
  font-size: 42px;
  line-height: 1.25;
  font-weight: 600;
  color: var(--ink);
}
.q-text.serif-quote {
  font-family: "Rozha One", Georgia, serif;
  font-weight: 400;
  font-size: 44px;
  line-height: 1.22;
}
.q-guess-chip {
  margin-top: 22px;
  padding: 16px 22px;
  border-radius: 12px;
  border: 2px solid var(--ink);
  background: var(--surface-2);
  font-size: 27px;
  line-height: 1.28;
  font-weight: 700;
  color: var(--vermilion-dark);
  opacity: 0;
  transform: scale(0.95);
}
.q-source {
  margin-top: 22px;
  padding-top: 14px;
  border-top: 2px solid var(--line);
  font-size: 24px;
  font-weight: 600;
  color: var(--body);
}
.punchline-bar {
  width: 100%;
  margin-top: 26px;
  padding: 24px 40px;
  display: flex;
  align-items: center;
  justify-content: center;
  opacity: 0;
  transform: translateY(24px) scale(0.98);
}
.punchline-text {
  font-size: 48px;
  color: var(--saffron-bright);
  letter-spacing: 0.01em;
}
"""
    body = f"""
<div class="canvas">
  <div class="s2-wrap">
  <div class="s2-head" id="head">
    <div>
      <div class="kicker" style="margin-bottom: 12px;">The Problem</div>
      <h1 class="font-title">When AI callers guess, local shops pay the price</h1>
    </div>
  </div>

  <div class="quotes-grid">
    <div class="paper-card q-card" id="card1">
      <span class="screw tl"></span><span class="screw tr"></span>
      <div>
        <span class="q-tag">Industry Shift</span>
        <div class="q-text">Google &lsquo;Ask for Me&rsquo; calls businesses for customers</div>
        <div class="q-guess-chip" id="guessChip">No live machine-readable menu &rarr; AI guesses prices &amp; offers</div>
      </div>
      <div class="q-source">&mdash; Search Engine Journal, 2025</div>
    </div>

    <div class="paper-card q-card alert-card" id="card2">
      <span class="screw tl"></span><span class="screw tr"></span>
      <div>
        <span class="q-tag red">Real Merchant Fallout</span>
        <div class="q-text serif-quote">&ldquo;Google AI is ... telling people specials that do not exist, which is causing angry customers to yell at our employees.&rdquo;</div>
      </div>
      <div class="q-source">&mdash; Stefanina&rsquo;s Pizzeria, Live 5 News (2025)</div>
    </div>
  </div>

  <div class="sign-card punchline-bar" id="punchline">
    <span class="screw tl"></span><span class="screw tr"></span>
    <span class="screw bl"></span><span class="screw br"></span>
    <div class="font-title punchline-text">Called by machines. Misquoted by them.</div>
  </div>
  </div>
</div>
<script>
{_ease_helpers_js()}
window.__setVideoTime = function(t) {{
  const pHead = easeOutCubic(prog(t, 0.2, 0.6));
  const head = document.getElementById('head');
  head.style.opacity = pHead;
  head.style.transform = `translateY(${{-16 * (1 - pHead)}}px)`;

  // S2-1 (0.3 -> 5.2): Card 1 animates in
  const p1 = easeOutCubic(prog(t, 0.45, 0.75));
  const c1 = document.getElementById('card1');
  c1.style.opacity = p1;
  c1.style.transform = `translateY(${{34 * (1 - p1)}}px)`;

  // S2-2 (5.2 -> 9.37): "And when an AI cannot reach a shop, it guesses."
  const pG = easeOutBack(prog(t, 5.2, 0.65));
  const gc = document.getElementById('guessChip');
  gc.style.opacity = clamp01(pG);
  gc.style.transform = `scale(${{0.95 + 0.05 * clamp01(pG)}})`;

  // S2-3 (9.37 -> 18.13): Card 2 animates in
  const p2 = easeOutCubic(prog(t, 9.35, 0.8));
  const c2 = document.getElementById('card2');
  c2.style.opacity = p2;
  c2.style.transform = `translateY(${{34 * (1 - p2)}}px)`;

  // S2-4 (18.13 -> 23.44): "Called by machines. Misquoted by them."
  const p3 = easeOutBack(prog(t, 18.0, 0.7));
  const pb = document.getElementById('punchline');
  pb.style.opacity = clamp01(p3);
  pb.style.transform = `translateY(${{24 * (1 - clamp01(p3))}}px) scale(${{0.98 + 0.02 * clamp01(p3)}})`;
}};
</script>
</body></html>
"""
    return HTML_HEAD.format(css=css) + body


def build_s3_html() -> str:
    css = COMMON_CSS + """
.s3-wrap {
  display: flex;
  flex-direction: column;
  align-items: center;
  text-align: center;
  gap: 36px;
}
.top-pills {
  display: flex;
  align-items: center;
  gap: 32px;
}
.top-pill {
  display: inline-flex;
  align-items: center;
  gap: 16px;
  padding: 20px 38px;
  border-radius: 14px;
  border: 2px solid var(--ink);
  background: var(--surface);
  box-shadow: 6px 6px 0 var(--saffron);
  font-size: 34px;
  font-weight: 700;
  color: var(--ink);
  opacity: 0;
  transform: translateY(20px);
}
.top-pill.crossed {
  background: #FDE7E4;
  color: #9A1E15;
  box-shadow: 6px 6px 0 var(--vermilion);
}
.strike {
  text-decoration: line-through;
  text-decoration-thickness: 4px;
}
.hero-sign {
  width: 1400px;
  padding: 78px 96px 70px;
  display: flex;
  flex-direction: column;
  align-items: center;
  opacity: 0;
  transform: scale(0.94);
}
.painted-word-wrap {
  position: relative;
  display: inline-block;
}
.painted-word {
  font-size: 200px;
  line-height: 0.96;
  color: var(--saffron-bright);
  letter-spacing: 0.01em;
  text-shadow: 0 5px 0 rgba(0, 0, 0, 0.38);
  clip-path: inset(0 100% 0 0);
}
.brush-rule {
  width: 0px;
  height: 7px;
  background: var(--vermilion);
  border-radius: 4px;
  margin: 26px 0 28px;
}
.tagline {
  font-size: 56px;
  font-weight: 700;
  color: var(--board-text);
  letter-spacing: -0.01em;
  opacity: 0;
  transform: translateY(14px);
}
.sub-caption {
  font-size: 34px;
  color: var(--body);
  font-weight: 700;
  opacity: 0;
}
"""
    body = f"""
<div class="canvas">
  <div class="s3-wrap">
    <div class="top-pills">
      <div class="top-pill crossed" id="pillNoRing">
        <svg width="32" height="32" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><path d="M10.68 13.31a16 16 0 0 0 3.41 2.6l1.17-1.17a2 2 0 0 1 2.11-.45 12.84 12.84 0 0 0 2.81.7A2 2 0 0 1 22 16.92v3a2 2 0 0 1-2.18 2 19.79 19.79 0 0 1-8.63-3.07"/><line x1="2" y1="2" x2="22" y2="22"/></svg>
        <span class="strike">Ringing the shop</span>
      </div>
      <div class="top-pill" id="pillRead">
        <svg width="32" height="32" viewBox="0 0 24 24" fill="none" stroke="#2E7D4F" stroke-width="2.6"><polyline points="20 6 9 17 4 12"/></svg>
        <span>Read exact prices &amp; book via MCP</span>
      </div>
    </div>

    <div class="sign-card hero-sign" id="heroSign">
      <span class="screw tl"></span><span class="screw tr"></span>
      <span class="screw bl"></span><span class="screw br"></span>
      <div class="painted-word-wrap">
        <div class="font-title painted-word" id="wordSignboard">Signboard</div>
      </div>
      <div class="brush-rule" id="brushRule"></div>
      <div class="tagline" id="tagline">AI agents book, not ring.</div>
    </div>

    <div class="sub-caption" id="subCap">A signboard, for machines.</div>
  </div>
</div>
<script>
{_ease_helpers_js()}
window.__setVideoTime = function(t) {{
  // S3-1 (0.3 -> 3.18): "AI agents don't need to ring."
  const p1 = easeOutCubic(prog(t, 0.35, 0.6));
  const pn = document.getElementById('pillNoRing');
  pn.style.opacity = p1;
  pn.style.transform = `translateY(${{20 * (1 - p1)}}px)`;

  // S3-2 (3.18 -> 6.6): "They need something they can read, and book."
  const p2 = easeOutCubic(prog(t, 3.15, 0.6));
  const pr = document.getElementById('pillRead');
  pr.style.opacity = p2;
  pr.style.transform = `translateY(${{20 * (1 - p2)}}px)`;

  // S3-3 (6.6 -> 9.47): "A signboard, for machines."
  const pB = easeOutBack(prog(t, 6.2, 0.8));
  const hs = document.getElementById('heroSign');
  hs.style.opacity = clamp01(pB);
  hs.style.transform = `scale(${{0.94 + 0.06 * clamp01(pB)}})`;

  const pSub = easeOutCubic(prog(t, 6.7, 0.55));
  document.getElementById('subCap').style.opacity = pSub;

  // S3-4 (9.47 -> 11.96): clip-path reveal of "Signboard" + tagline
  const pWord = easeOutCubic(prog(t, 7.6, 1.8));
  const pct = (1 - pWord) * 100;
  document.getElementById('wordSignboard').style.clipPath = `inset(0 ${{pct}}% 0 0)`;

  const pRule = easeOutCubic(prog(t, 9.1, 0.7));
  document.getElementById('brushRule').style.width = `${{820 * pRule}}px`;

  const pTag = easeOutCubic(prog(t, 9.5, 0.6));
  const tg = document.getElementById('tagline');
  tg.style.opacity = pTag;
  tg.style.transform = `translateY(${{14 * (1 - pTag)}}px)`;
}};
</script>
</body></html>
"""
    return HTML_HEAD.format(css=css) + body


def build_s7_html() -> str:
    css = COMMON_CSS + """
.canvas { padding: 90px 44px 220px 44px; }
.s7-wrap {
  width: 100%;
  max-width: 1832px;
}
.s7-head {
  margin-bottom: 30px;
}
.s7-head h1 {
  font-size: 56px;
  line-height: 1.06;
  color: var(--ink);
  margin-top: 14px;
}
.flow-board {
  width: 100%;
  background: var(--surface);
  border: 2px solid var(--ink);
  border-radius: 18px;
  box-shadow: var(--shadow-saffron);
  padding: 40px 26px;
  position: relative;
}
.flow-row {
  display: grid;
  grid-template-columns: repeat(7, 1fr);
  gap: 14px;
  align-items: stretch;
  position: relative;
}
.flow-node {
  background: var(--bg);
  border: 2px solid var(--line-strong);
  border-radius: 14px;
  padding: 22px 12px 20px;
  display: flex;
  flex-direction: column;
  align-items: center;
  text-align: center;
  gap: 12px;
  opacity: 0.45;
  transform: translateY(8px);
  transition: none;
}
.flow-node.lit {
  opacity: 1;
  background: var(--surface-2);
  border-color: var(--ink);
  box-shadow: 5px 5px 0 var(--saffron);
  transform: translateY(0px);
}
.flow-node.lit.sponsor {
  background: linear-gradient(180deg, var(--board-2) 0%, var(--board) 100%);
  color: var(--board-text);
  border-color: var(--ink);
  box-shadow: 6px 6px 0 var(--saffron);
}
.flow-node.lit.owner-final {
  background: var(--success-tint);
  border-color: var(--success);
  box-shadow: 6px 6px 0 var(--success);
}
.node-num {
  width: 42px;
  height: 42px;
  border-radius: 50%;
  background: var(--ink);
  color: var(--saffron-bright);
  font-family: "Geist Mono", monospace;
  font-size: 22px;
  font-weight: 700;
  display: flex;
  align-items: center;
  justify-content: center;
}
.flow-node.lit.sponsor .node-num {
  background: var(--saffron-bright);
  color: var(--ink);
}
.flow-node.lit.owner-final .node-num {
  background: var(--success);
  color: #FFF;
}
.node-title {
  font-size: 28px;
  font-weight: 700;
  line-height: 1.15;
}
.flow-node.lit.sponsor .node-title {
  color: var(--saffron-bright);
}
.node-detail {
  font-size: 22px;
  line-height: 1.3;
  color: var(--body);
  font-weight: 500;
}
.flow-node.lit.sponsor .node-detail {
  color: var(--board-text);
}
.node-badge {
  margin-top: auto;
  padding: 6px 12px;
  border-radius: 8px;
  font-family: "Geist Mono", monospace;
  font-size: 22px;
  font-weight: 700;
  background: rgba(38, 23, 17, 0.08);
  color: var(--ink);
}
.flow-node.lit.sponsor .node-badge {
  background: rgba(245, 179, 22, 0.2);
  color: var(--saffron-bright);
  border: 1px solid rgba(245, 179, 22, 0.45);
}
.flow-node.lit.owner-final .node-badge {
  background: var(--success);
  color: #FFF;
}
.pillars-row {
  margin-top: 32px;
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: 22px;
}
.pillar {
  padding: 22px 24px;
  background: var(--surface);
  border: 2px solid var(--ink);
  border-radius: 14px;
  box-shadow: 5px 5px 0 var(--saffron);
  opacity: 0.35;
}
.pillar.active { opacity: 1; }
.pillar-k {
  font-size: 22px;
  font-weight: 800;
  text-transform: uppercase;
  letter-spacing: 0.05em;
  color: var(--vermilion);
  margin-bottom: 8px;
}
.pillar-v {
  font-size: 26px;
  font-weight: 700;
  color: var(--ink);
}
"""
    body = f"""
<div class="canvas">
  <div class="s7-wrap">
  <div class="s7-head">
    <div class="kicker">How It Fits Together</div>
    <h1 class="font-title">From one WhatsApp photo to a verified, owner-controlled booking</h1>
  </div>

  <div class="flow-board">
    <span class="screw tl"></span><span class="screw tr"></span>
    <span class="screw bl"></span><span class="screw br"></span>
    <div class="flow-row">
      <div class="flow-node" id="n1">
        <div class="node-num">1</div>
        <div class="node-title">WhatsApp photo</div>
        <div class="node-detail">Owner snaps rate card</div>
        <div class="node-badge">1 photo</div>
      </div>
      <div class="flow-node" id="n2">
        <div class="node-num">2</div>
        <div class="node-title">Gemini</div>
        <div class="node-detail">Extracts 19 services &amp; rules</div>
        <div class="node-badge">Reply 1</div>
      </div>
      <div class="flow-node sponsor" id="n3">
        <div class="node-num">3</div>
        <div class="node-title">Sandcovery</div>
        <div class="node-detail">Attacks generated code in sandbox</div>
        <div class="node-badge">7/7 pass</div>
      </div>
      <div class="flow-node sponsor" id="n4">
        <div class="node-num">4</div>
        <div class="node-title">BoxLite</div>
        <div class="node-detail">Hosts live page + MCP endpoint</div>
        <div class="node-badge">Online</div>
      </div>
      <div class="flow-node sponsor" id="n5">
        <div class="node-num">5</div>
        <div class="node-title">Wellknown</div>
        <div class="node-detail">Lists shop in agent registry</div>
        <div class="node-badge">Listed</div>
      </div>
      <div class="flow-node" id="n6">
        <div class="node-num">6</div>
        <div class="node-title">AI agent books</div>
        <div class="node-detail">Quotes &amp; holds chair via MCP</div>
        <div class="node-badge">Pending</div>
      </div>
      <div class="flow-node owner-final" id="n7">
        <div class="node-num">7</div>
        <div class="node-title">Owner taps 1</div>
        <div class="node-detail">Confirms &amp; signs Ed25519 receipt</div>
        <div class="node-badge">CONFIRMED</div>
      </div>
    </div>
  </div>

  <div class="pillars-row">
    <div class="pillar" id="p1"><div class="pillar-k">Sandcovery</div><div class="pillar-v">Proves the code is safe</div></div>
    <div class="pillar" id="p2"><div class="pillar-k">BoxLite</div><div class="pillar-v">Keeps the shop online</div></div>
    <div class="pillar" id="p3"><div class="pillar-k">Wellknown</div><div class="pillar-v">Makes it discoverable</div></div>
    <div class="pillar" id="p4"><div class="pillar-k">Owner Control</div><div class="pillar-v">Never auto-confirms</div></div>
  </div>
  </div>
</div>
<script>
{_ease_helpers_js()}
window.__setVideoTime = function(t) {{
  // Narration S7 (starts 0.3s):
  // 0.30-3.13: "Sandcovery proves the code is safe."
  // 3.13-6.14: "BoxLite keeps the shop online."
  // 6.14-8.92: "Wellknown makes it discoverable."
  // 8.92-13.38: "And the owner stays in control of every single booking."
  const triggers = [
    ['n1', 0.2],
    ['n2', 0.45],
    ['n3', 0.7],
    ['n4', 3.13],
    ['n5', 6.14],
    ['n6', 8.92],
    ['n7', 10.2]
  ];
  triggers.forEach(([id, ts]) => {{
    document.getElementById(id).classList.toggle('lit', t >= ts);
  }});
  const pillars = [['p1', 0.7], ['p2', 3.13], ['p3', 6.14], ['p4', 8.92]];
  pillars.forEach(([id, ts]) => {{
    document.getElementById(id).classList.toggle('active', t >= ts);
  }});
}};
</script>
</body></html>
"""
    return HTML_HEAD.format(css=css) + body


def build_s8_html(demo_img_b64: str) -> str:
    css = COMMON_CSS + """
.s8-layout {
  display: grid;
  grid-template-columns: 440px 1320px;
  gap: 52px;
  align-items: center;
  max-width: 1812px;
  margin: 0 auto;
  width: 100%;
}
.photo-box {
  padding: 20px;
  background: #FFF;
  border: 2px solid var(--ink);
  border-radius: 16px;
  box-shadow: var(--shadow-saffron);
  transform: rotate(-2.5deg);
  opacity: 0;
}
.photo-box img {
  width: 100%;
  height: auto;
  display: block;
  border-radius: 8px;
}
.photo-cap {
  margin-top: 14px;
  text-align: center;
  font-size: 28px;
  font-weight: 700;
  color: var(--body);
}
.final-board {
  width: 1320px;
  padding: 66px 72px 58px;
  opacity: 0;
  transform: translateY(20px);
}
.final-wordmark {
  font-size: 176px;
  line-height: 0.96;
  color: var(--saffron-bright);
  text-shadow: 0 4px 0 rgba(0, 0, 0, 0.35);
}
.final-tag {
  margin-top: 16px;
  font-size: 48px;
  font-weight: 700;
  color: var(--board-text);
  padding-bottom: 26px;
  border-bottom: 4px solid var(--vermilion);
}
.meta-lines {
  margin-top: 28px;
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.meta-links {
  font-family: "Geist Mono", monospace;
  font-size: 28px;
  line-height: 1.4;
  color: var(--saffron-bright);
  word-break: normal;
}
.meta-built {
  font-size: 26px;
  color: var(--board-muted);
  font-weight: 500;
}
"""
    body = f"""
<div class="canvas">
  <div class="s8-layout">
    <div class="photo-box" id="photoBox">
      <img src="data:image/png;base64,{demo_img_b64}" alt="Rate card photo" />
      <div class="photo-cap">One photo</div>
    </div>

    <div class="sign-card final-board" id="finalBoard">
      <span class="screw tl"></span><span class="screw tr"></span>
      <span class="screw bl"></span><span class="screw br"></span>
      <div class="font-title final-wordmark" id="wm">Signboard</div>
      <div class="final-tag" id="ftag">AI agents book, not ring.</div>
      <div class="meta-lines" id="metaLines">
        <div class="meta-links">github.com/A2rjav/signboard &middot; https://8800-d-6745747a59303069336d7931.proxy.boxlite.ai/</div>
        <div class="meta-built">Built for Agent Stack 48 on Sandcovery, BoxLite and Wellknown</div>
      </div>
    </div>
  </div>
</div>
<script>
{_ease_helpers_js()}
window.__setVideoTime = function(t) {{
  // S8-1 (0.3 -> 1.73): "One photo."
  const p1 = easeOutBack(prog(t, 0.25, 0.6));
  const pb = document.getElementById('photoBox');
  pb.style.opacity = clamp01(p1);
  pb.style.transform = `rotate(${{-2.5}}deg) scale(${{0.92 + 0.08 * clamp01(p1)}})`;

  // S8-2 (1.73 -> 6.28): "A shop that AI agents can book, instead of ring."
  const p2 = easeOutCubic(prog(t, 1.5, 0.75));
  const fb = document.getElementById('finalBoard');
  fb.style.opacity = p2;
  fb.style.transform = `translateY(${{20 * (1 - p2)}}px)`;

  // S8-3 (6.28 -> 8.29): "Signboard."
  const p3 = easeOutCubic(prog(t, 5.8, 0.5));
  document.getElementById('metaLines').style.opacity = 0.55 + 0.45 * p3;
}};
</script>
</body></html>
"""
    return HTML_HEAD.format(css=css) + body


def render_card_video(page, scene_id: str, html_content: str, duration_s: float) -> None:
    HTML_DIR.mkdir(parents=True, exist_ok=True)
    CLIPS_DIR.mkdir(parents=True, exist_ok=True)
    PREVIEW_DIR.mkdir(parents=True, exist_ok=True)

    html_path = HTML_DIR / f"{scene_id}.html"
    html_path.write_text(html_content, encoding="utf-8")
    out_mp4 = CLIPS_DIR / f"{scene_id}.mp4"

    page.goto(html_path.as_uri(), wait_until="networkidle")
    page.evaluate("() => document.fonts.ready")
    page.wait_for_timeout(300)

    fps = 30
    total_frames = int(round(duration_s * fps))
    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "image2pipe",
        "-vcodec",
        "png",
        "-r",
        str(fps),
        "-i",
        "-",
        "-c:v",
        "libx264",
        "-preset",
        "medium",
        "-crf",
        "16",
        "-pix_fmt",
        "yuv420p",
        "-r",
        str(fps),
        str(out_mp4),
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    assert proc.stdin is not None

    preview_frames = {0, total_frames // 3, (2 * total_frames) // 3, total_frames - 1}
    for i in range(total_frames):
        t = i / fps
        page.evaluate(f"window.__setVideoTime({t:.4f})")
        png_bytes = page.screenshot(type="png")
        proc.stdin.write(png_bytes)
        if i in preview_frames:
            (PREVIEW_DIR / f"{scene_id}_{i:04d}.png").write_bytes(png_bytes)

    proc.stdin.close()
    ret = proc.wait()
    if ret != 0:
        raise RuntimeError(f"ffmpeg exited with {ret} for {scene_id}")
    print(f"Rendered {scene_id}: {total_frames} frames ({duration_s:.3f}s) -> {out_mp4}")


def main() -> None:
    meta = json.loads(AUDIO_META.read_text(encoding="utf-8"))
    scenes_meta = meta["scenes"]
    demo_b64 = base64.b64encode((ROOT / "demo" / "shree_salon.png").read_bytes()).decode("ascii")

    cards = {
        "S1": build_s1_html(),
        "S2": build_s2_html(),
        "S3": build_s3_html(),
        "S7": build_s7_html(),
        "S8": build_s8_html(demo_b64),
    }

    only = set(sys.argv[1:])
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True)
        context = browser.new_context(viewport={"width": 1920, "height": 1080}, device_scale_factor=1)
        page = context.new_page()
        for sid, html in cards.items():
            if only and sid not in only:
                continue
            dur = scenes_meta[sid]["scene_duration_s"]
            render_card_video(page, sid, html, dur)
        browser.close()


if __name__ == "__main__":
    main()
