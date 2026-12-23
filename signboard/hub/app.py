"""Owner-facing Hub FastAPI application (port 8800)."""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import threading
import time
from collections import deque
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

import httpx
from fastapi import BackgroundTasks, FastAPI, File, Form, Header, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, StreamingResponse

from signboard import caller_agent, state
from signboard.config import FAVICON_SVG, PROJECT_ROOT, configure_utf8_stdio, get_settings
from signboard.hub.conversation import ConversationEngine
from signboard.hub import whatsapp
from signboard.hub.whatsapp import HubEventBus
from signboard.models import ShopSpec, StagingReport

configure_utf8_stdio()
logger = logging.getLogger(__name__)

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
  <link href="https://fonts.googleapis.com/css2?family=Geist+Mono:wght@400;500&family=Geist:wght@400;500;600;700&family=Rozha+One&display=swap" rel="stylesheet" />
  <style>
    :root {
      /* Warm Hand-Painted Signboard Palette (Daylight) */
      --bg: #FBF4EA;
      --bg-2: #F6E9D8;
      --surface: #FFFFFF;
      --surface-2: #FFF3E2;
      --line: #EBD8C1;
      --line-strong: #D8B892;
      --text: #261711;
      --text-2: #563F31;
      --muted: #75604F;
      --accent: #F5A511;
      --accent-ink: #261711;
      --primary: #C2410C;
      --primary-hover: #9A3412;
      --success: #2E7D4F;
      --success-text: #24663F;
      --success-bg: #E3F3E8;
      --warn: #B45309;
      --warn-text: #9A4506;
      --warn-bg: #FFF1D6;
      --danger: #B42318;
      --danger-bg: #FDE7E4;

      /* Kattha Brown Board & Phone Bezel */
      --board: #2B1912;
      --board-2: #3A2318;
      --board-line: #4D3022;
      --board-text: #FCEFE3;
      --board-muted: #CDB3A1;
      --board-success: #6EE7A8;
      --board-danger: #FCA5A5;

      /* Source / Sponsor Colours on Kattha Board */
      --src-wellknown: #FFB59E;
      --src-mcp: #FFD27A;
      --src-sandcovery: #8FE0C4;
      --src-boxlite: #FFC38A;
      --src-owner: #B5EFC0;
      --src-receipt: #E9C2FF;

      /* Sponsor Colours Darkened for AA on White */
      --src-wellknown-light: #B4441F;
      --src-sandcovery-light: #0F766E;
      --src-boxlite-light: #B45309;

      /* Mini Shop Card (Kattha-Brown Painted Fascia with Saffron Lettering) */
      --fascia: #3A2318;
      --fascia-2: #2B1912;
      --fascia-ink: #F5B316;
      --fascia-facts: #FCEFE3;

      /* WhatsApp Phone Mirror */
      --wa-header: #0B5C4B;
      --wa-bg: #EFE4D4;
      --wa-in: #DCF5C9;
      --wa-out: #FFFFFF;

      /* Type & Motion */
      --font-sans: "Geist", system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
      --font-mono: "Geist Mono", ui-monospace, SFMono-Regular, Menlo, monospace;
      --font-wordmark: "Rozha One", Georgia, serif;
      --ease-out: cubic-bezier(.22, 1, .36, 1);
      --ease-spring: cubic-bezier(.34, 1.4, .64, 1);
      --sign-shadow: 6px 6px 0 #F5A511;
      --sign-shadow-sm: 4px 4px 0 #F5A511;
      --elevated-shadow: 0 24px 48px -20px rgba(38, 23, 17, 0.28);
    }

    *, *::before, *::after { box-sizing: border-box; }
    html { scroll-behavior: smooth; }
    body {
      margin: 0;
      font-family: var(--font-sans);
      font-size: 14px;
      line-height: 1.5;
      background: var(--bg);
      color: var(--text);
      -webkit-font-smoothing: antialiased;
      font-variant-numeric: tabular-nums;
    }
    a { color: var(--primary); text-decoration: none; text-underline-offset: 2px; }
    a:hover { color: var(--primary-hover); text-decoration: underline; }
    code {
      font-family: var(--font-mono);
      font-size: 12.5px;
      color: var(--text);
      overflow-wrap: anywhere;
    }
    :focus-visible {
      outline: 2px solid #C2410C;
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

    .container {
      width: 100%;
      max-width: 1320px;
      margin: 0 auto;
      padding: 0 24px;
    }

    /* 1. Sticky Top Bar (56px) + Slim Demo Strip */
    .topbar {
      position: sticky;
      top: 0;
      z-index: 50;
      height: 56px;
      background: rgba(251, 244, 234, 0.94);
      backdrop-filter: blur(12px);
      -webkit-backdrop-filter: blur(12px);
      border-bottom: 1px solid var(--line);
    }
    .topbar-inner {
      height: 100%;
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 16px;
    }
    .topbar-left {
      display: flex;
      align-items: center;
      gap: 12px;
      min-width: 0;
    }
    .wordmark {
      font-family: var(--font-wordmark);
      font-size: 22px;
      line-height: 1;
      color: var(--primary);
      letter-spacing: 0.01em;
      text-decoration: none;
      flex-shrink: 0;
    }
    .wordmark:hover { color: var(--primary-hover); text-decoration: none; }
    .demo-pill {
      display: inline-flex;
      align-items: center;
      background: var(--accent);
      color: var(--accent-ink);
      font-size: 11px;
      font-weight: 700;
      letter-spacing: 0.05em;
      padding: 2px 7px;
      border-radius: 4px;
      flex-shrink: 0;
    }
    .topbar-right {
      display: flex;
      align-items: center;
      gap: 12px;
      min-width: 0;
    }
    .topbar-links {
      display: flex;
      align-items: center;
      gap: 14px;
    }
    .proof-link-item {
      display: inline-flex;
      align-items: center;
      gap: 4px;
      font-size: 13px;
      color: var(--text-2);
    }
    .proof-link-item a {
      color: var(--text-2);
      font-weight: 500;
    }
    .proof-link-item a:hover {
      color: var(--primary);
    }
    .icon-copy-btn {
      display: inline-flex;
      align-items: center;
      justify-content: center;
      width: 26px;
      height: 26px;
      padding: 0;
      border: 1px solid transparent;
      border-radius: 4px;
      background: transparent;
      color: var(--muted);
      cursor: pointer;
      transition: color 120ms ease, background-color 120ms ease, border-color 120ms ease;
    }
    .icon-copy-btn:hover {
      color: var(--text);
      background: var(--surface-2);
      border-color: var(--line);
    }
    .sse-status {
      display: inline-flex;
      align-items: center;
      gap: 7px;
      padding: 4px 10px;
      border-radius: 4px;
      background: var(--surface);
      border: 1px solid var(--line);
      font-size: 12px;
      font-weight: 500;
      color: var(--text-2);
      white-space: nowrap;
    }
    .sse-dot {
      width: 7px;
      height: 7px;
      border-radius: 50%;
      background: var(--success);
      flex-shrink: 0;
    }
    .sse-status.reconnecting .sse-dot { background: var(--warn); }

    .links-mobile {
      display: none;
      position: relative;
    }
    .links-mobile summary {
      list-style: none;
      cursor: pointer;
      min-height: 36px;
      padding: 6px 10px;
      border-radius: 8px;
      border: 1px solid var(--line);
      background: var(--surface);
      color: var(--text);
      font-size: 13px;
      font-weight: 500;
      display: inline-flex;
      align-items: center;
      gap: 6px;
    }
    .links-mobile summary::-webkit-details-marker { display: none; }
    .links-mobile-menu {
      position: absolute;
      right: 0;
      top: calc(100% + 6px);
      min-width: 220px;
      background: var(--surface);
      border: 2px solid var(--text);
      border-radius: 12px;
      padding: 8px;
      box-shadow: var(--sign-shadow-sm);
      display: flex;
      flex-direction: column;
      gap: 4px;
      z-index: 60;
    }
    .links-mobile-menu .proof-link-item {
      justify-content: space-between;
      padding: 6px 8px;
      border-radius: 6px;
    }
    .links-mobile-menu .proof-link-item:hover {
      background: var(--surface-2);
    }

    .demo-banner {
      background: var(--bg-2);
      border-bottom: 1px solid var(--line);
      font-size: 12px;
      color: var(--text-2);
    }
    .demo-banner-inner {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      padding-top: 6px;
      padding-bottom: 6px;
      flex-wrap: wrap;
    }
    .demo-banner-inner > span {
      min-width: 0;
      overflow-wrap: anywhere;
    }
    .muted-note { font-size: 12px; color: var(--muted); }

    /* Buttons */
    button {
      font-family: var(--font-sans);
      cursor: pointer;
      touch-action: manipulation;
    }
    .btn-ghost {
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 6px;
      min-height: 36px;
      padding: 6px 12px;
      border-radius: 8px;
      border: 1px solid var(--line-strong);
      background: var(--surface);
      color: var(--text);
      font-size: 13px;
      font-weight: 500;
      transition: background-color 120ms ease, border-color 120ms ease, transform 80ms ease;
    }
    .btn-ghost:hover:not(:disabled) { background: var(--surface-2); border-color: var(--text); }
    .btn-ghost:active:not(:disabled) { transform: translateY(1px); }
    .btn-ghost:disabled { opacity: 0.5; cursor: not-allowed; }

    .btn-secondary {
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 8px;
      min-height: 40px;
      padding: 8px 14px;
      border-radius: 8px;
      border: 1px solid var(--line-strong);
      background: var(--surface);
      color: var(--text);
      font-size: 13px;
      font-weight: 500;
      transition: background-color 120ms ease, border-color 120ms ease, transform 80ms ease;
    }
    .btn-secondary:hover:not(:disabled) { background: var(--surface-2); border-color: var(--text); }
    .btn-secondary:active:not(:disabled) { transform: translateY(1px); }
    .btn-secondary:disabled { opacity: 0.5; cursor: not-allowed; }

    .btn-copy {
      display: inline-flex;
      align-items: center;
      gap: 4px;
      min-height: 28px;
      padding: 3px 8px;
      border-radius: 4px;
      border: 1px solid var(--line-strong);
      background: var(--surface-2);
      color: var(--text);
      font-size: 12px;
      font-weight: 500;
      transition: background-color 120ms ease, color 120ms ease, border-color 120ms ease;
    }
    .btn-copy:hover { background: var(--bg-2); border-color: var(--text); }

    /* Primary Vermilion CTA with 5s saffron/vermilion conic shimmer border */
    @property --shimmer-angle {
      syntax: "<angle>";
      initial-value: 0deg;
      inherits: false;
    }
    .cta-shimmer-wrap {
      position: relative;
      display: inline-flex;
      padding: 2px;
      border-radius: 10px;
      background: conic-gradient(from var(--shimmer-angle), #F5A511 0deg, #FFD27A 55deg, #C2410C 135deg, #9A3412 240deg, #F5A511 360deg);
    }
    .cta-shimmer-wrap.is-running {
      background: var(--line-strong);
    }
    .btn-primary-marigold {
      display: inline-flex;
      align-items: center;
      justify-content: center;
      gap: 8px;
      min-height: 40px;
      padding: 8px 16px;
      border-radius: 8px;
      border: none;
      background: var(--primary);
      color: #FFFFFF;
      font-size: 14px;
      font-weight: 600;
      transition: background-color 120ms ease, transform 80ms ease;
      white-space: nowrap;
    }
    .btn-primary-marigold:hover:not(:disabled) { background: var(--primary-hover); }
    .btn-primary-marigold:active:not(:disabled) { transform: translateY(1px); }
    .btn-primary-marigold:disabled { opacity: 0.6; cursor: not-allowed; }

    @media (prefers-reduced-motion: no-preference) {
      .cta-shimmer-wrap:not(.is-running) {
        animation: cta-conic 5s linear infinite;
      }
      @keyframes cta-conic {
        to { --shimmer-angle: 360deg; }
      }
    }

    /* 2. Hero = The Transformation */
    .hero-section {
      padding: 28px 0 24px;
      border-bottom: 1px solid var(--line);
    }
    .hero-header {
      margin-bottom: 20px;
    }
    .hero-h1 {
      margin: 0 0 8px;
      font-size: 48px;
      font-weight: 600;
      line-height: 1.05;
      letter-spacing: -0.02em;
      color: var(--text);
    }
    .hero-line {
      display: inline-block;
    }
    .hero-sub {
      margin: 0;
      font-size: 16px;
      color: var(--text-2);
      max-width: 720px;
    }

    /* Elevated Hero Board with pointer spotlight & hand-painted sign shadow */
    .hero-board {
      position: relative;
      background: var(--surface);
      border: 2px solid #261711;
      border-radius: 16px;
      padding: 20px 24px;
      box-shadow: var(--sign-shadow);
      overflow: hidden;
      --mx: 50%;
      --my: 50%;
    }
    .hero-board::before {
      content: "";
      position: absolute;
      inset: 0;
      pointer-events: none;
      background: radial-gradient(360px circle at var(--mx) var(--my), rgba(245, 165, 17, 0.12), transparent 70%);
      opacity: 0;
      transition: opacity 200ms ease-out;
    }
    .hero-board:hover::before { opacity: 1; }

    .hero-board-grid {
      position: relative;
      z-index: 1;
      display: grid;
      grid-template-columns: 160px minmax(0, 1fr) 268px;
      gap: 24px;
      align-items: center;
    }

    /* Left: Price-list counter photo */
    .photo-stage {
      display: flex;
      flex-direction: column;
      align-items: center;
      gap: 8px;
    }
    .photo-frame {
      display: block;
      padding: 6px;
      background: #FFFFFF;
      border-radius: 8px;
      border: 2px solid #261711;
      box-shadow: 4px 4px 0 #F5A511;
      transform: rotate(-2deg);
      transition: transform 200ms var(--ease-out);
    }
    .photo-frame:hover { transform: rotate(0deg); }
    .demo-thumb {
      display: block;
      width: 112px;
      height: 132px;
      object-fit: cover;
      border-radius: 4px;
    }
    .photo-caption {
      font-size: 12px;
      color: var(--muted);
      text-align: center;
    }

    /* Center: 6-stage Pipeline Connector Track */
    .pipeline-track-wrap {
      min-width: 0;
      padding: 8px 4px;
    }
    .pipeline-track {
      display: grid;
      grid-template-columns: repeat(6, minmax(0, 1fr));
      gap: 0;
      position: relative;
      align-items: start;
    }
    .pipe-step {
      position: relative;
      display: flex;
      flex-direction: column;
      align-items: center;
      text-align: center;
      padding: 0 4px;
      z-index: 1;
    }
    /* Base connector line between nodes */
    .pipe-step::before {
      content: "";
      position: absolute;
      top: 11px;
      left: -50%;
      right: 50%;
      height: 2px;
      background: var(--line-strong);
      z-index: 0;
    }
    .pipe-step:first-child::before { display: none; }
    /* Filled connector line */
    .pipe-step::after {
      content: "";
      position: absolute;
      top: 11px;
      left: -50%;
      right: 50%;
      height: 2px;
      background: var(--primary);
      transform: scaleX(0);
      transform-origin: left center;
      transition: transform 420ms var(--ease-out);
      z-index: 0;
    }
    .pipe-step:first-child::after { display: none; }
    .pipe-step[data-state="done"]::after,
    .pipe-step[data-state="active"]::after {
      transform: scaleX(1);
    }
    .pipe-step[data-state="active"]::after {
      background: linear-gradient(90deg, var(--primary) 0%, var(--accent) 100%);
    }

    .pipe-packet {
      display: none;
      position: absolute;
      top: 9px;
      left: -50%;
      width: 28px;
      height: 6px;
      border-radius: 4px;
      background: linear-gradient(90deg, transparent, var(--accent), #FFFFFF);
      z-index: 2;
      pointer-events: none;
    }
    .pipe-step[data-state="active"] .pipe-packet {
      display: block;
    }
    .pipe-step:first-child .pipe-packet { display: none; }

    .pipe-node {
      position: relative;
      z-index: 3;
      width: 24px;
      height: 24px;
      border-radius: 50%;
      background: var(--surface-2);
      border: 2px solid var(--line-strong);
      display: flex;
      align-items: center;
      justify-content: center;
      transition: background-color 220ms ease, border-color 220ms ease, box-shadow 220ms ease;
    }
    .pipe-step[data-state="active"] .pipe-node {
      background: var(--accent);
      border-color: #261711;
      box-shadow: 0 0 0 4px rgba(245, 165, 17, 0.25);
    }
    .pipe-step[data-state="active"] .pipe-node::after {
      content: "";
      width: 8px;
      height: 8px;
      border-radius: 50%;
      background: #261711;
    }
    .pipe-step[data-state="done"] .pipe-node {
      background: var(--primary);
      border-color: var(--primary);
      color: #FFFFFF;
    }
    .pipe-step[data-state="error"] .pipe-node {
      background: var(--danger);
      border-color: var(--danger);
      color: #FFFFFF;
    }
    .pipe-tick {
      width: 13px;
      height: 13px;
      opacity: 0;
    }
    .pipe-step[data-state="done"] .pipe-tick {
      opacity: 1;
    }
    .pipe-step[data-state="done"] .pipe-tick path {
      stroke-dasharray: 24;
      stroke-dashoffset: 0;
    }
    .pipe-step.just-done .pipe-tick path {
      animation: draw-tick 300ms var(--ease-out) forwards;
    }
    .pipe-label {
      margin-top: 8px;
      font-size: 13px;
      font-weight: 500;
      color: var(--text);
      line-height: 1.25;
    }
    .pipe-step[data-state="pending"] .pipe-label { color: var(--muted); }
    .pipe-sponsor {
      margin-top: 2px;
      font-size: 12px;
      color: var(--muted);
      line-height: 1.2;
    }
    .pipe-sponsor[data-src="sandcovery"] { color: var(--src-sandcovery-light); font-weight: 500; }
    .pipe-sponsor[data-src="boxlite"] { color: var(--src-boxlite-light); font-weight: 500; }
    .pipe-sponsor[data-src="wellknown"] { color: var(--src-wellknown-light); font-weight: 500; }

    /* Right: Mini Live-Shop Card (Kattha-Brown Fascia Colours) */
    .mini-shop-card {
      background: linear-gradient(180deg, var(--fascia) 0%, var(--fascia-2) 100%);
      border: 2px solid #261711;
      border-radius: 12px;
      padding: 14px 16px;
      color: var(--fascia-ink);
      display: flex;
      flex-direction: column;
      gap: 10px;
    }
    .mini-shop-head {
      display: flex;
      align-items: flex-start;
      justify-content: space-between;
      gap: 8px;
    }
    .mini-shop-name {
      font-family: var(--font-wordmark);
      font-size: 20px;
      line-height: 1.1;
      color: var(--fascia-ink);
      padding-bottom: 6px;
      border-bottom: 2px solid #E0561B;
    }
    .mini-wk-flag {
      display: inline-flex;
      align-items: center;
      gap: 5px;
      padding: 2px 7px;
      border-radius: 4px;
      background: #F5B316;
      border: 1px solid #F5B316;
      color: #261711;
      font-size: 12px;
      font-weight: 600;
      white-space: nowrap;
      text-decoration: none;
    }
    .mini-wk-flag:hover { background: #FFD27A; border-color: #FFD27A; color: #261711; text-decoration: none; }
    .mini-mcp-box {
      background: var(--board);
      border: 1px solid var(--board-line);
      border-radius: 8px;
      padding: 8px 10px;
    }
    .mini-mcp-label {
      font-size: 12px;
      color: var(--board-muted);
      margin-bottom: 2px;
    }
    .mini-mcp-url {
      display: block;
      font-family: var(--font-mono);
      font-size: 12px;
      color: var(--src-mcp);
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }
    .mini-shop-actions {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      font-size: 12px;
    }
    .mini-shop-actions a {
      color: var(--fascia-facts);
      font-weight: 600;
    }
    .mini-shop-card .btn-copy {
      background: #FFF8EE;
      border: 1px solid #261711;
      color: #261711;
    }
    .mini-shop-card .btn-copy:hover {
      background: #FFFFFF;
    }
    .mini-proof-row {
      display: flex;
      gap: 12px;
      flex-wrap: wrap;
      font-size: 12px;
    }
    .mini-proof-row a {
      color: var(--fascia-facts);
      font-weight: 500;
    }

    /* Command Strip directly below Hero Board */
    .command-strip {
      margin-top: 16px;
      display: grid;
      grid-template-columns: auto minmax(0, 1fr) auto;
      gap: 12px;
      align-items: center;
      padding: 12px 16px;
      border: 1px solid var(--line-strong);
      border-radius: 12px;
      background: var(--bg-2);
    }
    .cmd-group {
      display: flex;
      align-items: center;
      gap: 8px;
      flex-wrap: wrap;
      min-width: 0;
    }
    .cmd-caller {
      display: flex;
      align-items: center;
      gap: 8px;
      min-width: 0;
    }
    .cmd-caller input[type="text"] {
      flex: 1;
      min-width: 200px;
      min-height: 40px;
      padding: 8px 12px;
      border: 1px solid var(--line-strong);
      border-radius: 8px;
      background: var(--surface);
      color: var(--text);
      font-family: var(--font-sans);
      font-size: 14px;
    }
    .cmd-caller input[type="text"]:focus {
      outline: none;
      border-color: var(--primary);
      box-shadow: 0 0 0 2px rgba(194, 65, 12, 0.22);
    }
    .cmd-approve {
      display: flex;
      align-items: center;
      gap: 8px;
      padding-left: 12px;
      border-left: 1px solid var(--line-strong);
    }
    .cmd-approve.step-attention .quick-btn#try-quick-1 {
      background: var(--accent);
      color: var(--accent-ink);
      border-color: #261711;
    }
    .cmd-status-bar {
      margin-top: 10px;
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      flex-wrap: wrap;
      font-size: 13px;
    }
    .status-chip {
      display: inline-flex;
      align-items: center;
      gap: 8px;
      color: var(--text-2);
    }
    .status-chip::before {
      content: "";
      width: 7px;
      height: 7px;
      border-radius: 50%;
      background: var(--success);
      flex-shrink: 0;
    }
    .status-chip.pending { color: var(--warn-text); }
    .status-chip.pending::before { background: var(--warn); }
    .status-chip.running { color: var(--primary); }
    .status-chip.running::before { background: var(--primary); }
    .upload-inline {
      display: inline-flex;
      align-items: center;
      gap: 6px;
    }
    .upload-label-btn {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      min-height: 40px;
      padding: 8px 12px;
      border-radius: 8px;
      border: 1px solid var(--line-strong);
      background: var(--surface);
      color: var(--text-2);
      font-size: 13px;
      font-weight: 500;
      cursor: pointer;
    }
    .upload-label-btn:hover { background: var(--surface-2); color: var(--text); border-color: var(--text); }

    /* 3. Workbench (7 cols stream / 5 cols fixed-360px sticky phone) */
    .workbench-section {
      padding: 32px 0;
      border-bottom: 1px solid var(--line);
    }
    .workbench-grid {
      display: grid;
      grid-template-columns: repeat(12, minmax(0, 1fr));
      gap: 24px;
      align-items: start;
    }
    .stream-col {
      grid-column: span 7;
      min-width: 0;
    }
    .phone-col {
      grid-column: span 5;
      min-width: 0;
      position: sticky;
      top: 72px;
      display: flex;
      justify-content: center;
    }

    /* Live Agent Event Stream (Kattha Brown Board + 24px radial dot grid at 7% #FCEFE3) */
    .stream-shell {
      position: relative;
      background-color: var(--board);
      color: var(--board-text);
      border: 2px solid #261711;
      border-radius: 12px;
      overflow: hidden;
      display: flex;
      flex-direction: column;
      height: 440px;
    }
    .stream-shell code {
      color: var(--board-text);
    }
    .stream-shell::before {
      content: "";
      position: absolute;
      inset: 0;
      pointer-events: none;
      background-image: radial-gradient(rgba(252, 239, 227, 0.07) 1px, transparent 1px);
      background-size: 24px 24px;
      -webkit-mask-image: radial-gradient(ellipse at 50% 45%, black 35%, transparent 90%);
      mask-image: radial-gradient(ellipse at 50% 45%, black 35%, transparent 90%);
    }
    .stream-topbar {
      position: relative;
      z-index: 1;
      height: 42px;
      padding: 0 14px;
      background: var(--board-2);
      border-bottom: 1px solid var(--board-line);
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
    }
    .stream-title-group {
      display: flex;
      align-items: center;
      gap: 8px;
      min-width: 0;
    }
    .stream-live-dot {
      width: 8px;
      height: 8px;
      border-radius: 50%;
      background: var(--accent);
      flex-shrink: 0;
    }
    .stream-title {
      font-size: 13px;
      font-weight: 600;
      color: var(--board-text);
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }
    .stream-meta {
      display: flex;
      align-items: center;
      gap: 10px;
      font-size: 12px;
      color: var(--board-muted);
    }
    .stream-live-pill {
      padding: 2px 7px;
      border-radius: 4px;
      background: var(--board);
      border: 1px solid var(--board-line);
      color: var(--board-text);
      font-size: 12px;
      font-weight: 500;
    }
    .caller-stream {
      position: relative;
      z-index: 1;
      flex: 1;
      overflow-y: auto;
      padding: 12px 14px;
      font-family: var(--font-mono);
      font-size: 13px;
      line-height: 1.5;
      display: flex;
      flex-direction: column;
      gap: 6px;
    }
    .c-line {
      position: relative;
      padding: 7px 10px 7px 12px;
      border-left: 3px solid var(--board-line);
      border-radius: 4px;
      background: transparent;
      overflow-wrap: anywhere;
    }
    .c-line[data-source="wellknown"] { border-left-color: var(--src-wellknown); }
    .c-line[data-source="mcp"] { border-left-color: var(--src-mcp); }
    .c-line[data-source="sandcovery"] { border-left-color: var(--src-sandcovery); }
    .c-line[data-source="boxlite"] { border-left-color: var(--src-boxlite); }
    .c-line[data-source="owner"] { border-left-color: var(--src-owner); }
    .c-line[data-source="receipt"] { border-left-color: var(--src-receipt); }
    .c-line[data-source="error"] { border-left-color: var(--board-danger); }

    .c-row-head {
      display: flex;
      align-items: baseline;
      gap: 8px;
      flex-wrap: wrap;
    }
    .c-time {
      font-size: 12px;
      color: var(--board-muted);
      flex-shrink: 0;
    }
    .c-tag {
      display: inline-block;
      padding: 1px 6px;
      border-radius: 4px;
      font-size: 11px;
      font-weight: 500;
      background: var(--board-2);
      color: var(--board-text);
      flex-shrink: 0;
    }
    .c-line[data-source="wellknown"] .c-tag { color: var(--src-wellknown); }
    .c-line[data-source="mcp"] .c-tag { color: var(--src-mcp); }
    .c-line[data-source="sandcovery"] .c-tag { color: var(--src-sandcovery); }
    .c-line[data-source="boxlite"] .c-tag { color: var(--src-boxlite); }
    .c-line[data-source="owner"] .c-tag { color: var(--src-owner); }
    .c-line[data-source="receipt"] .c-tag { color: var(--src-receipt); }
    .c-line[data-source="error"] .c-tag { color: var(--board-danger); }
    .c-tag.ours { color: var(--board-success); border: 1px solid rgba(110, 231, 168, 0.4); }
    .c-body {
      color: var(--board-text);
      flex: 1;
      min-width: 0;
    }
    .c-sub {
      margin-top: 4px;
      padding-left: 10px;
      border-left: 1px solid var(--board-line);
      color: var(--board-muted);
      font-size: 12px;
    }
    .c-expand {
      background: transparent;
      border: none;
      padding: 0 4px;
      color: var(--src-mcp);
      font-family: var(--font-mono);
      font-size: 12px;
      cursor: pointer;
    }
    .c-expand:hover { text-decoration: underline; }
    .stream-empty {
      margin: auto 0;
      text-align: center;
      color: var(--board-muted);
      font-family: var(--font-sans);
      font-size: 14px;
      padding: 24px 16px;
    }
    .stream-shell .skeleton {
      background: linear-gradient(90deg, var(--board-2) 25%, var(--board-line) 50%, var(--board-2) 75%);
      background-size: 200% 100%;
    }

    /* Fixed 360px Realistic Phone Mirror (Kattha Brown Bezel) */
    .phone-frame {
      width: 360px;
      max-width: 100%;
      background: var(--board);
      border: 8px solid var(--board-2);
      outline: 2px solid #261711;
      border-radius: 36px;
      overflow: hidden;
      box-shadow: var(--elevated-shadow);
      display: flex;
      flex-direction: column;
    }
    .wa-topbar {
      background: var(--wa-header);
      color: #FFF8EE;
      padding: 12px 14px;
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
    }
    .wa-contact {
      display: flex;
      align-items: center;
      gap: 10px;
      min-width: 0;
    }
    .wa-avatar {
      width: 34px;
      height: 34px;
      border-radius: 50%;
      background: var(--fascia);
      color: var(--fascia-ink);
      font-family: var(--font-wordmark);
      font-size: 15px;
      display: flex;
      align-items: center;
      justify-content: center;
      border: 1.5px solid #261711;
      flex-shrink: 0;
    }
    .wa-name {
      font-size: 14px;
      font-weight: 600;
      line-height: 1.2;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }
    .wa-status {
      font-size: 12px;
      color: #D6EFE6;
    }
    .chat-log {
      height: 330px;
      padding: 12px;
      background: var(--wa-bg);
      background-image: radial-gradient(rgba(38, 23, 17, 0.06) 1px, transparent 1px);
      background-size: 16px 16px;
      overflow-y: auto;
      display: flex;
      flex-direction: column;
      gap: 8px;
    }
    .chat-log .skeleton {
      background: linear-gradient(90deg, var(--line) 25%, #FFF8EE 50%, var(--line) 75%);
      background-size: 200% 100%;
    }
    .msg {
      position: relative;
      min-width: 96px;
      max-width: 82%;
      padding: 8px 10px 20px;
      border-radius: 10px;
      white-space: pre-wrap;
      font-size: 13px;
      line-height: 1.4;
      color: #261711;
      box-shadow: 0 1px 2px rgba(38, 23, 17, 0.12);
      overflow-wrap: anywhere;
    }
    .msg.in {
      align-self: flex-end;
      background: var(--wa-in);
      border-top-right-radius: 2px;
      transform-origin: bottom right;
    }
    .msg.out {
      align-self: flex-start;
      background: var(--wa-out);
      border-top-left-radius: 2px;
      transform-origin: bottom left;
    }
    .msg-meta {
      position: absolute;
      right: 8px;
      bottom: 3px;
      font-size: 11px;
      color: #563F31;
      display: inline-flex;
      align-items: center;
      gap: 3px;
      white-space: nowrap;
    }
    .quick-bar {
      display: grid;
      grid-template-columns: repeat(3, minmax(0, 1fr));
      gap: 6px;
      padding: 8px 10px;
      background: var(--bg-2);
      border-top: 1px solid var(--line-strong);
    }
    .quick-btn {
      min-height: 36px;
      min-width: 44px;
      padding: 5px 10px;
      border-radius: 8px;
      border: 1px solid var(--line-strong);
      background: var(--surface);
      color: var(--text);
      font-size: 12px;
      font-weight: 600;
      transition: background-color 120ms ease, transform 80ms ease;
    }
    .quick-btn:hover { background: var(--surface-2); border-color: var(--text); }
    .quick-btn:active { transform: translateY(1px); }
    .quick-btn.highlight {
      background: var(--accent);
      color: var(--accent-ink);
      border-color: #261711;
    }
    .chat-form {
      display: flex;
      flex-direction: column;
      gap: 6px;
      padding: 8px 10px 10px;
      background: var(--surface);
      border-top: 1px solid var(--line-strong);
    }
    .chat-input-row {
      display: flex;
      gap: 6px;
      align-items: center;
    }
    .chat-input-row input[type="text"] {
      flex: 1;
      min-width: 0;
      min-height: 38px;
      padding: 7px 10px;
      border: 1px solid var(--line-strong);
      border-radius: 8px;
      background: #FFF8EE;
      color: var(--text);
      font-family: var(--font-sans);
      font-size: 14px;
    }
    .chat-input-row button {
      min-height: 38px;
      padding: 7px 12px;
      border: none;
      border-radius: 8px;
      background: var(--primary);
      color: #FFFFFF;
      font-size: 13px;
      font-weight: 600;
    }
    .chat-input-row button:hover { background: var(--primary-hover); }
    .chat-attach-row {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      font-size: 12px;
      color: var(--text-2);
    }
    .attach-label {
      display: inline-flex;
      align-items: center;
      gap: 5px;
      padding: 4px 8px;
      border-radius: 6px;
      border: 1px solid var(--line-strong);
      background: var(--surface-2);
      color: var(--text);
      font-size: 12px;
      font-weight: 500;
      cursor: pointer;
    }

    /* 4. Bottom Row (7 cols Sandcovery Panel / 5 cols Live Bookings Ledger on hairlines) */
    .bottom-section {
      padding: 32px 0 56px;
    }
    .bottom-grid {
      display: grid;
      grid-template-columns: repeat(12, minmax(0, 1fr));
      gap: 24px;
      align-items: start;
    }
    .sandcovery-col {
      grid-column: span 7;
      min-width: 0;
    }
    .bookings-col {
      grid-column: span 5;
      min-width: 0;
    }

    /* Elevated Surface #3: Sandcovery Report Panel */
    .sandcovery-panel {
      background: var(--surface);
      border: 2px solid #261711;
      border-radius: 12px;
      padding: 20px;
      box-shadow: var(--sign-shadow-sm);
    }
    .section-head {
      display: flex;
      align-items: baseline;
      justify-content: space-between;
      gap: 12px;
      flex-wrap: wrap;
      margin-bottom: 14px;
    }
    .section-head h2 {
      margin: 0;
      font-size: 20px;
      font-weight: 600;
      color: var(--text);
      letter-spacing: -0.01em;
    }
    .score-pill {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      padding: 3px 9px;
      border-radius: 4px;
      font-size: 12px;
      font-weight: 600;
      background: var(--success-bg);
      color: var(--success-text);
    }
    .score-pill.fail {
      background: var(--danger-bg);
      color: var(--danger);
    }
    .sc-meta-row {
      display: flex;
      align-items: center;
      gap: 16px;
      flex-wrap: wrap;
      padding: 10px 0;
      border-top: 1px solid var(--line);
      border-bottom: 1px solid var(--line);
      margin-bottom: 12px;
      font-size: 13px;
      color: var(--text-2);
    }
    .sc-duration-val {
      display: inline-block;
      min-width: 62px;
      font-family: var(--font-mono);
      font-weight: 500;
      color: var(--text);
    }
    .fallback-banner {
      margin: 0 0 12px;
      padding: 8px 12px;
      border-radius: 8px;
      border-left: 3px solid var(--warn);
      background: var(--warn-bg);
      color: var(--warn-text);
      font-size: 13px;
      font-weight: 500;
    }
    .checks-list {
      display: flex;
      flex-direction: column;
    }
    .chk-row {
      display: flex;
      align-items: flex-start;
      gap: 10px;
      padding: 9px 0;
      border-bottom: 1px solid var(--line);
      font-size: 13px;
      line-height: 1.4;
    }
    .chk-row:last-child { border-bottom: none; }
    .chk-icon { flex-shrink: 0; margin-top: 2px; }
    .chk-pass { color: var(--success); }
    .chk-fail { color: var(--danger); }
    .chk-detail { color: var(--text-2); }

    /* Inline Attempts & Demand Gaps (no tabs, no nested boxes) */
    .sc-inline-block {
      margin-top: 16px;
      padding-top: 14px;
      border-top: 1px solid var(--line);
    }
    .sc-inline-title {
      font-size: 13px;
      font-weight: 600;
      color: var(--text);
      margin-bottom: 6px;
    }
    .attempts-timeline {
      font-size: 13px;
      color: var(--text-2);
      line-height: 1.5;
    }
    .inline-lists {
      display: flex;
      flex-direction: column;
      gap: 10px;
      margin-top: 12px;
    }
    .inline-list-row {
      display: flex;
      align-items: baseline;
      gap: 10px;
      padding: 6px 0;
      border-top: 1px solid var(--line);
      font-size: 13px;
      flex-wrap: wrap;
    }
    .inline-list-row b {
      min-width: 130px;
      color: var(--text);
      font-weight: 600;
    }
    .inline-list-row.is-warn b,
    .inline-list-row.is-warn span { color: var(--warn-text); }
    .inline-list-row.is-fail b,
    .inline-list-row.is-fail span { color: var(--danger); }

    .progress-stream {
      padding: 12px;
      border-left: 3px solid var(--src-sandcovery-light);
      background: var(--surface-2);
      border-radius: 8px;
      margin-bottom: 12px;
      font-size: 13px;
    }
    .progress-step { margin: 4px 0; color: var(--text-2); }

    /* Live Bookings Ledger (NO outer card; rows on hairlines) */
    .bookings-ledger {
      border-top: 1px solid var(--line);
    }
    .booking-row {
      padding: 12px 10px;
      border-bottom: 1px solid var(--line);
      display: flex;
      flex-direction: column;
      gap: 4px;
      transition: background-color 120ms ease;
    }
    .booking-row:hover { background: var(--surface-2); }
    .booking-row-top {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 10px;
      flex-wrap: wrap;
    }
    .booking-customer {
      font-size: 14px;
      font-weight: 600;
      color: var(--text);
      display: inline-flex;
      align-items: center;
      gap: 8px;
    }
    .booking-price {
      font-size: 14px;
      font-weight: 600;
      color: var(--text);
    }
    .booking-svc {
      font-size: 13px;
      color: var(--text-2);
    }
    .booking-meta {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 8px;
      flex-wrap: wrap;
      font-size: 12px;
      color: var(--muted);
    }
    .pill {
      display: inline-block;
      padding: 2px 7px;
      border-radius: 4px;
      font-size: 11px;
      font-weight: 600;
      text-transform: uppercase;
      letter-spacing: 0.03em;
      transition: background-color 200ms ease, color 200ms ease;
    }
    .pill-pending { background: var(--warn-bg); color: var(--warn-text); }
    .pill-confirmed { background: var(--success-bg); color: var(--success-text); }
    .pill-declined { background: var(--danger-bg); color: var(--danger); }

    .empty-state {
      padding: 20px 12px;
      text-align: center;
      color: var(--muted);
      font-size: 13px;
    }

    /* Skeleton Shimmer */
    .skeleton {
      height: 14px;
      border-radius: 4px;
      background: linear-gradient(90deg, var(--bg-2) 25%, var(--surface-2) 50%, var(--bg-2) 75%);
      background-size: 200% 100%;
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
      max-width: min(340px, calc(100vw - 32px));
    }
    .toast {
      background: var(--surface);
      color: var(--text);
      border: 2px solid #261711;
      border-left: 4px solid var(--success);
      border-radius: 8px;
      padding: 10px 14px;
      font-size: 13px;
      font-weight: 500;
      box-shadow: var(--sign-shadow-sm);
    }
    .toast.toast-error { border-left-color: var(--danger); }

    .modal-backdrop {
      position: fixed;
      inset: 0;
      background: rgba(38, 23, 17, 0.65);
      display: flex;
      align-items: center;
      justify-content: center;
      padding: 16px;
      z-index: 1000;
    }
    .modal-backdrop[hidden] { display: none; }
    .modal-card {
      background: var(--surface);
      border: 2px solid #261711;
      border-radius: 12px;
      max-width: 420px;
      width: 100%;
      padding: 20px;
      box-shadow: var(--sign-shadow);
    }
    .modal-card h3 {
      margin: 0 0 6px;
      font-size: 18px;
      font-weight: 600;
      color: var(--text);
    }
    .modal-card label {
      display: block;
      font-size: 13px;
      font-weight: 500;
      margin: 12px 0 6px;
      color: var(--text-2);
    }
    .modal-card input {
      width: 100%;
      min-height: 42px;
      padding: 8px 12px;
      border: 1px solid var(--line-strong);
      border-radius: 8px;
      background: var(--bg);
      color: var(--text);
      font: inherit;
      font-size: 15px;
    }
    .modal-actions {
      display: flex;
      justify-content: flex-end;
      gap: 8px;
      margin-top: 16px;
    }

    /* Animations (guarded for reduced motion) */
    @media (prefers-reduced-motion: no-preference) {
      .topbar { animation: fade-in 320ms var(--ease-out) both; }
      .hero-line-1 { animation: rise-12 420ms var(--ease-out) 60ms both; }
      .hero-line-2 { animation: rise-12 420ms var(--ease-out) 140ms both; }
      .hero-board { animation: board-in 480ms var(--ease-out) 180ms both; }

      .stream-live-dot.is-live {
        animation: live-pulse 1.6s ease-in-out infinite;
      }
      .pipe-step[data-state="active"] .pipe-packet {
        animation: packet-move 1.6s ease-in-out infinite;
      }
      .c-line.is-entering {
        animation: row-enter 240ms var(--ease-out) both, rule-flash 420ms var(--ease-out) both;
      }
      .c-line.is-newest {
        animation: row-enter 240ms var(--ease-out) both, rule-flash 420ms var(--ease-out) both, newest-fade 1.2s ease-out both;
      }
      .msg.is-entering {
        animation: bubble-in 220ms var(--ease-spring) both;
      }
      .chk-row.is-ticking .chk-icon polyline {
        stroke-dasharray: 26;
        stroke-dashoffset: 26;
        animation: draw-tick 280ms var(--ease-out) calc(var(--i, 0) * 120ms) forwards;
      }
      .booking-row.just-confirmed {
        animation: confirm-ring 600ms var(--ease-out);
      }
      .toast {
        animation: toast-in 220ms var(--ease-out) both;
      }
      .skeleton {
        animation: skel-shimmer 1.4s infinite linear;
      }
      @keyframes fade-in { from { opacity: 0; } to { opacity: 1; } }
      @keyframes rise-12 { from { opacity: 0; transform: translateY(12px); } to { opacity: 1; transform: translateY(0); } }
      @keyframes board-in { from { opacity: 0; transform: scale(0.98); } to { opacity: 1; transform: scale(1); } }
      @keyframes live-pulse { 0%, 100% { opacity: 1; } 50% { opacity: 0.3; } }
      @keyframes packet-move {
        0% { transform: translateX(0); opacity: 0; }
        20% { opacity: 1; }
        80% { opacity: 1; }
        100% { transform: translateX(90px); opacity: 0; }
      }
      @keyframes row-enter { from { opacity: 0; transform: translateY(8px); } to { opacity: 1; transform: translateY(0); } }
      @keyframes rule-flash { 0% { border-left-width: 3px; } 35% { border-left-width: 6px; } 100% { border-left-width: 3px; } }
      @keyframes newest-fade { 0% { background: var(--board-2); } 100% { background: transparent; } }
      @keyframes bubble-in { from { opacity: 0; transform: scale(0.96); } to { opacity: 1; transform: scale(1); } }
      @keyframes draw-tick { to { stroke-dashoffset: 0; } }
      @keyframes confirm-ring {
        0% { box-shadow: inset 0 0 0 2px var(--success); background: var(--success-bg); }
        100% { box-shadow: inset 0 0 0 2px transparent; background: transparent; }
      }
      @keyframes toast-in { from { opacity: 0; transform: translateY(10px); } to { opacity: 1; transform: translateY(0); } }
      @keyframes skel-shimmer { 0% { background-position: 200% 0; } 100% { background-position: -200% 0; } }
    }

    @media (max-width: 1080px) {
      .hero-board-grid {
        grid-template-columns: minmax(0, 1fr);
        gap: 18px;
      }
      .photo-stage { flex-direction: row; justify-content: flex-start; }
      .demo-thumb { width: 72px; height: 84px; }
      .command-strip {
        grid-template-columns: minmax(0, 1fr);
      }
      .cmd-approve {
        padding-left: 0;
        padding-top: 10px;
        border-left: none;
        border-top: 1px solid var(--line);
      }
      .workbench-grid, .bottom-grid {
        grid-template-columns: minmax(0, 1fr);
      }
      .stream-col, .phone-col, .sandcovery-col, .bookings-col {
        grid-column: span 1;
      }
      .phone-col { position: static; }
    }

    @media (max-width: 860px) {
      .topbar-links { display: none; }
      .links-mobile { display: block; }
    }

    @media (max-width: 640px) {
      .container { padding: 0 16px; }
      .topbar-inner { gap: 8px; }
      .topbar-left { gap: 8px; }
      .topbar-right { gap: 6px; }
      .wordmark { font-size: 19px; min-height: 44px; display: inline-flex; align-items: center; }
      .sse-status { padding: 4px 8px; min-height: 36px; }
      #live-badge-text { display: none; }
      .btn-ghost { min-height: 44px; padding: 6px 10px; font-size: 12px; white-space: nowrap; }
      .links-mobile summary { min-height: 44px; padding: 6px 10px; font-size: 12px; }
      .links-mobile-menu .proof-link-item a { min-height: 44px; display: inline-flex; align-items: center; }
      .links-mobile-menu .icon-copy-btn { min-width: 44px; min-height: 44px; width: auto; padding: 0 10px; }
      .hero-h1 { font-size: 32px; }
      .pipeline-track {
        grid-template-columns: minmax(0, 1fr);
        gap: 10px;
      }
      .pipe-step {
        flex-direction: row;
        text-align: left;
        gap: 12px;
        padding: 4px 0;
      }
      .pipe-step::before, .pipe-step::after, .pipe-packet { display: none !important; }
      .pipe-label { margin-top: 0; }
      .cmd-caller { flex-direction: column; align-items: stretch; }
      .cmd-caller input[type="text"] { min-width: 0; width: 100%; font-size: 16px; min-height: 44px; }
      .btn-secondary, .btn-primary-marigold, .quick-btn, .upload-label-btn, .btn-copy, .attach-label { min-height: 44px; }
      .chat-input-row input[type="text"], .chat-input-row button { min-height: 44px; }
      .mini-shop-actions a, .mini-proof-row a, .mini-wk-flag { min-height: 44px; display: inline-flex; align-items: center; }
      .cta-shimmer-wrap { width: 100%; }
      .btn-primary-marigold { width: 100%; }
      .stream-shell { height: 340px; }
      .phone-frame { width: 100%; max-width: 360px; }
    }

    @media (prefers-reduced-motion: reduce) {
      *, *::before, *::after {
        animation-duration: 0.01ms !important;
        animation-iteration-count: 1 !important;
        transition-duration: 0.01ms !important;
        scroll-behavior: auto !important;
      }
    }
  </style>
</head>
<body>
  <header class="topbar">
    <div class="container topbar-inner">
      <div class="topbar-left">
        <a href="/" class="wordmark">Signboard</a>
        <span class="sr-only">Signboard Owner Hub</span>
        <span class="demo-pill">DEMO</span>
      </div>
      <div class="topbar-right">
        <nav class="topbar-links" aria-label="Live endpoints">
          <span class="proof-link-item">
            <a id="top-shop-link" href="/s/shree-unisex-salon" target="_blank" rel="noopener">Shop page</a>
            <button type="button" class="icon-copy-btn" data-copy-href="top-shop-link" aria-label="Copy Shop page URL">
              <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="9" y="9" width="13" height="13" rx="2"></rect><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"></path></svg>
            </button>
          </span>
          <span class="proof-link-item">
            <a id="top-mcp-link" href="/s/shree-unisex-salon/mcp" target="_blank" rel="noopener">MCP</a>
            <button type="button" class="icon-copy-btn" data-copy-href="top-mcp-link" aria-label="Copy MCP endpoint URL">
              <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="9" y="9" width="13" height="13" rx="2"></rect><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"></path></svg>
            </button>
          </span>
          <span class="proof-link-item">
            <a id="top-card-link" href="/s/shree-unisex-salon/.well-known/agent-card.json" target="_blank" rel="noopener">agent-card.json</a>
            <button type="button" class="icon-copy-btn" data-copy-href="top-card-link" aria-label="Copy agent-card.json URL">
              <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="9" y="9" width="13" height="13" rx="2"></rect><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"></path></svg>
            </button>
          </span>
          <span class="proof-link-item">
            <a id="top-llms-link" href="/s/shree-unisex-salon/llms.txt" target="_blank" rel="noopener">llms.txt</a>
            <button type="button" class="icon-copy-btn" data-copy-href="top-llms-link" aria-label="Copy llms.txt URL">
              <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="9" y="9" width="13" height="13" rx="2"></rect><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"></path></svg>
            </button>
          </span>
        </nav>

        <details class="links-mobile">
          <summary>Links</summary>
          <div class="links-mobile-menu">
            <span class="proof-link-item"><a id="mob-shop-link" href="/s/shree-unisex-salon" target="_blank" rel="noopener">Shop page</a><button type="button" class="icon-copy-btn" data-copy-href="mob-shop-link" aria-label="Copy Shop URL">Copy</button></span>
            <span class="proof-link-item"><a id="mob-mcp-link" href="/s/shree-unisex-salon/mcp" target="_blank" rel="noopener">MCP</a><button type="button" class="icon-copy-btn" data-copy-href="mob-mcp-link" aria-label="Copy MCP URL">Copy</button></span>
            <span class="proof-link-item"><a id="mob-card-link" href="/s/shree-unisex-salon/.well-known/agent-card.json" target="_blank" rel="noopener">agent-card.json</a><button type="button" class="icon-copy-btn" data-copy-href="mob-card-link" aria-label="Copy agent-card URL">Copy</button></span>
            <span class="proof-link-item"><a id="mob-llms-link" href="/s/shree-unisex-salon/llms.txt" target="_blank" rel="noopener">llms.txt</a><button type="button" class="icon-copy-btn" data-copy-href="mob-llms-link" aria-label="Copy llms.txt URL">Copy</button></span>
          </div>
        </details>

        <span id="live-badge" class="sse-status"><span class="sse-dot" aria-hidden="true"></span><span id="live-badge-text">SSE Connecting...</span></span>
        <button type="button" id="reset-demo-btn" class="btn-ghost" onclick="resetDemo()">Reset demo</button>
      </div>
    </div>
  </header>

  <div class="demo-banner" role="note">
    <div class="container demo-banner-inner">
      <span>Fictional demo shop (<b>SHREE UNISEX SALON</b>) built with Signboard 2.0 for UNTHOUGHT 2026. Not a real business; bookings are demonstration holds.</span>
      <span id="rate-limit-note" class="muted-note">AI caller: 1 run at a time, max 20/hr</span>
    </div>
  </div>

  <main class="container">
    <section class="hero-section" aria-label="Photo to agent-bookable endpoint">
      <div class="hero-header">
        <h1 class="hero-h1">
          <span class="hero-line hero-line-1">AI agents book,</span>
          <span class="hero-line hero-line-2">not ring.</span>
        </h1>
        <p class="hero-sub">One photo and a voice note become prices and rules that AI can trust: checked before going live, approved by the owner, and dated.</p>
      </div>

      <div id="hero-board" class="hero-board">
        <div class="hero-board-grid">
          <div class="photo-stage">
            <a href="/demo/shree_salon.png" target="_blank" class="photo-frame" title="Open full demo rate card">
              <img src="/demo/shree_salon.png" alt="Demo rate card for Shree Unisex Salon" class="demo-thumb" />
            </a>
            <span class="photo-caption">WhatsApp rate card</span>
          </div>

          <div class="pipeline-track-wrap">
            <div class="pipeline-track" id="hero-pipeline-track" aria-label="Onboarding pipeline">
              <div class="pipe-step" data-stage="extract" data-state="pending">
                <span class="pipe-packet" aria-hidden="true"></span>
                <span class="pipe-node">
                  <svg class="pipe-tick" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20 6 9 17l-5-5"/></svg>
                </span>
                <div>
                  <div class="pipe-label">Extract</div>
                  <div class="pipe-sponsor">Gemini vision</div>
                </div>
              </div>
              <div class="pipe-step" data-stage="owner_check" data-state="pending">
                <span class="pipe-packet" aria-hidden="true"></span>
                <span class="pipe-node">
                  <svg class="pipe-tick" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20 6 9 17l-5-5"/></svg>
                </span>
                <div>
                  <div class="pipe-label">Owner approval</div>
                  <div class="pipe-sponsor">WhatsApp</div>
                </div>
              </div>
              <div class="pipe-step" data-stage="rules_generated" data-state="pending">
                <span class="pipe-packet" aria-hidden="true"></span>
                <span class="pipe-node">
                  <svg class="pipe-tick" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20 6 9 17l-5-5"/></svg>
                </span>
                <div>
                  <div class="pipe-label">Rules</div>
                  <div class="pipe-sponsor">AST verified</div>
                </div>
              </div>
              <div class="pipe-step" data-stage="staging" data-state="pending">
                <span class="pipe-packet" aria-hidden="true"></span>
                <span class="pipe-node">
                  <svg class="pipe-tick" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20 6 9 17l-5-5"/></svg>
                </span>
                <div>
                  <div class="pipe-label">Sandbox checks</div>
                </div>
              </div>
              <div class="pipe-step" data-stage="boxlite" data-state="pending">
                <span class="pipe-packet" aria-hidden="true"></span>
                <span class="pipe-node">
                  <svg class="pipe-tick" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20 6 9 17l-5-5"/></svg>
                </span>
                <div>
                  <div class="pipe-label">Publish</div>
                </div>
              </div>
              <div class="pipe-step" data-stage="wellknown" data-state="pending">
                <span class="pipe-packet" aria-hidden="true"></span>
                <span class="pipe-node">
                  <svg class="pipe-tick" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20 6 9 17l-5-5"/></svg>
                </span>
                <div>
                  <div class="pipe-label">Agent card</div>
                </div>
              </div>
            </div>
          </div>

          <div class="mini-shop-card">
            <div class="mini-shop-head">
              <div class="mini-shop-name" id="hero-shop-name">SHREE UNISEX SALON</div>
              <a id="badge-wellknown" href="https://wellknown.network/agents/shree-unisex-salon" target="_blank" rel="noopener" class="mini-wk-flag" hidden>listed</a>
            </div>
            <div class="mini-mcp-box">
              <div class="mini-mcp-label">MCP endpoint</div>
              <code id="hero-mcp-url" class="mini-mcp-url">/s/shree-unisex-salon/mcp</code>
            </div>
            <div class="mini-shop-actions">
              <a id="hero-shop-link" href="/s/shree-unisex-salon" target="_blank" rel="noopener">Open shop page</a>
              <button type="button" class="btn-copy" onclick="copyText(document.getElementById('hero-mcp-url').textContent, 'MCP endpoint')">Copy MCP</button>
            </div>
            <div class="mini-proof-row">
              <a id="badge-sandcovery" href="#sandcovery-report">Sandbox checks</a>
              <a id="badge-boxlite" href="#boxlite-proof">Live runtime</a>
            </div>
          </div>
        </div>
      </div>

      <div class="command-strip" aria-label="Interactive demo controls">
        <div class="cmd-group" id="step-card-1">
          <button type="button" id="send-demo-photo-btn" class="btn-secondary" onclick="sendDemoPhoto()">Send demo price-list photo</button>
          <form id="try-upload-form" class="upload-inline">
            <label for="try-photo-input" class="upload-label-btn">Upload own</label>
            <input id="try-photo-input" type="file" accept="image/*" class="sr-only" />
          </form>
        </div>

        <div class="cmd-caller" id="step-card-2">
          <label for="caller-need" class="sr-only">Customer booking request</label>
          <input id="caller-need" type="text" value="" placeholder="Men's haircut near Indiranagar..." />
          <div id="cta-shimmer-wrap" class="cta-shimmer-wrap">
            <button type="button" id="ask-caller-btn" class="btn-primary-marigold" onclick="askCallerAgent()">
              <svg width="15" height="15" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><polygon points="5 3 19 12 5 21 5 3"></polygon></svg>
              <span>Ask an AI agent to book</span>
            </button>
          </div>
        </div>

        <div class="cmd-approve" id="step-card-3">
          <span class="muted-note" id="step3-hint">Owner approves</span>
          <button type="button" id="try-quick-1" class="quick-btn" onclick="sendQuick('1')">1</button>
          <button type="button" id="try-quick-2" class="quick-btn" onclick="sendQuick('2')">2</button>
        </div>
      </div>

      <div class="cmd-status-bar">
        <span id="try-status" class="status-chip">Seeded demo shop is live and ready for AI bookings.</span>
      </div>
    </section>

    <section class="workbench-section" aria-label="Live agent stream and owner WhatsApp mirror">
      <div class="workbench-grid">
        <div class="stream-col">
          <div class="stream-shell">
            <div class="stream-topbar">
              <div class="stream-title-group">
                <span id="stream-live-dot" class="stream-live-dot" aria-hidden="true"></span>
                <span class="stream-title">Agent activity</span>
              </div>
              <div class="stream-meta">
                <span id="stream-count">0 events</span>
                <span id="stream-state-pill" class="stream-live-pill">Ready</span>
              </div>
            </div>
            <div id="caller-stream" class="caller-stream" aria-live="polite">
              <div class="stream-empty">Press "Ask an AI agent to book" to watch it find this shop.</div>
            </div>
          </div>
        </div>

        <div class="phone-col" id="panel-mirror">
          <div class="phone-frame">
            <div class="wa-topbar">
              <div class="wa-contact">
                <div class="wa-avatar" aria-hidden="true">S</div>
                <div>
                  <div class="wa-name">Signboard · Shree Unisex Salon</div>
                  <div class="wa-status">WhatsApp simulator (in-browser)</div>
                </div>
              </div>
              <span style="font-size:11px;color:#CDEAE2">IST</span>
            </div>
            <div id="chat-log" class="chat-log" aria-live="polite">
              <div class="skeleton" style="width:75%;height:48px"></div>
              <div class="skeleton" style="width:55%;height:34px;align-self:flex-end"></div>
            </div>
            <div class="quick-bar">
              <button type="button" id="quick-1" class="quick-btn" onclick="sendQuick('1')" aria-label="Reply 1 to confirm">1 · Confirm</button>
              <button type="button" id="quick-2" class="quick-btn" onclick="sendQuick('2')" aria-label="Reply 2 to decline">2 · Decline</button>
              <button type="button" id="quick-0" class="quick-btn" onclick="sendQuick('0')" aria-label="Reply 0 to skip">0 · Skip</button>
            </div>
            <form id="mirror-form" class="chat-form">
              <div class="chat-input-row">
                <label for="chat-input" class="sr-only">WhatsApp reply or owner rule</label>
                <input id="chat-input" type="text" placeholder="Type message, rules, or 2=200..." />
                <button type="submit">Send</button>
              </div>
              <div class="chat-attach-row">
                <label for="photo-input" class="attach-label">
                  <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="3" width="18" height="18" rx="2" ry="2"></rect><circle cx="8.5" cy="8.5" r="1.5"></circle><polyline points="21 15 16 10 5 21"></polyline></svg>
                  <span>Attach rate-card photo</span>
                </label>
                <input id="photo-input" type="file" accept="image/*" title="Upload price list photo" class="sr-only" />
                <span id="photo-filename">No image selected</span>
              </div>
            </form>
          </div>
        </div>
      </div>
    </section>

    <section class="bottom-section" aria-label="Sandbox checks report and live bookings">
      <div class="bottom-grid">
        <div class="sandcovery-col" id="panel-pipeline">
          <div class="sandcovery-panel">
            <div class="section-head">
              <h2>Sandbox checks report</h2>
              <span class="score-pill" id="pipeline-score-badge">Contract suite</span>
            </div>
            <div id="pipeline-body">
              <div class="skeleton" style="width:60%;height:18px;margin-bottom:10px"></div>
              <div class="skeleton" style="width:100%;height:56px;margin-bottom:10px"></div>
              <div class="skeleton" style="width:88%;height:16px"></div>
            </div>
          </div>
        </div>

        <div class="bookings-col" id="panel-bookings">
          <div class="section-head">
            <h2>Live bookings</h2>
            <span class="muted-note" id="bookings-count-badge">0 bookings</span>
          </div>
          <div id="bookings-body" class="bookings-ledger">
            <div class="skeleton" style="width:100%;height:54px;margin-top:12px"></div>
          </div>
          <div id="shop-links" class="sr-only"></div>
        </div>
      </div>
    </section>
  </main>

  <div id="toast-region" class="toast-region" aria-live="polite" aria-atomic="true"></div>

  <div id="reset-modal" class="modal-backdrop" role="dialog" aria-modal="true" aria-labelledby="reset-modal-title" hidden>
    <div class="modal-card">
      <h3 id="reset-modal-title">Reset Demo Shop</h3>
      <p class="muted-note" style="margin:0">Restores <b>SHREE UNISEX SALON</b> to its seeded state and clears demonstration bookings.</p>
      <form id="reset-modal-form">
        <label for="reset-token-input">Admin token</label>
        <input id="reset-token-input" type="password" autocomplete="off" placeholder="Enter admin token..." required />
        <div class="modal-actions">
          <button type="button" class="btn-secondary" onclick="closeResetModal()">Cancel</button>
          <button type="submit" class="btn-primary-marigold" id="reset-confirm-btn">Reset demo</button>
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
    const ctaShimmerWrap = document.getElementById('cta-shimmer-wrap');
    const callerNeedInput = document.getElementById('caller-need');
    const badgeSandcovery = document.getElementById('badge-sandcovery');
    const badgeBoxlite = document.getElementById('badge-boxlite');
    const badgeWellknown = document.getElementById('badge-wellknown');
    const heroShopName = document.getElementById('hero-shop-name');
    const heroMcpUrl = document.getElementById('hero-mcp-url');
    const heroShopLink = document.getElementById('hero-shop-link');
    const topShopLink = document.getElementById('top-shop-link');
    const topMcpLink = document.getElementById('top-mcp-link');
    const topCardLink = document.getElementById('top-card-link');
    const topLlmsLink = document.getElementById('top-llms-link');
    const mobShopLink = document.getElementById('mob-shop-link');
    const mobMcpLink = document.getElementById('mob-mcp-link');
    const mobCardLink = document.getElementById('mob-card-link');
    const mobLlmsLink = document.getElementById('mob-llms-link');
    const tryStatus = document.getElementById('try-status');
    const streamStatePill = document.getElementById('stream-state-pill');
    const streamCount = document.getElementById('stream-count');
    const streamLiveDot = document.getElementById('stream-live-dot');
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
    const heroBoard = document.getElementById('hero-board');

    const prefersReduced = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;

    const ICON_OK = '<svg class="chk-icon chk-pass" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="20 6 9 17 4 12"></polyline></svg>';
    const ICON_FAIL = '<svg class="chk-icon chk-fail" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="18" y1="6" x2="6" y2="18"></line><line x1="6" y1="6" x2="18" y2="18"></line></svg>';

    let seenMessageIds = new Set();
    let seenCallerSig = '';
    let renderedCallerCount = 0;
    let streamUserScrolledUp = false;
    let lastStagingSig = '';
    let lastPipeStates = {};
    let pipeInitialOrchestrated = false;
    let lastBookingStatuses = new Map();
    let bookingsInitialized = false;

    /* Pointer spotlight on hero board (rAF-throttled, disabled on reduced motion) */
    if (heroBoard && !prefersReduced) {
      let spotRaf = 0;
      heroBoard.addEventListener('pointermove', (e) => {
        if (spotRaf) return;
        const clientX = e.clientX;
        const clientY = e.clientY;
        spotRaf = requestAnimationFrame(() => {
          spotRaf = 0;
          const rect = heroBoard.getBoundingClientRect();
          heroBoard.style.setProperty('--mx', (clientX - rect.left) + 'px');
          heroBoard.style.setProperty('--my', (clientY - rect.top) + 'px');
        });
      });
    }

    /* Stream auto-scroll guard */
    callerStream.addEventListener('scroll', () => {
      const dist = callerStream.scrollHeight - callerStream.scrollTop - callerStream.clientHeight;
      streamUserScrolledUp = dist > 28;
    });

    function scrollStreamIfPinned() {
      if (!streamUserScrolledUp) {
        callerStream.scrollTop = callerStream.scrollHeight;
      }
    }

    function computeDefaultNeed() {
      const now = new Date();
      const tom = new Date(now.getTime() + 86400000);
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

    document.querySelectorAll('.icon-copy-btn[data-copy-href]').forEach(btn => {
      btn.addEventListener('click', () => {
        const a = document.getElementById(btn.dataset.copyHref);
        if (a) copyText(a.href, a.textContent.trim());
      });
    });

    function setTryStatus(msg, variant = 'ready') {
      tryStatus.textContent = msg;
      tryStatus.className = 'status-chip' + (variant === 'pending' ? ' pending' : variant === 'running' ? ' running' : '');
    }

    photoInput.addEventListener('change', () => {
      photoFilename.textContent = photoInput.files.length ? photoInput.files[0].name : 'No image selected';
    });

    function renderMessages(list) {
      const msgs = Array.isArray(list) ? list : [];
      if (!msgs.length) {
        seenMessageIds.clear();
        chatLog.innerHTML = '<div class="empty-state">No WhatsApp messages yet. Send a demo photo or click Ask an AI agent to book.</div>';
        return;
      }
      const nextSig = msgs.map(m => m.id || m.text).join('|');
      if (chatLog.dataset.sig === nextSig) return;
      const isInitial = !chatLog.dataset.sig;
      chatLog.dataset.sig = nextSig;

      chatLog.innerHTML = msgs.map(m => {
        const isIn = m.direction === 'in';
        const ticks = isIn ? '<span aria-hidden="true">✓✓</span>' : '';
        const role = isIn ? 'Owner' : 'Signboard';
        const isNew = !isInitial && m.id && !seenMessageIds.has(m.id);
        if (m.id) seenMessageIds.add(m.id);
        return `<div class="msg ${isIn ? 'in' : 'out'}${isNew ? ' is-entering' : ''}">${esc(m.text)}<span class="msg-meta">${role} ${ticks}</span></div>`;
      }).join('');
      chatLog.scrollTop = chatLog.scrollHeight;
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
          const fb = a.fallback_reason ? ' (fallback: local)' : '';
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
      return parts.join(' -> ');
    }

    function animateDurationTicker(el, targetVal) {
      if (!el) return;
      const target = Number(targetVal) || 0;
      if (prefersReduced || target <= 0) {
        el.textContent = target.toFixed(2) + 's';
        return;
      }
      let start = null;
      const dur = 900;
      function frame(now) {
        if (start === null) start = now;
        const t = Math.max(0, Math.min(1, (now - start) / dur));
        const eased = 1 - Math.pow(1 - t, 3);
        el.textContent = (target * eased).toFixed(2) + 's';
        if (t < 1) requestAnimationFrame(frame);
        else el.textContent = target.toFixed(2) + 's';
      }
      requestAnimationFrame(frame);
    }

    function updateHeroPipelineTrack(stages) {
      const track = document.getElementById('hero-pipeline-track');
      if (!track) return;
      const stgRunning = stages.staging_progress && stages.staging_progress.status === 'running';
      const states = {
        extract: stages.extract ? 'done' : 'pending',
        owner_check: stages.owner_check ? 'done' : (stages.extract ? 'active' : 'pending'),
        rules_generated: stages.rules_generated ? 'done' : (stages.owner_check ? 'active' : 'pending'),
        staging: stgRunning ? 'active' : (stages.staging ? 'done' : (stages.rules_generated ? 'active' : 'pending')),
        boxlite: (stages.boxlite && stages.boxlite.status === 'error') ? 'error'
          : ((stages.boxlite || stages.promoted) ? 'done' : (stages.staging ? 'active' : 'pending')),
        wellknown: (stages.wellknown && (stages.wellknown.ok === false || stages.wellknown.status === 'error')) ? 'error'
          : (stages.wellknown ? 'done' : (stages.promoted ? 'pending' : 'pending')),
      };
      const order = ['extract', 'owner_check', 'rules_generated', 'staging', 'boxlite', 'wellknown'];

      if (!pipeInitialOrchestrated && !prefersReduced) {
        pipeInitialOrchestrated = true;
        order.forEach((key, idx) => {
          const el = track.querySelector(`.pipe-step[data-stage="${key}"]`);
          if (!el) return;
          const nextState = states[key];
          el.dataset.state = 'pending';
          setTimeout(() => {
            el.dataset.state = nextState;
            if (nextState === 'done') el.classList.add('just-done');
          }, 260 + idx * 90);
          lastPipeStates[key] = nextState;
        });
        return;
      }

      order.forEach(key => {
        const el = track.querySelector(`.pipe-step[data-stage="${key}"]`);
        if (!el) return;
        const nextState = states[key];
        const prevState = lastPipeStates[key];
        el.dataset.state = nextState;
        if (nextState === 'done' && prevState !== 'done') {
          el.classList.add('just-done');
        }
        lastPipeStates[key] = nextState;
      });
    }

    function renderInlineListRow(title, items, variantClass) {
      const arr = Array.isArray(items) ? items : [];
      const content = arr.length ? arr.map(x => esc(x)).join(' / ') : 'None';
      return `<div class="inline-list-row ${arr.length ? variantClass : ''}"><b>${esc(title)} (${arr.length})</b><span>${content}</span></div>`;
    }

    function renderPipeline(p) {
      const stages = p.stages || {};
      updateHeroPipelineTrack(stages);

      const stgProgress = stages.staging_progress;
      const stg = stages.staging;
      const bx = stages.boxlite;
      const wk = stages.wellknown;

      let progressHtml = '';
      if (stgProgress && (stgProgress.status === 'running' || !stg)) {
        const evts = (stgProgress.events || []).map(e =>
          `<div class="progress-step"><code>${esc(e.step || 'step')}</code> ${esc(e.message || '')}</div>`
        ).join('');
        progressHtml = `
          <div class="progress-stream">
            <div style="font-weight:600;color:var(--src-sandcovery-light);margin-bottom:4px">Live Staging Progress (${esc(stgProgress.status || 'running')})</div>
            ${evts || '<div>Starting staging...</div>'}
          </div>`;
      }

      if (!stg) {
        pipelineBody.innerHTML = progressHtml || '<div class="empty-state">Waiting for shop photo. Send the demo price list or upload your own.</div>';
        return;
      }

      const allChecks = stg.checks || [];
      const passedCount = allChecks.filter(c => c.passed).length;
      const totalCount = allChecks.length || 7;
      const allPassed = totalCount > 0 && passedCount === totalCount;
      pipelineScoreBadge.textContent = `${passedCount}/${totalCount} ${allPassed ? 'Passed' : 'Checked'}`;
      pipelineScoreBadge.className = 'score-pill' + (allPassed ? '' : ' fail');

      const stgSig = JSON.stringify({
        p: stg.provider,
        d: stg.duration_s,
        c: allChecks.map(c => c.name + c.passed),
        a: (stg.attempts || []).length,
        f: stg.failures,
        g: stg.demand_gaps,
        q: stg.owner_questions,
        pr: stgProgress && stgProgress.status,
      });
      if (stgSig === lastStagingSig) return;
      lastStagingSig = stgSig;

      const routeStr = stg.route ? [stg.route.strategy, stg.route.slug].filter(Boolean).join(' / ') : 'local';
      const estData = stg.estimate && stg.estimate.data && stg.estimate.data[0];
      let estStr = '';
      if (estData) {
        const hr = estData.hourly_micro_usd ?? estData.price_micros;
        const ttl = estData.ttl_micro_usd;
        estStr = `${estData.provider || ''} ${hr != null ? hr + ' µ$/hr' : ''}${ttl != null ? ' (' + ttl + ' µ$/run)' : ''}`.trim();
      }
      const attemptsList = stg.attempts || [];
      const sbAttempts = attemptsList.flatMap(a => a.sandbox_attempts || []);
      const attemptsStr = `${attemptsList.length || 1}` + (sbAttempts.length ? ` (sandbox attempts: ${sbAttempts.length})` : '');
      const timelineStr = formatAttemptsTimeline(stg);
      const fbBanner = stg.fallback_reason
        ? `<div class="fallback-banner">fallback: local (${esc(stg.fallback_reason)})</div>`
        : '';

      const checksHtml = allChecks.map((c, idx) =>
        `<div class="chk-row is-ticking" style="--i:${idx}">${c.passed ? ICON_OK : ICON_FAIL}<div><b>${esc(c.name)}</b> <span class="chk-detail">— ${esc(c.detail)}</span></div></div>`
      ).join('');

      let boxWkHtml = '';
      if (bx) {
        if (bx.status === 'error') {
          boxWkHtml += `<div id="boxlite-proof" class="inline-list-row is-fail"><b>Deploy Runtime (BoxLite)</b><span>${esc(bx.error)}</span></div>`;
        } else {
          boxWkHtml += `<div id="boxlite-proof" class="inline-list-row"><b>Deploy Runtime (BoxLite)</b><span>Box <code>${esc(bx.box_id)}</code> (auto_stop=${esc(bx.auto_stop)}) <a href="${esc(bx.public_url)}" target="_blank" rel="noopener">${esc(bx.public_url)}</a></span></div>`;
        }
      }
      if (wk) {
        if (wk.ok === false || wk.status === 'error') {
          boxWkHtml += `<div class="inline-list-row is-fail"><b>Register (Wellknown)</b><span>${esc(wk.error || 'Wellknown registration failed')}</span></div>`;
        } else {
          const handle = wk.handle || 'shree-unisex-salon';
          const idLabel = [wk.handle, wk.agent_id].filter(Boolean).join(' / ');
          boxWkHtml += `<div class="inline-list-row"><b>Register (Wellknown)</b><span><code>${esc(idLabel)}</code> (${wk.claimVerified ? 'Claim verified' : 'Unclaimed'}) <a href="https://wellknown.network/agents/${esc(handle)}" target="_blank" rel="noopener">wellknown.network/agents/${esc(handle)}</a></span></div>`;
        }
      }

      pipelineBody.innerHTML = `
        ${progressHtml}
        <div id="sandcovery-report">
          ${fbBanner}
          <div class="sc-meta-row">
            <span>Provider: <code>${esc(stg.provider)}</code></span>
            <span>Duration: <span id="sc-duration-val" class="sc-duration-val">${esc((Number(stg.duration_s) || 0).toFixed(2))}s</span></span>
            <span>Route: <code>${esc(routeStr)}</code></span>
            <span>Attempts: <code>${esc(attemptsStr)}</code></span>
            ${estStr ? `<span>Estimate: <code>${esc(estStr)}</code></span>` : ''}
          </div>
          <div class="checks-list">${checksHtml}</div>
          <div class="sc-inline-block">
            <div class="sc-inline-title">Attempts history</div>
            <div class="attempts-timeline">${esc(timelineStr)}</div>
            <div class="inline-lists">
              ${renderInlineListRow('Failures', stg.failures, 'is-fail')}
              ${renderInlineListRow('Owner questions', stg.owner_questions, 'is-warn')}
              ${renderInlineListRow('Demand gaps', stg.demand_gaps, 'is-warn')}
              ${boxWkHtml}
            </div>
          </div>
        </div>`;

      animateDurationTicker(document.getElementById('sc-duration-val'), stg.duration_s);
    }

    function renderBookings(list) {
      const bookings = Array.isArray(list) ? list : [];
      const hasPending = bookings.some(b => b.status === 'pending');
      const hasConfirmed = bookings.some(b => b.status === 'confirmed');
      quick1Btn.classList.toggle('highlight', hasPending);
      tryQuick1Btn.classList.toggle('highlight', hasPending);
      stepCard3.classList.toggle('step-attention', hasPending);
      if (hasPending) {
        step3Hint.textContent = 'Tap 1 to confirm';
        setTryStatus('Pending booking arrived — reply A1 yes / tap 1 in WhatsApp simulator to confirm.', 'pending');
      } else if (hasConfirmed && !askCallerBtn.disabled) {
        step3Hint.textContent = 'Confirmed';
        setTryStatus('Booking confirmed. Chair hold locked and Ed25519 receipt issued.', 'ready');
      } else {
        step3Hint.textContent = 'Owner approves';
      }

      bookingsCountBadge.textContent = `${bookings.length} booking${bookings.length === 1 ? '' : 's'}`;
      if (!bookings.length) {
        lastBookingStatuses.clear();
        bookingsInitialized = true;
        bookingsBody.innerHTML = '<div class="empty-state">No booking requests yet. Click Ask an AI agent to book above to create a live chair hold.</div>';
        return;
      }

      let newlyConfirmedCount = 0;
      const rowsHtml = bookings.map(b => {
        const prevStatus = lastBookingStatuses.get(b.id);
        const justConfirmed = bookingsInitialized && prevStatus === 'pending' && b.status === 'confirmed';
        if (justConfirmed) newlyConfirmedCount += 1;
        lastBookingStatuses.set(b.id, b.status);
        return `
          <div class="booking-row${justConfirmed ? ' just-confirmed' : ''}">
            <div class="booking-row-top">
              <span class="booking-customer">
                <span>${esc(b.customer_name)}</span>
                <span class="pill pill-${esc(b.status)}">${esc(b.status)}</span>
              </span>
              <span class="booking-price">₹${esc(b.quote_inr)}</span>
            </div>
            <div class="booking-svc">${esc(b.service_id)}${b.variant ? ' (' + esc(b.variant) + ')' : ''}</div>
            <div class="booking-meta">
              <span>${esc(b.start)} via ${esc(b.agent_name || b.channel)}</span>
              <span><code>${esc(b.id)}</code> <button type="button" class="btn-copy" onclick="copyText('${esc(b.id)}', 'booking id')">Copy</button></span>
            </div>
          </div>`;
      }).join('');

      bookingsInitialized = true;
      bookingsBody.innerHTML = rowsHtml;
      if (newlyConfirmedCount > 0) {
        showToast('Booking confirmed');
      }
    }

    function renderHeaderProofs(data) {
      const stages = (data.pipeline && data.pipeline.stages) || {};
      const stg = stages.staging;
      if (stg && stg.provider) {
        const checks = stg.checks || [];
        const passed = checks.filter(c => c.passed).length;
        const total = checks.length || 7;
        const stgLabel = String(stg.provider).toLowerCase().includes('sandcovery') ? 'Sandcovery staging' : 'Sandbox checks';
        badgeSandcovery.textContent = `${stgLabel} ${passed}/${total}`;
      }
      const promoted = stages.promoted || {};
      const bx = stages.boxlite || {};
      const extractStg = stages.extract || {};
      const slug = promoted.slug || extractStg.slug || 'shree-unisex-salon';
      const liveUrl = promoted.live_url || (bx.public_url ? `${bx.public_url}/s/${slug}` : `/s/${slug}`);
      const mcpUrl = promoted.mcp_url || `${liveUrl}/mcp`;

      if (extractStg.shop_name) heroShopName.textContent = extractStg.shop_name;
      heroMcpUrl.textContent = mcpUrl;
      heroShopLink.href = liveUrl;

      [topShopLink, mobShopLink].forEach(a => { if (a) a.href = liveUrl; });
      [topMcpLink, mobMcpLink].forEach(a => { if (a) a.href = mcpUrl; });
      [topCardLink, mobCardLink].forEach(a => { if (a) a.href = `${liveUrl}/.well-known/agent-card.json`; });
      [topLlmsLink, mobLlmsLink].forEach(a => { if (a) a.href = `${liveUrl}/llms.txt`; });

      if (promoted.live_url || bx.public_url) {
        badgeBoxlite.href = liveUrl;
        badgeBoxlite.target = '_blank';
        badgeBoxlite.rel = 'noopener';
        badgeBoxlite.textContent = (bx.box_id || bx.public_url) ? 'Live on BoxLite' : 'Live runtime';
      }
      const wk = stages.wellknown || {};
      if (wk.handle || wk.agent_id) {
        const handle = wk.handle || slug;
        badgeWellknown.href = `https://wellknown.network/agents/${handle}`;
        badgeWellknown.textContent = wk.claimVerified ? 'listed' : (wk.status || 'submitted');
        badgeWellknown.hidden = false;
      } else {
        badgeWellknown.hidden = true;
      }

      if (promoted.live_url) {
        shopLinksEl.innerHTML = `<a href="${esc(promoted.live_url)}">${esc(promoted.live_url)}</a> <code>${esc(promoted.mcp_url)}</code>`;
      }
    }

    function formatArgs(args) {
      const entries = Object.entries(args || {});
      if (!entries.length) return '{}';
      return entries.map(([k, v]) => `${k}=${typeof v === 'string' ? v : JSON.stringify(v)}`).join(', ');
    }

    function formatTimeShort(ts) {
      if (!ts) {
        const now = new Date();
        return now.toTimeString().slice(0, 8);
      }
      const m = String(ts).match(/T(\\d{2}:\\d{2}:\\d{2})/);
      return m ? m[1] : String(ts).slice(0, 8);
    }

    function formatCallerEvent(evt, animClass = '') {
      if (!evt || !evt.type) return '';
      const timeStr = formatTimeShort(evt.ts);
      const wrap = (source, tag, bodyHtml, subHtml = '') =>
        `<div class="c-line ${animClass}" data-source="${source}">
          <div class="c-row-head">
            <span class="c-time">${esc(timeStr)}</span>
            <span class="c-tag">${esc(tag)}</span>
            <span class="c-body">${bodyHtml}</span>
          </div>
          ${subHtml}
        </div>`;

      if (evt.type === 'wellknown_start') {
        return wrap('wellknown', 'Wellknown', `Searching directory for <code>${esc(evt.need)}</code>`);
      }
      if (evt.type === 'wellknown_candidates') {
        const rows = (evt.candidates || []).map(c =>
          `<div class="c-sub">[${esc(c.source)}] <b>${esc(c.handle || c.id)}</b> (${esc(c.status)}) ${c.ours ? '<span class="c-tag ours">OURS</span>' : ''}</div>`
        ).join('');
        return wrap('wellknown', 'Wellknown', `Found ${(evt.candidates || []).length} candidate(s); selected <code>${esc(evt.selected_mcp_url)}</code>`, rows);
      }
      if (evt.type === 'mcp_connected') {
        return wrap('mcp', 'MCP', `Handshake OK (${esc(evt.protocol)}) tools: <code>${esc((evt.tools || []).join(', '))}</code>`);
      }
      if (evt.type === 'tool_call') {
        const argStr = formatArgs(evt.args);
        if (argStr.length > 90) {
          const shortArgs = argStr.slice(0, 90) + '...';
          return wrap('mcp', 'MCP call', `<b>${esc(evt.name)}</b>(<code class="arg-short">${esc(shortArgs)}</code><code class="arg-full" hidden>${esc(argStr)}</code>) <button type="button" class="c-expand" onclick="toggleExpandArg(this)">expand</button>`);
        }
        return wrap('mcp', 'MCP call', `<b>${esc(evt.name)}</b>(<code>${esc(argStr)}</code>)`);
      }
      if (evt.type === 'tool_result') {
        const txt = JSON.stringify(evt.result || {});
        if (txt.length > 140) {
          const shortTxt = txt.slice(0, 140) + '...';
          return wrap('mcp', 'MCP result', `<code>${esc(evt.name)}</code> <code class="arg-short">${esc(shortTxt)}</code><code class="arg-full" hidden>${esc(txt)}</code> <button type="button" class="c-expand" onclick="toggleExpandArg(this)">expand</button>`);
        }
        return wrap('mcp', 'MCP result', `<code>${esc(evt.name)}</code> <code>${esc(txt)}</code>`);
      }
      if (evt.type === 'booking_pending') {
        return wrap('owner', 'Hold', `Booking <code>${esc(evt.booking_id)}</code> held at ₹${esc(evt.quote_inr)} (${esc(evt.status)}). Reply A1 yes / 1 in WhatsApp simulator to confirm.`);
      }
      if (evt.type === 'booking_decided') {
        const src = evt.status === 'confirmed' ? 'owner' : 'error';
        return wrap(src, 'Owner', `Booking <code>${esc(evt.booking_id)}</code> is now <b>${esc(evt.status)}</b> (₹${esc(evt.quote_inr)}).`);
      }
      if (evt.type === 'receipt') {
        const r = evt.receipt || {};
        const lv = r.localVerified || {};
        const wkVer = r.wellknownVerify && typeof r.wellknownVerify.verified === 'boolean' ? ` Wellknown verified=${r.wellknownVerify.verified}` : '';
        const wkId = r.wellknownSubmit && r.wellknownSubmit.id ? ` id=${r.wellknownSubmit.id}` : '';
        return wrap('receipt', 'Receipt', `Ed25519 hash <code>${esc((r.hash || '').slice(0, 16))}...</code> requester=${lv.requester} provider=${lv.provider}${esc(wkVer)}${esc(wkId)}`);
      }
      if (evt.type === 'demo_contact') {
        return wrap('mcp', 'Demo', esc(evt.detail || `Using demo contact details: ${evt.customer_name} (${evt.customer_phone})`));
      }
      if (evt.type === 'error') {
        return wrap('error', 'Error', esc(evt.detail || 'Caller run failed'));
      }
      return '';
    }

    function toggleExpandArg(btn) {
      const parent = btn.parentElement;
      const shortEl = parent.querySelector('.arg-short');
      const fullEl = parent.querySelector('.arg-full');
      if (!shortEl || !fullEl) return;
      const expanded = !fullEl.hidden;
      fullEl.hidden = expanded;
      shortEl.hidden = !expanded;
      btn.textContent = expanded ? 'expand' : 'collapse';
    }

    function renderCallerLog(list) {
      if (!list || !list.length) return;
      const sig = list.map(e => `${e.ts || ''}:${e.type}:${e.name || ''}:${e.booking_id || ''}`).join('|');
      if (sig === seenCallerSig) return;
      seenCallerSig = sig;
      const rows = list.map((e, i) => formatCallerEvent(e, i === list.length - 1 ? 'is-newest' : '')).filter(Boolean);
      callerStream.innerHTML = rows.join('');
      renderedCallerCount = rows.length;
      streamCount.textContent = `${rows.length} event${rows.length === 1 ? '' : 's'}`;
      scrollStreamIfPinned();
    }

    function setCallerRunningUI(running) {
      askCallerBtn.disabled = Boolean(running);
      ctaShimmerWrap.classList.toggle('is-running', Boolean(running));
      streamStatePill.textContent = running ? 'Streaming...' : (renderedCallerCount > 0 ? 'Complete' : 'Ready');
    }

    async function refreshState() {
      const r = await fetch('/api/state');
      const data = await r.json();
      renderMessages(data.mirror_log || []);
      renderPipeline(data.pipeline || {});
      renderBookings(data.bookings || []);
      renderHeaderProofs(data);
      if (data.caller_log && data.caller_log.length && !askCallerBtn.disabled) {
        renderCallerLog(data.caller_log);
      }
      setCallerRunningUI(data.caller_running);
    }

    async function sendQuick(val) {
      const fd = new FormData();
      fd.append('text', val);
      const r = await fetch('/api/mirror/send', { method: 'POST', body: fd });
      if (r.ok) {
        showToast(`Sent reply "${val}" to WhatsApp simulator`);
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
        setTryStatus('Demo photo read. Reply 1 in the WhatsApp simulator to approve.', 'pending');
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
      setCallerRunningUI(true);
      streamStatePill.textContent = 'Streaming...';
      streamUserScrolledUp = false;
      seenCallerSig = '';
      renderedCallerCount = 0;
      streamCount.textContent = '0 events';
      callerStream.innerHTML =
        '<div class="skeleton" style="width:72%;margin:6px 0"></div>' +
        '<div class="skeleton" style="width:88%;margin:6px 0"></div>' +
        '<div class="skeleton" style="width:64%;margin:6px 0"></div>';
      setTryStatus('AI caller agent running — watching discovery & MCP tool calls...', 'running');
      try {
        const resp = await fetch('/api/demo/ask-caller', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ need: callerNeedInput.value }),
        });
        if (!resp.ok) {
          const err = await resp.json().catch(() => ({}));
          callerStream.innerHTML = formatCallerEvent({ type: 'error', detail: err.detail || resp.statusText }, 'is-newest');
          setTryStatus(err.detail || 'Caller request rejected', 'pending');
          showToast(err.detail || 'Caller request rejected', true);
          return;
        }
        const reader = resp.body.getReader();
        const decoder = new TextDecoder();
        let buffer = '';
        let clearedSkeleton = false;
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
              const html = formatCallerEvent(evt, 'is-newest');
              if (html) {
                if (!clearedSkeleton) {
                  callerStream.innerHTML = '';
                  clearedSkeleton = true;
                }
                const prevNewest = callerStream.querySelector('.c-line.is-newest');
                if (prevNewest) prevNewest.classList.remove('is-newest');
                callerStream.insertAdjacentHTML('beforeend', html);
                renderedCallerCount += 1;
                streamCount.textContent = `${renderedCallerCount} event${renderedCallerCount === 1 ? '' : 's'}`;
                scrollStreamIfPinned();
              }
              if (evt.type === 'booking_pending') {
                setTryStatus('Pending booking arrived. Tap 1 in the WhatsApp simulator to confirm.', 'pending');
              } else if (evt.type === 'booking_decided') {
                setTryStatus(`Booking ${evt.status}.`, 'ready');
              }
            } catch (_) {}
          }
        }
        await refreshState();
      } catch (e) {
        callerStream.insertAdjacentHTML('beforeend', formatCallerEvent({ type: 'error', detail: e.message }, 'is-newest'));
        showToast(e.message, true);
      } finally {
        setCallerRunningUI(false);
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
        seenCallerSig = '';
        renderedCallerCount = 0;
        lastStagingSig = '';
        bookingsInitialized = false;
        streamCount.textContent = '0 events';
        callerStream.innerHTML = '<div class="stream-empty">Demo reset. Press "Ask an AI agent to book" to run again.</div>';
        streamStatePill.textContent = 'Ready';
        setTryStatus('Demo shop restored to seeded state.', 'ready');
        showToast('Demo shop restored');
        await refreshState();
      } finally {
        btn.disabled = false;
      }
    });

    document.getElementById('try-photo-input').addEventListener('change', async (e) => {
      const photo = e.target;
      if (!photo.files.length) return;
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
      streamLiveDot.classList.add('is-live');
    };
    es.onerror = () => {
      liveBadge.classList.add('reconnecting');
      liveBadgeText.textContent = 'SSE Reconnecting...';
      streamLiveDot.classList.remove('is-live');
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

    is_boxlite = os.environ.get("DEPLOY", "local").strip().lower() == "boxlite"
    hub_public = (
        os.environ.get("HUB_PUBLIC_URL")
        or (state.load_state().get("HUB_PUBLIC_URL") if is_boxlite else None)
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
    readback_fn: Callable[..., Any] | None = None,
) -> FastAPI:
    """Create the Signboard Hub FastAPI application."""
    bus = HubEventBus()
    engine = ConversationEngine(
        bus=bus,
        runtime_url=runtime_url,
        runtime_token=runtime_token,
        staging_fn=staging_fn,
        readback_fn=readback_fn,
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
        deploy_mode = os.environ.get("DEPLOY", "local").strip().lower()
        is_boxlite = deploy_mode == "boxlite"
        settings = get_settings()
        st_data = state.load_state() if is_boxlite else {}
        snap = bus.snapshot()
        stages = (snap.get("pipeline") or {}).get("stages") or {}
        stg = stages.get("staging") or {}
        persisted = state.load_staging_report("shree-unisex-salon")

        staging_mode = os.environ.get("STAGING", "local").strip().lower()
        staging_provider = stg.get("provider") or (persisted.provider if persisted else staging_mode)
        staging_duration_s = stg.get("duration_s") or (persisted.duration_s if persisted else None)
        staging_fallback_reason = stg.get("fallback_reason") or (persisted.fallback_reason if persisted else None)

        if is_boxlite:
            rt_url = (
                os.environ.get("RUNTIME_PUBLIC_URL")
                or st_data.get("RUNTIME_PUBLIC_URL")
                or engine._rt_url()
            ).strip().rstrip("/")
            hub_pub = (
                os.environ.get("HUB_PUBLIC_URL")
                or st_data.get("HUB_PUBLIC_URL")
                or os.environ.get("HUB_URL")
                or settings.hub_url
            ).strip().rstrip("/")
        else:
            rt_url = (
                os.environ.get("RUNTIME_PUBLIC_URL")
                or os.environ.get("PUBLIC_BASE_URL")
                or engine._runtime_url
                or os.environ.get("RUNTIME_URL")
                or f"http://{settings.runtime_host}:{settings.runtime_port}"
            ).strip().rstrip("/")
            hub_pub = (
                os.environ.get("HUB_PUBLIC_URL")
                or os.environ.get("HUB_URL")
                or os.environ.get("PUBLIC_BASE_URL")
                or f"http://{settings.hub_host}:{settings.hub_port}"
            ).strip().rstrip("/")

        wk_shops = (st_data.get("wellknown") or {}).get("shops") or {}
        wk_demo = wk_shops.get("shree-unisex-salon")
        if not isinstance(wk_demo, dict) and wk_shops:
            first_val = next(iter(wk_shops.values()))
            wk_demo = first_val if isinstance(first_val, dict) else {}
        wk_stage = stages.get("wellknown") or {}
        if not is_boxlite and os.environ.get("WELLKNOWN_SUBMIT", "0").strip() != "1":
            wk_stage = {}
        agent_id = (wk_demo or {}).get("agent_id") or wk_stage.get("agent_id")
        handle = (wk_demo or {}).get("handle") or wk_stage.get("handle") or ("shree-unisex-salon" if agent_id else None)
        wk_status = (wk_demo or {}).get("status") or wk_stage.get("status")
        claim_verified = bool((wk_demo or {}).get("claimVerified") or wk_stage.get("claimVerified"))

        boxlite_meta = st_data.get("boxlite") or {}
        sid = os.environ.get("TWILIO_ACCOUNT_SID", "").strip()
        tok = os.environ.get("TWILIO_AUTH_TOKEN", "").strip()
        from_num = os.environ.get("TWILIO_WHATSAPP_FROM", "").strip()
        gem_key = (os.environ.get("GEMINI_API_KEY") or settings.gemini_api_key).strip()

        return {
            "status": "ok",
            "deploy_mode": deploy_mode,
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
        audio_bytes: bytes | None = None
        audio_mime: str | None = None
        media_label: str | None = None
        if file is not None and file.filename:
            raw_bytes = await file.read()
            media_label = file.filename
            ct = (file.content_type or "").lower()
            if ct.startswith("audio/") or file.filename.lower().endswith((".ogg", ".opus", ".mp3", ".m4a", ".wav")):
                audio_bytes = raw_bytes
                audio_mime = ct or None
            else:
                image_bytes = raw_bytes
        try:
            result = await asyncio.to_thread(
                engine.handle_message,
                owner_id=owner_id,
                text=text,
                image_bytes=image_bytes,
                audio_bytes=audio_bytes,
                audio_mime=audio_mime,
                media_label=media_label,
                is_demo=is_demo,
                slug_override=shop_slug.strip() or None,
            )
            return {"ok": True, **result}
        except Exception as exc:
            logger.exception("Error in /api/mirror/send for %s", owner_id)
            fallback_msg = "The check could not finish just now. Reply RETRY in a minute."
            whatsapp.send(owner_id, fallback_msg, bus=engine.bus)
            sess = engine.get_session(owner_id)
            return {"ok": False, "state": sess.state, "replies": [fallback_msg], "error": str(exc)}

    @app.post("/api/demo/send-photo")
    def demo_send_photo(owner_id: str = "demo-owner") -> dict[str, Any]:
        png = PROJECT_ROOT / "demo" / "shree_salon.png"
        if not png.is_file():
            raise HTTPException(status_code=404, detail="Demo price list image missing")
        try:
            result = engine.handle_message(
                owner_id=owner_id,
                text="",
                image_bytes=png.read_bytes(),
                media_label="shree_salon.png",
                is_demo=True,
            )
            return {"ok": True, **result}
        except Exception as exc:
            logger.exception("Error in /api/demo/send-photo for %s", owner_id)
            fallback_msg = "The check could not finish just now. Reply RETRY in a minute."
            whatsapp.send(owner_id, fallback_msg, bus=engine.bus)
            sess = engine.get_session(owner_id)
            return {"ok": False, "state": sess.state, "replies": [fallback_msg], "error": str(exc)}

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
        raw_name = str(body.get("customer_name") or "").strip()
        raw_phone = str(body.get("customer_phone") or "").strip()
        used_demo_contact = (not raw_name) or (not raw_phone)
        customer_name = raw_name or "Rohan"
        customer_phone = raw_phone or "+910000000001"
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

        # Determine whether Wellknown filters exist or fall back to runtime's root /mcp connector
        is_boxlite = os.environ.get("DEPLOY", "local").strip().lower() == "boxlite"
        handles, agent_ids, _ = state.get_wellknown_filters() if (is_boxlite or os.environ.get("WELLKNOWN_SUBMIT", "0").strip() == "1") else (set(), set(), {})
        use_wellknown = explicit_mcp is None and bool(handles or agent_ids)
        if not use_wellknown and explicit_mcp is None:
            explicit_mcp = f"{engine._rt_url()}/mcp"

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
                if used_demo_contact:
                    _on_evt(
                        {
                            "type": "demo_contact",
                            "customer_name": customer_name,
                            "customer_phone": customer_phone,
                            "demo_name": not raw_name,
                            "demo_phone": not raw_phone,
                            "detail": f"Using demo contact details: {customer_name} ({customer_phone})",
                        }
                    )
                caller_agent.run_caller(
                    need=need,
                    mcp_url=explicit_mcp,
                    use_wellknown=use_wellknown,
                    receipt=True,
                    customer_name=customer_name,
                    customer_phone=customer_phone,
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
            raise HTTPException(
                status_code=401,
                detail="Invalid or missing admin token (check ADMIN_TOKEN or RUNTIME_TOKEN)",
            )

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
    async def twilio_whatsapp(request: Request, background_tasks: BackgroundTasks) -> PlainTextResponse:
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
        media_ct0 = str(form.get("MediaContentType0") or "").strip().lower()
        sid = os.environ.get("TWILIO_ACCOUNT_SID", "").strip()

        def _process_in_background() -> None:
            try:
                image_bytes: bytes | None = None
                audio_bytes: bytes | None = None
                audio_mime: str | None = None
                if num_media > 0 and media_url0:
                    auth = (sid, auth_token) if (sid and auth_token) else None
                    try:
                        with httpx.Client(timeout=30.0, follow_redirects=True) as client:
                            resp = client.get(media_url0, auth=auth)
                            resp.raise_for_status()
                            content = resp.content
                            ct = media_ct0 or (resp.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
                            if ct.startswith("audio/"):
                                audio_bytes = content
                                audio_mime = ct
                            else:
                                image_bytes = content
                    except Exception as exc:
                        logger.warning("Twilio media download failed for %s: %s", from_num, exc)
                        whatsapp.send(
                            from_num,
                            "Could not download your WhatsApp attachment. Please send it again.",
                            bus=engine.bus,
                        )
                        return
                engine.handle_message(
                    owner_id=from_num,
                    text=body,
                    image_bytes=image_bytes,
                    audio_bytes=audio_bytes,
                    audio_mime=audio_mime,
                    media_label=media_url0,
                )
            except Exception:
                logger.exception("Background WhatsApp processing failed for %s", from_num)
                whatsapp.send(
                    from_num,
                    "Sorry, that did not go through. Please send it again.",
                    bus=engine.bus,
                )

        # Reply 200 immediately so Twilio never hits its 15-second webhook timeout.
        background_tasks.add_task(_process_in_background)
        return PlainTextResponse("", status_code=200)

    @app.post("/api/runtime-event")
    def runtime_event(
        payload: dict[str, Any],
        x_runtime_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        expected = runtime_token or os.environ.get("RUNTIME_TOKEN") or get_settings().runtime_token
        if x_runtime_token != expected:
            raise HTTPException(
                status_code=401,
                detail="Invalid or missing runtime token (check RUNTIME_TOKEN)",
            )

        evt_type = payload.get("type")
        if evt_type == "booking_requested":
            booking = payload.get("booking") or {}
            notified_owner = engine.notify_booking_requested(booking)
            return {"ok": True, "notified": notified_owner}
        if evt_type == "booking_expired":
            booking = payload.get("booking") or {}
            notified_owner = engine.notify_booking_expired(booking)
            return {"ok": True, "notified": notified_owner}

        return {"ok": True, "ignored": evt_type}

    return app


app = create_hub_app()
