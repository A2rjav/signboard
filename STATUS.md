# Signboard M3 Status

## Public Live URLs (BoxLite + Wellknown)
- **Owner Hub Dashboard (`signboard-hub`)**: https://8800-d-6745747a59303069336d7931.proxy.boxlite.ai
  - Health & sponsor wiring (`GET /api/health`): https://8800-d-6745747a59303069336d7931.proxy.boxlite.ai/api/health
  - Twilio WhatsApp webhook (`POST`): `https://8800-d-6745747a59303069336d7931.proxy.boxlite.ai/twilio/whatsapp`
- **Multi-Tenant Shop Runtime (`signboard-runtime`)**: https://8801-d-77766c666a6d725741447271.proxy.boxlite.ai
  - Demo Shop Booking Page: https://8801-d-77766c666a6d725741447271.proxy.boxlite.ai/s/shree-unisex-salon
  - Shop MCP Endpoint: `https://8801-d-77766c666a6d725741447271.proxy.boxlite.ai/s/shree-unisex-salon/mcp`
  - Shop A2A Agent Card: https://8801-d-77766c666a6d725741447271.proxy.boxlite.ai/s/shree-unisex-salon/.well-known/agent-card.json
  - Shop `llms.txt`: https://8801-d-77766c666a6d725741447271.proxy.boxlite.ai/s/shree-unisex-salon/llms.txt
- **Wellknown Listing**: https://wellknown.network/agents/shree-unisex-salon (`agent_id`: `ag_3aduuu33ppjz`, `claimVerified=true`, `status="live"`)

## What a Judge Should Click
1. Open the **Owner Hub Dashboard** (`https://8800-d-6745747a59303069336d7931.proxy.boxlite.ai`).
2. Check the **DEMO banner** and header **live proof badges**:
   - **Sandcovery staging ✓ (`sandcovery (ec2)`, `82.6s`)** -> jumps to the persisted Sandcovery staging report card showing `provider`, `route`, `estimate`, `attempts`, `duration`, all 7 checks, and the three lists (**Failures**, **Owner questions**, **Demand gaps**).
   - **Live on BoxLite ✓** -> opens the live customer booking page on `signboard-runtime`.
   - **Listed on Wellknown ✓ claimed** -> opens `https://wellknown.network/agents/shree-unisex-salon`.
3. In the **Try the End-to-End Loop Live** box:
   - Click **Ask an AI agent to book** (or customize the request). Watch the dark streaming panel discover Wellknown candidates (highlighting `shree-unisex-salon [OURS]`), connect over MCP, call `list_services`, `get_price`, `check_slots`, and `request_booking`.
   - Watch the booking alert arrive in **1. Phone Mirror (WhatsApp)** (pushed from `signboard-runtime` via `HUB_URL` with 2s polling fallback) and **3. Live Bookings**.
   - Click **Reply 1 (Approve/Confirm)** in the Phone Mirror (or **Tap 1 · Confirm** in step 3). The caller stream immediately shows `booking_decided: confirmed` and a two-party Ed25519 receipt.
   - Optionally click **Send demo price-list photo** (1-click) or upload your own price-list image to run the WhatsApp onboarding flow (`1` to approve reading -> rules like `Tuesday closed, 2 chairs` -> live).
   - Rate limits on the AI caller button: 1 run at a time, max 20 runs per hour.
   - **Reset demo** (top-right, protected by admin token) restores `shree-unisex-salon` and the seeded Sandcovery report cleanly.

## What Works
- **M1 Local End-to-End Flow**:
  - Demo rate card (`demo/shree_salon.png`), Gemini extraction + disk cache (`signboard/llm.py`, `signboard/extract.py`), AST-validated rules generation (`signboard/rules_gen.py`), isolated `rules_worker.py` subprocess, multi-tenant runtime (`signboard/runtime/app.py`, port 8801), local staging suite (`signboard/staging/local.py` + `suite.py`), Owner Hub dashboard (`signboard/hub/app.py`, port 8800), and Gemini caller agent (`signboard/caller_agent.py`).
- **M2 Pipeline Wiring (`signboard/hub/pipeline.py`, `signboard/hub/conversation.py`, `signboard/state.py`)**:
  - Env switches: `STAGING=local|sandcovery`, `DEPLOY=local|boxlite`, `WELLKNOWN_SUBMIT=0|1`.
  - Persistent non-env state in `data/state.json` (gitignored) and per-shop persisted staging report in `data/shops/<slug>/staging_report.json` (`demo/seeded_*` committed for demo seeding/reset).
- **M3 Public Hub + Demo Polish (`signboard/hub/app.py`, `signboard/deploy/boxlite.py`, `signboard/caller_agent.py`)**:
  - Public `signboard-hub` box (`ROkf8wkY13IY`, `auto_stop=0`, inbound enabled) wired bidirectionally with `signboard-runtime` (`wvlfjmrWADrq`, `HUB_URL` set to `HUB_PUBLIC_URL`, 2s polling fallback kept active on `DEPLOY=boxlite`).
  - `GET /api/health` exposes sponsor wiring (`staging_provider`, `runtime_url`, `hub_url`, `wellknown`, `boxlite`, `twilio_configured`, `gemini_configured`) with zero secrets.
  - Proxy-tolerant Twilio signature validation on `POST /twilio/whatsapp` using `RequestValidator` against `HUB_PUBLIC_URL + path`.
  - Judge-friendly warm shop-signboard dashboard (deep red / cream / brass, mobile-friendly, DEMO banner, 1-click demo photo, server-side SSE caller streaming with 1-concurrent / 20-per-hour rate limits, admin-token demo reset, full Sandcovery staging report card).

## Sponsor Verification Matrix (Live vs. Untested)

### 1. Sandcovery (`signboard/staging/sandcovery.py`, `signboard/check_sandcovery.py`)
- **Verified live (Sandcovery account key, re-run 2026-12-13 on `SHREE UNISEX SALON`; the earlier accountless-trial run took 99.43s):**
  - `STAGING=sandcovery` live run completed in **`82.6s`** on `provider="sandcovery (ec2)"`, `route.strategy="fastest"` -> budget fallback `sandcovery/1x2:cheapest` (`180s` TTL), `estimate`: `64600` hourly micro-USD (`3230` TTL micro-USD), `attempts=1` (`sandbox_attempts=1`, `duration_ms=35393`), **7/7 checks passed**, `failures=[]`, `owner_questions=[]`, `demand_gaps=["bridal"]`.
  - Persisted to `data/shops/shree-unisex-salon/staging_report.json` and `demo/seeded_staging_report.json`.
- **Untested live:** Paid Sandcovery key (`SANDCOVERY_API_KEY`) on non-`ec2` providers (`daytona`, `baseten`, `e2b`) supporting `egress.mode="allowlist"`.

### 2. BoxLite Cloud (`signboard/deploy/boxlite.py`, `signboard/check_boxlite.py`)
- **Verified live against `https://api.boxlite.ai` (both 2-box limit boxes running, `auto_stop=0`):**
  - `signboard-runtime` (`wvlfjmrWADrq`): `https://8801-d-77766c666a6d725741447271.proxy.boxlite.ai` (`HUB_URL` wired to `HUB_PUBLIC_URL`).
  - `signboard-hub` (`ROkf8wkY13IY`): `https://8800-d-6745747a59303069336d7931.proxy.boxlite.ai` (`RUNTIME_PUBLIC_URL` wired to `RUNTIME_PUBLIC_URL`).
- **BoxLite Placeholder Secrets (`GEMINI_API_KEY`) — Verified Live:**
  - Configured `POST /v1/boxes` with `secrets=[{"name": "gemini", "value": <real>, "hosts": ["generativelanguage.googleapis.com"], "headers": {"x-goog-api-key": "{value}"}}]` and `env={"GEMINI_API_KEY": "<BOXLITE_SECRET:gemini>", "SSL_CERT_FILE": "/etc/ssl/certs/ca-certificates.crt", "REQUESTS_CA_BUNDLE": "/etc/ssl/certs/ca-certificates.crt"}`.
  - `google-genai` SDK sends `x-goog-api-key` in request headers (not query param), and trusts BoxLite's outbound TLS proxy CA when `SSL_CERT_FILE` points to `/etc/ssl/certs/ca-certificates.crt`.
  - Verified live inside `ROkf8wkY13IY` via `verify_box_gemini_secret` (`exit_code=0`, confirming `GEMINI_API_KEY` starts with `<BOXLITE_SECRET:`) AND via full live SSE `POST /api/demo/ask-caller` function-calling flow on the public Hub URL.

### 3. Wellknown (`signboard/wellknown.py`, `signboard/check_wellknown.py`, `signboard/hub/pipeline.py`)
- **Verified live:**
  - `shree-unisex-salon` (`ag_3aduuu33ppjz`) listed, claimed (`claimVerified=True`), and `status="live"` on `https://wellknown.network/agents/shree-unisex-salon`.
  - Verified live in M3 via `POST https://8800-d-6745747a59303069336d7931.proxy.boxlite.ai/api/demo/ask-caller`: discovered 20 candidates from Wellknown, selected `shree-unisex-salon [OURS]`, booked `bk_082d63a3a9` (`₹300`), pushed to Hub, confirmed via `/api/mirror/send` (`1`), and generated two-party Ed25519 receipt (`6c1120fc8e5df348...`, `localVerified={'requester': True, 'provider': True}`), followed by `POST /api/demo/reset` (`runtime_synced=True`).

### 4. Twilio WhatsApp (`signboard/hub/app.py`, `signboard/hub/whatsapp.py`)
- **Verified live (webhook signature validation & config wiring):**
  - `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_WHATSAPP_FROM`, `OWNER_WHATSAPP_TO` configured in `signboard-hub` box env (never printed; `GET /api/health` reports `"twilio_configured": true`).
  - Live `POST https://8800-d-6745747a59303069336d7931.proxy.boxlite.ai/twilio/whatsapp`: invalid signature returns `403`, valid `RequestValidator` signature computed against `HUB_PUBLIC_URL + /twilio/whatsapp` returns `200`.
- **Untested live:** External Twilio Sandbox inbound webhook delivery from a physical WhatsApp handset (requires pasting `<HUB_PUBLIC_URL>/twilio/whatsapp` into Twilio Console Sandbox settings).

## Test Results
- `.\.venv\Scripts\python.exe -m pytest -q`: **21 passed** (verified after final edits; includes all M1, M2, and M3 tests: staging report persistence, `/api/health` secret-free check, `/api/demo/reset` auth & sync, `/api/demo/send-photo`, `/api/demo/ask-caller` SSE & 1-concurrent/20-per-hour rate limits, proxy-tolerant Twilio signature validation, and BoxLite secrets config).
- `.\.venv\Scripts\python.exe -m signboard.demo_e2e`: **passed** (verified after final edits).
