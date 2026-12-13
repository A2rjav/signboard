"""Owner-facing Hub FastAPI application (port 8800)."""

from __future__ import annotations

import asyncio
import json
import os
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import httpx
from fastapi import FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, PlainTextResponse, StreamingResponse

from signboard.config import get_settings
from signboard.hub.conversation import ConversationEngine
from signboard.hub.whatsapp import HubEventBus
from signboard.models import ShopSpec, StagingReport

DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Signboard Hub — Owner Dashboard</title>
  <style>
    :root {
      --bg: #f3f1ec;
      --card: #ffffff;
      --ink: #1e1b18;
      --muted: #6c655e;
      --accent: #075e54;
      --accent-2: #128c7e;
      --wa-bg: #efeae2;
      --wa-in: #ffffff;
      --wa-out: #d9fdd3;
      --border: #ddd6cc;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
      background: var(--bg);
      color: var(--ink);
    }
    header {
      background: var(--accent);
      color: #fff;
      padding: 14px 20px;
      display: flex;
      justify-content: space-between;
      align-items: center;
    }
    header h1 { margin: 0; font-size: 1.2rem; }
    .grid {
      display: grid;
      grid-template-columns: 1.05fr 1fr 0.95fr;
      gap: 16px;
      padding: 16px;
      max-width: 1440px;
      margin: 0 auto;
    }
    @media (max-width: 1024px) { .grid { grid-template-columns: 1fr; } }
    .panel {
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 14px;
      display: flex;
      flex-direction: column;
      min-height: 540px;
      overflow: hidden;
    }
    .panel h2 {
      margin: 0;
      padding: 12px 16px;
      font-size: 1rem;
      border-bottom: 1px solid var(--border);
      background: #faf8f4;
    }
    .chat-log {
      flex: 1;
      padding: 14px;
      background: var(--wa-bg);
      overflow-y: auto;
      display: flex;
      flex-direction: column;
      gap: 8px;
      max-height: 460px;
    }
    .msg {
      max-width: 85%;
      padding: 8px 12px;
      border-radius: 10px;
      white-space: pre-wrap;
      font-size: 0.9rem;
      line-height: 1.38;
      box-shadow: 0 1px 1px rgba(0,0,0,0.06);
    }
    .msg.in { align-self: flex-end; background: var(--wa-out); }
    .msg.out { align-self: flex-start; background: var(--wa-in); }
    .quick-bar {
      display: flex;
      gap: 6px;
      padding: 8px 12px;
      border-top: 1px solid var(--border);
      background: #faf8f4;
      flex-wrap: wrap;
    }
    .quick-btn {
      padding: 5px 10px;
      border-radius: 999px;
      border: 1px solid var(--accent-2);
      background: #fff;
      color: var(--accent);
      font-weight: 600;
      cursor: pointer;
      font-size: 0.82rem;
    }
    .chat-form {
      display: flex;
      gap: 6px;
      padding: 10px;
      border-top: 1px solid var(--border);
    }
    .chat-form input[type="text"] {
      flex: 1;
      padding: 8px 10px;
      border: 1px solid var(--border);
      border-radius: 8px;
    }
    .chat-form button {
      background: var(--accent);
      color: #fff;
      border: none;
      border-radius: 8px;
      padding: 8px 14px;
      font-weight: 600;
      cursor: pointer;
    }
    .panel-body { padding: 14px; overflow-y: auto; flex: 1; }
    .stage {
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 10px 12px;
      margin-bottom: 10px;
      font-size: 0.9rem;
    }
    .stage-title { font-weight: 700; margin-bottom: 4px; }
    .chk-pass { color: #1a7f37; }
    .chk-fail { color: #cf222e; }
    .booking-card {
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 10px 12px;
      margin-bottom: 10px;
      font-size: 0.9rem;
    }
    .pill {
      display: inline-block;
      padding: 2px 8px;
      border-radius: 999px;
      font-size: 0.75rem;
      font-weight: 700;
      text-transform: uppercase;
    }
    .pill-pending { background: #fff3cd; color: #664d03; }
    .pill-confirmed { background: #d1e7dd; color: #0f5132; }
    .pill-declined { background: #f8d7da; color: #842029; }
    code { background: #f1ede6; padding: 1px 4px; border-radius: 4px; }
  </style>
</head>
<body>
  <header>
    <h1>Signboard Owner Hub</h1>
    <span id="live-badge">SSE Connecting...</span>
  </header>
  <main class="grid">
    <section class="panel">
      <h2>1. Phone Mirror (WhatsApp)</h2>
      <div id="chat-log" class="chat-log"></div>
      <div class="quick-bar">
        <button class="quick-btn" onclick="sendQuick('1')">Reply 1 (Approve/Confirm)</button>
        <button class="quick-btn" onclick="sendQuick('2')">Reply 2 (Decline)</button>
        <button class="quick-btn" onclick="sendQuick('0')">Reply 0 (None/Skip)</button>
      </div>
      <form id="mirror-form" class="chat-form">
        <input id="chat-input" type="text" placeholder="Type message or 2=200..." />
        <input id="photo-input" type="file" accept="image/*" title="Upload price list photo" style="max-width:110px" />
        <button type="submit">Send</button>
      </form>
    </section>

    <section class="panel">
      <h2>2. Pipeline Timeline</h2>
      <div id="pipeline-body" class="panel-body">Waiting for shop photo...</div>
    </section>

    <section class="panel">
      <h2>3. Live Bookings</h2>
      <div id="bookings-body" class="panel-body">No booking requests yet.</div>
    </section>
  </main>

  <script>
    const chatLog = document.getElementById('chat-log');
    const pipelineBody = document.getElementById('pipeline-body');
    const bookingsBody = document.getElementById('bookings-body');
    const liveBadge = document.getElementById('live-badge');

    function esc(s) {
      return String(s ?? '').replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
    }

    function renderMessages(list) {
      chatLog.innerHTML = list.map(m =>
        `<div class="msg ${m.direction === 'in' ? 'in' : 'out'}">${esc(m.text)}</div>`
      ).join('');
      chatLog.scrollTop = chatLog.scrollHeight;
    }

    function renderPipeline(p) {
      const stages = p.stages || {};
      const order = [
        ['extract', 'Extract Rate Card'],
        ['owner_check', 'Owner Approval'],
        ['rules_generated', 'Generate Rules'],
        ['staging', 'Staging Contract Suite'],
        ['boxlite', 'Deploy Runtime (BoxLite)'],
        ['promoted', 'Promoted Runtime'],
        ['wellknown', 'Register (Wellknown)'],
      ];
      let html = '';
      for (const [key, label] of order) {
        const s = stages[key];
        if (!s) continue;
        if (key === 'staging') {
          const checks = (s.checks || []).map(c =>
            `<div class="${c.passed ? 'chk-pass' : 'chk-fail'}">${c.passed ? '✓' : '✗'} ${esc(c.name)} — ${esc(c.detail)}</div>`
          ).join('');
          const routeStr = s.route ? (s.route.strategy || s.route.slug || 'local') : '';
          const estData = s.estimate && s.estimate.data && s.estimate.data[0];
          const estStr = estData ? `${esc(estData.provider || '')} ~${esc(estData.price_micros ?? '')}µ$` : (s.estimate ? esc(JSON.stringify(s.estimate)) : '');
          const attemptsList = s.attempts || [];
          const sbAttempts = attemptsList.flatMap(a => a.sandbox_attempts || []);
          const metaParts = [
            routeStr ? `route: <code>${esc(routeStr)}</code>` : '',
            estStr ? `estimate: <code>${estStr}</code>` : '',
            `attempts: <code>${attemptsList.length || 1}</code>` + (sbAttempts.length ? ` (sandbox: ${sbAttempts.length})` : ''),
            `duration: <code>${esc(s.duration_s ?? 0)}s</code>`
          ].filter(Boolean).join(' · ');
          const qs = (s.owner_questions || []).length ? `<div><b>Questions:</b> ${esc(s.owner_questions.join('; '))}</div>` : '';
          const gaps = (s.demand_gaps || []).length ? `<div><b>Demand gaps:</b> ${esc(s.demand_gaps.join(', '))}</div>` : '';
          html += `<div class="stage"><div class="stage-title">${label} (${esc(s.provider)}, ${s.duration_s}s)</div><div style="font-size:0.82rem;margin-bottom:4px">${metaParts}</div>${checks}${qs}${gaps}</div>`;
        } else if (key === 'boxlite') {
          if (s.status === 'error') {
            html += `<div class="stage"><div class="stage-title">${label}</div><div class="chk-fail">✗ ${esc(s.error)}</div></div>`;
          } else {
            html += `<div class="stage"><div class="stage-title">${label}</div><div>Box ID: <code>${esc(s.box_id)}</code> · auto_stop: <code>${esc(s.auto_stop)}</code></div><div>Public URL: <a href="${esc(s.public_url)}" target="_blank">${esc(s.public_url)}</a></div></div>`;
          }
        } else if (key === 'promoted') {
          html += `<div class="stage"><div class="stage-title">${label}</div><div>Booking URL: <a href="${esc(s.live_url)}" target="_blank">${esc(s.live_url)}</a></div><div>MCP: <code>${esc(s.mcp_url)}</code></div></div>`;
        } else if (key === 'wellknown') {
          if (s.ok === false || s.status === 'error') {
            html += `<div class="stage"><div class="stage-title">${label}</div><div class="chk-fail">✗ ${esc(s.error || 'Wellknown registration failed')}</div></div>`;
          } else {
            const idLabel = [s.handle, s.agent_id].filter(Boolean).join(' / ');
            html += `<div class="stage"><div class="stage-title">${label}</div><div>Agent: <code>${esc(idLabel)}</code> · status: <code>${esc(s.status)}</code> · claimVerified: <span class="${s.claimVerified ? 'chk-pass' : 'chk-fail'}">${s.claimVerified ? '✓ true' : '✗ false'}</span></div></div>`;
          }
        } else {
          html += `<div class="stage"><div class="stage-title">${label}</div><div><code>${esc(JSON.stringify(s))}</code></div></div>`;
        }
      }
      pipelineBody.innerHTML = html || 'Waiting for shop photo...';
    }

    function renderBookings(list) {
      if (!list.length) {
        bookingsBody.innerHTML = 'No booking requests yet.';
        return;
      }
      bookingsBody.innerHTML = list.map(b => `
        <div class="booking-card">
          <div><b>${esc(b.customer_name)}</b> <span class="pill pill-${esc(b.status)}">${esc(b.status)}</span></div>
          <div>${esc(b.service_id)}${b.variant ? ' (' + esc(b.variant) + ')' : ''} · ₹${esc(b.quote_inr)}</div>
          <div>${esc(b.start)} · via ${esc(b.agent_name || b.channel)}</div>
        </div>
      `).join('');
    }

    async function refreshState() {
      const r = await fetch('/api/state');
      const data = await r.json();
      renderMessages(data.mirror_log || []);
      renderPipeline(data.pipeline || {});
      renderBookings(data.bookings || []);
    }

    async function sendQuick(val) {
      const fd = new FormData();
      fd.append('text', val);
      await fetch('/api/mirror/send', { method: 'POST', body: fd });
    }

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

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/", response_class=HTMLResponse)
    def dashboard() -> HTMLResponse:
        return HTMLResponse(DASHBOARD_HTML)

    @app.get("/api/state")
    def api_state() -> dict[str, Any]:
        return bus.snapshot()

    @app.get("/api/events")
    async def api_events(request: Request) -> StreamingResponse:
        _, queue = bus.subscribe()

        async def event_stream():
            try:
                yield "data: {\"type\":\"connected\"}\n\n"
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
        file: UploadFile | None = File(default=None),
    ) -> dict[str, Any]:
        image_bytes: bytes | None = None
        media_label: str | None = None
        if file is not None and file.filename:
            image_bytes = await file.read()
            media_label = file.filename
        result = engine.handle_message(
            owner_id=owner_id,
            text=text,
            image_bytes=image_bytes,
            media_label=media_label,
            is_demo=is_demo,
        )
        return {"ok": True, **result}

    @app.post("/twilio/whatsapp", response_class=PlainTextResponse)
    async def twilio_whatsapp(
        From: str = Form(...),
        Body: str = Form(""),
        NumMedia: str = Form("0"),
        MediaUrl0: str | None = Form(default=None),
    ) -> PlainTextResponse:
        image_bytes: bytes | None = None
        if int(NumMedia or "0") > 0 and MediaUrl0:
            sid = os.environ.get("TWILIO_ACCOUNT_SID", "").strip()
            tok = os.environ.get("TWILIO_AUTH_TOKEN", "").strip()
            auth = (sid, tok) if (sid and tok) else None
            async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
                resp = await client.get(MediaUrl0, auth=auth)
                resp.raise_for_status()
                image_bytes = resp.content
        engine.handle_message(
            owner_id=From,
            text=Body,
            image_bytes=image_bytes,
            media_label=MediaUrl0,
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
