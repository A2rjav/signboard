# Signboard M2 Status

## What Works
- **M1 Local End-to-End Flow**:
  - Demo rate card (`demo/shree_salon.png`), Gemini extraction + disk cache (`signboard/llm.py`, `signboard/extract.py`), AST-validated rules generation (`signboard/rules_gen.py`), isolated `rules_worker.py` subprocess (Python 3.9–3.12 compatible), multi-tenant runtime (`signboard/runtime/app.py`, port 8801), local staging suite (`signboard/staging/local.py` + `suite.py`), Owner Hub dashboard (`signboard/hub/app.py`, port 8800), and Gemini caller agent (`signboard/caller_agent.py`).
- **M2 Pipeline Wiring (`signboard/hub/pipeline.py`, `signboard/hub/conversation.py`, `signboard/hub/app.py`, `signboard/state.py`)**:
  - Env switches: `STAGING=local|sandcovery`, `DEPLOY=local|boxlite`, `WELLKNOWN_SUBMIT=0|1` (defaults keep local M1 behavior).
  - Persistent non-env state in `data/state.json` (`signboard/state.py`, gitignored) for accountless trial keys, `RUNTIME_PUBLIC_URL`, Wellknown `wk_live_` owner key, and registered shop handles/IDs.
  - Hub polling fallback: when `HUB_URL` is local and runtime is remote (`DEPLOY=boxlite`), Hub lifespan polls `GET /internal/bookings?status=pending` every 2s (token-protected) and emits deduplicated owner alerts.
  - Dashboard timeline renders Sandcovery (provider, route, estimate, attempts, duration), BoxLite (box id, auto_stop, public URL), and Wellknown (agent id/handle, status, `claimVerified`).
- **Caller Agent `--wellknown` & `--receipt` (`signboard/caller_agent.py`, `signboard/runtime/app.py`)**:
  - `--wellknown`: queries `POST /resolve` and `GET /search`, prints discovered candidates, filters to our `data/state.json` handles/IDs, and connects to the shop's MCP URL.
  - `--receipt`: implements Wellknown v1 two-party Ed25519 receipts (`PyNaCl`, SHA-256 canonical JSON hash) per `docs/vendor/wellknown/receipts.md`, with shop signing keys persisted on the runtime and exposed via token-protected `POST /internal/receipts/sign`.

## Sponsor Verification Matrix (Live vs. Untested)

### 1. Sandcovery (`signboard/staging/sandcovery.py`, `signboard/check_sandcovery.py`)
- **Verified live (accountless trial, no user key in `.env`):**
  - `.\.venv\Scripts\python.exe -m signboard.check_sandcovery --accountless`: provisioned/reused accountless trial org (`POST /api/v1/accountless`, key stored in `data/state.json`, never printed), ran `route-preview` (`1.453s`), `estimates` (`1.0s`), `create_sandbox` (`ec2/2x4`, `6.938s`, `attempts=1`), `exec` `python3 -c "print(42)"` (`exit_code=0`, `1.984s`), port preview URL (`status=200`, `9.891s`), and `destroy_sandbox` (`1.734s`).
  - Full live `STAGING=sandcovery` contract suite on demo shop (`SHREE UNISEX SALON`):
    `provider="sandcovery (ec2)"`, `route.strategy="fastest"`, budget fallback to `sandcovery/1x2:cheapest` (`ttl_seconds=180`, `estimate=64600 micro_usd/hr`, `ttl_micro_usd=3230`), `duration_s=102.12`, `failures=[]`, **7/7 checks passed** (`mcp_handshake_and_tools`, `exact_service_quotes` 19 items, `surface_consistency`, `closed_and_outside_hours_refused`, `edge_cases_and_safety`, `parallel_slot_race` 2 holds / 18 `slot_full`, `never_auto_confirms`).
- **Notes / Findings from live run:**
  - `ec2` sandbox runs Python 3.9 without `pip` preinstalled and rejects custom OCI images and `egress.mode="allowlist"`; `sandcovery.py` falls back to `provider_default` egress, bootstraps `pip` (`ensurepip` / `get-pip.py`), installs `eval_type_backport`, and `rules_worker.py` prepends `from __future__ import annotations` on Python `<3.10`.
- **Untested live:** Paid Sandcovery key (`SANDCOVERY_API_KEY`) on non-`ec2` providers (e.g. `daytona`, `baseten`, `e2b`) that support `egress.mode="allowlist"`.

### 2. BoxLite Cloud (`signboard/deploy/boxlite.py`, `signboard/check_boxlite.py`)
- **Verified live against `https://api.boxlite.ai`:**
  - `.\.venv\Scripts\python.exe -m signboard.check_boxlite`: created public box (`network.inbound.mode="enabled"`, `auto_stop=0`), started `python3 -m http.server 8080 --bind 0.0.0.0` detached, opened tunnel via `POST /v1/boxes/{box_id}/network/tunnel?port=8080` -> `{"uri": "https://8080-...", "isPublic": true, "token": null}`, verified `set_auto_stop(box_id, 0)` (`already_set`), and removed the test box.
  - **No interstitial / preview warning on `*.proxy.boxlite.ai`:**
    - Plain `GET` (no `X-BoxLite-Skip-Preview-Warning` header): `200`, `Server: SimpleHTTP/0.6 Python/3.12.16`, body is our backend's content directly (`Directory listing for /`), not a preview notice/interstitial.
    - Plain `POST` with `Content-Type: application/json` (no `X-BoxLite-Skip-Preview-Warning` header): `501` from `SimpleHTTP/0.6 Python/3.12.16` (`Unsupported method ('POST')` from inside the box), confirming JSON POST traffic passes directly to the box without interstitial interception.
  - **Live `DEPLOY=boxlite` runtime deployment (`signboard-runtime`, kept running):**
    - Box ID: `wvlfjmrWADrq` (`name="signboard-runtime"`, `status="running"`, `auto_stop=0`, `network.inbound.mode="enabled"`).
    - Public URL: `https://8801-d-77766c666a6d725741447271.proxy.boxlite.ai` (persisted to `data/state.json` as `RUNTIME_PUBLIC_URL` and `boxlite.runtime_public_url`).
    - Promoted demo shop `shree-unisex-salon` via `PUT /internal/shops/shree-unisex-salon`:
      - Plain `GET https://8801-d-77766c666a6d725741447271.proxy.boxlite.ai/s/shree-unisex-salon` -> `200` (17,040 bytes, `SHREE UNISEX SALON` HTML + JSON-LD).
      - Plain `GET .../s/shree-unisex-salon/.well-known/agent-card.json` -> `200`.
      - Official `mcp` Python `streamable_http_client` + `ClientSession` against `https://8801-d-77766c666a6d725741447271.proxy.boxlite.ai/s/shree-unisex-salon/mcp`: `initialize` (`protocol_version="2025-06-18"`), `list_tools` (5 tools), `call_tool("list_services")` (14 services), `call_tool("get_price", {"service_id": "haircut-gents-ladies", "variant": "Gents"})` (`₹300`).
- **Findings from live REST API:**
  - `POST /api/box/{id}/public/{isPublic}` and `GET /api/box/{id}/ports/{port}/preview-url` return 404 on `api.boxlite.ai`; inbound is set at creation (`POST /v1/boxes` with `network.inbound.mode="enabled"`), and `POST /v1/boxes/{id}/network/tunnel?port={port}` (query param, not JSON body) opens the tunnel and returns `uri`.
  - `POST /v1/boxes/{id}/exec` returns `{"execution_id": ...}` (not `"id"`), and `GET /v1/boxes/{id}/executions/{exec_id}` returns `status` and `exit_code` (not `stdout`); `boxlite.py` now polls `execution_id` and checks `exit_code == 0` for health probes and uploads.
- **Verified in unit/integration tests:**
  - `DEPLOY=boxlite` pipeline wiring (`ensure_hub_box` skip when local, `ensure_runtime_box` with `auto_stop=0`, `RUNTIME_PUBLIC_URL` persisted to `data/state.json`, `PUT /internal/shops/{slug}`, dashboard `boxlite` timeline event, Hub 2s `GET /internal/bookings?status=pending` polling fallback, and `execution_id` / `network/tunnel?port=` REST shapes).

### 3. Wellknown (`signboard/wellknown.py`, `signboard/check_wellknown.py`)
- **Verified live (read-only endpoints, no key required):**
  - `.\.venv\Scripts\python.exe -m signboard.check_wellknown`: `GET /search` (`q="salon booking"`, `total=2209`, `tookMs=436`), `POST /resolve` (`recommendation=salon-booking-demo-atithi`, `status=live`, `confidence=observed`).
- **Verified in unit/integration tests (mocked Wellknown endpoints + real local runtime):**
  - `WELLKNOWN_SUBMIT=1` (`POST /submit` -> `POST /claims` `well_known_file` -> `PUT /internal/wellknown/verify` -> origin root `/.well-known/wellknown-verify.txt` -> `POST /claims/{id}/verify` -> `wk_live_` owner key saved & reused -> `PATCH /internal/shops/{slug}/wellknown` badge update).
  - Caller `--wellknown` discovery (`resolve` + `search`, candidate printing, `data/state.json` filtering) and `--receipt` two-party Ed25519 signing (`POST /internal/receipts/sign` + PyNaCl verification).
- **Untested live:** Live `POST /submit` + `POST /claims` + `POST /claims/{id}/verify` + `POST /receipts` (blocked on having a live public HTTPS runtime URL via BoxLite). Also note `docs/vendor/wellknown/openapi.json` has no REST endpoint to programmatically attach a shop Ed25519 public key to an agent record for remote `/receipts/verify` key lookup (public keys are managed via Wellknown account/dashboard).

### 4. Twilio WhatsApp
- **Untested live:** `TWILIO_ACCOUNT_SID` / `TWILIO_AUTH_TOKEN` / `OWNER_WHATSAPP_TO` not configured (`whatsapp.send` operates in mirror-only mode).

## Test Results
- `.\.venv\Scripts\python.exe -m pytest -q`: **14 passed** (verified after final edits; covers M1 core/runtime/staging/hub/caller plus M2B Sandcovery, BoxLite, Hub polling fallback, Wellknown submit/claim, and `--wellknown` + `--receipt`).
- `.\.venv\Scripts\python.exe -m signboard.demo_e2e`: **passed** (verified after final edits; photo -> reading -> `1` -> rules -> 7/7 local staging -> promoted -> Gemini caller booked -> owner confirmed).
- `.\.venv\Scripts\python.exe -m signboard.check_boxlite`: **passed** (live BoxLite Cloud box create, detached `http.server 8080`, tunnel open, plain GET 200 & plain JSON POST backend verification, `auto_stop=0`, cleanup).
