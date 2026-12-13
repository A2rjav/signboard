# Signboard

**AI agents book, not ring.** Signboard turns one WhatsApp photo of a local shop's rate card and a few plain-text rules into a verified customer booking page, `llms.txt`, A2A Agent Card, and MCP server—staged in an isolated **Sandcovery** ephemeral sandbox, deployed onto **BoxLite Cloud**, and listed on **Wellknown**—while keeping the shop owner in control of every booking via text reply (`1` to confirm, `2` to decline).

---

## For judges: try it

- **GitHub Repo (public):** https://github.com/A2rjav/signboard
- **Public Owner Hub Dashboard:** https://8800-d-54786a3949576b747a504631.proxy.boxlite.ai/
- **Live Demo Booking Page:** https://8801-d-77766c666a6d725741447271.proxy.boxlite.ai/s/shree-unisex-salon
- **Wellknown Agent Listing:** https://wellknown.network/agents/shree-unisex-salon

> **Twilio / Phone Mirror note:** Twilio credentials are configured (`twilio_configured: true`), but the Twilio trial WhatsApp number only allows pre-approved templates for outbound messages, so the demo drives the same webhook engine through the hub's in-browser phone mirror.

**3 clicks to run the full end-to-end loop live:**
1. Open the **Owner Hub Dashboard** and click **Ask an AI agent to book** in the *Try the End-to-End Loop Live* box (watch Wellknown candidate discovery, MCP tool calls `list_services` / `get_price` / `check_slots` / `request_booking`, and the pending hold arrive in the **Phone Mirror**).
2. Click **Reply 1 (Approve/Confirm)** in **1. Phone Mirror (WhatsApp)** (or **Tap 1 · Confirm** in step 3) to confirm the chair hold.
3. Watch the caller stream immediately show `DECIDED: confirmed` and a two-party **Ed25519 receipt** (`localVerified: requester=true, provider=true`). You can also click **Send demo price-list photo** (or upload your own price-list image) to trigger the full WhatsApp onboarding + live **Sandcovery** staging flow.

---

## Architecture

```mermaid
flowchart LR
    Owner["Shop Owner\nWhatsApp / Browser Phone Mirror"] -->|"1. Rate-card photo & rules\n6. Reply '1' to confirm"| Hub

    subgraph CP["Control-Plane Hub (signboard/hub/app.py · BoxLite Txj9IWktzPF1 · auto_stop=0)"]
        Hub["Conversation Engine\n& Pipeline Orchestrator"]
        Gemini["Gemini 3.5 Flash\n(extract.py + rules_gen.py\nSHA-256 disk cache)"]
        AST["AST Safety Gate\n(datetime & math only)"]
        Hub --> Gemini --> AST
    end

    AST -->|"2. Boot untrusted rules.py\n& template server"| SC

    subgraph SC["Sandcovery Staging (ec2 · route fastest)"]
        Suite["7-Check MCP/HTTP Contract Suite\nAttempt 1: 99.43s (boot 35.4s) · 7/7 passed\n(quotes, surface parity, fuzz,\n20-parallel slot race)"]
    end

    Suite -->|"If a check fails -> 1 auto-regen\n& owner questions"| Hub
    Hub -->|"3. PUT /internal/shops/{slug}\n(0 Hub/LLM/Twilio secrets)"| RT

    subgraph BL["BoxLite Cloud Runtime (box wvlfjmrWADrq · auto_stop=0)"]
        RT["Multi-Tenant FastAPI Runtime\n(signboard/runtime/app.py · port 8801)"]
        Worker["rules_worker.py\n(empty-env subprocess, 3s timeout)"]
        DB["SQLite Store\n(BEGIN IMMEDIATE slot holds)"]
        Endpoints["Surfaces:\n/s/{slug} (HTML + JSON-LD)\n/s/{slug}/llms.txt\n/.well-known/agent-card.json\n/s/{slug}/mcp (2025-06-18)"]
        RT --> Worker
        RT --> DB
        RT --> Endpoints
    end

    Hub <-->|"Push /api/runtime-event & 2s poll\nPOST /internal/bookings/{id}/decision"| RT
    Hub -->|"4. POST /submit (manifest)\n+ well_known_file claim"| WK

    subgraph WK["Wellknown (wellknown.network/api/v1)"]
        Index["Agent Index: ag_3aduuu33ppjz\nClaim: cl_capnbhx3bdjz (live)\n5 MCP tools observed"]
        Receipts["POST /receipts -> two-party Ed25519\n(local Ed25519 valid; verify keysOnRecord=0)"]
    end

    Caller["Caller Agent (caller_agent.py)"] -->|"5a. POST /resolve & GET /search"| Index
    Caller -->|"5b. list_services, get_price,\ncheck_slots, request_booking"| Endpoints
    Caller -->|"7. Two-party Ed25519 receipt"| Receipts
```

---

## How Sponsors & Tools Are Used

- **Sandcovery** (`STAGING=sandcovery`): Every uploaded shop's Gemini-generated `rules.py` is treated as untrusted code and booted inside an ephemeral Sandcovery sandbox (`sandcovery (ec2)`, route strategy `fastest`; live Attempt 1 passed **7/7 in 99.43s** with 35.4s sandbox boot). A 7-check HTTP/MCP contract suite verifies `mcp_handshake_and_tools` (5 tools), `exact_service_quotes` (19 items), `surface_consistency` (HTML = JSON-LD = `llms.txt` = MCP), `closed_and_outside_hours_refused`, `edge_cases_and_safety` (6 edge cases), `parallel_slot_race` (20 parallel -> `2` holds, `18` `slot_full`, `chairs=2`), and `never_auto_confirms`. If a check fails, Signboard regenerates the rules once and asks the owner (this safety net exists in code and did not need to trigger in the live run). Streaming `staging_progress` events (`creating_sandbox`, `provider`, `installing`, each check) broadcast over SSE, with automatic `fallback: local (reason)` if Sandcovery is unavailable.
  - Files: [`signboard/staging/sandcovery.py`](signboard/staging/sandcovery.py), [`signboard/staging/suite.py`](signboard/staging/suite.py), [`signboard/staging/local.py`](signboard/staging/local.py), [`signboard/hub/pipeline.py`](signboard/hub/pipeline.py), [`signboard/check_sandcovery.py`](signboard/check_sandcovery.py)
- **BoxLite Cloud** (`DEPLOY=boxlite`): Hosts both persistent microVM boxes (`auto_stop=0`, inbound enabled): `signboard-hub` (`Txj9IWktzPF1`, port 8800) and `signboard-runtime` (`wvlfjmrWADrq`, port 8801). The Hub uses BoxLite **Placeholder Secrets** (`<BOXLITE_SECRET:gemini>` and `<BOXLITE_SECRET:sandcovery>`) so raw API keys stay in BoxLite's outbound HTTPS proxy, while `signboard-runtime` holds zero Hub, LLM, Sandcovery, or Twilio keys and executes `rules.py` inside an empty-env `rules_worker.py` subprocess.
  - Files: [`signboard/deploy/boxlite.py`](signboard/deploy/boxlite.py), [`signboard/check_boxlite.py`](signboard/check_boxlite.py), [`signboard/runtime/app.py`](signboard/runtime/app.py), [`signboard/runtime/rules_worker.py`](signboard/runtime/rules_worker.py), [`signboard/runtime/store.py`](signboard/runtime/store.py)
- **Wellknown**: Registers the shop manifest (`ag_3aduuu33ppjz`), completes `well_known_file` ownership verification via `/.well-known/wellknown-verify.txt` (`cl_capnbhx3bdjz`, `claimVerified=true`, `status="live"`), resolves candidate MCP endpoints via `POST /resolve` and `GET /search`, and submits two-party Ed25519-signed task receipts (`POST /receipts`).
  - Files: [`signboard/wellknown.py`](signboard/wellknown.py), [`signboard/check_wellknown.py`](signboard/check_wellknown.py), [`signboard/hub/pipeline.py`](signboard/hub/pipeline.py), [`signboard/caller_agent.py`](signboard/caller_agent.py)
- **Google Gemini** (`gemini-3.5-flash` model fallback chain, 25s timeout): Multimodal rate-card extraction (`ShopSpec`), AST-checked `rules.py` generation with failure-guided regeneration, and MCP function-calling in the caller agent—backed by deterministic SHA-256 disk caching. If Gemini quota is exhausted, the caller agent switches to a rule-based planner that calls the same MCP tools in the same order (`list_services` -> `get_price` -> `check_slots` -> `request_booking`), and the event stream reports it.
  - Files: [`signboard/llm.py`](signboard/llm.py), [`signboard/extract.py`](signboard/extract.py), [`signboard/rules_gen.py`](signboard/rules_gen.py), [`signboard/caller_agent.py`](signboard/caller_agent.py)
- **Twilio WhatsApp**: Signed webhook handling (`POST /twilio/whatsapp` validated via `twilio.request_validator.RequestValidator` against `HUB_PUBLIC_URL`) and outbound alerts wired alongside the in-browser Phone Mirror.
  - Files: [`signboard/hub/whatsapp.py`](signboard/hub/whatsapp.py), [`signboard/hub/app.py`](signboard/hub/app.py), [`signboard/hub/conversation.py`](signboard/hub/conversation.py)

---

## Local Run Instructions

```powershell
# 1. Create and activate a virtual environment, then install dependencies
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

# 2. Configure environment variables in .env
# Required for live extraction / caller: GEMINI_API_KEY=...
# Optional sponsors: SANDCOVERY_API_KEY=..., BOXLITE_API_KEY=..., WELLKNOWN_API_KEY=..., TWILIO_*

# 3. Run the unit & integration test suite
python -m pytest -q

# 4. Run the scripted end-to-end local demo
python -m signboard.demo_e2e

# 5. Start local Hub (localhost port 8800) and Runtime (localhost port 8801)
python scripts/run_local.py
```

---

## Honest Limitations

- **Fictional demo business:** `SHREE UNISEX SALON` (`is_demo=True`) is a synthetic rate card created for demonstration; bookings are demo holds only and every customer-facing surface carries a `DEMO` banner/notice.
- **Twilio WhatsApp trial templates:** Twilio credentials are configured (`twilio_configured: true`), but the Twilio trial WhatsApp number only allows pre-approved templates for outbound messages, so the demo drives the same webhook engine through the hub's in-browser phone mirror (while `POST /twilio/whatsapp` remains wired and signature-verified).
- **Wellknown receipt key verification:** Two-party Ed25519 receipts (`POST /receipts`) are signed by both the caller and the runtime's per-shop Ed25519 key (`POST /internal/receipts/sign`) and verified locally (`localVerified={"requester": True, "provider": True}`), but Wellknown's `POST /receipts/verify` reports `keysOnRecord=0` / `verified=False` because Wellknown's REST API does not expose a public-key registration endpoint.

---

## License

MIT
