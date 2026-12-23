<p align="center">
  <img src="docs/readme/hero-3d.svg?v=2" alt="Signboard 2.0 — One photo and a voice note become prices and rules that AI can trust" width="100%">
</p>

<p align="center">
  <a href="https://github.com/A2rjav/signboard/compare/unthought-start...main">
    <img src="https://img.shields.io/badge/UNTHOUGHT_Round_2-Diff_unthought--start...main-F5A511?style=for-the-badge&logo=git&logoColor=261711&labelColor=3A2318" alt="UNTHOUGHT diff">
  </a>
  <a href="#quickstart">
    <img src="https://img.shields.io/badge/Pytest-Passing-2E7D4F?style=for-the-badge&logo=pytest&logoColor=white&labelColor=1F140E" alt="Tests passing">
  </a>
  <a href="#walkthrough">
    <img src="https://img.shields.io/badge/MCP-2025--06--18-2DD4BF?style=for-the-badge&labelColor=1F140E" alt="MCP 2025-06-18">
  </a>
  <a href="#quickstart">
    <img src="https://img.shields.io/badge/Python-3.12%2B-FDBA74?style=for-the-badge&logo=python&logoColor=white&labelColor=1F140E" alt="Python 3.12+">
  </a>
  <a href="#license">
    <img src="https://img.shields.io/badge/License-MIT-EED9BE?style=for-the-badge&labelColor=1F140E" alt="MIT License">
  </a>
</p>

<h3 align="center">
  One photo and a voice note become prices and rules that AI can trust:<br>
  <em>checked independently before going live, approved by the owner, and dated.</em>
</h3>

<p align="center">
  On our demo rate card, the read-back test checked 10 bookings, flagged 2 where the published price or hours differed from an independent reading, and the shop went live only after the owner settled both (<a href="docs/runs/2026-12-23-readback-live.md">run log</a>). This is one synthetic demo card with a team member as owner, not an evaluation.
</p>

<p align="center">
  <a href="#3d-trust-pipeline"><strong>3D Pipeline</strong></a> ·
  <a href="#walkthrough"><strong>Walkthrough</strong></a> ·
  <a href="#built-during-unthought-unthought-startmain"><strong>What's New (v2.0)</strong></a> ·
  <a href="#evaluation-not-yet-run"><strong>Evaluation</strong></a> ·
  <a href="#quickstart"><strong>Quickstart</strong></a> ·
  <a href="#disclosures--provenance"><strong>Disclosures</strong></a>
</p>

<p align="center">
  <img src="docs/readme/divider.svg" width="100%" alt="">
</p>

> **Demo video (2:20):** https://youtu.be/WBoxkpLNhtY — the real app running locally, AI-voice narration, built with the scripts in [`video/`](video/)  
> Before going live, Signboard runs an **independent read-back check** comparing one model reading of the raw photo and owner words against the `/mcp` quote function (`quote_service_booking`), and stamps every surface (`HTML`, `JSON-LD`, `llms.txt`, `A2A Agent Card`, and `/mcp`) with `N/N checked, approved by owner on <date>`. Seeded demo shops are marked `Seeded demo data: read-back test not run` with no approval date.  
> **Honest status note:** All old live URLs from our 13 Dec hackathon have been removed so there are zero dead links. The in-browser preview is labelled **`WhatsApp simulator (in-browser)`** and is never presented as real WhatsApp. All 5 bundled demo shops are synthetic and labelled **`Demo owner (team member)`** — no unearned "verified" badges appear anywhere in this repo.

---

## 3D Trust Pipeline

<p align="center">
  <img src="docs/readme/pipeline-3d.svg?v=2" alt="Signboard 2.0 3D Trust Pipeline" width="100%">
</p>

### Sequence Diagram

```mermaid
sequenceDiagram
    autonumber
    actor Owner as Shop Owner (WhatsApp / Simulator)
    participant Hub as Hub (port 8800, non-blocking)
    participant Reader as Independent Reader (photo and owner words)
    participant Quote as Published Quote (quote_service_booking)
    participant RT as Runtime (port 8801, /mcp)
    actor Agent as AI Assistant (Claude)
    actor Cust as Customer (Allowlisted WA)

    Owner->>Hub: Photo and voice note or rules
    Hub-->>Owner: 200 OK immediately (Twilio timeout safe)
    Hub->>Reader: 8-10 concrete bookings (photo and words only)
    Hub->>Quote: Same bookings (no model, same engine as /mcp)
    Reader-->>Hub: Open or closed and total price (Rs 300)
    Quote-->>Hub: Published quote (Rs 350)
    Hub-->>Owner: Numbered item 1 - reply to settle
    Owner->>Hub: 1=350
    Hub->>RT: Publish dated (10/10 checked, approved on date)
    Agent->>RT: find_shops Indiranagar, haircut, under Rs 400, Saturday 6pm
    RT-->>Agent: Shree Rs 300 and Metro Rs 380 (skips Kora Cuts Rs 420)
    Agent->>RT: request_booking shree-unisex-salon (phone required)
    RT-->>Owner: A1 Rohan haircut Sat 6pm Rs 300 - reply A1 yes or A1 no
    Owner->>Hub: A1 yes
    Hub->>RT: Confirm hold A1
    Hub-->>Cust: Confirmed (allowlisted numbers only)
```

<p align="center">
  <img src="docs/readme/divider.svg" width="100%" alt="">
</p>

## Walkthrough

### 1. Independent Read-Back Test — why it never grades itself

In v1, a single AI reading produced both the data and the checks — so a misread price still passed. In **Signboard 2.0**, [`signboard/readback.py`](signboard/readback.py) checks **8 to 10 concrete booking requests** (service, variant, weekday, time) before a shop can go live. A model that sees service names and the owner's words — never prices — picks test slots alongside fixed boundary cases added by code (closed days, opening time, last half-hour before closing).

- **Independent reader (`answer_from_raw`):** one model call sees **only** the photo and the owner's own words, and answers each booking with open or closed and the total price.
- **Published answer (`answer_from_published`):** not a model. It calls `quote_service_booking` in [`signboard/runtime/mcp_server.py`](signboard/runtime/mcp_server.py) — the exact quote function `/mcp` uses for a customer.
- **Owner settlement (cannot skip):** any mismatch becomes a short numbered WhatsApp item. The shop goes live only after every item is settled, stamped `N/N checked, approved by owner on <date>` using the date of the owner's last reply.
- **Default on & outages:** `READBACK_ENABLED` is on by default (`READBACK_ENABLED=0` exists only for tests). If the model is unavailable, the shop stays not live and the owner is asked to reply `RETRY`.

Real owner message from our [23 Dec live run](docs/runs/2026-12-23-readback-live.md):

```text
Checked 10 bookings against your card and voice note: 8 match, 2 to confirm.
1) Haircut (Gents / Ladies) (Gents), Mon 6:00 pm
   Card + your words: Rs 300 · Published: Rs 350
   Reply 1=300 or 1=350, or explain in words.
2) Classic Shave, Mon 8:15 pm
   Card + your words: closed · Published: open, Rs 170
   Reply 2=closed or 2=open, or explain in words.
```

Item 1 flagged a Rs 300 vs Rs 350 evening surcharge boundary on Mon 6:00 pm and item 2 flagged closed vs open on Mon 8:15 pm; the owner replied `1=350` and `2=open`, settling both before the shop went live as `10/10 checked, approved by owner on 2026-12-23` ([run log](docs/runs/2026-12-23-readback-live.md)).

### 2. Unified `/mcp` & `find_shops` — skips evening-surcharge shops live

Connect once to `POST /mcp` (`2025-06-18`) — it exposes `find_shops(area, service, max_price, when)` alongside per-shop tools (`shop_slug`). `find_shops(when=...)` accepts both ISO datetimes and plain phrases such as `"Saturday 6pm"`, returns `resolved_when`, and runs each shop's AST-checked `rules.py` at that datetime:

```json
{
  "resolved_when": "2026-12-26T18:00:00+05:30",
  "query": {
    "area": "Indiranagar",
    "service": "haircut",
    "max_price": 400,
    "when": "2026-12-26T18:00:00+05:30"
  },
  "matching_shops": [
    { "slug": "shree-unisex-salon", "quoted_price_inr": 300, "verification_label": "Demo owner (team member)" },
    { "slug": "metro-trim-indiranagar", "quoted_price_inr": 380, "verification_label": "Demo owner (team member)" }
  ],
  "skipped_shops": [
    { "slug": "kora-cuts-indiranagar", "quoted_price_inr": 420, "reason": "Haircut (Gents) quoted ₹420 (exceeds max_price ₹400): After 6pm peak surcharge: ₹100" },
    { "slug": "indiranagar-care-clinic", "reason": "Does not offer 'haircut'." },
    { "slug": "indiranagar-study-hub", "reason": "Does not offer 'haircut'." }
  ]
}
```

### 3. Short Codes, Hold Expiry & Allowlisted Customer WhatsApp Updates

- Every booking receives a short code (`A1`, `A2`, …) and an expiry timestamp (`BOOKING_HOLD_TTL_SECONDS`, default **`900` s / 15 min**; **`45` s** for demo video retakes).
- Customer phone (`customer_phone`) is required on every booking (both `/mcp` `request_booking` and the web form).
- Each shop maps to its own `owner_whatsapp`. Owner confirmations (`A1 yes` / `A1 no`, or `1` / `2`) are accepted **only** from the number that owns that shop; expired or already-settled bookings cannot be confirmed.
- Customers receive WhatsApp messages **only** for **`confirmed`** and **`expired`** — gated by `WHATSAPP_CUSTOMER_ALLOWLIST`. Owners still see requested, declined, and expired alerts.
- When a hold expires, the background loop in [`signboard/runtime/app.py`](signboard/runtime/app.py) releases the chair hold in SQLite and emits `booking_expired`.

### 4. The 5 Seeded Demo Shops (zero unearned "verified" badges)

All 5 demo shops are synthetic, marked `is_demo=True`, and labelled **`Demo owner (team member)`**. Seeded demo shops display `Seeded demo data: read-back test not run` with no approval date; only a shop onboarded through the real flow gets `N/N checked, approved by owner on <date>`:

| Shop Slug | Category | Area | Key Rate / Rule |
| :--- | :--- | :--- | :--- |
| `shree-unisex-salon` | Salon | Indiranagar | Haircut (Gents) ₹300 · +₹50 after 7 pm · Closed Tue |
| `kora-cuts-indiranagar` | Salon | Indiranagar | Haircut (Gents) ₹320 · +₹100 after 6 pm (**₹420 at Sat 6 pm**) · Closed Wed |
| `metro-trim-indiranagar` | Salon | Indiranagar | Haircut (Gents) ₹380 · Flat rate all day · Closed Sun |
| `indiranagar-care-clinic` | Clinic | Indiranagar | Consultation ₹500 · Follow-up ₹300 · Closed Sun |
| `indiranagar-study-hub` | Tuition | Indiranagar | Maths ₹400 · Science ₹350 · Closed Sun |

<p align="center">
  <img src="docs/readme/divider.svg" width="100%" alt="">
</p>

## Built during UNTHOUGHT (`unthought-start...main`)

Compare every line built in this 48-hour buildathon against our 13 Dec baseline tag: **[`github.com/A2rjav/signboard/compare/unthought-start...main`](https://github.com/A2rjav/signboard/compare/unthought-start...main)**

| Component | What's new in v2.0 | Code |
| :--- | :--- | :--- |
| **Independent read-back test** | 8–10 concrete bookings, one model reading (photo + owner words) vs `quote_service_booking`, non-skippable numbered owner settlement, `RETRY` on model outage | [`signboard/readback.py`](signboard/readback.py), [`signboard/hub/conversation.py`](signboard/hub/conversation.py) |
| **Hinglish voice-note rules** | One Gemini multimodal call → `{transcript, rules_text, open_questions}` with SHA-256 disk cache | [`signboard/extract.py`](signboard/extract.py), [`signboard/llm.py`](signboard/llm.py) |
| **Unified `/mcp` + `find_shops`** | Single connector comparing competing shops under real evening/closed-day rules; accepts ISO datetimes or plain phrases (`"Saturday 6pm"`) and returns `resolved_when` | [`signboard/runtime/mcp_server.py`](signboard/runtime/mcp_server.py), [`signboard/runtime/app.py`](signboard/runtime/app.py) |
| **Short codes, owner checks & hold expiry** | Required `customer_phone`, owner-only `A1 yes` / `A1 no` confirmations, guards against expired/settled bookings, `BOOKING_HOLD_TTL_SECONDS` (`15m` / `45s` demo) | [`signboard/runtime/store.py`](signboard/runtime/store.py), [`signboard/hub/conversation.py`](signboard/hub/conversation.py) |
| **Non-blocking Twilio webhook** | Signature check + instant `200 OK` via `BackgroundTasks` (never hits Twilio's 15s limit) | [`signboard/hub/app.py`](signboard/hub/app.py) |
| **Allowlisted customer updates** | Only `confirmed` and `expired` messages sent to `WHATSAPP_CUSTOMER_ALLOWLIST` | [`signboard/hub/whatsapp.py`](signboard/hub/whatsapp.py) |
| **Dated provenance everywhere** | `N/N checked, approved by owner on <date>` for onboarded shops; `Seeded demo data: read-back test not run` for seeded demos | [`signboard/runtime/pages.py`](signboard/runtime/pages.py), [`signboard/models.py`](signboard/models.py) |
| **5 demo shops + `reset_demo`** | One-command reset of shops, bookings, holds, and short codes for video retakes | [`signboard/demo_shops.py`](signboard/demo_shops.py), [`signboard/reset_demo.py`](signboard/reset_demo.py), [`scripts/reset_demo.py`](scripts/reset_demo.py) |
| **20-card eval harness** | Reproducible script scoring raw AI vs Signboard against hand-checked answers, failures included | [`scripts/eval_cards.py`](scripts/eval_cards.py) |
| **Signboard 2.0 test suite** | Read-back gating, Hinglish voice rules, unified `/mcp`, short codes, hold expiry, allowlist, and eval scoring tests | [`tests/test_signboard_v2.py`](tests/test_signboard_v2.py) |
| **Read-back, demo & retry tests** | Owner-only confirmations, `RETRY` handling, concrete booking read-back, settlement loop, and AST retry prompts | [`tests/test_u3_demo.py`](tests/test_u3_demo.py), [`tests/test_readback_u4.py`](tests/test_readback_u4.py), [`tests/test_u5_settle.py`](tests/test_u5_settle.py), [`tests/test_rules_gen_retry.py`](tests/test_rules_gen_retry.py) |

<p align="center">
  <img src="docs/readme/divider.svg" width="100%" alt="">
</p>

## Evaluation (not yet run)

[`scripts/eval_cards.py`](scripts/eval_cards.py) will measure price and rule accuracy against hand-checked answers (comparing raw photo + voice AI against Signboard) and how many errors the read-back test catches. The 20-card dataset is not in this repo and the script has not been run yet, so no evaluation numbers are claimed; the [one live demo run](docs/runs/2026-12-23-readback-live.md) above is the only measured result so far.

```bash
python scripts/eval_cards.py --manifest eval_data/cards.jsonl --out eval_results
```

## Quickstart

```bash
git clone https://github.com/A2rjav/signboard.git
cd signboard
python -m venv .venv
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
# Linux / macOS:      source .venv/bin/activate
pip install -r requirements.txt

# Run unit & integration tests (no API key needed)
python -m pytest -q

# Seed/reset all 5 demo shops for video retakes
python scripts/reset_demo.py

# Launch Hub (:8800) + Runtime (:8801)
python scripts/run_local.py
```

### Environment variables (`.env` — see [`.env.example`](.env.example), never committed)

- **Required for the full live demo (LLM extraction, voice notes, read-back, caller agent):** `GEMINI_API_KEY` (optional model overrides: `GEMINI_MODEL`, `GEMINI_MODEL_FAST`)
- **Optional — Signboard 2.0 flags:** `READBACK_ENABLED` (on by default; set to `0` only to switch the check off in tests), `BOOKING_HOLD_TTL_SECONDS=900` (`45` for demo), `WHATSAPP_CUSTOMER_ALLOWLIST=+91...,+91...`
- **Optional — Twilio WhatsApp (omit to use the in-browser WhatsApp simulator only):** `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_WHATSAPP_FROM`, `OWNER_WHATSAPP_TO`
- **Optional — Local / tunnel URLs & tokens:** `HUB_URL`, `HUB_PUBLIC_URL`, `RUNTIME_URL`, `RUNTIME_PUBLIC_URL`, `PUBLIC_BASE_URL`, `RUNTIME_TOKEN`, `ADMIN_TOKEN`

<p align="center">
  <img src="docs/readme/divider.svg" width="100%" alt="">
</p>

## Disclosures & Provenance

- **Pre-existing code (13 Dec 2026):** Core FastAPI Hub/Runtime, AST-checked `rules.py` execution, SQLite `BEGIN IMMEDIATE` holds, 7-check contract suite, and local/sandbox adapters existed at tag `unthought-start` (commit `8a49785`, built for Agent Stack 48). Prototype submission materials from that event are archived in [`docs/archive/agent-stack-48/`](docs/archive/agent-stack-48/).
- **New in UNTHOUGHT (22–24 Dec 2026):** Listed above — full diff at [`unthought-start...main`](https://github.com/A2rjav/signboard/compare/unthought-start...main).
- **Third-party vendor documentation:** [`docs/vendor/boxlite`](docs/vendor/boxlite), [`docs/vendor/sandcovery`](docs/vendor/sandcovery), and [`docs/vendor/wellknown`](docs/vendor/wellknown) are API reference files copied from those vendors' public docs.
- **Libraries & external services:** Built with `fastapi`, `uvicorn`, `httpx`, `pydantic`, `python-dotenv`, `google-genai`, `jinja2`, `python-multipart`, `pillow`, `mcp`, `pynacl`, `twilio`, `pytest`, and `pytest-asyncio` (see [`requirements.txt`](requirements.txt)). External services used in the live demo are the Gemini API (`google-genai`) and Twilio WhatsApp sandbox (`twilio`).
- **Demo data:** Synthetic demo rate card (`demo/shree_salon.png`) and seeded shop configs ([`signboard/demo_shops.py`](signboard/demo_shops.py)).
- **Live run cache disclosure:** The price reading of the demo card in the [run log](docs/runs/2026-12-23-readback-live.md) was served from a cached model reply stored in `data/cache` from an earlier real run; the read-back calls were live.
- **AI coding agents:** Parts of this codebase were drafted with AI coding agents under human review and test verification.
- **No unearned verification:** Shops without explicit real-owner approval are anonymised and labelled `Demo owner (team member)`.

## License

[MIT](LICENSE)
