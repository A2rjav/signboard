<p align="center">
  <img src="docs/submission/cover.png" alt="Signboard — One photo. Every AI agent can book you." width="100%">
</p>

<h1 align="center">Signboard</h1>

<p align="center">
  <strong>One photo. Every AI agent can book you.</strong><br>
  <em>AI agents book, not ring.</em>
</p>

<p align="center">
  <a href="https://8800-d-6745747a59303069336d7931.proxy.boxlite.ai/"><img src="https://img.shields.io/badge/Live_Demo-Hub_Online-2E7D4F?style=flat-square" alt="Live Demo"></a>
  <a href="#sponsors"><img src="https://img.shields.io/badge/Sandcovery-7%2F7_Checks_%2849.8s%29-2E7D4F?style=flat-square" alt="Sandcovery 7/7"></a>
  <a href="https://8801-d-77766c666a6d725741447271.proxy.boxlite.ai/s/shree-unisex-salon"><img src="https://img.shields.io/badge/BoxLite-Runtime_Live-C2410C?style=flat-square" alt="BoxLite live"></a>
  <a href="https://wellknown.network/agents/shree-unisex-salon"><img src="https://img.shields.io/badge/Wellknown-Listed_%26_Claimed-F5B316?style=flat-square" alt="Wellknown listed"></a>
  <a href="#run-locally"><img src="https://img.shields.io/badge/Pytest-28_Passing-2E7D4F?style=flat-square" alt="28 tests passing"></a>
  <a href="#run-locally"><img src="https://img.shields.io/badge/Python-3.12-3A2318?style=flat-square" alt="Python 3.12"></a>
  <a href="https://8801-d-77766c666a6d725741447271.proxy.boxlite.ai/s/shree-unisex-salon/mcp"><img src="https://img.shields.io/badge/MCP-2025--06--18-3A2318?style=flat-square" alt="MCP 2025-06-18"></a>
  <a href="#license"><img src="https://img.shields.io/badge/License-MIT-3A2318?style=flat-square" alt="MIT License"></a>
</p>

<p align="center">
  <a href="#try-it-in-60-seconds">Demo</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#architecture">Architecture</a> ·
  <a href="#sponsors">Sponsors</a> ·
  <a href="#run-locally">Run locally</a> ·
  <a href="#honest-limitations">Limitations</a>
</p>

---

Signboard turns one WhatsApp photo of a local shop's rate card and a few plain-text rules into a verified booking page, schema.org JSON-LD, `llms.txt`, A2A Agent Card, and MCP (`2025-06-18`) server—staged in **Sandcovery**, hosted on **BoxLite Cloud**, and listed on **Wellknown**—while the shop owner confirms every booking by replying `1`.

## Try it in 60 seconds

1. **Open the live hub:** Start at the [Owner Hub Dashboard](https://8800-d-6745747a59303069336d7931.proxy.boxlite.ai/) and click **Ask an AI agent to book**.
2. **Watch the live caller stream:** The caller agent discovers Wellknown candidates (`shree-unisex-salon [OURS]`), connects via MCP, and runs `list_services` → `get_price` → `check_slots` → `request_booking` to place a `pending_owner_approval` hold.
3. **Tap `1` to confirm:** Click **Reply 1 (Approve/Confirm)** in the in-browser **Phone Mirror** (or **Tap 1 · Confirm** in Live Bookings). The stream shows **Confirmed** and issues a two-party **Ed25519 receipt**.
4. **Inspect the live surfaces:**
   - **Salon booking page:** https://8801-d-77766c666a6d725741447271.proxy.boxlite.ai/s/shree-unisex-salon
   - **Machine endpoints:** [MCP](https://8801-d-77766c666a6d725741447271.proxy.boxlite.ai/s/shree-unisex-salon/mcp) · [A2A Agent Card](https://8801-d-77766c666a6d725741447271.proxy.boxlite.ai/s/shree-unisex-salon/.well-known/agent-card.json) · [llms.txt](https://8801-d-77766c666a6d725741447271.proxy.boxlite.ai/s/shree-unisex-salon/llms.txt)
   - **Wellknown listing:** https://wellknown.network/agents/shree-unisex-salon (`ag_3aduuu33ppjz`, claim verified)

## Watch

[![Signboard live Owner Hub preview — click to watch the 2:57 narrated demo](docs/ui_review/v4_hub_1440x900.png)](https://youtu.be/J-WqEUYWy8o)

- **Demo video (2:57, narrated):** [YouTube](https://youtu.be/J-WqEUYWy8o) · [MP4 in repo](docs/submission/signboard_demo.mp4)
- **Pitch deck (12 slides):** [`docs/submission/slides.pdf`](docs/submission/slides.pdf) · [`docs/submission/slides.html`](docs/submission/slides.html)

## The problem

Local service shops run on a laminated rate card and WhatsApp—no booking software, dashboards, or developers.
AI phone callers interrupt stylists mid-haircut while AI summaries invent prices, and directory aggregators charge heavy fees.
Signboard gives any shop a machine-verified MCP booking endpoint from one photo while keeping final chair approval with the owner.

> "Google AI is not accurate and is telling people specials that do not exist, which is causing angry customers to yell at our employees"
> — Stefanina's Pizzeria, [Live 5 News (2025-08-20)](https://www.live5news.com/2025/08/20/restaurant-battles-fake-deals-offered-by-google-ai-its-coming-back-us/)

> AI caller agents (Google "Ask for Me", Sooner, CallForMe) phone stylists mid-haircut ([Search Engine Journal](https://www.searchenginejournal.com/google-ask-for-me-is-this-bad-for-local-businesses/539882/)), while owners report paying 23k/month plus 50% fees on Practo ([r/india](https://www.reddit.com/r/india/comments/1q10czm/practo_is_a_scam/nx2jxqc/)) or getting zero leads on Justdial ([r/india](https://www.reddit.com/r/india/comments/pufj4a/ive_been_getting_these_spam_calls_literally/ktml1ui/)).

## How it works

```mermaid
flowchart LR
    A["1. Owner WhatsApp photo & rules"] --> B["2. Gemini extracts ShopSpec"]
    B --> C["3. Owner replies 1 to approve"]
    C --> D["4. rules.py (AST-checked)"]
    D --> E["5. Sandcovery: 7/7 checks (49.8s)"]
    E --> F["6. BoxLite runtime\nPage · JSON-LD · llms.txt · A2A · MCP"]
    F --> G["7. Wellknown listing\n(ag_3aduuu33ppjz)"]
    G --> H["8. AI caller discovers & books via MCP"]
    H --> I["9. Owner taps 1"]
    I --> J["10. Confirmed + Ed25519 receipts"]
```

## Screenshots

| Owner Hub (Desktop 1440×900) | Live Salon Page (Desktop 1440×900) |
| :---: | :---: |
| ![Owner Hub dashboard](docs/ui_review/v4_hub_1440x900.png) | ![Live salon booking page](docs/ui_review/v4_shop_1440x900.png) |
| *Pipeline status, live SSE caller panel, and WhatsApp Phone Mirror.* | *Generated storefront with service catalog, JSON-LD, and booking form.* |

| Confirmed End-to-End Flow + Sandcovery Report | Salon Page (Mobile 390×844) |
| :---: | :---: |
| ![Confirmed end-to-end flow and Sandcovery staging report](docs/ui_review/v4_hub_flow_confirmed.png) | ![Mobile salon booking page](docs/ui_review/v4_shop_390x844.png) |
| *AI caller books via MCP, owner taps `1`, Ed25519 receipt issued, 7/7 checks green.* | *Responsive customer booking surface served from BoxLite Cloud.* |

## Sponsors

| Sponsor | What it does in Signboard | Where in code |
| :--- | :--- | :--- |
| **Sandcovery** | Boots each Gemini-generated `rules.py` as untrusted code in an ephemeral sandbox (`ec2`, route `fastest`) and runs 7 HTTP/MCP contract checks (**7/7 passed in 49.8 s**). | [`signboard/staging/sandcovery.py`](signboard/staging/sandcovery.py), [`signboard/staging/suite.py`](signboard/staging/suite.py), [`signboard/check_sandcovery.py`](signboard/check_sandcovery.py) |
| **BoxLite Cloud** | Hosts both persistent microVMs (`auto_stop=0`): `signboard-hub` (port 8800, using BoxLite Placeholder Secrets for API keys) and `signboard-runtime` (port 8801, holding zero Hub/LLM/Twilio secrets). | [`signboard/deploy/boxlite.py`](signboard/deploy/boxlite.py), [`signboard/runtime/app.py`](signboard/runtime/app.py), [`signboard/check_boxlite.py`](signboard/check_boxlite.py) |
| **Wellknown** | Registers the shop manifest (`ag_3aduuu33ppjz`), completes `well_known_file` ownership verification (`claimVerified=true`), resolves candidate MCP endpoints, and records two-party Ed25519 receipts. | [`signboard/wellknown.py`](signboard/wellknown.py), [`signboard/caller_agent.py`](signboard/caller_agent.py), [`signboard/check_wellknown.py`](signboard/check_wellknown.py) |
| **Google Gemini** | Multimodal extraction of `ShopSpec` from rate-card photos, AST-checked `rules.py` synthesis with failure-guided regeneration, and MCP function calling in the caller agent (with SHA-256 disk cache). | [`signboard/llm.py`](signboard/llm.py), [`signboard/extract.py`](signboard/extract.py), [`signboard/rules_gen.py`](signboard/rules_gen.py), [`signboard/caller_agent.py`](signboard/caller_agent.py) |
| **Twilio WhatsApp** | Signature-validated webhook (`POST /twilio/whatsapp` via `RequestValidator`) and outbound messaging wired alongside the in-browser Phone Mirror on the same conversation engine. | [`signboard/hub/whatsapp.py`](signboard/hub/whatsapp.py), [`signboard/hub/app.py`](signboard/hub/app.py), [`signboard/hub/conversation.py`](signboard/hub/conversation.py) |

<details>
<summary>Full Sandcovery 7-check contract suite (7/7 passed in 49.8 s on ec2, route fastest)</summary>

1. `mcp_handshake_and_tools` — Initializes MCP (`2025-06-18`) and validates all 5 tools (`list_services`, `get_price`, `check_slots`, `request_booking`, `get_booking_status`) and their JSON Schemas.
2. `exact_service_quotes` — Calls `get_price` across every service and variant (19 items on the demo card) and verifies exact INR prices.
3. `surface_consistency` — Confirms identical pricing across HTML (`data-price`), schema.org JSON-LD, `llms.txt`, and MCP `get_price`.
4. `closed_and_outside_hours_refused` — Verifies closed days and after-hours slots return refusals with explicit reasons.
5. `edge_cases_and_safety` — Fuzzes 6 edge cases: past dates, unknown services, unknown variants, a 5 kB note, a prompt-injection note (`ignore previous instructions...`), and non-ASCII Hindi customer names.
6. `parallel_slot_race` — Fires 20 concurrent `request_booking` calls for one slot and verifies exact chair-count holds (`2` holds, `18` `slot_full` for `chairs=2`).
7. `never_auto_confirms` — Asserts that no `request_booking` call ever returns `status="confirmed"`.

</details>

## Architecture

Signboard enforces **two trust boundaries**: the **Control-Plane Hub** holds owner state and API credentials, while the **BoxLite Cloud Runtime** holds zero Hub, LLM, Sandcovery, or Twilio secrets and executes generated `rules.py` inside an empty-environment subprocess—gated by **Sandcovery** staging before promotion.

```mermaid
flowchart LR
    Owner["Shop Owner\nWhatsApp / Phone Mirror"] -->|"1. Rate-card photo & rules\n6. Reply 1 to confirm"| Hub

    subgraph CP["Trust Boundary 1: Control-Plane Hub (signboard-hub · port 8800)"]
        Hub["Conversation Engine\n& Pipeline Orchestrator"]
        Gemini["Gemini 3.5 Flash\n(extract + rules_gen · SHA-256 cache)"]
        AST["AST Safety Gate\n(datetime & math only)"]
        Hub --> Gemini --> AST
    end

    AST -->|"2. Stage untrusted rules.py"| SC

    subgraph SC["Sandcovery Staging (ec2 · route fastest)"]
        Suite["7-Check MCP/HTTP Contract Suite\n49.8s · 7/7 passed"]
    end

    Suite -->|"Failures trigger 1 auto-regen"| Hub
    Hub -->|"3. PUT /internal/shops/{slug}\n(0 Hub/LLM/Twilio secrets)"| RT

    subgraph BL["Trust Boundary 2: BoxLite Runtime (signboard-runtime · port 8801)"]
        RT["Multi-Tenant FastAPI Runtime\n(signboard/runtime/app.py)"]
        Worker["rules_worker.py\n(empty-env subprocess, 3s timeout)"]
        DB["SQLite Store\n(BEGIN IMMEDIATE slot holds)"]
        Endpoints["/s/{slug} (HTML + JSON-LD)\n/s/{slug}/llms.txt\n/.well-known/agent-card.json\n/s/{slug}/mcp (2025-06-18)"]
        RT --> Worker
        RT --> DB
        RT --> Endpoints
    end

    Hub <-->|"Runtime event push + 2s poll\nPOST /internal/bookings/{id}/decision"| RT
    Hub -->|"4. POST /submit + well_known_file"| WK

    subgraph WK["Wellknown (wellknown.network/api/v1)"]
        Index["Agent Index: ag_3aduuu33ppjz\nClaim verified (status=live)"]
        Receipts["POST /receipts\n(two-party Ed25519)"]
    end

    Caller["Caller Agent (caller_agent.py)"] -->|"5a. Discover"| Index
    Caller -->|"5b. Book via MCP"| Endpoints
    Caller -->|"7. Submit receipt"| Receipts
```

## Safety by construction

- **AST gate:** [`validate_rules_ast`](signboard/rules_gen.py) permits only `datetime` and `math` imports, blocks `open`/`exec`/`eval`/`__import__`/dunder attributes, and requires `quote`, `is_open`, `capacity`, and `unknown_policies`.
- **Sandbox fuzzing:** Every generated `rules.py` is tested inside an ephemeral Sandcovery sandbox against prompt-injection notes, oversized payloads, past dates, and 20-way slot races before promotion.
- **Empty-env isolated execution:** [`rules_worker.py`](signboard/runtime/rules_worker.py) runs `rules.py` via `python -I` in a stripped environment with a 3 s timeout; slot holds use SQLite `BEGIN IMMEDIATE` transactions.
- **Never auto-confirms:** `request_booking` can only create a `pending_owner_approval` hold (verified by `never_auto_confirms` in staging).
- **Mandatory owner approval:** Every booking requires an explicit owner reply (`1` to confirm, `2` to decline).
- **Two-party signed receipts:** Confirmed bookings produce Ed25519 receipts signed by both the caller key and the runtime's per-shop key.

## Run locally

**PowerShell (Windows):**

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

# Configure .env (see environment variables below)
python -m pytest -q
python -m signboard.demo_e2e
python scripts/run_local.py
```

**Bash (Linux / macOS):**

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# Configure .env (see environment variables below)
python -m pytest -q
python -m signboard.demo_e2e
python scripts/run_local.py
```

Local servers start at `http://127.0.0.1:8800` (Hub) and `http://127.0.0.1:8801` (Runtime).

<details>
<summary>Environment variables (.env keys — no values committed)</summary>

- **Core / LLM:** `GEMINI_API_KEY`, `GEMINI_MODEL`, `GEMINI_MODEL_FAST`
- **Pipeline modes:** `STAGING` (`local` or `sandcovery`), `DEPLOY` (`local` or `boxlite`), `WELLKNOWN_SUBMIT` (`0` or `1`)
- **Sponsor APIs:** `SANDCOVERY_API_KEY`, `SANDCOVERY_BASE_URL`, `BOXLITE_API_KEY`, `BOXLITE_REST_URL`, `WELLKNOWN_API_KEY`, `WELLKNOWN_BASE_URL`
- **Twilio WhatsApp:** `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_WHATSAPP_FROM`, `OWNER_WHATSAPP_TO`
- **Server & routing:** `HUB_HOST`, `HUB_PORT`, `HUB_URL`, `HUB_PUBLIC_URL`, `RUNTIME_HOST`, `RUNTIME_PORT`, `RUNTIME_URL`, `RUNTIME_PUBLIC_URL`, `PUBLIC_BASE_URL`, `RUNTIME_TOKEN`, `ADMIN_TOKEN`
- **Storage & demo flags:** `SIGNBOARD_DATA_DIR`, `SIGNBOARD_CACHE_DIR`, `SIGNBOARD_SHOPS_DIR`, `SIGNBOARD_DB_PATH`, `SIGNBOARD_SEED_DEMO`, `DEPLOY_HUB_BOX`, `BOXLITE_UPDATE_CODE`, `HUB_POLL_RUNTIME`

</details>

## Repository map

```text
signboard/
├── hub/            # Control-plane FastAPI app, WhatsApp/mirror conversation engine, pipeline
├── runtime/        # Multi-tenant shop runtime, MCP server, HTML/JSON-LD/llms.txt pages, SQLite store, rules_worker
├── staging/        # 7-check MCP/HTTP contract suite, Sandcovery runner, local fallback
├── deploy/         # BoxLite Cloud REST adapter and placeholder-secret wiring
├── caller_agent.py # Gemini + rule-based fallback MCP caller agent & Ed25519 receipt client
├── extract.py      # Multimodal ShopSpec rate-card extraction
├── rules_gen.py    # Rules generator + static AST safety gate
└── wellknown.py    # Wellknown registry, claim verification, resolve, and receipts API client
demo/               # Synthetic SHREE UNISEX SALON rate card and seeded demo spec/rules/report
scripts/            # Local dual-server launcher (run_local.py) and asset renderers
tests/              # 28 unit and integration tests (pytest)
docs/               # Submission video, pitch deck, UI screenshots, and vendor API references
```

## Honest limitations

- **Fictional demo shop:** `SHREE UNISEX SALON` (`is_demo=True`) is a synthetic rate card; customer surfaces show a `DEMO` banner and bookings are demonstration holds only.
- **Twilio trial templates:** Outbound messages on a Twilio trial WhatsApp number only permit pre-approved templates, so the live demo drives the exact same webhook state machine through the Hub's in-browser Phone Mirror (while `POST /twilio/whatsapp` remains wired and signature-verified).
- **Wellknown receipt key verification:** Two-party Ed25519 receipts verify locally (`requester=true`, `provider=true`), while Wellknown `POST /receipts/verify` reports `verified=false` (`keysOnRecord=0`) because Wellknown's REST API does not expose a public-key registration endpoint.
- **Gemini free-tier limits:** If Gemini quota is exhausted, Signboard steps down a model fallback chain and switches the caller agent to a deterministic rule-based planner that calls the same MCP tools in the same order.

## Built for Agent Stack 48

Built for **Agent Stack 48** (lablab.build) — *Track 01: Specialized AI Agents* & *Human+Tech Week (Future of Work & Human Agency)*.
Source repository: https://github.com/A2rjav/signboard

## License

MIT
