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
  <link rel="preconnect" href="https://fonts.googleapis.com" />
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />
  <link href="https://fonts.googleapis.com/css2?family=JetBrains+Mono:wght@400;500;600&family=Playfair+Display:wght@600;700&family=Plus+Jakarta+Sans:wght@400;500;600;700&display=swap" rel="stylesheet" />
  <style>
    :root {
      /* Primitive brand tokens (aligned with cover & slides) */
      --sb-red: #8B1E22;
      --sb-red-dark: #5E1215;
      --sb-red-soft: #F9EBEA;
      --sb-cream: #F5EBDD;
      --sb-cream-light: #FCF6EC;
      --sb-white: #FFFFFF;
      --sb-brass: #B8925A;
      --sb-brass-light: #D9B77E;
      --sb-brass-soft: #F4E7CE;
      --sb-dark: #1F1410;
      --sb-dark-elevated: #2B1D18;
      --sb-muted: #5A4338;
      --sb-border: #DFCBB0;
      --sb-border-soft: #ECE0CE;

      /* Semantic tokens */
      --bg: var(--sb-cream);
      --surface: var(--sb-cream-light);
      --card: var(--sb-white);
      --ink: var(--sb-dark);
      --muted: var(--sb-muted);
      --primary: var(--sb-red);
      --primary-hover: var(--sb-red-dark);
      --accent: var(--sb-brass);
      --pass: #1E663A;
      --pass-bg: #E7F5EC;
      --warn: #7A4B0A;
      --warn-bg: #FFF4DC;
      --fail: #9B1C1F;
      --fail-bg: #FDECEC;

      /* WhatsApp mirror tokens */
      --wa-header: #0E5A49;
      --wa-bg: #EAE1D3;
      --wa-in: #FFFFFF;
      --wa-out: #D7F4D2;

      /* Typography & layout tokens */
      --font-display: "Playfair Display", Georgia, "Times New Roman", serif;
      --font-sans: "Plus Jakarta Sans", system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
      --font-mono: "JetBrains Mono", ui-monospace, SFMono-Regular, Menlo, monospace;
      --radius-sm: 6px;
      --radius-md: 10px;
      --radius-lg: 14px;
      --radius-pill: 9999px;
      --shadow-sm: 0 1px 2px rgba(31, 20, 16, 0.06);
      --shadow-md: 0 6px 20px rgba(31, 20, 16, 0.08);
    }

    *, *::before, *::after { box-sizing: border-box; }
    html { scroll-behavior: smooth; max-width: 100%; overflow-x: clip; }
    body {
      margin: 0;
      max-width: 100%;
      overflow-x: clip;
      font-family: var(--font-sans);
      font-size: 15px;
      background: var(--bg);
      color: var(--ink);
      line-height: 1.5;
      -webkit-font-smoothing: antialiased;
    }
    a { color: var(--primary); text-underline-offset: 2px; overflow-wrap: anywhere; }
    a:hover { color: var(--primary-hover); }
    code {
      font-family: var(--font-mono);
      background: #F1E6D5;
      color: var(--sb-dark);
      padding: 2px 6px;
      border-radius: var(--radius-sm);
      font-size: 0.82em;
      overflow-wrap: anywhere;
    }

    :focus-visible {
      outline: 2px solid var(--sb-brass);
      outline-offset: 2px;
    }

    .sr-only {
      position: absolute;
      width: 1px;
      height: 1px;
      padding: 0;
      margin: -1px;
      overflow: hidden;
      clip: rect(0, 0, 0, 0);
      white-space: nowrap;
      border: 0;
    }

    /* Demo Notice Bar */
    .demo-banner {
      background: var(--sb-brass-soft);
      border-bottom: 1.5px solid var(--sb-brass);
      color: #4A310B;
      padding: 8px 20px;
      font-size: 0.85rem;
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 12px;
      flex-wrap: wrap;
    }
    .demo-banner-inner {
      max-width: 1440px;
      width: 100%;
      margin: 0 auto;
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 10px;
      flex-wrap: wrap;
    }
    .demo-banner-inner > span {
      min-width: 0;
      max-width: 100%;
      overflow-wrap: anywhere;
    }
    .demo-pill {
      display: inline-block;
      background: var(--sb-red);
      color: var(--sb-cream-light);
      font-size: 0.72rem;
      font-weight: 700;
      letter-spacing: 0.05em;
      padding: 2px 7px;
      border-radius: 4px;
      margin-right: 6px;
      vertical-align: middle;
    }
    .muted-note { font-size: 0.82rem; color: var(--muted); }

    /* Heritage Storefront Header */
    header {
      background: linear-gradient(180deg, var(--sb-red) 0%, var(--sb-red-dark) 100%);
      color: var(--sb-cream-light);
      padding: 18px 20px;
      border-bottom: 3px solid var(--sb-brass);
    }
    .header-inner {
      max-width: 1440px;
      width: 100%;
      margin: 0 auto;
      display: flex;
      justify-content: space-between;
      align-items: flex-start;
      gap: 16px;
      flex-wrap: wrap;
    }
    .brand {
      min-width: 0;
      max-width: 100%;
    }
    .brand-row {
      display: flex;
      align-items: center;
      gap: 12px;
    }
    .brand-mark {
      width: 38px;
      height: 38px;
      flex-shrink: 0;
    }
    .brand h1 {
      margin: 0;
      font-family: var(--font-display);
      font-size: clamp(1.5rem, 2.5vw, 1.95rem);
      font-weight: 700;
      letter-spacing: -0.01em;
      line-height: 1.1;
      color: var(--sb-cream);
    }
    .pitch {
      margin: 8px 0 12px;
      font-size: 0.94rem;
      color: #F6E6D0;
      max-width: 740px;
      line-height: 1.48;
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
      max-width: 100%;
      min-height: 34px;
      padding: 5px 12px;
      border-radius: var(--radius-pill);
      background: rgba(31, 20, 16, 0.28);
      border: 1px solid var(--sb-brass-light);
      color: var(--sb-cream-light);
      text-decoration: none;
      font-size: 0.82rem;
      font-weight: 600;
      transition: background 150ms ease, transform 150ms ease;
      font-variant-numeric: tabular-nums;
      overflow-wrap: anywhere;
    }
    .proof-badge:hover {
      background: rgba(31, 20, 16, 0.45);
      color: #FFFFFF;
    }
    .proof-badge.proof-highlight {
      background: rgba(30, 102, 58, 0.36);
      border-color: #7ED6A0;
    }
    .header-actions {
      display: flex;
      align-items: center;
      gap: 10px;
      flex-wrap: wrap;
    }
    .sse-pill {
      display: inline-flex;
      align-items: center;
      gap: 7px;
      padding: 6px 12px;
      border-radius: var(--radius-pill);
      background: rgba(31, 20, 16, 0.35);
      border: 1px solid rgba(217, 183, 126, 0.35);
      color: var(--sb-cream);
      font-size: 0.8rem;
      font-weight: 600;
    }
    .sse-dot {
      width: 8px;
      height: 8px;
      border-radius: 50%;
      background: #4ADE80;
      box-shadow: 0 0 0 2px rgba(74, 222, 128, 0.25);
    }
    .sse-pill.reconnecting .sse-dot {
      background: #FBBF24;
      box-shadow: 0 0 0 2px rgba(251, 191, 36, 0.25);
    }

    /* Buttons (shadcn-inspired variants) */
    button, .btn-like {
      font-family: var(--font-sans);
      cursor: pointer;
      touch-action: manipulation;
      transition: background-color 150ms ease, border-color 150ms ease, box-shadow 150ms ease, opacity 150ms ease;
    }
    .btn-red {
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 7px;
      min-height: 42px;
      background: var(--primary);
      color: var(--sb-cream-light);
      border: 1px solid var(--primary-hover);
      border-radius: var(--radius-md);
      padding: 9px 16px;
      font-weight: 700;
      font-size: 0.9rem;
      box-shadow: var(--shadow-sm);
    }
    .btn-red:hover:not(:disabled) { background: var(--primary-hover); }
    .btn-red:disabled { opacity: 0.55; cursor: not-allowed; }

    .btn-brass {
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 6px;
      min-height: 38px;
      background: var(--sb-brass);
      color: var(--sb-dark);
      border: 1px solid var(--sb-brass-light);
      border-radius: var(--radius-md);
      padding: 7px 14px;
      font-weight: 700;
      font-size: 0.84rem;
    }
    .btn-brass:hover:not(:disabled) { background: var(--sb-brass-light); }
    .btn-brass:disabled { opacity: 0.55; cursor: not-allowed; }

    .btn-outline {
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 6px;
      min-height: 38px;
      background: var(--card);
      color: var(--primary);
      border: 1px solid var(--sb-brass);
      border-radius: var(--radius-md);
      padding: 7px 13px;
      font-weight: 600;
      font-size: 0.84rem;
      text-decoration: none;
    }
    .btn-outline:hover:not(:disabled) { background: var(--sb-brass-soft); }
    .btn-outline:disabled { opacity: 0.55; cursor: not-allowed; }

    .btn-copy {
      display: inline-flex;
      align-items: center;
      gap: 4px;
      min-height: 28px;
      padding: 3px 9px;
      border-radius: var(--radius-sm);
      border: 1px solid var(--sb-border);
      background: var(--surface);
      color: var(--sb-muted);
      font-size: 0.76rem;
      font-weight: 600;
    }
    .btn-copy:hover {
      background: var(--sb-brass-soft);
      color: var(--ink);
      border-color: var(--sb-brass);
    }

    .container {
      width: 100%;
      max-width: 1440px;
      margin: 0 auto;
      padding: 18px 20px 32px;
    }

    /* Judge Try-It Command Center */
    .try-box {
      max-width: 100%;
      background: var(--surface);
      border: 1.5px solid var(--sb-brass);
      border-radius: var(--radius-lg);
      padding: 16px 18px;
      margin-bottom: 18px;
      box-shadow: var(--shadow-md);
    }
    .try-head {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 12px;
      margin-bottom: 14px;
      flex-wrap: wrap;
    }
    .try-head-title {
      display: flex;
      align-items: center;
      gap: 10px;
      flex-wrap: wrap;
      min-width: 0;
      max-width: 100%;
    }
    .try-head h2 {
      margin: 0;
      font-family: var(--font-display);
      font-size: 1.25rem;
      font-weight: 700;
      color: var(--sb-red-dark);
    }
    .status-chip {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      max-width: 100%;
      padding: 4px 11px;
      border-radius: var(--radius-pill);
      background: var(--pass-bg);
      color: var(--pass);
      border: 1px solid #B7E1C7;
      font-size: 0.8rem;
      font-weight: 600;
      overflow-wrap: anywhere;
    }
    .status-chip.pending {
      background: var(--warn-bg);
      color: var(--warn);
      border-color: #E7C278;
    }
    .status-chip.running {
      background: var(--sb-red-soft);
      color: var(--sb-red-dark);
      border-color: #E2A9AC;
    }

    .try-grid {
      display: grid;
      grid-template-columns: minmax(0, 0.85fr) minmax(0, 1.6fr) minmax(0, 0.78fr);
      gap: 14px;
      align-items: stretch;
    }
    @media (max-width: 1080px) { .try-grid { grid-template-columns: minmax(0, 1fr); } }

    .try-step {
      min-width: 0;
      max-width: 100%;
      background: var(--card);
      border: 1px solid var(--sb-border);
      border-radius: 12px;
      padding: 14px;
      display: flex;
      flex-direction: column;
      gap: 10px;
      transition: border-color 150ms ease, box-shadow 150ms ease;
    }
    .try-step.step-primary {
      border-color: var(--sb-brass);
      box-shadow: 0 2px 10px rgba(139, 30, 34, 0.06);
    }
    .try-step.step-attention {
      border-color: var(--sb-red);
      box-shadow: 0 0 0 2px rgba(139, 30, 34, 0.14);
    }
    .step-header {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      flex-wrap: wrap;
    }
    .step-label {
      display: inline-flex;
      align-items: center;
      gap: 8px;
      font-size: 0.86rem;
      font-weight: 700;
      color: var(--sb-red-dark);
    }
    .step-num {
      width: 22px;
      height: 22px;
      border-radius: 50%;
      background: var(--sb-red);
      color: var(--sb-cream-light);
      display: inline-flex;
      align-items: center;
      justify-content: center;
      font-size: 0.76rem;
      font-weight: 700;
      flex-shrink: 0;
    }
    .step-hint {
      font-size: 0.75rem;
      font-weight: 600;
      color: var(--muted);
      background: var(--surface);
      border: 1px solid var(--sb-border-soft);
      padding: 2px 8px;
      border-radius: var(--radius-pill);
      white-space: nowrap;
    }
    .demo-thumb-row {
      display: flex;
      gap: 12px;
      align-items: center;
      flex-wrap: wrap;
    }
    .demo-thumb {
      width: 66px;
      height: 66px;
      object-fit: cover;
      border-radius: 8px;
      border: 1.5px solid var(--sb-brass);
      box-shadow: var(--shadow-sm);
      display: block;
    }
    .upload-inline {
      display: flex;
      gap: 8px;
      align-items: center;
      flex-wrap: wrap;
      padding-top: 6px;
      border-top: 1px dashed var(--sb-border);
    }
    .file-input-styled {
      flex: 1;
      width: 100%;
      max-width: 100%;
      min-width: 0;
      font-size: 0.82rem;
      color: var(--muted);
    }
    .file-input-styled::file-selector-button {
      font-family: var(--font-sans);
      font-size: 0.8rem;
      font-weight: 600;
      padding: 6px 10px;
      margin-right: 8px;
      border-radius: var(--radius-sm);
      border: 1px solid var(--sb-border);
      background: var(--surface);
      color: var(--ink);
      cursor: pointer;
    }
    .file-input-styled::file-selector-button:hover { background: var(--sb-brass-soft); }

    .caller-controls {
      display: flex;
      gap: 8px;
      flex-wrap: wrap;
    }
    .caller-controls input[type="text"] {
      flex: 1;
      min-width: 190px;
      max-width: 100%;
      min-height: 42px;
      padding: 9px 12px;
      border: 1px solid var(--sb-border);
      border-radius: var(--radius-md);
      background: var(--surface);
      color: var(--ink);
      font: inherit;
      font-size: 0.92rem;
    }

    /* Dark Espresso Agent Stream (claude/DESIGN.md code-window-card inspired) */
    .stream-shell {
      min-width: 0;
      max-width: 100%;
      background: var(--sb-dark);
      border: 1px solid #4A352E;
      border-radius: 12px;
      overflow: hidden;
      display: flex;
      flex-direction: column;
      flex: 1;
    }
    .stream-topbar {
      background: var(--sb-dark-elevated);
      border-bottom: 1px solid #3D2B24;
      padding: 6px 12px;
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      flex-wrap: wrap;
      font-size: 0.76rem;
      color: #E2D2BD;
    }
    .stream-title {
      min-width: 0;
      font-family: var(--font-mono);
      font-weight: 500;
      letter-spacing: 0.01em;
      overflow-wrap: anywhere;
    }
    .stream-live-pill {
      padding: 2px 8px;
      border-radius: var(--radius-pill);
      background: rgba(184, 146, 90, 0.18);
      color: var(--sb-brass-light);
      font-weight: 600;
      font-size: 0.72rem;
    }
    .caller-stream {
      background: var(--sb-dark);
      color: #F6EDE0;
      padding: 12px;
      font-size: 0.83rem;
      min-height: 210px;
      max-height: 290px;
      overflow-y: auto;
      display: flex;
      flex-direction: column;
      gap: 7px;
    }
    .caller-stream code {
      background: #2E201B;
      color: #F3DEC0;
      border: 1px solid #47322A;
    }
    .c-line {
      line-height: 1.45;
      padding-bottom: 5px;
      border-bottom: 1px solid rgba(255, 245, 232, 0.06);
      overflow-wrap: anywhere;
    }
    .c-line:last-child { border-bottom: none; padding-bottom: 0; }
    .c-sub {
      margin: 4px 0 0 8px;
      padding-left: 8px;
      border-left: 2px solid #47322A;
      color: #E8D9C5;
      font-size: 0.8rem;
    }
    .c-tag {
      display: inline-block;
      padding: 2px 7px;
      border-radius: 4px;
      font-family: var(--font-mono);
      font-size: 0.7rem;
      font-weight: 600;
      margin-right: 7px;
      background: #422A22;
      color: #F4D599;
      vertical-align: middle;
    }
    .c-tag.ours { background: #1E663A; color: #E7F5EC; }
    .c-tag.tool { background: var(--sb-red); color: #FCF6EC; }
    .c-tag.ok { background: #1E663A; color: #FFFFFF; }
    .c-tag.warn { background: #8A530D; color: #FFF8E6; }
    .c-tag.err { background: #9B1C1F; color: #FFFFFF; }

    /* Mobile Panel Switcher Tabs */
    .mobile-tabs {
      display: none;
      gap: 4px;
      margin-bottom: 12px;
      background: var(--surface);
      border: 1px solid var(--sb-border);
      padding: 4px;
      border-radius: var(--radius-md);
    }
    .mobile-tab {
      flex: 1;
      min-width: 0;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
      min-height: 40px;
      padding: 6px 6px;
      border: none;
      border-radius: var(--radius-sm);
      background: transparent;
      color: var(--muted);
      font-weight: 600;
      font-size: 0.78rem;
    }
    .mobile-tab.active {
      background: var(--sb-red);
      color: var(--sb-cream-light);
    }
    @media (max-width: 1080px) {
      .mobile-tabs { display: flex; }
      .panel.tab-hidden { display: none; }
    }

    /* Main 3-Column Workspace */
    .grid {
      display: grid;
      grid-template-columns: minmax(0, 1fr) minmax(0, 1.2fr) minmax(0, 0.9fr);
      gap: 16px;
      align-items: stretch;
    }
    @media (max-width: 1080px) { .grid { grid-template-columns: minmax(0, 1fr); } }

    .panel {
      min-width: 0;
      max-width: 100%;
      background: var(--card);
      border: 1px solid var(--sb-border);
      border-radius: var(--radius-lg);
      display: flex;
      flex-direction: column;
      min-height: 540px;
      overflow: hidden;
      box-shadow: var(--shadow-sm);
    }
    .panel > h2 {
      margin: 0;
      padding: 13px 16px;
      font-size: 0.98rem;
      font-weight: 700;
      border-bottom: 1px solid var(--sb-border);
      background: var(--surface);
      color: var(--sb-red-dark);
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 8px;
      flex-wrap: wrap;
    }
    .panel-badge {
      font-size: 0.74rem;
      font-weight: 700;
      padding: 2px 8px;
      border-radius: var(--radius-pill);
      background: var(--sb-brass-soft);
      color: #5A3D10;
      border: 1px solid var(--sb-brass-light);
    }

    /* Realistic WhatsApp Phone Mirror */
    .wa-topbar {
      background: var(--wa-header);
      color: #FFFFFF;
      padding: 10px 14px;
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
      border-bottom: 1px solid rgba(0,0,0,0.12);
    }
    .wa-contact {
      display: flex;
      align-items: center;
      gap: 10px;
      min-width: 0;
    }
    .wa-contact > div {
      min-width: 0;
      overflow-wrap: anywhere;
    }
    .wa-avatar {
      width: 34px;
      height: 34px;
      border-radius: 50%;
      background: var(--sb-cream);
      color: var(--sb-red);
      font-family: var(--font-display);
      font-weight: 700;
      font-size: 1rem;
      display: flex;
      align-items: center;
      justify-content: center;
      border: 1.5px solid var(--sb-brass-light);
      flex-shrink: 0;
    }
    .wa-name {
      font-size: 0.88rem;
      font-weight: 700;
      line-height: 1.2;
    }
    .wa-status {
      font-size: 0.74rem;
      color: #CDEAE2;
    }
    .chat-log {
      flex: 1;
      padding: 14px;
      background: var(--wa-bg);
      background-image: radial-gradient(rgba(90, 67, 56, 0.08) 1px, transparent 1px);
      background-size: 16px 16px;
      overflow-y: auto;
      display: flex;
      flex-direction: column;
      gap: 10px;
      min-height: 300px;
      max-height: 440px;
    }
    .msg {
      position: relative;
      min-width: 104px;
      max-width: 88%;
      padding: 9px 12px 22px;
      border-radius: 10px;
      white-space: pre-wrap;
      font-size: 0.88rem;
      line-height: 1.42;
      box-shadow: 0 1px 2px rgba(31, 20, 16, 0.09);
      overflow-wrap: anywhere;
    }
    .msg.in {
      align-self: flex-end;
      background: var(--wa-out);
      border: 1px solid #BFE3B5;
      border-top-right-radius: 2px;
    }
    .msg.out {
      align-self: flex-start;
      background: var(--wa-in);
      border: 1px solid #DFD3C0;
      border-top-left-radius: 2px;
    }
    .msg-meta {
      position: absolute;
      right: 10px;
      bottom: 4px;
      font-size: 0.68rem;
      color: #5C6B5E;
      display: inline-flex;
      align-items: center;
      gap: 3px;
      white-space: nowrap;
    }
    .quick-bar {
      display: flex;
      gap: 8px;
      padding: 10px 12px;
      border-top: 1px solid var(--sb-border);
      background: var(--surface);
      flex-wrap: wrap;
    }
    .quick-btn {
      min-height: 40px;
      padding: 7px 13px;
      border-radius: var(--radius-pill);
      border: 1px solid var(--sb-brass);
      background: var(--card);
      color: var(--sb-red-dark);
      font-weight: 700;
      font-size: 0.82rem;
    }
    .quick-btn:hover { background: var(--sb-brass-soft); }
    .quick-btn.highlight {
      background: var(--sb-red);
      color: var(--sb-cream-light);
      border-color: var(--sb-red-dark);
    }
    @media (prefers-reduced-motion: no-preference) {
      .quick-btn.highlight {
        animation: sb-pulse 1.8s infinite;
      }
      @keyframes sb-pulse {
        0%, 100% { box-shadow: 0 0 0 0 rgba(139, 30, 34, 0.35); }
        50% { box-shadow: 0 0 0 6px rgba(139, 30, 34, 0); }
      }
    }

    .chat-form {
      display: flex;
      flex-direction: column;
      gap: 8px;
      padding: 10px 12px;
      border-top: 1px solid var(--sb-border);
      background: var(--card);
    }
    .chat-input-row {
      display: flex;
      gap: 8px;
      align-items: center;
    }
    .chat-input-row input[type="text"] {
      flex: 1;
      min-width: 0;
      max-width: 100%;
      min-height: 42px;
      padding: 9px 12px;
      border: 1px solid var(--sb-border);
      border-radius: var(--radius-md);
      background: var(--surface);
      color: var(--ink);
      font: inherit;
      font-size: 0.92rem;
    }
    .chat-input-row button {
      min-height: 42px;
      background: var(--primary);
      color: var(--sb-cream-light);
      border: none;
      border-radius: var(--radius-md);
      padding: 8px 16px;
      font-weight: 700;
      font-size: 0.9rem;
    }
    .chat-input-row button:hover { background: var(--primary-hover); }
    .chat-attach-row {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      flex-wrap: wrap;
    }
    .attach-label {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      min-height: 34px;
      padding: 4px 10px;
      border-radius: var(--radius-sm);
      border: 1px solid var(--sb-border);
      background: var(--surface);
      color: var(--ink);
      font-size: 0.8rem;
      font-weight: 600;
      cursor: pointer;
    }
    .attach-label:hover { background: var(--sb-brass-soft); }

    /* Pipeline & Sandcovery Report */
    .panel-body {
      padding: 14px;
      overflow-y: auto;
      flex: 1;
      min-width: 0;
    }
    .stage {
      min-width: 0;
      max-width: 100%;
      border: 1px solid var(--sb-border);
      border-radius: 12px;
      padding: 12px 14px;
      margin-bottom: 12px;
      font-size: 0.88rem;
      background: var(--card);
      overflow-wrap: anywhere;
    }
    .stage.staging-card {
      border: 1.5px solid var(--sb-brass);
      background: var(--surface);
      box-shadow: var(--shadow-sm);
    }
    .stage-head {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      flex-wrap: wrap;
      margin-bottom: 10px;
    }
    .stage-title {
      font-weight: 700;
      color: var(--sb-red-dark);
      font-size: 0.94rem;
    }
    .score-pill {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      padding: 4px 10px;
      border-radius: var(--radius-pill);
      font-size: 0.78rem;
      font-weight: 700;
      font-variant-numeric: tabular-nums;
      background: var(--pass-bg);
      color: var(--pass);
      border: 1px solid #B7E1C7;
    }
    .score-pill.fail {
      background: var(--fail-bg);
      color: var(--fail);
      border-color: #F3B8BA;
    }
    .meta-grid {
      min-width: 0;
      max-width: 100%;
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 6px 12px;
      font-size: 0.81rem;
      margin-bottom: 10px;
      padding: 8px 10px;
      background: var(--card);
      border: 1px solid var(--sb-border-soft);
      border-radius: 8px;
      font-variant-numeric: tabular-nums;
    }
    .meta-grid > span {
      min-width: 0;
      overflow-wrap: anywhere;
    }
    @media (max-width: 520px) { .meta-grid { grid-template-columns: minmax(0, 1fr); } }
    .chk-row {
      display: flex;
      align-items: flex-start;
      gap: 7px;
      margin: 5px 0;
      font-size: 0.84rem;
      line-height: 1.4;
    }
    .chk-row > div {
      min-width: 0;
      overflow-wrap: anywhere;
    }
    .chk-icon {
      flex-shrink: 0;
      margin-top: 2px;
    }
    .chk-pass { color: var(--pass); }
    .chk-fail { color: var(--fail); }

    .lists-grid {
      display: grid;
      grid-template-columns: repeat(3, minmax(0, 1fr));
      gap: 8px;
      margin-top: 10px;
      padding-top: 10px;
      border-top: 1px dashed var(--sb-border);
    }
    @media (max-width: 640px) { .lists-grid { grid-template-columns: minmax(0, 1fr); } }
    .list-box {
      min-width: 0;
      background: var(--card);
      border: 1px solid var(--sb-border);
      border-radius: 8px;
      padding: 8px 10px;
      font-size: 0.8rem;
      overflow-wrap: anywhere;
    }
    .list-box b { display: block; color: var(--sb-red-dark); margin-bottom: 3px; }

    .attempts-timeline {
      margin: 0 0 10px;
      padding: 8px 10px;
      border-radius: 8px;
      background: var(--sb-brass-soft);
      border: 1px solid var(--sb-brass-light);
      font-size: 0.82rem;
      line-height: 1.45;
      font-variant-numeric: tabular-nums;
    }
    .attempts-timeline .tl-label { font-weight: 700; color: var(--sb-red-dark); margin-right: 4px; }

    .fallback-banner {
      margin: 0 0 10px;
      padding: 7px 10px;
      border-radius: 8px;
      background: var(--warn-bg);
      border: 1px solid #D97706;
      color: var(--warn);
      font-size: 0.82rem;
      font-weight: 600;
    }
    .progress-stream {
      border: 1.5px solid var(--sb-brass);
      background: var(--sb-dark);
      color: var(--sb-cream);
      border-radius: 12px;
      padding: 12px 14px;
      margin-bottom: 12px;
      font-size: 0.82rem;
    }
    .progress-stream .stage-title { color: var(--sb-brass-light); margin-bottom: 6px; }
    .progress-step { margin: 3px 0; }

    .kv-row {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      flex-wrap: wrap;
      margin: 5px 0;
    }
    .kv-row > span,
    .kv-row > a {
      min-width: 0;
      max-width: 100%;
      overflow-wrap: anywhere;
    }
    .chip-group {
      display: flex;
      flex-wrap: wrap;
      gap: 6px;
      margin-top: 4px;
    }
    .info-chip {
      display: inline-flex;
      align-items: center;
      flex-wrap: wrap;
      gap: 5px;
      max-width: 100%;
      padding: 3px 9px;
      border-radius: var(--radius-sm);
      background: var(--surface);
      border: 1px solid var(--sb-border);
      font-size: 0.8rem;
      color: var(--ink);
      overflow-wrap: anywhere;
    }

    /* Bookings & Proof Links */
    .shop-links {
      min-width: 0;
      max-width: 100%;
      border: 1px solid var(--sb-brass);
      background: var(--surface);
      border-radius: 12px;
      padding: 12px;
      margin-bottom: 14px;
      font-size: 0.84rem;
      display: flex;
      flex-direction: column;
      gap: 8px;
    }
    .booking-card {
      min-width: 0;
      max-width: 100%;
      border: 1px solid var(--sb-border);
      border-radius: 10px;
      padding: 11px 12px;
      margin-bottom: 10px;
      font-size: 0.88rem;
      background: var(--surface);
      display: flex;
      flex-direction: column;
      gap: 4px;
      overflow-wrap: anywhere;
    }
    .booking-card-top {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 8px;
      flex-wrap: wrap;
    }
    .booking-price {
      font-weight: 700;
      color: var(--sb-red-dark);
      font-variant-numeric: tabular-nums;
    }
    .pill {
      display: inline-block;
      padding: 2px 9px;
      border-radius: var(--radius-pill);
      font-size: 0.72rem;
      font-weight: 700;
      text-transform: uppercase;
      letter-spacing: 0.03em;
    }
    .pill-pending { background: var(--warn-bg); color: var(--warn); border: 1px solid #E7C278; }
    .pill-confirmed { background: var(--pass-bg); color: var(--pass); border: 1px solid #B7E1C7; }
    .pill-declined { background: var(--fail-bg); color: var(--fail); border: 1px solid #F3B8BA; }

    /* Empty & Skeleton States */
    .empty-state {
      border: 1px dashed var(--sb-border);
      border-radius: 10px;
      padding: 18px 14px;
      text-align: center;
      color: var(--muted);
      background: var(--surface);
      font-size: 0.86rem;
    }
    .skeleton {
      height: 16px;
      border-radius: 6px;
      background: linear-gradient(90deg, #EFE5D6 25%, #F8F1E5 50%, #EFE5D6 75%);
      background-size: 200% 100%;
      margin-bottom: 10px;
    }
    @media (prefers-reduced-motion: no-preference) {
      .skeleton { animation: sb-shimmer 1.4s infinite linear; }
      @keyframes sb-shimmer {
        0% { background-position: 200% 0; }
        100% { background-position: -200% 0; }
      }
    }

    /* Toast & Modal */
    .toast-region {
      position: fixed;
      right: 16px;
      bottom: 16px;
      z-index: 900;
      display: flex;
      flex-direction: column;
      gap: 8px;
      max-width: min(360px, calc(100vw - 32px));
    }
    .toast {
      background: var(--sb-dark);
      color: var(--sb-cream-light);
      border: 1px solid var(--sb-brass);
      border-radius: var(--radius-md);
      padding: 10px 14px;
      font-size: 0.84rem;
      font-weight: 500;
      box-shadow: var(--shadow-md);
      display: flex;
      align-items: center;
      gap: 8px;
    }
    .toast.toast-error {
      background: var(--fail);
      border-color: #FCA5A5;
    }

    .modal-backdrop {
      position: fixed;
      inset: 0;
      background: rgba(31, 20, 16, 0.58);
      display: flex;
      align-items: center;
      justify-content: center;
      padding: 16px;
      z-index: 1000;
    }
    .modal-backdrop[hidden] { display: none; }
    .modal-card {
      background: var(--card);
      border: 1.5px solid var(--sb-brass);
      border-radius: var(--radius-lg);
      max-width: 420px;
      width: 100%;
      padding: 20px;
      box-shadow: 0 18px 48px rgba(31, 20, 16, 0.28);
    }
    .modal-card h3 {
      margin: 0 0 6px;
      font-family: var(--font-display);
      font-size: 1.25rem;
      color: var(--sb-red-dark);
    }
    .modal-card label {
      display: block;
      font-size: 0.85rem;
      font-weight: 600;
      margin: 12px 0 6px;
    }
    .modal-card input {
      width: 100%;
      min-height: 42px;
      padding: 9px 12px;
      border: 1px solid var(--sb-border);
      border-radius: var(--radius-md);
      font: inherit;
      font-size: 16px;
    }
    .modal-actions {
      display: flex;
      justify-content: flex-end;
      gap: 8px;
      margin-top: 16px;
    }

    /* Mobile usability */
    @media (max-width: 640px) {
      .container { padding: 12px 12px 28px; }
      header { padding: 14px 14px; }
      .demo-banner { padding: 8px 14px; font-size: 0.8rem; }
      .caller-controls input[type="text"],
      .chat-input-row input[type="text"] { font-size: 16px; min-height: 44px; min-width: 0; width: 100%; max-width: 100%; }
      .btn-red, .btn-brass, .btn-outline, .quick-btn { min-height: 44px; max-width: 100%; }
      .caller-controls .btn-red { width: 100%; }
    }
  </style>
</head>
<body>
  <div class="demo-banner" role="note">
    <div class="demo-banner-inner">
      <span><span class="demo-pill">DEMO</span>Fictional shop (<b>SHREE UNISEX SALON</b>) built with Signboard for the Agent Stack 48 hackathon. Not a real business; bookings are demonstration holds.</span>
      <span id="rate-limit-note" class="muted-note">AI caller: 1 run at a time · max 20/hr</span>
    </div>
  </div>

  <header>
    <div class="header-inner">
      <div class="brand">
        <div class="brand-row">
          <svg class="brand-mark" viewBox="0 0 64 64" aria-hidden="true">
            <rect width="64" height="64" rx="14" fill="#5E1215" stroke="#D9B77E" stroke-width="2.5"/>
            <path d="M18 14h28M22 14v7M42 14v7" stroke="#D9B77E" stroke-width="3.5" stroke-linecap="round"/>
            <rect x="11" y="21" width="42" height="30" rx="6" fill="#F5EBDD" stroke="#B8925A" stroke-width="2.5"/>
            <rect x="17" y="27" width="30" height="5" rx="2.5" fill="#8B1E22"/>
            <rect x="17" y="36" width="21" height="4" rx="2" fill="#B8925A"/>
            <rect x="17" y="43" width="25" height="3.5" rx="1.75" fill="#5A4338"/>
          </svg>
          <h1>Signboard Owner Hub</h1>
        </div>
        <p class="pitch">Turn one WhatsApp photo of a shop's rate card into an isolated booking runtime, verified by Sandcovery, hosted on BoxLite, and discoverable on Wellknown.</p>
        <div class="proof-badges">
          <a id="badge-sandcovery" href="#sandcovery-report" class="proof-badge proof-highlight">Sandcovery staging ✓</a>
          <a id="badge-boxlite" href="#boxlite-proof" class="proof-badge">Live on BoxLite</a>
          <a id="badge-wellknown" href="https://wellknown.network/agents/shree-unisex-salon" target="_blank" rel="noopener" class="proof-badge">Listed on Wellknown ✓ claimed</a>
        </div>
      </div>
      <div class="header-actions">
        <span id="live-badge" class="sse-pill"><span class="sse-dot" aria-hidden="true"></span><span id="live-badge-text">SSE Connecting...</span></span>
        <button type="button" id="reset-demo-btn" class="btn-brass" onclick="resetDemo()">Reset demo</button>
      </div>
    </div>
  </header>

  <div class="container">
    <section class="try-box" aria-label="Interactive Judge Try-It Box">
      <div class="try-head">
        <div class="try-head-title">
          <h2>Try the End-to-End Loop Live</h2>
          <span id="try-status" class="status-chip">Seeded demo shop is live and ready for AI bookings.</span>
        </div>
        <span class="muted-note">1. Photo → 2. AI Caller → 3. Owner Approval</span>
      </div>
      <div class="try-grid">
        <div class="try-step" id="step-card-1">
          <div class="step-header">
            <div class="step-label"><span class="step-num">1</span> Owner sends price list</div>
            <span class="step-hint">Seeded</span>
          </div>
          <div class="demo-thumb-row">
            <a href="/demo/shree_salon.png" target="_blank" title="Open full demo rate card">
              <img src="/demo/shree_salon.png" alt="Demo rate card for Shree Unisex Salon" class="demo-thumb" />
            </a>
            <div style="flex:1;min-width:150px">
              <button type="button" id="send-demo-photo-btn" class="btn-outline" style="width:100%" onclick="sendDemoPhoto()">Send demo price-list photo</button>
              <div class="muted-note" style="margin-top:4px">Re-runs extraction or upload your own below.</div>
            </div>
          </div>
          <form id="try-upload-form" class="upload-inline">
            <label for="try-photo-input" class="sr-only">Upload your own price list image</label>
            <input id="try-photo-input" class="file-input-styled" type="file" accept="image/*" />
            <button type="submit" class="btn-outline">Upload own</button>
          </form>
        </div>

        <div class="try-step step-primary" id="step-card-2">
          <div class="step-header">
            <div class="step-label"><span class="step-num">2</span> Ask an AI agent to book</div>
            <span class="step-hint">Start here</span>
          </div>
          <div class="caller-controls">
            <label for="caller-need" class="sr-only">Customer booking request</label>
            <input id="caller-need" type="text" value="" placeholder="Men's haircut near Indiranagar..." />
            <button type="button" id="ask-caller-btn" class="btn-red" onclick="askCallerAgent()">
              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polygon points="5 3 19 12 5 21 5 3"></polygon></svg>
              <span>Ask an AI agent to book</span>
            </button>
          </div>
          <div class="stream-shell">
            <div class="stream-topbar">
              <span class="stream-title">caller-agent · Wellknown → MCP → Receipt</span>
              <span id="stream-state-pill" class="stream-live-pill">Ready</span>
            </div>
            <div id="caller-stream" class="caller-stream" aria-live="polite">
              <div class="c-line" style="color:#D6C7B2">Click <b>Ask an AI agent to book</b> to stream Wellknown candidate discovery and live MCP tool calls.</div>
            </div>
          </div>
        </div>

        <div class="try-step" id="step-card-3">
          <div class="step-header">
            <div class="step-label"><span class="step-num">3</span> Owner approves in Mirror</div>
            <span class="step-hint" id="step3-hint">Waiting for hold</span>
          </div>
          <div style="font-size:0.86rem;color:var(--ink)">
            When the AI caller requests a slot, the alert lands in the <b>Phone Mirror</b> below (and Twilio WhatsApp if configured).
          </div>
          <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:2px">
            <button type="button" id="try-quick-1" class="quick-btn" onclick="sendQuick('1')">Tap 1 · Confirm</button>
            <button type="button" id="try-quick-2" class="quick-btn" onclick="sendQuick('2')">Tap 2 · Decline</button>
          </div>
          <div class="muted-note" style="margin-top:auto">Owner approval confirms or releases the SQLite chair hold and issues a two-party Ed25519 receipt.</div>
        </div>
      </div>
    </section>

    <div class="mobile-tabs" role="tablist" aria-label="Dashboard sections">
      <button type="button" class="mobile-tab active" role="tab" aria-selected="true" data-tab="all" onclick="switchMobileTab('all', this)">All</button>
      <button type="button" class="mobile-tab" role="tab" aria-selected="false" data-tab="mirror" onclick="switchMobileTab('mirror', this)">Mirror</button>
      <button type="button" class="mobile-tab" role="tab" aria-selected="false" data-tab="pipeline" onclick="switchMobileTab('pipeline', this)">Sandcovery</button>
      <button type="button" class="mobile-tab" role="tab" aria-selected="false" data-tab="bookings" onclick="switchMobileTab('bookings', this)">Bookings</button>
    </div>

    <main class="grid">
      <section class="panel" id="panel-mirror" data-panel="mirror">
        <h2>
          <span>1. Phone Mirror (WhatsApp)</span>
          <span class="panel-badge">Owner Channel</span>
        </h2>
        <div class="wa-topbar">
          <div class="wa-contact">
            <div class="wa-avatar" aria-hidden="true">S</div>
            <div>
              <div class="wa-name">Signboard · Shree Unisex Salon</div>
              <div class="wa-status">WhatsApp Business Mirror · online</div>
            </div>
          </div>
          <span style="font-size:0.74rem;color:#CDEAE2">IST (+05:30)</span>
        </div>
        <div id="chat-log" class="chat-log" aria-live="polite">
          <div class="skeleton" style="width:75%;height:54px"></div>
          <div class="skeleton" style="width:55%;height:36px;align-self:flex-end"></div>
        </div>
        <div class="quick-bar">
          <button type="button" id="quick-1" class="quick-btn" onclick="sendQuick('1')">Reply 1 (Approve/Confirm)</button>
          <button type="button" id="quick-2" class="quick-btn" onclick="sendQuick('2')">Reply 2 (Decline)</button>
          <button type="button" id="quick-0" class="quick-btn" onclick="sendQuick('0')">Reply 0 (None/Skip)</button>
        </div>
        <form id="mirror-form" class="chat-form">
          <div class="chat-input-row">
            <label for="chat-input" class="sr-only">WhatsApp reply or owner rule</label>
            <input id="chat-input" type="text" placeholder="Type message, rules, or 2=200..." />
            <button type="submit">Send</button>
          </div>
          <div class="chat-attach-row">
            <label for="photo-input" class="attach-label">
              <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="3" width="18" height="18" rx="2" ry="2"></rect><circle cx="8.5" cy="8.5" r="1.5"></circle><polyline points="21 15 16 10 5 21"></polyline></svg>
              <span>Attach rate-card photo</span>
            </label>
            <input id="photo-input" type="file" accept="image/*" title="Upload price list photo" class="sr-only" />
            <span id="photo-filename" class="muted-note">No image selected</span>
          </div>
        </form>
      </section>

      <section class="panel" id="panel-pipeline" data-panel="pipeline">
        <h2>
          <span>2. Sandcovery Report &amp; Pipeline</span>
          <span class="panel-badge" id="pipeline-score-badge">Contract Suite</span>
        </h2>
        <div id="pipeline-body" class="panel-body">
          <div class="skeleton" style="width:60%;height:22px"></div>
          <div class="skeleton" style="width:100%;height:90px"></div>
          <div class="skeleton" style="width:92%;height:18px"></div>
          <div class="skeleton" style="width:86%;height:18px"></div>
        </div>
      </section>

      <section class="panel" id="panel-bookings" data-panel="bookings">
        <h2>
          <span>3. Live Bookings &amp; Proof Links</span>
          <span class="panel-badge" id="bookings-count-badge">0 bookings</span>
        </h2>
        <div class="panel-body">
          <div id="shop-links" class="shop-links">
            <div class="skeleton" style="width:85%;height:18px;margin-bottom:6px"></div>
            <div class="skeleton" style="width:70%;height:16px;margin-bottom:0"></div>
          </div>
          <div id="bookings-body">
            <div class="skeleton" style="width:100%;height:68px"></div>
          </div>
        </div>
      </section>
    </main>
  </div>

  <div id="toast-region" class="toast-region" aria-live="polite" aria-atomic="true"></div>

  <div id="reset-modal" class="modal-backdrop" role="dialog" aria-modal="true" aria-labelledby="reset-modal-title" hidden>
    <div class="modal-card">
      <h3 id="reset-modal-title">Reset Demo Shop</h3>
      <p class="muted-note" style="margin:0">Restores <b>SHREE UNISEX SALON</b> to its seeded state and clears demonstration bookings.</p>
      <form id="reset-modal-form">
        <label for="reset-token-input">Admin token</label>
        <input id="reset-token-input" type="password" autocomplete="off" placeholder="Enter admin token..." required />
        <div class="modal-actions">
          <button type="button" class="btn-outline" onclick="closeResetModal()">Cancel</button>
          <button type="submit" class="btn-red" id="reset-confirm-btn">Reset demo</button>
        </div>
      </form>
    </div>
  </div>

  <script>
    const chatLog = document.getElementById('chat-log');
    const pipelineBody = document.getElementById('pipeline-body');
    const bookingsBody = document.getElementById('bookings-body');
    const shopLinksEl = document.getElementById('shop-links');
    const liveBadge = document.getElementById('live-badge');
    const liveBadgeText = document.getElementById('live-badge-text');
    const callerStream = document.getElementById('caller-stream');
    const askCallerBtn = document.getElementById('ask-caller-btn');
    const callerNeedInput = document.getElementById('caller-need');
    const badgeSandcovery = document.getElementById('badge-sandcovery');
    const badgeBoxlite = document.getElementById('badge-boxlite');
    const badgeWellknown = document.getElementById('badge-wellknown');
    const tryStatus = document.getElementById('try-status');
    const streamStatePill = document.getElementById('stream-state-pill');
    const quick1Btn = document.getElementById('quick-1');
    const tryQuick1Btn = document.getElementById('try-quick-1');
    const stepCard3 = document.getElementById('step-card-3');
    const step3Hint = document.getElementById('step3-hint');
    const pipelineScoreBadge = document.getElementById('pipeline-score-badge');
    const bookingsCountBadge = document.getElementById('bookings-count-badge');
    const photoInput = document.getElementById('photo-input');
    const photoFilename = document.getElementById('photo-filename');
    const toastRegion = document.getElementById('toast-region');
    const resetModal = document.getElementById('reset-modal');
    const resetTokenInput = document.getElementById('reset-token-input');

    const ICON_OK = '<svg class="chk-icon chk-pass" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="20 6 9 17 4 12"></polyline></svg>';
    const ICON_FAIL = '<svg class="chk-icon chk-fail" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="18" y1="6" x2="6" y2="18"></line><line x1="6" y1="6" x2="18" y2="18"></line></svg>';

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

    function showToast(msg, isError = false) {
      const el = document.createElement('div');
      el.className = 'toast' + (isError ? ' toast-error' : '');
      el.textContent = msg;
      toastRegion.appendChild(el);
      setTimeout(() => { el.remove(); }, 3400);
    }

    async function copyText(text, label) {
      try {
        await navigator.clipboard.writeText(text);
        showToast(`Copied ${label || 'link'}`);
      } catch (_) {
        showToast('Copy failed — select text manually', true);
      }
    }

    function switchMobileTab(tab, btn) {
      document.querySelectorAll('.mobile-tab').forEach(b => {
        b.classList.toggle('active', b === btn);
        b.setAttribute('aria-selected', b === btn ? 'true' : 'false');
      });
      document.querySelectorAll('.panel').forEach(p => {
        if (tab === 'all' || p.dataset.panel === tab) {
          p.classList.remove('tab-hidden');
        } else {
          p.classList.add('tab-hidden');
        }
      });
    }

    function setTryStatus(msg, variant = 'ready') {
      tryStatus.textContent = msg;
      tryStatus.className = 'status-chip' + (variant === 'pending' ? ' pending' : variant === 'running' ? ' running' : '');
    }

    photoInput.addEventListener('change', () => {
      photoFilename.textContent = photoInput.files.length ? photoInput.files[0].name : 'No image selected';
    });

    function renderMessages(list) {
      if (!list || !list.length) {
        chatLog.innerHTML = '<div class="empty-state">No WhatsApp messages yet. Send a demo photo or click Ask an AI agent to book.</div>';
        return;
      }
      chatLog.innerHTML = list.map(m => {
        const isIn = m.direction === 'in';
        const ticks = isIn ? '<span aria-hidden="true">✓✓</span>' : '';
        const role = isIn ? 'Owner' : 'Signboard';
        return `<div class="msg ${isIn ? 'in' : 'out'}">${esc(m.text)}<span class="msg-meta">${role} ${ticks}</span></div>`;
      }).join('');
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
          const allChecks = s.checks || [];
          const passedCount = allChecks.filter(c => c.passed).length;
          const totalCount = allChecks.length || 7;
          const allPassed = totalCount > 0 && passedCount === totalCount;
          pipelineScoreBadge.textContent = `${passedCount}/${totalCount} ${allPassed ? 'Passed' : 'Checked'}`;
          const checks = allChecks.map(c =>
            `<div class="chk-row">${c.passed ? ICON_OK : ICON_FAIL}<div><b class="${c.passed ? 'chk-pass' : 'chk-fail'}">${esc(c.name)}</b> — ${esc(c.detail)}</div></div>`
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
              <div class="stage-head">
                <div class="stage-title">${esc(label)} · ${esc(s.provider)}</div>
                <span class="score-pill ${allPassed ? '' : 'fail'}">${passedCount}/${totalCount} checks · ${esc(s.duration_s ?? 0)}s</span>
              </div>
              ${fbBanner}
              <div class="meta-grid">
                <span><b>Provider:</b> <code>${esc(s.provider)}</code></span>
                <span><b>Duration:</b> <code>${esc(s.duration_s ?? 0)}s</code></span>
                <span><b>Route:</b> <code>${esc(routeStr)}</code></span>
                <span><b>Attempts:</b> <code>${esc(attemptsStr)}</code></span>
                ${estStr ? `<span style="grid-column:1/-1"><b>Estimate:</b> <code>${esc(estStr)}</code></span>` : ''}
              </div>
              <div class="attempts-timeline"><span class="tl-label">History:</span> ${esc(timelineStr)}${esc(summarySuffix)}</div>
              <div>${checks}</div>
              ${listsHtml}
            </div>`;
        } else if (key === 'boxlite') {
          if (s.status === 'error') {
            html += `<div id="boxlite-proof" class="stage"><div class="stage-title">${label}</div><div class="chk-fail">✗ ${esc(s.error)}</div></div>`;
          } else {
            html += `
              <div id="boxlite-proof" class="stage">
                <div class="stage-head"><div class="stage-title">${label}</div><span class="info-chip">Box <code>${esc(s.box_id)}</code> · auto_stop: <code>${esc(s.auto_stop)}</code></span></div>
                <div class="kv-row">
                  <span><b>Public URL:</b> <a href="${esc(s.public_url)}" target="_blank" rel="noopener">${esc(s.public_url)}</a></span>
                  <button type="button" class="btn-copy" onclick="copyText('${esc(s.public_url)}', 'BoxLite URL')">Copy</button>
                </div>
              </div>`;
          }
        } else if (key === 'promoted') {
          html += `
            <div class="stage">
              <div class="stage-title" style="margin-bottom:6px">${label}</div>
              <div class="kv-row">
                <span><b>Booking Page:</b> <a href="${esc(s.live_url)}" target="_blank" rel="noopener">${esc(s.live_url)}</a></span>
                <button type="button" class="btn-copy" onclick="copyText('${esc(s.live_url)}', 'Booking Page URL')">Copy</button>
              </div>
              <div class="kv-row">
                <span><b>MCP:</b> <code>${esc(s.mcp_url)}</code></span>
                <button type="button" class="btn-copy" onclick="copyText('${esc(s.mcp_url)}', 'MCP endpoint')">Copy</button>
              </div>
            </div>`;
        } else if (key === 'wellknown') {
          if (s.ok === false || s.status === 'error') {
            html += `<div class="stage"><div class="stage-title">${label}</div><div class="chk-fail">✗ ${esc(s.error || 'Wellknown registration failed')}</div></div>`;
          } else {
            const handle = s.handle || 'shree-unisex-salon';
            const idLabel = [s.handle, s.agent_id].filter(Boolean).join(' / ');
            html += `
              <div class="stage">
                <div class="stage-head">
                  <div class="stage-title">${label}</div>
                  <span class="score-pill ${s.claimVerified ? '' : 'fail'}">${s.claimVerified ? 'Claim verified ✓' : 'Unclaimed'}</span>
                </div>
                <div class="chip-group">
                  <span class="info-chip">Agent: <code>${esc(idLabel)}</code></span>
                  <span class="info-chip">Status: <code>${esc(s.status)}</code></span>
                </div>
                <div style="margin-top:6px">Profile: <a href="https://wellknown.network/agents/${esc(handle)}" target="_blank" rel="noopener">wellknown.network/agents/${esc(handle)}</a></div>
              </div>`;
          }
        } else if (key === 'extract') {
          html += `
            <div class="stage">
              <div class="stage-head"><div class="stage-title">${label}</div><span class="info-chip">${esc(s.status || 'done')}</span></div>
              <div class="chip-group">
                <span class="info-chip">Shop: <b>${esc(s.shop_name || s.slug)}</b></span>
                <span class="info-chip">Slug: <code>${esc(s.slug)}</code></span>
                <span class="info-chip">${esc(s.service_count ?? 0)} services extracted</span>
              </div>
            </div>`;
        } else if (key === 'owner_check') {
          html += `
            <div class="stage">
              <div class="stage-head"><div class="stage-title">${label}</div><span class="info-chip">${esc(s.status || 'approved')} · Spec v${esc(s.spec_version ?? 1)}</span></div>
            </div>`;
        } else if (key === 'rules_generated') {
          html += `
            <div class="stage">
              <div class="stage-head"><div class="stage-title">${label}</div><span class="info-chip">${esc(s.status || 'done')} · Attempt ${esc(s.attempt ?? 1)} · Spec v${esc(s.spec_version ?? 1)}</span></div>
            </div>`;
        } else {
          html += `<div class="stage"><div class="stage-title">${label}</div><div><code>${esc(JSON.stringify(s))}</code></div></div>`;
        }
      }
      pipelineBody.innerHTML = html || '<div class="empty-state">Waiting for shop photo... Send the demo price list or upload your own.</div>';
    }

    function renderBookings(list) {
      const bookings = Array.isArray(list) ? list : [];
      const hasPending = bookings.some(b => b.status === 'pending');
      const hasConfirmed = bookings.some(b => b.status === 'confirmed');
      quick1Btn.classList.toggle('highlight', hasPending);
      tryQuick1Btn.classList.toggle('highlight', hasPending);
      stepCard3.classList.toggle('step-attention', hasPending);
      if (hasPending) {
        step3Hint.textContent = 'Action needed!';
        setTryStatus('Pending booking arrived — tap 1 in Phone Mirror or Step 3 to confirm.', 'pending');
      } else if (hasConfirmed && !askCallerBtn.disabled) {
        step3Hint.textContent = 'Confirmed ✓';
        setTryStatus('Booking confirmed! Chair hold locked and Ed25519 receipt issued.', 'ready');
      } else {
        step3Hint.textContent = 'Waiting for hold';
      }

      bookingsCountBadge.textContent = `${bookings.length} booking${bookings.length === 1 ? '' : 's'}`;
      if (!bookings.length) {
        bookingsBody.innerHTML = '<div class="empty-state">No booking requests yet. Click <b>Ask an AI agent to book</b> above to create a live chair hold.</div>';
        return;
      }
      bookingsBody.innerHTML = bookings.map(b => `
        <div class="booking-card">
          <div class="booking-card-top">
            <div><b>${esc(b.customer_name)}</b> <span class="pill pill-${esc(b.status)}">${esc(b.status)}</span></div>
            <span class="booking-price">₹${esc(b.quote_inr)}</span>
          </div>
          <div>${esc(b.service_id)}${b.variant ? ' (' + esc(b.variant) + ')' : ''}</div>
          <div class="muted-note">${esc(b.start)} · via ${esc(b.agent_name || b.channel)} · <code>${esc(b.id)}</code></div>
        </div>
      `).join('');
    }

    function renderHeaderProofs(data) {
      const stages = (data.pipeline && data.pipeline.stages) || {};
      const stg = stages.staging;
      if (stg && stg.provider) {
        const checks = stg.checks || [];
        const passed = checks.filter(c => c.passed).length;
        const total = checks.length || 7;
        badgeSandcovery.textContent = `Sandcovery staging ✓ ${passed}/${total} (${stg.provider}, ${stg.duration_s ?? 0}s)`;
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
          <div class="kv-row">
            <a href="${esc(promoted.live_url)}" target="_blank" rel="noopener" class="btn-outline" style="flex:1">Open Shop Booking Page ↗</a>
            <button type="button" class="btn-copy" onclick="copyText('${esc(promoted.live_url)}', 'Shop URL')">Copy URL</button>
          </div>
          <div class="kv-row">
            <span style="min-width:0;flex:1"><b>MCP Endpoint:</b> <code>${esc(promoted.mcp_url)}</code></span>
            <button type="button" class="btn-copy" onclick="copyText('${esc(promoted.mcp_url)}', 'MCP endpoint')">Copy</button>
          </div>
          <div class="chip-group">
            <a href="${esc(promoted.live_url)}/.well-known/agent-card.json" target="_blank" rel="noopener" class="info-chip">agent-card.json ↗</a>
            <a href="${esc(promoted.live_url)}/llms.txt" target="_blank" rel="noopener" class="info-chip">llms.txt ↗</a>
          </div>
        `;
      } else {
        shopLinksEl.innerHTML = '<span class="muted-note">No shop promoted yet.</span>';
      }
    }

    function formatArgs(args) {
      const entries = Object.entries(args || {});
      if (!entries.length) return '{}';
      return entries.map(([k, v]) => `${k}=${typeof v === 'string' ? v : JSON.stringify(v)}`).join(', ');
    }

    function formatCallerEvent(evt) {
      if (!evt || !evt.type) return '';
      if (evt.type === 'wellknown_start') {
        return `<div class="c-line"><span class="c-tag">WELLKNOWN</span>Searching Wellknown for: <code>${esc(evt.need)}</code></div>`;
      }
      if (evt.type === 'wellknown_candidates') {
        const rows = (evt.candidates || []).map(c =>
          `<div class="c-sub">[${esc(c.source)}] <b>${esc(c.handle || c.id)}</b> <code>${esc(c.status)}</code> ${c.ours ? '<span class="c-tag ours">OURS</span>' : ''}</div>`
        ).join('');
        return `<div class="c-line"><span class="c-tag">CANDIDATES</span>Found ${(evt.candidates || []).length} candidate(s) · Selected <code>${esc(evt.selected_mcp_url)}</code>${rows}</div>`;
      }
      if (evt.type === 'mcp_connected') {
        return `<div class="c-line"><span class="c-tag ok">MCP</span>Handshake OK (<code>${esc(evt.protocol)}</code>) · tools: <code>${esc((evt.tools || []).join(', '))}</code></div>`;
      }
      if (evt.type === 'tool_call') {
        return `<div class="c-line"><span class="c-tag tool">CALL</span><b>${esc(evt.name)}</b>(<code>${esc(formatArgs(evt.args))}</code>)</div>`;
      }
      if (evt.type === 'tool_result') {
        const txt = JSON.stringify(evt.result || {});
        const shortTxt = txt.length > 220 ? txt.slice(0, 220) + '…' : txt;
        return `<div class="c-line"><span class="c-tag">RESULT</span><code>${esc(evt.name)}</code> → <code>${esc(shortTxt)}</code></div>`;
      }
      if (evt.type === 'booking_pending') {
        return `<div class="c-line"><span class="c-tag warn">HOLD</span>Booking <code>${esc(evt.booking_id)}</code> held at <b>₹${esc(evt.quote_inr)}</b> (<code>${esc(evt.status)}</code>). <b>Tap 1 in Phone Mirror to confirm!</b></div>`;
      }
      if (evt.type === 'booking_decided') {
        const cls = evt.status === 'confirmed' ? 'ok' : 'err';
        return `<div class="c-line"><span class="c-tag ${cls}">DECIDED</span>Booking <code>${esc(evt.booking_id)}</code> is now <b>${esc(evt.status)}</b> (₹${esc(evt.quote_inr)}).</div>`;
      }
      if (evt.type === 'receipt') {
        const r = evt.receipt || {};
        const lv = r.localVerified || {};
        const wkVer = r.wellknownVerify && typeof r.wellknownVerify.verified === 'boolean' ? ` · Wellknown verified=${r.wellknownVerify.verified}` : '';
        const wkId = r.wellknownSubmit && r.wellknownSubmit.id ? ` · Wellknown id=${r.wellknownSubmit.id}` : '';
        return `<div class="c-line"><span class="c-tag ok">RECEIPT</span>Ed25519 hash <code>${esc((r.hash || '').slice(0, 16))}…</code> · local requester=${lv.requester} provider=${lv.provider}${esc(wkVer)}${esc(wkId)}</div>`;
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
      streamStatePill.textContent = data.caller_running ? 'Streaming...' : 'Ready';
    }

    async function sendQuick(val) {
      const fd = new FormData();
      fd.append('text', val);
      const r = await fetch('/api/mirror/send', { method: 'POST', body: fd });
      if (r.ok) {
        showToast(`Sent reply "${val}" to WhatsApp Mirror`);
      } else {
        showToast('Failed to send reply', true);
      }
      refreshState();
    }

    async function sendDemoPhoto() {
      const btn = document.getElementById('send-demo-photo-btn');
      btn.disabled = true;
      setTryStatus('Sending demo price-list photo & extracting services...', 'running');
      try {
        const r = await fetch('/api/demo/send-photo', { method: 'POST' });
        if (!r.ok) {
          const err = await r.json().catch(() => ({}));
          throw new Error(err.detail || 'Failed to send demo photo');
        }
        setTryStatus('Demo photo read! Reply 1 in the Phone Mirror to approve.', 'pending');
        showToast('Demo price-list photo sent');
        await refreshState();
      } catch (e) {
        setTryStatus(e.message, 'pending');
        showToast(e.message, true);
      } finally {
        btn.disabled = false;
      }
    }

    async function askCallerAgent() {
      askCallerBtn.disabled = true;
      streamStatePill.textContent = 'Streaming...';
      callerStream.innerHTML = '<div class="c-line"><span class="c-tag">START</span>Launching server-side AI caller agent...</div>';
      setTryStatus('AI caller agent running — watching Wellknown discovery & MCP tool calls...', 'running');
      try {
        const resp = await fetch('/api/demo/ask-caller', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ need: callerNeedInput.value }),
        });
        if (!resp.ok) {
          const err = await resp.json().catch(() => ({}));
          callerStream.innerHTML += `<div class="c-line"><span class="c-tag err">${resp.status}</span>${esc(err.detail || resp.statusText)}</div>`;
          setTryStatus(err.detail || 'Caller request rejected', 'pending');
          showToast(err.detail || 'Caller request rejected', true);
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
                setTryStatus('Pending booking arrived! Tap 1 in the Phone Mirror to confirm.', 'pending');
              } else if (evt.type === 'booking_decided') {
                setTryStatus(`Booking ${evt.status}!`, 'ready');
              }
            } catch (_) {}
          }
        }
        await refreshState();
      } catch (e) {
        callerStream.innerHTML += `<div class="c-line"><span class="c-tag err">ERR</span>${esc(e.message)}</div>`;
        showToast(e.message, true);
      } finally {
        askCallerBtn.disabled = false;
        streamStatePill.textContent = 'Complete';
      }
    }

    function resetDemo() {
      resetTokenInput.value = '';
      resetModal.hidden = false;
      resetTokenInput.focus();
    }

    function closeResetModal() {
      resetModal.hidden = true;
    }

    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && !resetModal.hidden) closeResetModal();
    });
    resetModal.addEventListener('click', (e) => {
      if (e.target === resetModal) closeResetModal();
    });

    document.getElementById('reset-modal-form').addEventListener('submit', async (e) => {
      e.preventDefault();
      const token = resetTokenInput.value.trim();
      if (!token) return;
      const btn = document.getElementById('reset-confirm-btn');
      btn.disabled = true;
      setTryStatus('Resetting demo shop...', 'running');
      try {
        const resp = await fetch('/api/demo/reset', {
          method: 'POST',
          headers: { 'X-Admin-Token': token },
        });
        if (!resp.ok) {
          const err = await resp.json().catch(() => ({}));
          showToast(err.detail || `Reset failed (${resp.status})`, true);
          setTryStatus('Demo reset unauthorized or failed.', 'pending');
          return;
        }
        closeResetModal();
        callerStream.innerHTML = '<div class="c-line" style="color:#D6C7B2">Demo reset. Click <b>Ask an AI agent to book</b> to run again.</div>';
        streamStatePill.textContent = 'Ready';
        setTryStatus('Demo shop restored to seeded state.', 'ready');
        showToast('Demo shop restored');
        await refreshState();
      } finally {
        btn.disabled = false;
      }
    });

    document.getElementById('try-upload-form').addEventListener('submit', async (e) => {
      e.preventDefault();
      const photo = document.getElementById('try-photo-input');
      if (!photo.files.length) {
        showToast('Please choose an image file first', true);
        return;
      }
      const fd = new FormData();
      fd.append('text', '');
      fd.append('file', photo.files[0]);
      photo.value = '';
      setTryStatus('Uploading custom price-list photo...', 'running');
      await fetch('/api/mirror/send', { method: 'POST', body: fd });
      showToast('Uploaded custom rate-card photo');
      await refreshState();
    });

    document.getElementById('mirror-form').addEventListener('submit', async (e) => {
      e.preventDefault();
      const input = document.getElementById('chat-input');
      const photo = document.getElementById('photo-input');
      if (!input.value.trim() && !photo.files.length) return;
      const fd = new FormData();
      fd.append('text', input.value);
      if (photo.files.length > 0) {
        fd.append('file', photo.files[0]);
      }
      input.value = '';
      photo.value = '';
      photoFilename.textContent = 'No image selected';
      await fetch('/api/mirror/send', { method: 'POST', body: fd });
      await refreshState();
    });

    const es = new EventSource('/api/events');
    es.onopen = () => {
      liveBadge.classList.remove('reconnecting');
      liveBadgeText.textContent = 'Live SSE';
    };
    es.onerror = () => {
      liveBadge.classList.add('reconnecting');
      liveBadgeText.textContent = 'SSE Reconnecting...';
    };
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
