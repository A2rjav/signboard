"""Render animated HTML motion cards for Signboard 2.0 (S1, S2, S5, S6) at 1920x1080 30fps."""

from __future__ import annotations

import base64
import json
import re
import subprocess
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
BUILD_DIR = ROOT / "video" / "build"
AUDIO_META = BUILD_DIR / "v2_audio" / "narration_meta.json"
RAW_DIR = BUILD_DIR / "v2_raw"
CLIPS_DIR = BUILD_DIR / "v2_clips"
HTML_DIR = BUILD_DIR / "v2_cards_html"
PREVIEW_DIR = BUILD_DIR / "v2_cards_preview"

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
  --warn-tint: #FEF3C7;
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
    radial-gradient(circle at 14% 18%, rgba(245, 165, 17, 0.09), transparent 42%),
    radial-gradient(circle at 86% 80%, rgba(194, 65, 12, 0.07), transparent 46%),
    var(--bg);
  padding: 60px 64px 180px 64px;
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
.font-mono { font-family: "Geist Mono", "Consolas", monospace; }
.kicker {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  padding: 6px 15px;
  border-radius: 8px;
  border: 2px solid var(--ink);
  background: var(--saffron-bright);
  color: var(--ink);
  font-size: 20px;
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

EASE_JS = """
function clamp01(x) { return Math.max(0, Math.min(1, x)); }
function easeOutCubic(x) { const t = clamp01(x); return 1 - Math.pow(1 - t, 3); }
function easeOutBack(x) {
  const t = clamp01(x);
  const c1 = 1.70158, c3 = c1 + 1;
  return 1 + c3 * Math.pow(t - 1, 3) + c1 * Math.pow(t - 1, 2);
}
function prog(t, start, dur) { return clamp01((t - start) / dur); }
"""


def build_s1_html(demo_img_b64: str, n_checked: int, m_flagged: int, settled_label: str) -> str:
    css = COMMON_CSS + """
.s1-wrap {
  width: 100%;
  max-width: 1780px;
  display: grid;
  grid-template-columns: 520px 1fr;
  gap: 52px;
  align-items: center;
}
.card-frame {
  background: #FFF;
  border: 3px solid var(--ink);
  border-radius: 18px;
  padding: 16px;
  box-shadow: var(--shadow-saffron);
  position: relative;
  opacity: 0;
  transform: translateY(20px) rotate(-1.2deg);
}
.card-frame img {
  width: 100%;
  height: auto;
  max-height: 700px;
  object-fit: contain;
  border-radius: 10px;
  display: block;
}
.card-cap {
  margin-top: 12px;
  display: flex;
  justify-content: space-between;
  align-items: center;
  font-size: 20px;
  font-weight: 700;
  color: var(--body);
}
.right-col {
  display: flex;
  flex-direction: column;
  gap: 24px;
}
.top-meta {
  display: flex;
  justify-content: space-between;
  align-items: center;
}
.ai-voice-tag {
  font-size: 20px;
  font-weight: 600;
  color: var(--muted);
  background: var(--surface);
  border: 1.5px solid var(--line-strong);
  padding: 6px 14px;
  border-radius: 8px;
}
.rule-quote {
  padding: 26px 32px;
  opacity: 0;
  transform: translateX(30px);
}
.rule-label {
  font-size: 20px;
  font-weight: 700;
  text-transform: uppercase;
  letter-spacing: 0.08em;
  color: var(--saffron-bright);
  margin-bottom: 10px;
}
.rule-text {
  font-size: 40px;
  font-weight: 700;
  color: var(--board-text);
  line-height: 1.25;
}
.question-line {
  font-size: 44px;
  font-weight: 800;
  color: var(--ink);
  line-height: 1.2;
  opacity: 0;
  transform: translateY(14px);
}
.compare-grid {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 24px;
}
.price-box {
  padding: 28px 30px;
  border: 3px solid var(--ink);
  border-radius: 16px;
  background: var(--surface);
  box-shadow: 6px 6px 0 var(--saffron);
  opacity: 0;
  transform: translateY(20px);
}
.price-box.warn {
  background: #FFF6ED;
  box-shadow: 6px 6px 0 var(--vermilion);
}
.box-src {
  font-size: 22px;
  font-weight: 700;
  color: var(--muted);
  text-transform: uppercase;
  letter-spacing: 0.04em;
}
.box-val {
  margin-top: 10px;
  font-size: 56px;
  font-weight: 800;
  color: var(--ink);
}
.price-box.warn .box-val { color: var(--vermilion); }
.box-sub {
  margin-top: 6px;
  font-size: 22px;
  color: var(--body);
}
.result-strip {
  padding: 20px 26px;
  background: var(--success-tint);
  border: 2.5px solid var(--success);
  border-radius: 14px;
  font-size: 26px;
  font-weight: 700;
  color: #1B4D30;
  opacity: 0;
  transform: translateY(14px);
}
"""
    body = f"""
<div class="canvas">
  <div class="s1-wrap">
    <div class="card-frame" id="cardFrame">
      <img src="data:image/png;base64,{demo_img_b64}" alt="Shree Unisex Salon demo rate card" />
      <div class="card-cap">
        <span>demo/shree_salon.png</span>
        <span>Gents haircut: Rs 300</span>
      </div>
    </div>

    <div class="right-col">
      <div class="top-meta">
        <span class="kicker">Signboard 2.0</span>
        <span class="ai-voice-tag">Narration: AI voice</span>
      </div>

      <div class="sign-card rule-quote" id="ruleQuote">
        <span class="screw tl"></span><span class="screw tr"></span>
        <span class="screw bl"></span><span class="screw br"></span>
        <div class="rule-label">Owner's rule on WhatsApp</div>
        <div class="rule-text">"after 6 pm, Rs 50 extra"</div>
      </div>

      <div class="question-line" id="qLine">
        What does a gents haircut cost at <span style="color:var(--vermilion);">exactly 6:00 pm</span>?
      </div>

      <div class="compare-grid">
        <div class="price-box" id="boxA">
          <div class="box-src">Card + owner's words</div>
          <div class="box-val">Rs 300</div>
          <div class="box-sub">Independent reading of the photo and her words</div>
        </div>
        <div class="price-box warn" id="boxB">
          <div class="box-src">Published</div>
          <div class="box-val">Rs 350</div>
          <div class="box-sub">The quote the connector gives a customer</div>
        </div>
      </div>

      <div class="result-strip" id="resStrip">
        Live run: {n_checked} bookings checked, {m_flagged} flagged, {settled_label} before go-live (one demo card)
      </div>
    </div>
  </div>
</div>
<script>
{EASE_JS}
window.__setVideoTime = function(t) {{
  const pCard = easeOutCubic(prog(t, 0.15, 0.7));
  const cf = document.getElementById('cardFrame');
  cf.style.opacity = pCard;
  cf.style.transform = `translateY(${{20*(1-pCard)}}px) rotate(${{-1.2 * pCard}}deg)`;

  const pRule = easeOutCubic(prog(t, 3.3, 0.7));
  const rq = document.getElementById('ruleQuote');
  rq.style.opacity = pRule;
  rq.style.transform = `translateX(${{30*(1-pRule)}}px)`;

  const pQ = easeOutCubic(prog(t, 7.2, 0.6));
  const ql = document.getElementById('qLine');
  ql.style.opacity = pQ;
  ql.style.transform = `translateY(${{14*(1-pQ)}}px)`;

  const pA = easeOutBack(prog(t, 10.6, 0.6));
  const bA = document.getElementById('boxA');
  bA.style.opacity = clamp01(pA);
  bA.style.transform = `translateY(${{20*(1-clamp01(pA))}}px)`;

  const pB = easeOutBack(prog(t, 12.6, 0.6));
  const bB = document.getElementById('boxB');
  bB.style.opacity = clamp01(pB);
  bB.style.transform = `translateY(${{20*(1-clamp01(pB))}}px)`;

  const pR = easeOutCubic(prog(t, 16.5, 0.7));
  const rs = document.getElementById('resStrip');
  rs.style.opacity = pR;
  rs.style.transform = `translateY(${{14*(1-pR)}}px)`;
}};
</script>
</body></html>
"""
    return HTML_HEAD.format(css=css) + body


def build_s2_html() -> str:
    css = COMMON_CSS + """
.s2-wrap {
  width: 100%;
  max-width: 1620px;
  display: flex;
  flex-direction: column;
  gap: 36px;
}
.hero-sign {
  padding: 46px 56px;
  opacity: 0;
  transform: translateY(20px);
}
.hero-title {
  font-size: 74px;
  line-height: 1.08;
  color: var(--saffron-bright);
  margin-top: 14px;
}
.hero-sub {
  margin-top: 16px;
  font-size: 32px;
  color: var(--board-text);
  line-height: 1.38;
  max-width: 1380px;
}
.pillars {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 28px;
}
.pillar {
  padding: 32px 30px;
  opacity: 0;
  transform: translateY(24px);
}
.pillar-num {
  font-size: 20px;
  font-weight: 800;
  color: var(--vermilion);
  text-transform: uppercase;
  letter-spacing: 0.08em;
}
.pillar-title {
  margin-top: 10px;
  font-size: 34px;
  font-weight: 800;
  color: var(--ink);
}
.pillar-desc {
  margin-top: 10px;
  font-size: 23px;
  color: var(--body);
  line-height: 1.4;
}
"""
    body = f"""
<div class="canvas">
  <div class="s2-wrap">
    <div class="sign-card hero-sign" id="heroSign">
      <span class="screw tl"></span><span class="screw tr"></span>
      <span class="screw bl"></span><span class="screw br"></span>
      <span class="kicker">Signboard 2.0</span>
      <div class="font-title hero-title">Prices &amp; rules AI assistants can trust</div>
      <div class="hero-sub">One photo of a rate card + the owner's own words &rarr; a live MCP booking connector.</div>
    </div>

    <div class="pillars">
      <div class="paper-card pillar" id="pil1">
        <div class="pillar-num">01 &middot; Read-back test</div>
        <div class="pillar-title">Checked before go-live</div>
        <div class="pillar-desc">10 boundary bookings compare card + voice note against the published connector.</div>
      </div>
      <div class="paper-card pillar" id="pil2">
        <div class="pillar-num">02 &middot; Zero silent guesses</div>
        <div class="pillar-title">Approved by the owner</div>
        <div class="pillar-desc">Every mismatch is asked directly on WhatsApp and cannot be skipped.</div>
      </div>
      <div class="paper-card pillar" id="pil3">
        <div class="pillar-num">03 &middot; Audit stamp</div>
        <div class="pillar-title">Dated &amp; visible</div>
        <div class="pillar-desc">Published with exact scope: <span class="font-mono" style="font-size:21px;font-weight:700;">10/10 checked, 2026-12-23</span>.</div>
      </div>
    </div>
  </div>
</div>
<script>
{EASE_JS}
window.__setVideoTime = function(t) {{
  const pH = easeOutCubic(prog(t, 0.2, 0.7));
  const hs = document.getElementById('heroSign');
  hs.style.opacity = pH;
  hs.style.transform = `translateY(${{20*(1-pH)}}px)`;

  ['pil1', 'pil2', 'pil3'].forEach((id, idx) => {{
    const p = easeOutBack(prog(t, 3.8 + idx * 1.4, 0.65));
    const el = document.getElementById(id);
    el.style.opacity = clamp01(p);
    el.style.transform = `translateY(${{24*(1-clamp01(p))}}px)`;
  }});
}};
</script>
</body></html>
"""
    return HTML_HEAD.format(css=css) + body


def _format_answer_cell(ans: dict | None) -> str:
    if not ans:
        return "—"
    avail = ans.get("available")
    price = ans.get("total_price_inr")
    if avail is False:
        return "closed"
    if avail is True and price is not None:
        return f"open, Rs {price}"
    if price is not None:
        return f"Rs {price}"
    return "open" if avail else "—"


def _short_booking_label(q_text: str) -> str:
    s = re.sub(r"^Can I book\s+", "", q_text.strip(), flags=re.IGNORECASE)
    s = re.sub(r",?\s*and what is the total price\??$", "", s, flags=re.IGNORECASE)
    s = s.replace("Haircut (Gents / Ladies)", "Haircut")
    return s


def build_s5_html(readback_data: dict) -> str:
    items = readback_data.get("items") or []
    total = len(items)
    flagged_count = sum(1 for it in items if it.get("verdict") != "match")

    rows_html: list[str] = []
    for idx, it in enumerate(items, start=1):
        verdict = it.get("verdict", "match")
        is_flagged = verdict != "match"
        booking_str = _short_booking_label(it.get("question", ""))
        raw_str = _format_answer_cell(it.get("raw"))
        pub_str = _format_answer_cell(it.get("published"))
        res_label = "flagged · settled" if is_flagged else "match"
        row_cls = "row-flagged" if is_flagged else "row-ok"
        badge_cls = "badge-flagged" if is_flagged else "badge-ok"
        rows_html.append(
            f'<tr class="{row_cls}" id="rbRow{idx}">'
            f'<td class="col-num">{idx}</td>'
            f'<td class="col-q">{booking_str}</td>'
            f'<td class="col-raw">{raw_str}</td>'
            f'<td class="col-pub">{pub_str}</td>'
            f'<td class="col-res"><span class="badge {badge_cls}">{res_label}</span></td>'
            f"</tr>"
        )

    css = COMMON_CSS + """
.s5-wrap {
  width: 100%;
  max-width: 1760px;
  display: flex;
  flex-direction: column;
  gap: 20px;
}
.s5-head {
  display: flex;
  justify-content: space-between;
  align-items: flex-end;
}
.s5-title {
  font-size: 46px;
  font-weight: 800;
  color: var(--ink);
  margin-top: 6px;
}
.s5-scope {
  font-size: 21px;
  font-weight: 600;
  color: var(--body);
  background: var(--surface-2);
  border: 2px solid var(--ink);
  border-radius: 10px;
  padding: 10px 18px;
}
.table-card {
  padding: 18px 22px;
  overflow: hidden;
}
table {
  width: 100%;
  border-collapse: collapse;
  font-size: 20px;
}
th {
  text-align: left;
  padding: 10px 14px;
  font-size: 16px;
  font-weight: 800;
  text-transform: uppercase;
  letter-spacing: 0.06em;
  color: var(--muted);
  border-bottom: 2px solid var(--ink);
}
td {
  padding: 10px 14px;
  border-bottom: 1px solid var(--line);
  color: var(--ink);
  font-weight: 500;
}
tr.row-flagged {
  background: #FFF0DF;
}
tr.row-flagged td {
  font-weight: 700;
  border-bottom-color: #E9B98A;
}
.col-num { width: 48px; color: var(--muted); font-family: "Geist Mono", monospace; }
.col-q { width: 46%; }
.col-raw, .col-pub { width: 17%; font-family: "Geist Mono", monospace; font-size: 19px; }
.col-res { width: 16%; text-align: right; }
.badge {
  display: inline-block;
  padding: 4px 12px;
  border-radius: 999px;
  font-size: 16px;
  font-weight: 800;
  text-transform: uppercase;
  letter-spacing: 0.04em;
}
.badge-ok { background: var(--success-tint); color: #1B5E37; border: 1.5px solid #2E7D4F; }
.badge-flagged { background: #FDE2CE; color: var(--vermilion-dark); border: 1.5px solid var(--vermilion); }
.s5-foot {
  font-size: 22px;
  color: var(--body);
  font-weight: 600;
  text-align: center;
}
"""
    body = f"""
<div class="canvas">
  <div class="s5-wrap">
    <div class="s5-head">
      <div>
        <span class="kicker">Real Read-Back Log &middot; Kept Take</span>
        <div class="s5-title">{total} checks &middot; {flagged_count} flagged &middot; settled before go-live</div>
      </div>
      <div class="s5-scope">1 synthetic demo card &middot; team member as owner</div>
    </div>

    <div class="paper-card table-card">
      <table>
        <thead>
          <tr>
            <th>#</th>
            <th>Booking asked</th>
            <th>Card + owner's words</th>
            <th>Published</th>
            <th style="text-align:right;">Result</th>
          </tr>
        </thead>
        <tbody>
          {''.join(rows_html)}
        </tbody>
      </table>
    </div>

    <div class="s5-foot" id="s5Foot">
      Demonstration on one synthetic card (not an evaluation). Larger evaluation on 20 real cards has not been run yet.
    </div>
  </div>
</div>
<script>
{EASE_JS}
window.__setVideoTime = function(t) {{
  for (let i = 1; i <= {total}; i++) {{
    const row = document.getElementById('rbRow' + i);
    if (!row) continue;
    const p = easeOutCubic(prog(t, 0.25 + (i - 1) * 0.25, 0.4));
    row.style.opacity = p;
  }}
  const pFoot = easeOutCubic(prog(t, 11.5, 0.8));
  document.getElementById('s5Foot').style.opacity = 0.35 + 0.65 * pFoot;
}};
</script>
</body></html>
"""
    return HTML_HEAD.format(css=css) + body


def build_s6_html() -> str:
    css = COMMON_CSS + """
.s6-wrap {
  width: 100%;
  max-width: 1700px;
  display: flex;
  flex-direction: column;
  gap: 28px;
}
.s6-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
}
.s6-title {
  font-size: 62px;
  color: var(--ink);
}
.repo-pill {
  padding: 12px 24px;
  border-radius: 12px;
  background: var(--board);
  color: var(--saffron-bright);
  border: 2px solid var(--ink);
  box-shadow: 5px 5px 0 var(--saffron);
  font-family: "Geist Mono", monospace;
  font-size: 28px;
  font-weight: 700;
}
.cols {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 36px;
}
.col-card {
  padding: 36px 40px;
  opacity: 0;
  transform: translateY(20px);
}
.col-tag {
  font-size: 18px;
  font-weight: 800;
  text-transform: uppercase;
  letter-spacing: 0.08em;
  margin-bottom: 10px;
}
.col-title {
  font-size: 34px;
  font-weight: 800;
  margin-bottom: 20px;
  padding-bottom: 14px;
}
.col-list {
  list-style: none;
  display: flex;
  flex-direction: column;
  gap: 14px;
  font-size: 25px;
  line-height: 1.35;
}
.col-list li::before {
  content: "▸ ";
  font-weight: 800;
  color: var(--saffron);
}
"""
    body = f"""
<div class="canvas">
  <div class="s6-wrap">
    <div class="s6-header">
      <div>
        <span class="kicker">Provenance &amp; Credit</span>
        <div class="font-title s6-title">Signboard 2.0</div>
      </div>
      <div class="repo-pill">github.com/A2rjav/signboard</div>
    </div>

    <div class="cols">
      <div class="paper-card col-card" id="colOld">
        <div class="col-tag" style="color:var(--muted);">Baseline</div>
        <div class="col-title" style="border-bottom:2px solid var(--line);color:var(--ink);">13 Dec prototype (tag unthought-start)</div>
        <ul class="col-list" style="color:var(--body);">
          <li>Photo-to-MCP rate card extraction</li>
          <li>Deterministic pricing rules worker</li>
          <li>Sandcovery staging &amp; BoxLite runtime</li>
          <li>Booking holds &amp; two-party Ed25519 receipts</li>
        </ul>
      </div>

      <div class="sign-card col-card" id="colNew">
        <span class="screw tl"></span><span class="screw tr"></span>
        <span class="screw bl"></span><span class="screw br"></span>
        <div class="col-tag" style="color:var(--saffron-bright);">48-hour build</div>
        <div class="col-title" style="border-bottom:3px solid var(--vermilion);color:var(--board-text);">Built during UNTHOUGHT</div>
        <ul class="col-list" style="color:var(--board-text);">
          <li>10-case read-back test before going live</li>
          <li>Voice-note &amp; Hinglish rule extraction</li>
          <li>Unified <span class="font-mono" style="color:var(--saffron-bright);">find_shops</span> search connector</li>
          <li>Short-code confirmations (<span class="font-mono" style="color:var(--saffron-bright);">A1 yes</span>) &amp; dated approval</li>
        </ul>
      </div>
    </div>
  </div>
</div>
<script>
{EASE_JS}
window.__setVideoTime = function(t) {{
  const p1 = easeOutCubic(prog(t, 0.3, 0.7));
  const c1 = document.getElementById('colOld');
  c1.style.opacity = p1;
  c1.style.transform = `translateY(${{20*(1-p1)}}px)`;

  const p2 = easeOutCubic(prog(t, 3.8, 0.75));
  const c2 = document.getElementById('colNew');
  c2.style.opacity = p2;
  c2.style.transform = `translateY(${{20*(1-p2)}}px)`;
}};
</script>
</body></html>
"""
    return HTML_HEAD.format(css=css) + body


def render_card_video(
    page,
    scene_id: str,
    html_content: str,
    duration_s: float,
    active_windows: list[tuple[float, float]] | None = None,
) -> None:
    HTML_DIR.mkdir(parents=True, exist_ok=True)
    CLIPS_DIR.mkdir(parents=True, exist_ok=True)
    PREVIEW_DIR.mkdir(parents=True, exist_ok=True)

    html_path = HTML_DIR / f"{scene_id}.html"
    html_path.write_text(html_content, encoding="utf-8")
    out_mp4 = CLIPS_DIR / f"{scene_id}.mp4"

    page.goto(html_path.as_uri(), wait_until="networkidle")
    page.evaluate("() => document.fonts.ready")
    page.wait_for_timeout(250)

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

    last_png: bytes | None = None
    in_hold = False
    for i in range(total_frames):
        t = i / fps
        if active_windows is None or i == 0 or i == total_frames - 1:
            need_shot = True
        else:
            active_now = any((a - 0.05) <= t <= (b + 0.08) for a, b in active_windows)
            if active_now:
                need_shot = True
                in_hold = False
            elif not in_hold:
                # Capture the settled end-of-transition frame once, then reuse while static
                need_shot = True
                in_hold = True
            else:
                need_shot = False

        if need_shot or last_png is None:
            page.evaluate(f"window.__setVideoTime({t:.4f})")
            last_png = page.screenshot(type="png")
        proc.stdin.write(last_png)

    proc.stdin.close()
    ret = proc.wait()
    if ret != 0:
        raise RuntimeError(f"ffmpeg exited with {ret} for {scene_id}")
    print(f"Rendered {scene_id}: {total_frames} frames ({duration_s:.3f}s) -> {out_mp4}")


def main() -> None:
    meta = json.loads(AUDIO_META.read_text(encoding="utf-8"))
    scenes_meta = meta["scenes"]
    demo_b64 = base64.b64encode((ROOT / "demo" / "shree_salon.png").read_bytes()).decode("ascii")

    s3_state = json.loads((RAW_DIR / "s3_state.json").read_text(encoding="utf-8"))
    readback_data = ((s3_state.get("pipeline") or {}).get("stages") or {}).get("readback") or {}
    items = readback_data.get("items") or []
    n_checked = len(items)
    m_flagged = sum(1 for it in items if it.get("verdict") != "match")
    settled_label = "both settled by the owner" if m_flagged == 2 else "all settled by the owner"

    cards = {
        "S1": (
            build_s1_html(demo_b64, n_checked, m_flagged, settled_label),
            [(0.15, 0.90), (3.30, 4.05), (7.20, 7.85), (10.60, 11.25), (12.60, 13.25), (16.50, 17.25)],
        ),
        "S2": (
            build_s2_html(),
            [(0.20, 0.95), (3.80, 7.30)],
        ),
        "S5": (
            build_s5_html(readback_data),
            [(0.25, 2.95), (11.50, 12.35)],
        ),
        "S6": (
            build_s6_html(),
            [(0.30, 1.05), (3.80, 4.60)],
        ),
    }

    only = set(sys.argv[1:])
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True)
        context = browser.new_context(viewport={"width": 1920, "height": 1080}, device_scale_factor=1)
        page = context.new_page()
        for sid, (html, windows) in cards.items():
            if only and sid not in only:
                continue
            dur = scenes_meta[sid]["scene_duration_s"]
            render_card_video(page, sid, html, dur, active_windows=windows)
        browser.close()


if __name__ == "__main__":
    main()
