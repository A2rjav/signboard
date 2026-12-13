"""Owner-facing Hub FastAPI application (port 8800)."""

from __future__ import annotations

import asyncio
import hmac
import json
import os
import threading
import time
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

import httpx
from fastapi import FastAPI, File, Form, Header, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, StreamingResponse

from signboard import caller_agent, state
from signboard.config import FAVICON_SVG, PROJECT_ROOT, get_settings
from signboard.hub.conversation import ConversationEngine
from signboard.hub.whatsapp import HubEventBus
from signboard.models import ShopSpec, StagingReport

IST = timezone(timedelta(hours=5, minutes=30))


def _default_open_need() -> str:
    now = datetime.now(IST)
    tomorrow = (now + timedelta(days=1)).date()
    if tomorrow.weekday() == 1:
        target = (now + timedelta(days=2)).strftime("%A %d %b")
        return f"Men's haircut near Indiranagar on {target} at 6pm under ₹400"
    return "Men's haircut near Indiranagar tomorrow 6pm under ₹400"


DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Signboard Owner Hub — Live Demo</title>
  <link rel="icon" type="image/svg+xml" href="/favicon.svg" />
  <style>
    :root {
      --bg: #faf5eb;
      --surface: #fffdf8;
      --card: #ffffff;
      --ink: #211815;
      --muted: #6f6259;
      --red: #7a1c2a;
      --red-dark: #58111c;
      --red-soft: #f6e8ea;
      --cream: #fff7e6;
      --brass: #b88422;
      --brass-soft: #f7ecd1;
      --brass-border: #d9b45f;
      --wa-bg: #efe7d8;
      --wa-in: #ffffff;
      --wa-out: #e3f6dc;
      --border: #e3d6c3;
      --pass: #146c43;
      --fail: #b42318;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
      background: var(--bg);
      color: var(--ink);
      line-height: 1.45;
    }
    a { color: var(--red); }
    code {
      background: #f3ebdc;
      padding: 1px 5px;
      border-radius: 5px;
      font-size: 0.85em;
      word-break: break-all;
    }

    .demo-banner {
      background: var(--brass-soft);
      border-bottom: 2px solid var(--brass);
      color: #5c3d06;
      padding: 8px 18px;
      font-size: 0.88rem;
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 10px;
      flex-wrap: wrap;
    }
    .demo-banner strong { color: var(--red-dark); }

    header {
      background: linear-gradient(135deg, var(--red-dark) 0%, var(--red) 100%);
      color: #fff8ec;
      padding: 16px 20px;
      border-bottom: 3px solid var(--brass);
    }
    .header-inner {
      max-width: 1440px;
      margin: 0 auto;
      display: flex;
      justify-content: space-between;
      align-items: flex-start;
      gap: 16px;
      flex-wrap: wrap;
    }
    .brand h1 {
      margin: 0;
      font-size: 1.35rem;
      letter-spacing: 0.01em;
      display: flex;
      align-items: center;
      gap: 8px;
    }
    .pitch {
      margin: 4px 0 10px;
      font-size: 0.94rem;
      color: #fbead0;
      max-width: 720px;
    }
    .proof-badges {
      display: flex;
      flex-wrap: wrap;
      gap: 8px;
      align-items: center;
    }
    .proof-badge {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      padding: 5px 11px;
      border-radius: 999px;
      background: rgba(255, 248, 236, 0.14);
      border: 1px solid var(--brass-border);
      color: #fff7e6;
      text-decoration: none;
      font-size: 0.82rem;
      font-weight: 600;
      transition: background 0.15s ease;
    }
    .proof-badge:hover { background: rgba(255, 248, 236, 0.26); }
    .header-actions {
      display: flex;
      align-items: center;
      gap: 8px;
      flex-wrap: wrap;
    }
    .sse-pill {
      padding: 5px 10px;
      border-radius: 999px;
      background: rgba(0, 0, 0, 0.22);
      color: #fbead0;
      font-size: 0.78rem;
      font-weight: 600;
    }
    .btn-brass {
      background: var(--brass);
      color: #fffdf8;
      border: 1px solid #e7c675;
      border-radius: 8px;
      padding: 7px 12px;
      font-weight: 700;
      font-size: 0.84rem;
      cursor: pointer;
    }
    .btn-brass:hover { background: #9e6f18; }
    .btn-red {
      background: var(--red);
      color: #fffdf8;
      border: 1px solid var(--red-dark);
      border-radius: 8px;
      padding: 9px 14px;
      font-weight: 700;
      font-size: 0.88rem;
      cursor: pointer;
    }
    .btn-red:hover { background: var(--red-dark); }
    .btn-red:disabled, .btn-brass:disabled { opacity: 0.55; cursor: not-allowed; }
    .btn-outline {
      background: var(--surface);
      color: var(--red);
      border: 1px solid var(--brass);
      border-radius: 8px;
      padding: 7px 12px;
      font-weight: 700;
      font-size: 0.84rem;
      cursor: pointer;
    }
    .btn-outline:hover { background: var(--brass-soft); }

    .container {
      max-width: 1440px;
      margin: 0 auto;
      padding: 16px;
    }

    .try-box {
      background: var(--surface);
      border: 2px solid var(--brass-border);
      border-radius: 14px;
      padding: 14px 16px;
      margin-bottom: 16px;
      box-shadow: 0 2px 8px rgba(88, 17, 28, 0.06);
    }
    .try-head {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 10px;
      margin-bottom: 12px;
      flex-wrap: wrap;
    }
    .try-head h2 {
      margin: 0;
      font-size: 1.05rem;
      color: var(--red-dark);
    }
    .try-grid {
      display: grid;
      grid-template-columns: 0.9fr 1.35fr 0.75fr;
      gap: 12px;
    }
    @media (max-width: 980px) { .try-grid { grid-template-columns: 1fr; } }
    .try-step {
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 12px;
      display: flex;
      flex-direction: column;
      gap: 8px;
    }
    .step-label {
      font-size: 0.85rem;
      font-weight: 800;
      color: var(--red);
      text-transform: uppercase;
      letter-spacing: 0.03em;
    }
    .demo-thumb-row {
      display: flex;
      gap: 10px;
      align-items: center;
      flex-wrap: wrap;
    }
    .demo-thumb {
      width: 64px;
      height: 64px;
      object-fit: cover;
      border-radius: 8px;
      border: 1px solid var(--brass-border);
    }
    .caller-controls {
      display: flex;
      gap: 8px;
      flex-wrap: wrap;
    }
    .caller-controls input[type="text"] {
      flex: 1;
      min-width: 180px;
      padding: 8px 10px;
      border: 1px solid var(--border);
      border-radius: 8px;
      font: inherit;
      font-size: 0.88rem;
    }
    .caller-stream {
      background: #1d1614;
      color: #f8efe0;
      border-radius: 10px;
      padding: 10px 12px;
      font-size: 0.81rem;
      max-height: 220px;
      overflow-y: auto;
      display: flex;
      flex-direction: column;
      gap: 6px;
      border: 1px solid #4a352e;
    }
    .c-line { line-height: 1.35; }
    .c-tag {
      display: inline-block;
      padding: 1px 6px;
      border-radius: 4px;
      font-size: 0.72rem;
      font-weight: 700;
      margin-right: 6px;
      background: #4e2b24;
      color: #f7d996;
    }
    .c-tag.ours { background: #146c43; color: #e8fff1; }
    .c-tag.tool { background: #7a1c2a; color: #fff8ec; }
    .c-tag.ok { background: #146c43; color: #fff; }
    .c-tag.err { background: #b42318; color: #fff; }
    .muted-note { font-size: 0.78rem; color: var(--muted); }

    .grid {
      display: grid;
      grid-template-columns: 1fr 1.15fr 0.85fr;
      gap: 16px;
    }
    @media (max-width: 1080px) { .grid { grid-template-columns: 1fr; } }
    .panel {
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 14px;
      display: flex;
      flex-direction: column;
      min-height: 520px;
      overflow: hidden;
    }
    .panel h2 {
      margin: 0;
      padding: 12px 16px;
      font-size: 1rem;
      border-bottom: 1px solid var(--border);
      background: var(--cream);
      color: var(--red-dark);
      display: flex;
      justify-content: space-between;
      align-items: center;
    }
    .chat-log {
      flex: 1;
      padding: 14px;
      background: var(--wa-bg);
      overflow-y: auto;
      display: flex;
      flex-direction: column;
      gap: 8px;
      max-height: 440px;
    }
    .msg {
      max-width: 86%;
      padding: 8px 12px;
      border-radius: 10px;
      white-space: pre-wrap;
      font-size: 0.89rem;
      line-height: 1.38;
      box-shadow: 0 1px 2px rgba(0,0,0,0.06);
      word-break: break-word;
    }
    .msg.in { align-self: flex-end; background: var(--wa-out); border: 1px solid #c4e2b8; }
    .msg.out { align-self: flex-start; background: var(--wa-in); border: 1px solid var(--border); }
    .quick-bar {
      display: flex;
      gap: 6px;
      padding: 8px 12px;
      border-top: 1px solid var(--border);
      background: var(--cream);
      flex-wrap: wrap;
    }
    .quick-btn {
      padding: 7px 12px;
      border-radius: 999px;
      border: 1px solid var(--brass);
      background: #fff;
      color: var(--red-dark);
      font-weight: 700;
      cursor: pointer;
      font-size: 0.82rem;
    }
    .quick-btn.highlight {
      background: var(--red);
      color: #fff;
      border-color: var(--red-dark);
      animation: pulse 1.6s infinite;
    }
    @keyframes pulse {
      0%, 100% { box-shadow: 0 0 0 0 rgba(122, 28, 42, 0.35); }
      50% { box-shadow: 0 0 0 5px rgba(122, 28, 42, 0); }
    }
    .chat-form {
      display: flex;
      gap: 6px;
      padding: 10px;
      border-top: 1px solid var(--border);
      background: #fff;
      flex-wrap: wrap;
    }
    .chat-form input[type="text"] {
      flex: 1;
      min-width: 140px;
      padding: 8px 10px;
      border: 1px solid var(--border);
      border-radius: 8px;
      font: inherit;
    }
    .chat-form button {
      background: var(--red);
      color: #fff;
      border: none;
      border-radius: 8px;
      padding: 8px 14px;
      font-weight: 700;
      cursor: pointer;
    }

    .panel-body { padding: 14px; overflow-y: auto; flex: 1; }
    .stage {
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 10px 12px;
      margin-bottom: 10px;
      font-size: 0.88rem;
      background: #fffefb;
    }
    .stage.staging-card {
      border: 1.5px solid var(--brass-border);
      background: #fffcf5;
    }
    .stage-title { font-weight: 800; margin-bottom: 6px; color: var(--red-dark); }
    .meta-grid {
      display: flex;
      flex-wrap: wrap;
      gap: 6px 12px;
      font-size: 0.82rem;
      margin-bottom: 8px;
      padding: 6px 8px;
      background: var(--cream);
      border-radius: 8px;
    }
    .chk-row { margin: 3px 0; font-size: 0.84rem; }
    .chk-pass { color: var(--pass); font-weight: 600; }
    .chk-fail { color: var(--fail); font-weight: 600; }
    .lists-grid {
      display: grid;
      grid-template-columns: repeat(3, 1fr);
      gap: 8px;
      margin-top: 8px;
      padding-top: 8px;
      border-top: 1px dashed var(--border);
    }
    @media (max-width: 640px) { .lists-grid { grid-template-columns: 1fr; } }
    .list-box {
      background: #fff;
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 6px 8px;
      font-size: 0.8rem;
    }
    .list-box b { display: block; color: var(--red-dark); margin-bottom: 3px; }
    .attempts-timeline {
      margin: 6px 0 8px;
      padding: 7px 10px;
      border-radius: 8px;
      background: #fff8eb;
      border: 1px solid var(--brass-border);
      font-size: 0.82rem;
      line-height: 1.4;
    }
    .attempts-timeline .tl-label { font-weight: 700; color: var(--red-dark); margin-right: 4px; }
    .fallback-banner {
      margin: 6px 0 8px;
      padding: 6px 10px;
      border-radius: 8px;
      background: #fff3cd;
      border: 1px solid #d97706;
      color: #78350f;
      font-size: 0.81rem;
      font-weight: 600;
    }
    .progress-stream {
      border: 1.5px solid var(--brass);
      background: #1d1614;
      color: #f8efe0;
      border-radius: 10px;
      padding: 10px 12px;
      margin-bottom: 10px;
      font-size: 0.81rem;
    }
    .progress-stream .stage-title { color: #f7d996; }
    .progress-step { margin: 2px 0; }
    .booking-card {
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 10px 12px;
      margin-bottom: 10px;
      font-size: 0.89rem;
      background: #fffefb;
    }
    .pill {
      display: inline-block;
      padding: 2px 8px;
      border-radius: 999px;
      font-size: 0.74rem;
      font-weight: 700;
      text-transform: uppercase;
    }
    .pill-pending { background: #fff3cd; color: #664d03; }
    .pill-confirmed { background: #d1e7dd; color: #0f5132; }
    .pill-declined { background: #f8d7da; color: #842029; }
    .shop-links {
      border: 1px solid var(--brass-border);
      background: var(--cream);
      border-radius: 10px;
      padding: 10px 12px;
      margin-bottom: 12px;
      font-size: 0.84rem;
    }
    .shop-links div { margin: 4px 0; }
  </style>
</head>
<body>
  <div class="demo-banner" role="note">
    <span><strong>DEMO</strong> — Fictional shop (<b>SHREE UNISEX SALON</b>) built with Signboard for the Agent Stack 48 hackathon. Not a real business; bookings are demonstration holds.</span>
    <span id="rate-limit-note" class="muted-note">AI caller: 1 run at a time · max 20/hr</span>
  </div>

  <header>
    <div class="header-inner">
      <div class="brand">
        <h1>Signboard Owner Hub</h1>
        <p class="pitch">Turn one WhatsApp photo of a shop's rate card into an isolated booking runtime, verified by Sandcovery, hosted on BoxLite, and discoverable on Wellknown.</p>
        <div class="proof-badges">
          <a id="badge-sandcovery" href="#sandcovery-report" class="proof-badge">Sandcovery staging ✓</a>
          <a id="badge-boxlite" href="#boxlite-proof" class="proof-badge">Live on BoxLite</a>
          <a id="badge-wellknown" href="https://wellknown.network/agents/shree-unisex-salon" target="_blank" rel="noopener" class="proof-badge">Listed on Wellknown ✓ claimed</a>
        </div>
      </div>
      <div class="header-actions">
        <span id="live-badge" class="sse-pill">SSE Connecting...</span>
        <button type="button" id="reset-demo-btn" class="btn-brass" onclick="resetDemo()">Reset demo</button>
      </div>
    </div>
  </header>

  <div class="container">
    <section class="try-box" aria-label="Interactive Judge Try-It Box">
      <div class="try-head">
        <h2>Try the End-to-End Loop Live</h2>
        <span id="try-status" class="muted-note">Seeded demo shop is live and ready for AI bookings.</span>
      </div>
      <div class="try-grid">
        <div class="try-step">
          <div class="step-label">1. Owner sends price list</div>
          <div class="demo-thumb-row">
            <a href="/demo/shree_salon.png" target="_blank" title="Open full demo rate card">
              <img src="/demo/shree_salon.png" alt="Demo rate card" class="demo-thumb" />
            </a>
            <div style="flex:1;min-width:150px">
              <button type="button" id="send-demo-photo-btn" class="btn-red" style="width:100%" onclick="sendDemoPhoto()">Send demo price-list photo</button>
              <div class="muted-note" style="margin-top:4px">Or upload your own image below in the Phone Mirror.</div>
            </div>
          </div>
          <form id="try-upload-form" style="display:flex;gap:6px;align-items:center;flex-wrap:wrap">
            <input id="try-photo-input" type="file" accept="image/*" style="flex:1;min-width:140px;font-size:0.8rem" />
            <button type="submit" class="btn-outline">Upload own</button>
          </form>
        </div>

        <div class="try-step">
          <div class="step-label">2. Ask an AI agent to book</div>
          <div class="caller-controls">
            <input id="caller-need" type="text" value="" placeholder="Men's haircut near Indiranagar..." />
            <button type="button" id="ask-caller-btn" class="btn-red" onclick="askCallerAgent()">Ask an AI agent to book</button>
          </div>
          <div id="caller-stream" class="caller-stream">
            <div class="c-line" style="color:#d6c7b2">Click <b>Ask an AI agent to book</b> to stream Wellknown candidate discovery and live MCP tool calls.</div>
          </div>
        </div>

        <div class="try-step">
          <div class="step-label">3. Owner approves in Mirror</div>
          <div style="font-size:0.86rem">
            When the AI caller requests a slot, the alert lands in the <b>Phone Mirror</b> below (and Twilio WhatsApp if configured).
          </div>
          <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:4px">
            <button type="button" class="quick-btn" onclick="sendQuick('1')">Tap 1 · Confirm</button>
            <button type="button" class="quick-btn" onclick="sendQuick('2')">Tap 2 · Decline</button>
          </div>
          <div class="muted-note">Owner approval releases or confirms the SQLite chair hold and issues a two-party Ed25519 receipt.</div>
        </div>
      </div>
    </section>

    <main class="grid">
      <section class="panel">
        <h2><span>1. Phone Mirror (WhatsApp)</span></h2>
        <div id="chat-log" class="chat-log"></div>
        <div class="quick-bar">
          <button id="quick-1" class="quick-btn" onclick="sendQuick('1')">Reply 1 (Approve/Confirm)</button>
          <button id="quick-2" class="quick-btn" onclick="sendQuick('2')">Reply 2 (Decline)</button>
          <button id="quick-0" class="quick-btn" onclick="sendQuick('0')">Reply 0 (None/Skip)</button>
        </div>
        <form id="mirror-form" class="chat-form">
          <input id="chat-input" type="text" placeholder="Type message, rules, or 2=200..." />
          <input id="photo-input" type="file" accept="image/*" title="Upload price list photo" style="max-width:120px" />
          <button type="submit">Send</button>
        </form>
      </section>

      <section class="panel">
        <h2><span>2. Sandcovery Report &amp; Pipeline</span></h2>
        <div id="pipeline-body" class="panel-body">Waiting for shop photo...</div>
      </section>

      <section class="panel">
        <h2><span>3. Live Bookings &amp; Proof Links</span></h2>
        <div class="panel-body">
          <div id="shop-links" class="shop-links">Loading endpoints...</div>
          <div id="bookings-body">No booking requests yet.</div>
        </div>
      </section>
    </main>
  </div>

  <script>
    const chatLog = document.getElementById('chat-log');
    const pipelineBody = document.getElementById('pipeline-body');
    const bookingsBody = document.getElementById('bookings-body');
    const shopLinksEl = document.getElementById('shop-links');
    const liveBadge = document.getElementById('live-badge');
    const callerStream = document.getElementById('caller-stream');
    const askCallerBtn = document.getElementById('ask-caller-btn');
    const callerNeedInput = document.getElementById('caller-need');
    const badgeSandcovery = document.getElementById('badge-sandcovery');
    const badgeBoxlite = document.getElementById('badge-boxlite');
    const badgeWellknown = document.getElementById('badge-wellknown');
    const tryStatus = document.getElementById('try-status');
    const quick1Btn = document.getElementById('quick-1');

    function computeDefaultNeed() {
      const now = new Date();
      const tom = new Date(now.getTime() + 86400000);
      // Tuesday is weekday 2 in JS Date.getDay() (0=Sun,1=Mon,2=Tue)
      if (tom.getDay() === 2) {
        const wed = new Date(now.getTime() + 2 * 86400000);
        const label = wed.toLocaleDateString('en-US', { weekday: 'long', month: 'short', day: 'numeric' });
        return `Men's haircut near Indiranagar on ${label} at 6pm under ₹400`;
      }
      return "Men's haircut near Indiranagar tomorrow 6pm under ₹400";
    }
    callerNeedInput.value = computeDefaultNeed();

    function esc(s) {
      return String(s ?? '').replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
    }

    function renderMessages(list) {
      chatLog.innerHTML = list.map(m =>
        `<div class="msg ${m.direction === 'in' ? 'in' : 'out'}">${esc(m.text)}</div>`
      ).join('');
      chatLog.scrollTop = chatLog.scrollHeight;
    }

    function renderListBox(title, items) {
      const arr = Array.isArray(items) ? items : [];
      if (!arr.length) {
        return `<div class="list-box"><b>${esc(title)} (0)</b><span class="muted-note">None</span></div>`;
      }
      const lis = arr.map(x => `<div>• ${esc(x)}</div>`).join('');
      return `<div class="list-box"><b>${esc(title)} (${arr.length})</b>${lis}</div>`;
    }

    function formatAttemptsTimeline(s) {
      const attempts = Array.isArray(s.attempts) ? s.attempts : [];
      if (!attempts.length) {
        const total = (s.checks || []).length || 7;
        const passed = (s.checks || []).filter(c => c.passed).length;
        return `Attempt 1: ${passed}/${total} ${passed === total ? '✓' : '✗'}`;
      }
      const parts = attempts.map((a, idx) => {
        const num = a.attempt ?? (idx + 1);
        const total = a.checks_total ?? ((s.checks || []).length || 7);
        const fList = Array.isArray(a.failures) ? a.failures : [];
        const passedCnt = a.checks_passed ?? (a.passed ? total : Math.max(0, total - fList.length));
        if (a.passed) {
          const fb = a.fallback_reason ? ` (fallback: local)` : '';
          return `Attempt ${num}: ${passedCnt}/${total} ✓${fb}`;
        }
        const fCount = fList.length || 1;
        const shortErr = fList[0] ? String(fList[0]).slice(0, 70) : 'check failed';
        let txt = `Attempt ${num}: ${fCount} failure${fCount === 1 ? '' : 's'} (${shortErr})`;
        const nextAttempt = attempts[idx + 1];
        if (nextAttempt && (nextAttempt.regenerated || nextAttempt.rules_file)) {
          txt += ', rules regenerated';
        }
        return txt;
      });
      return parts.join(' → ');
    }

    function renderPipeline(p) {
      const stages = p.stages || {};
      const order = [
        ['staging_progress', 'Live Staging Progress'],
        ['staging', 'Sandcovery Staging Contract Suite'],
        ['boxlite', 'Deploy Runtime (BoxLite)'],
        ['promoted', 'Promoted Runtime'],
        ['wellknown', 'Register (Wellknown)'],
        ['extract', 'Extract Rate Card'],
        ['owner_check', 'Owner Approval'],
        ['rules_generated', 'Generate Rules'],
      ];
      let html = '';
      for (const [key, label] of order) {
        const s = stages[key];
        if (!s) continue;
        if (key === 'staging_progress') {
          if (s.status !== 'running' && stages.staging) continue;
          const evts = (s.events || []).map(e =>
            `<div class="progress-step">• <code>${esc(e.step || 'step')}</code> ${esc(e.message || '')}</div>`
          ).join('');
          html += `
            <div class="progress-stream">
              <div class="stage-title">${esc(label)} · ${esc(s.status || 'running')}</div>
              ${evts || '<div>Starting staging...</div>'}
            </div>`;
        } else if (key === 'staging') {
          const checks = (s.checks || []).map(c =>
            `<div class="chk-row ${c.passed ? 'chk-pass' : 'chk-fail'}">${c.passed ? '✓' : '✗'} <b>${esc(c.name)}</b> — ${esc(c.detail)}</div>`
          ).join('');
          const routeStr = s.route ? [s.route.strategy, s.route.slug].filter(Boolean).join(' · ') : 'local';
          const estData = s.estimate && s.estimate.data && s.estimate.data[0];
          let estStr = '';
          if (estData) {
            const hr = estData.hourly_micro_usd ?? estData.price_micros;
            const ttl = estData.ttl_micro_usd;
            estStr = `${estData.provider || ''} ${hr != null ? hr + ' µ$/hr' : ''}${ttl != null ? ' (' + ttl + ' µ$/run)' : ''}`.trim();
          } else if (s.estimate) {
            estStr = JSON.stringify(s.estimate);
          }
          const attemptsList = s.attempts || [];
          const sbAttempts = attemptsList.flatMap(a => a.sandbox_attempts || []);
          const attemptsStr = `${attemptsList.length || 1}` + (sbAttempts.length ? ` (sandbox attempts: ${sbAttempts.length})` : '');
          const timelineStr = formatAttemptsTimeline(s);
          const hasFailure = attemptsList.some(a => !a.passed);
          const gapCount = (s.demand_gaps || []).length;
          const qCount = (s.owner_questions || []).length;
          const summarySuffix = !hasFailure
            ? ` · ${gapCount} demand gap${gapCount === 1 ? '' : 's'}, ${qCount} owner question${qCount === 1 ? '' : 's'}`
            : '';
          const fbBanner = s.fallback_reason
            ? `<div class="fallback-banner">fallback: local (${esc(s.fallback_reason)})</div>`
            : '';
          const listsHtml = `
            <div class="lists-grid">
              ${renderListBox('Failures', s.failures)}
              ${renderListBox('Owner questions', s.owner_questions)}
              ${renderListBox('Demand gaps', s.demand_gaps)}
            </div>`;
          html += `
            <div id="sandcovery-report" class="stage staging-card">
              <div class="stage-title">${esc(label)} · ${esc(s.provider)}</div>
              ${fbBanner}
              <div class="meta-grid">
                <span><b>Provider:</b> <code>${esc(s.provider)}</code></span>
                <span><b>Route:</b> <code>${esc(routeStr)}</code></span>
                ${estStr ? `<span><b>Estimate:</b> <code>${esc(estStr)}</code></span>` : ''}
                <span><b>Attempts:</b> <code>${esc(attemptsStr)}</code></span>
                <span><b>Duration:</b> <code>${esc(s.duration_s ?? 0)}s</code></span>
              </div>
              <div class="attempts-timeline"><span class="tl-label">History:</span> ${esc(timelineStr)}${esc(summarySuffix)}</div>
              <div>${checks}</div>
              ${listsHtml}
            </div>`;
        } else if (key === 'boxlite') {
          if (s.status === 'error') {
            html += `<div id="boxlite-proof" class="stage"><div class="stage-title">${label}</div><div class="chk-fail">✗ ${esc(s.error)}</div></div>`;
          } else {
            html += `<div id="boxlite-proof" class="stage"><div class="stage-title">${label}</div><div>Box ID: <code>${esc(s.box_id)}</code> · auto_stop: <code>${esc(s.auto_stop)}</code></div><div>Public URL: <a href="${esc(s.public_url)}" target="_blank" rel="noopener">${esc(s.public_url)}</a></div></div>`;
          }
        } else if (key === 'promoted') {
          html += `<div class="stage"><div class="stage-title">${label}</div><div>Booking Page: <a href="${esc(s.live_url)}" target="_blank" rel="noopener">${esc(s.live_url)}</a></div><div>MCP: <code>${esc(s.mcp_url)}</code></div></div>`;
        } else if (key === 'wellknown') {
          if (s.ok === false || s.status === 'error') {
            html += `<div class="stage"><div class="stage-title">${label}</div><div class="chk-fail">✗ ${esc(s.error || 'Wellknown registration failed')}</div></div>`;
          } else {
            const handle = s.handle || 'shree-unisex-salon';
            const idLabel = [s.handle, s.agent_id].filter(Boolean).join(' / ');
            html += `<div class="stage"><div class="stage-title">${label}</div><div>Agent: <code>${esc(idLabel)}</code> · status: <code>${esc(s.status)}</code> · claimVerified: <span class="${s.claimVerified ? 'chk-pass' : 'chk-fail'}">${s.claimVerified ? '✓ true' : '✗ false'}</span></div><div>Profile: <a href="https://wellknown.network/agents/${esc(handle)}" target="_blank" rel="noopener">wellknown.network/agents/${esc(handle)}</a></div></div>`;
          }
        } else {
          html += `<div class="stage"><div class="stage-title">${label}</div><div><code>${esc(JSON.stringify(s))}</code></div></div>`;
        }
      }
      pipelineBody.innerHTML = html || 'Waiting for shop photo...';
    }

    function renderBookings(list) {
      const hasPending = list.some(b => b.status === 'pending');
      quick1Btn.classList.toggle('highlight', hasPending);
      if (!list.length) {
        bookingsBody.innerHTML = '<div class="muted-note">No booking requests yet. Click "Ask an AI agent to book" above to test!</div>';
        return;
      }
      bookingsBody.innerHTML = list.map(b => `
        <div class="booking-card">
          <div><b>${esc(b.customer_name)}</b> <span class="pill pill-${esc(b.status)}">${esc(b.status)}</span></div>
          <div>${esc(b.service_id)}${b.variant ? ' (' + esc(b.variant) + ')' : ''} · ₹${esc(b.quote_inr)}</div>
          <div class="muted-note">${esc(b.start)} · via ${esc(b.agent_name || b.channel)} · <code>${esc(b.id)}</code></div>
        </div>
      `).join('');
    }

    function renderHeaderProofs(data) {
      const stages = (data.pipeline && data.pipeline.stages) || {};
      const stg = stages.staging;
      if (stg && stg.provider) {
        badgeSandcovery.textContent = `Sandcovery staging ✓ (${stg.provider}, ${stg.duration_s ?? 0}s)`;
      }
      const promoted = stages.promoted || {};
      const bx = stages.boxlite || {};
      const liveUrl = promoted.live_url || (bx.public_url ? `${bx.public_url}/s/shree-unisex-salon` : '');
      if (liveUrl) {
        badgeBoxlite.href = liveUrl;
        badgeBoxlite.target = '_blank';
        badgeBoxlite.rel = 'noopener';
        badgeBoxlite.textContent = 'Live on BoxLite ✓';
      }
      const wk = stages.wellknown || {};
      if (wk.handle || wk.agent_id) {
        const handle = wk.handle || 'shree-unisex-salon';
        badgeWellknown.href = `https://wellknown.network/agents/${handle}`;
        badgeWellknown.textContent = `Listed on Wellknown ${wk.claimVerified ? '✓ claimed' : ''}`.trim();
      }

      if (promoted.live_url) {
        shopLinksEl.innerHTML = `
          <div><b>Customer Page:</b> <a href="${esc(promoted.live_url)}" target="_blank" rel="noopener">${esc(promoted.live_url)}</a></div>
          <div><b>MCP Endpoint:</b> <code>${esc(promoted.mcp_url)}</code></div>
          <div><b>Agent Card:</b> <a href="${esc(promoted.live_url)}/.well-known/agent-card.json" target="_blank" rel="noopener">agent-card.json</a> · <a href="${esc(promoted.live_url)}/llms.txt" target="_blank" rel="noopener">llms.txt</a></div>
        `;
      } else {
        shopLinksEl.innerHTML = '<span class="muted-note">No shop promoted yet.</span>';
      }
    }

    function formatCallerEvent(evt) {
      if (!evt || !evt.type) return '';
      if (evt.type === 'wellknown_start') {
        return `<div class="c-line"><span class="c-tag">WELLKNOWN</span>Searching Wellknown for: <code>${esc(evt.need)}</code></div>`;
      }
      if (evt.type === 'wellknown_candidates') {
        const rows = (evt.candidates || []).map(c =>
          `<div style="margin-left:10px">• [${esc(c.source)}] <b>${esc(c.handle || c.id)}</b> (${esc(c.id)}) status=<code>${esc(c.status)}</code> ${c.ours ? '<span class="c-tag ours">OURS</span>' : ''}</div>`
        ).join('');
        return `<div class="c-line"><span class="c-tag">CANDIDATES</span>Discovered ${(evt.candidates || []).length} candidate(s), selected <code>${esc(evt.selected_mcp_url)}</code>${rows}</div>`;
      }
      if (evt.type === 'mcp_connected') {
        return `<div class="c-line"><span class="c-tag">MCP</span>Handshake OK (<code>${esc(evt.protocol)}</code>) · tools: <code>${esc((evt.tools || []).join(', '))}</code></div>`;
      }
      if (evt.type === 'tool_call') {
        return `<div class="c-line"><span class="c-tag tool">CALL</span><code>${esc(evt.name)}(${esc(JSON.stringify(evt.args || {}))})</code></div>`;
      }
      if (evt.type === 'tool_result') {
        const txt = JSON.stringify(evt.result || {});
        const shortTxt = txt.length > 260 ? txt.slice(0, 260) + '…' : txt;
        return `<div class="c-line"><span class="c-tag">RESULT</span><code>${esc(evt.name)}</code> → <code>${esc(shortTxt)}</code></div>`;
      }
      if (evt.type === 'booking_pending') {
        return `<div class="c-line"><span class="c-tag">HOLD</span>Booking <code>${esc(evt.booking_id)}</code> held at ₹${esc(evt.quote_inr)} (status: <code>${esc(evt.status)}</code>). <b>Tap 1 in Phone Mirror to confirm!</b></div>`;
      }
      if (evt.type === 'booking_decided') {
        return `<div class="c-line"><span class="c-tag ok">DECIDED</span>Booking <code>${esc(evt.booking_id)}</code> is now <b>${esc(evt.status)}</b> (₹${esc(evt.quote_inr)}).</div>`;
      }
      if (evt.type === 'receipt') {
        const r = evt.receipt || {};
        const lv = r.localVerified || {};
        const wkId = r.wellknownSubmit && r.wellknownSubmit.id ? ` · Wellknown receipt ${r.wellknownSubmit.id}` : '';
        return `<div class="c-line"><span class="c-tag ok">RECEIPT</span>Ed25519 hash <code>${esc((r.hash || '').slice(0, 16))}…</code> · requester=${lv.requester} provider=${lv.provider}${esc(wkId)}</div>`;
      }
      if (evt.type === 'error') {
        return `<div class="c-line"><span class="c-tag err">ERROR</span>${esc(evt.detail || 'Caller run failed')}</div>`;
      }
      return '';
    }

    function renderCallerLog(list) {
      if (!list || !list.length) return;
      callerStream.innerHTML = list.map(formatCallerEvent).filter(Boolean).join('');
      callerStream.scrollTop = callerStream.scrollHeight;
    }

    async function refreshState() {
      const r = await fetch('/api/state');
      const data = await r.json();
      renderMessages(data.mirror_log || []);
      renderPipeline(data.pipeline || {});
      renderBookings(data.bookings || []);
      renderHeaderProofs(data);
      if (data.caller_log && data.caller_log.length) {
        renderCallerLog(data.caller_log);
      }
      askCallerBtn.disabled = Boolean(data.caller_running);
    }

    async function sendQuick(val) {
      const fd = new FormData();
      fd.append('text', val);
      await fetch('/api/mirror/send', { method: 'POST', body: fd });
      refreshState();
    }

    async function sendDemoPhoto() {
      const btn = document.getElementById('send-demo-photo-btn');
      btn.disabled = true;
      tryStatus.textContent = 'Sending demo price-list photo & extracting services...';
      try {
        const r = await fetch('/api/demo/send-photo', { method: 'POST' });
        if (!r.ok) {
          const err = await r.json().catch(() => ({}));
          throw new Error(err.detail || 'Failed to send demo photo');
        }
        tryStatus.textContent = 'Demo photo read! Reply 1 in the Phone Mirror to approve.';
        await refreshState();
      } catch (e) {
        tryStatus.textContent = e.message;
      } finally {
        btn.disabled = false;
      }
    }

    async function askCallerAgent() {
      askCallerBtn.disabled = true;
      callerStream.innerHTML = '<div class="c-line"><span class="c-tag">START</span>Launching server-side AI caller agent...</div>';
      tryStatus.textContent = 'AI caller agent running — watch Wellknown discovery & MCP tool calls stream...';
      try {
        const resp = await fetch('/api/demo/ask-caller', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ need: callerNeedInput.value }),
        });
        if (!resp.ok) {
          const err = await resp.json().catch(() => ({}));
          callerStream.innerHTML += `<div class="c-line"><span class="c-tag err">${resp.status}</span>${esc(err.detail || resp.statusText)}</div>`;
          tryStatus.textContent = err.detail || 'Caller request rejected';
          return;
        }
        const reader = resp.body.getReader();
        const decoder = new TextDecoder();
        let buffer = '';
        while (true) {
          const { value, done } = await reader.read();
          if (done) break;
          buffer += decoder.decode(value, { stream: true });
          const parts = buffer.split('\\n\\n');
          buffer = parts.pop() || '';
          for (const part of parts) {
            const line = part.split('\\n').find(l => l.startsWith('data: '));
            if (!line) continue;
            try {
              const evt = JSON.parse(line.slice(6));
              const html = formatCallerEvent(evt);
              if (html) {
                callerStream.innerHTML += html;
                callerStream.scrollTop = callerStream.scrollHeight;
              }
              if (evt.type === 'booking_pending') {
                tryStatus.textContent = 'Pending booking arrived! Tap 1 in the Phone Mirror to confirm.';
              } else if (evt.type === 'booking_decided') {
                tryStatus.textContent = `Booking ${evt.status}!`;
              }
            } catch (_) {}
          }
        }
        await refreshState();
      } catch (e) {
        callerStream.innerHTML += `<div class="c-line"><span class="c-tag err">ERR</span>${esc(e.message)}</div>`;
      } finally {
        askCallerBtn.disabled = false;
      }
    }

    async function resetDemo() {
      const token = window.prompt('Enter admin token to reset the demo shop:');
      if (!token) return;
      tryStatus.textContent = 'Resetting demo shop...';
      const resp = await fetch('/api/demo/reset', {
        method: 'POST',
        headers: { 'X-Admin-Token': token },
      });
      if (!resp.ok) {
        const err = await resp.json().catch(() => ({}));
        window.alert(err.detail || `Reset failed (${resp.status})`);
        tryStatus.textContent = 'Demo reset unauthorized or failed.';
        return;
      }
      callerStream.innerHTML = '<div class="c-line" style="color:#d6c7b2">Demo reset. Click <b>Ask an AI agent to book</b> to run again.</div>';
      tryStatus.textContent = 'Demo shop restored to seeded state.';
      await refreshState();
    }

    document.getElementById('try-upload-form').addEventListener('submit', async (e) => {
      e.preventDefault();
      const photo = document.getElementById('try-photo-input');
      if (!photo.files.length) return;
      const fd = new FormData();
      fd.append('text', '');
      fd.append('file', photo.files[0]);
      photo.value = '';
      tryStatus.textContent = 'Uploading custom price-list photo...';
      await fetch('/api/mirror/send', { method: 'POST', body: fd });
      await refreshState();
    });

    document.getElementById('mirror-form').addEventListener('submit', async (e) => {
      e.preventDefault();
      const input = document.getElementById('chat-input');
      const photo = document.getElementById('photo-input');
      const fd = new FormData();
      fd.append('text', input.value);
      if (photo.files.length > 0) {
        fd.append('file', photo.files[0]);
      }
      input.value = '';
      photo.value = '';
      await fetch('/api/mirror/send', { method: 'POST', body: fd });
      await refreshState();
    });

    const es = new EventSource('/api/events');
    es.onopen = () => { liveBadge.textContent = 'Live SSE'; };
    es.onerror = () => { liveBadge.textContent = 'SSE Reconnecting...'; };
    es.onmessage = () => { refreshState(); };
    refreshState();
  </script>
</body>
</html>
"""


def _validate_twilio_request(request: Request, form_items: list[tuple[str, str]], auth_token: str) -> bool:
    """Validate Twilio webhook signature tolerantly behind HTTPS reverse proxies."""
    from twilio.request_validator import RequestValidator

    signature = request.headers.get("X-Twilio-Signature") or request.headers.get("x-twilio-signature") or ""
    if not signature:
        return False

    path_qs = request.url.path + (f"?{request.url.query}" if request.url.query else "")
    candidates: list[str] = []

    hub_public = (
        os.environ.get("HUB_PUBLIC_URL")
        or state.load_state().get("HUB_PUBLIC_URL")
        or os.environ.get("HUB_URL")
        or ""
    ).strip().rstrip("/")
    if hub_public:
        candidates.append(f"{hub_public}{path_qs}")

    x_proto = request.headers.get("X-Forwarded-Proto", "").split(",")[0].strip()
    x_host = (request.headers.get("X-Forwarded-Host") or request.headers.get("Host") or "").split(",")[0].strip()
    if x_host:
        candidates.append(f"{x_proto or 'https'}://{x_host}{path_qs}")
        candidates.append(f"https://{x_host}{path_qs}")

    candidates.append(str(request.url))

    # Deduplicate preserving order
    unique_urls: list[str] = []
    for u in candidates:
        if u and u not in unique_urls:
            unique_urls.append(u)

    validator = RequestValidator(auth_token)
    params_dict = {k: v for k, v in form_items}
    return any(validator.validate(url, params_dict, signature) for url in unique_urls)


def create_hub_app(
    runtime_url: str | None = None,
    runtime_token: str | None = None,
    staging_fn: Callable[[ShopSpec, str], StagingReport] | None = None,
) -> FastAPI:
    """Create the Signboard Hub FastAPI application."""
    bus = HubEventBus()
    engine = ConversationEngine(
        bus=bus,
        runtime_url=runtime_url,
        runtime_token=runtime_token,
        staging_fn=staging_fn,
    )

    caller_lock = threading.Lock()
    caller_rate_lock = threading.Lock()
    caller_timestamps: deque[float] = deque()
    CALLER_MAX_PER_HOUR = 20

    should_seed = (
        os.environ.get("SIGNBOARD_SEED_DEMO", "").strip() == "1"
        or state.staging_report_path("shree-unisex-salon").is_file()
    )
    if should_seed:
        try:
            engine.seed_demo_shop()
        except Exception:
            pass

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        stop_event = asyncio.Event()

        async def _poll_loop() -> None:
            while not stop_event.is_set():
                try:
                    await asyncio.to_thread(engine.poll_pending_bookings_once)
                except Exception:
                    pass
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=2.0)
                except asyncio.TimeoutError:
                    pass

        task = asyncio.create_task(_poll_loop())
        try:
            yield
        finally:
            stop_event.set()
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    app = FastAPI(title="Signboard Owner Hub", version="0.1.0", lifespan=lifespan)
    app.state.bus = bus
    app.state.engine = engine
    app.state.caller_lock = caller_lock
    app.state.caller_timestamps = caller_timestamps

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/health")
    def api_health() -> dict[str, Any]:
        st_data = state.load_state()
        snap = bus.snapshot()
        stages = (snap.get("pipeline") or {}).get("stages") or {}
        stg = stages.get("staging") or {}
        persisted = state.load_staging_report("shree-unisex-salon")

        staging_mode = os.environ.get("STAGING", "local").strip().lower()
        staging_provider = stg.get("provider") or (persisted.provider if persisted else staging_mode)
        staging_duration_s = stg.get("duration_s") or (persisted.duration_s if persisted else None)
        staging_fallback_reason = stg.get("fallback_reason") or (persisted.fallback_reason if persisted else None)

        rt_url = (
            os.environ.get("RUNTIME_PUBLIC_URL")
            or st_data.get("RUNTIME_PUBLIC_URL")
            or engine._rt_url()
        ).strip().rstrip("/")
        hub_pub = (
            os.environ.get("HUB_PUBLIC_URL")
            or st_data.get("HUB_PUBLIC_URL")
            or os.environ.get("HUB_URL")
            or get_settings().hub_url
        ).strip().rstrip("/")

        wk_shops = (st_data.get("wellknown") or {}).get("shops") or {}
        wk_demo = wk_shops.get("shree-unisex-salon")
        if not isinstance(wk_demo, dict) and wk_shops:
            first_val = next(iter(wk_shops.values()))
            wk_demo = first_val if isinstance(first_val, dict) else {}
        wk_stage = stages.get("wellknown") or {}
        agent_id = (wk_demo or {}).get("agent_id") or wk_stage.get("agent_id")
        handle = (wk_demo or {}).get("handle") or wk_stage.get("handle") or ("shree-unisex-salon" if agent_id else None)
        wk_status = (wk_demo or {}).get("status") or wk_stage.get("status")
        claim_verified = bool((wk_demo or {}).get("claimVerified") or wk_stage.get("claimVerified"))

        boxlite_meta = st_data.get("boxlite") or {}
        sid = os.environ.get("TWILIO_ACCOUNT_SID", "").strip()
        tok = os.environ.get("TWILIO_AUTH_TOKEN", "").strip()
        from_num = os.environ.get("TWILIO_WHATSAPP_FROM", "").strip()
        gem_key = (os.environ.get("GEMINI_API_KEY") or get_settings().gemini_api_key).strip()

        return {
            "status": "ok",
            "deploy_mode": os.environ.get("DEPLOY", "local").strip().lower(),
            "staging_mode": staging_mode,
            "staging_provider": staging_provider,
            "staging_duration_s": staging_duration_s,
            "staging_fallback_reason": staging_fallback_reason,
            "runtime_url": rt_url,
            "hub_url": hub_pub,
            "wellknown": {
                "agent_id": agent_id,
                "handle": handle,
                "status": wk_status,
                "claim_verified": claim_verified,
                "url": f"https://wellknown.network/agents/{handle}" if handle else None,
            },
            "boxlite": {
                "runtime_box_id": boxlite_meta.get("runtime_box_id"),
                "hub_box_id": boxlite_meta.get("hub_box_id"),
                "auto_stop": boxlite_meta.get("auto_stop", 0),
            },
            "twilio_configured": bool(sid and tok and from_num),
            "gemini_configured": bool(gem_key),
        }

    @app.get("/", response_class=HTMLResponse)
    def dashboard() -> HTMLResponse:
        return HTMLResponse(DASHBOARD_HTML)

    @app.get("/favicon.svg")
    @app.get("/favicon.ico")
    def favicon() -> Response:
        return Response(content=FAVICON_SVG, media_type="image/svg+xml")

    @app.get("/demo/shree_salon.png")
    def demo_price_list_image() -> FileResponse:
        png = PROJECT_ROOT / "demo" / "shree_salon.png"
        if not png.is_file():
            raise HTTPException(status_code=404, detail="Demo price list image not found")
        return FileResponse(png, media_type="image/png")

    @app.get("/api/state")
    def api_state() -> dict[str, Any]:
        return bus.snapshot()

    @app.get("/api/events")
    async def api_events(request: Request) -> StreamingResponse:
        _, queue = bus.subscribe()

        async def event_stream():
            try:
                yield 'data: {"type":"connected"}\n\n'
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        item = await asyncio.wait_for(queue.get(), timeout=15.0)
                        yield f"data: {json.dumps(item, ensure_ascii=False)}\n\n"
                    except asyncio.TimeoutError:
                        yield ": keepalive\n\n"
            finally:
                bus.unsubscribe((asyncio.get_running_loop(), queue))

        return StreamingResponse(event_stream(), media_type="text/event-stream")

    @app.post("/api/mirror/send")
    async def mirror_send(
        owner_id: str = Form("demo-owner"),
        text: str = Form(""),
        is_demo: bool = Form(False),
        shop_slug: str = Form(""),
        file: UploadFile | None = File(default=None),
    ) -> dict[str, Any]:
        image_bytes: bytes | None = None
        media_label: str | None = None
        if file is not None and file.filename:
            image_bytes = await file.read()
            media_label = file.filename
        result = await asyncio.to_thread(
            engine.handle_message,
            owner_id=owner_id,
            text=text,
            image_bytes=image_bytes,
            media_label=media_label,
            is_demo=is_demo,
            slug_override=shop_slug.strip() or None,
        )
        return {"ok": True, **result}

    @app.post("/api/demo/send-photo")
    def demo_send_photo(owner_id: str = "demo-owner") -> dict[str, Any]:
        png = PROJECT_ROOT / "demo" / "shree_salon.png"
        if not png.is_file():
            raise HTTPException(status_code=404, detail="Demo price list image missing")
        result = engine.handle_message(
            owner_id=owner_id,
            text="",
            image_bytes=png.read_bytes(),
            media_label="shree_salon.png",
            is_demo=True,
        )
        return {"ok": True, **result}

    @app.post("/api/demo/ask-caller")
    async def demo_ask_caller(request: Request) -> StreamingResponse:
        body: dict[str, Any] = {}
        try:
            raw = await request.body()
            if raw:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    body = parsed
        except Exception:
            body = {}

        need = str(body.get("need") or "").strip() or _default_open_need()
        customer_name = str(body.get("customer_name") or "Rohan").strip() or "Rohan"
        agent_name = str(body.get("agent_name") or "SignboardCaller").strip() or "SignboardCaller"
        explicit_mcp = str(body.get("mcp_url") or "").strip() or None

        now_ts = time.monotonic()
        with caller_rate_lock:
            while caller_timestamps and (now_ts - caller_timestamps[0]) >= 3600.0:
                caller_timestamps.popleft()
            if len(caller_timestamps) >= CALLER_MAX_PER_HOUR:
                retry_after = int(max(1.0, 3600.0 - (now_ts - caller_timestamps[0])))
                raise HTTPException(
                    status_code=429,
                    detail="Rate limit exceeded: maximum 20 AI caller runs per hour.",
                    headers={"Retry-After": str(retry_after)},
                )
            if not caller_lock.acquire(blocking=False):
                raise HTTPException(
                    status_code=429,
                    detail="An AI caller run is already in progress. Please wait for it to finish.",
                )
            caller_timestamps.append(now_ts)

        # Determine whether Wellknown filters exist or fall back to promoted runtime MCP URL
        handles, agent_ids, _ = state.get_wellknown_filters()
        use_wellknown = explicit_mcp is None and bool(handles or agent_ids)
        if not use_wellknown and explicit_mcp is None:
            promoted_mcp = ((bus.snapshot().get("pipeline") or {}).get("stages") or {}).get("promoted", {}).get("mcp_url")
            explicit_mcp = promoted_mcp or f"{engine._rt_url()}/s/shree-unisex-salon/mcp"

        loop = asyncio.get_running_loop()
        q: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        bus.clear_caller_log()
        bus.set_caller_running(True)

        def _on_evt(evt: dict[str, Any]) -> None:
            bus.append_caller_step(evt)
            try:
                loop.call_soon_threadsafe(q.put_nowait, evt)
            except Exception:
                pass

        def _worker() -> None:
            try:
                caller_agent.run_caller(
                    need=need,
                    mcp_url=explicit_mcp,
                    use_wellknown=use_wellknown,
                    receipt=True,
                    customer_name=customer_name,
                    agent_name=agent_name,
                    poll_interval_s=1.5,
                    max_wait_s=90.0,
                    event_cb=_on_evt,
                    use_cache=False,
                )
            except Exception as exc:
                _on_evt({"type": "error", "detail": str(exc)})
            finally:
                bus.set_caller_running(False)
                caller_lock.release()
                try:
                    loop.call_soon_threadsafe(q.put_nowait, None)
                except Exception:
                    pass

        threading.Thread(target=_worker, daemon=True).start()

        async def _stream():
            while True:
                item = await q.get()
                if item is None:
                    break
                yield f"data: {json.dumps(item, ensure_ascii=False)}\n\n"

        return StreamingResponse(_stream(), media_type="text/event-stream")

    def _verify_admin_token(
        x_admin_token: str | None,
        x_runtime_token: str | None,
        authorization: str | None,
    ) -> None:
        expected = (
            os.environ.get("ADMIN_TOKEN")
            or os.environ.get("RUNTIME_TOKEN")
            or get_settings().runtime_token
        ).strip()
        provided = (x_admin_token or x_runtime_token or "").strip()
        if not provided and authorization and authorization.lower().startswith("bearer "):
            provided = authorization[7:].strip()
        if not provided or not expected or not hmac.compare_digest(provided, expected):
            raise HTTPException(status_code=401, detail="Invalid or missing admin token")

    @app.post("/api/demo/reset")
    def demo_reset(
        x_admin_token: str | None = Header(default=None),
        x_runtime_token: str | None = Header(default=None),
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _verify_admin_token(x_admin_token, x_runtime_token, authorization)
        return engine.reset_demo_shop(sync_runtime=True)

    @app.delete("/api/shops/{slug}")
    def delete_shop(
        slug: str,
        x_admin_token: str | None = Header(default=None),
        x_runtime_token: str | None = Header(default=None),
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _verify_admin_token(x_admin_token, x_runtime_token, authorization)
        return engine.delete_shop(slug, sync_runtime=True)

    @app.post("/twilio/whatsapp", response_class=PlainTextResponse)
    async def twilio_whatsapp(request: Request) -> PlainTextResponse:
        form = await request.form()
        form_items = [(k, str(v)) for k, v in form.multi_items()]
        auth_token = os.environ.get("TWILIO_AUTH_TOKEN", "").strip()
        if auth_token:
            if not _validate_twilio_request(request, form_items, auth_token):
                raise HTTPException(status_code=403, detail="Invalid Twilio signature")

        from_num = str(form.get("From") or "").strip()
        if not from_num:
            raise HTTPException(status_code=422, detail="Missing From field")
        body = str(form.get("Body") or "")
        num_media_raw = str(form.get("NumMedia") or "0").strip()
        num_media = int(num_media_raw) if num_media_raw.isdigit() else 0
        media_url0 = str(form.get("MediaUrl0") or "").strip() or None

        image_bytes: bytes | None = None
        if num_media > 0 and media_url0:
            sid = os.environ.get("TWILIO_ACCOUNT_SID", "").strip()
            auth = (sid, auth_token) if (sid and auth_token) else None
            async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
                resp = await client.get(media_url0, auth=auth)
                resp.raise_for_status()
                image_bytes = resp.content
        await asyncio.to_thread(
            engine.handle_message,
            owner_id=from_num,
            text=body,
            image_bytes=image_bytes,
            media_label=media_url0,
        )
        return PlainTextResponse("", status_code=200)

    @app.post("/api/runtime-event")
    def runtime_event(
        payload: dict[str, Any],
        x_runtime_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        expected = runtime_token or os.environ.get("RUNTIME_TOKEN") or get_settings().runtime_token
        if x_runtime_token != expected:
            raise HTTPException(status_code=401, detail="Invalid or missing runtime token")

        evt_type = payload.get("type")
        if evt_type == "booking_requested":
            booking = payload.get("booking") or {}
            notified_owner = engine.notify_booking_requested(booking)
            return {"ok": True, "notified": notified_owner}

        return {"ok": True, "ignored": evt_type}

    return app


app = create_hub_app()
