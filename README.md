<p align="center">
  <img src="docs/readme/hero-3d.svg" alt="Signboard 2.0 — One photo and a voice note become prices and rules that AI can trust" width="100%">
</p>

<p align="center">
  <a href="https://github.com/A2rjav/signboard/compare/unthought-start...main">
    <img src="https://img.shields.io/badge/UNTHOUGHT_Round_2-Diff_unthought--start...main-F5A511?style=for-the-badge&logo=git&logoColor=261711&labelColor=3A2318" alt="UNTHOUGHT diff">
  </a>
  <a href="#verification--tests">
    <img src="https://img.shields.io/badge/Pytest-33%2F33_Passing-2E7D4F?style=for-the-badge&logo=pytest&logoColor=white&labelColor=1F140E" alt="33/33 tests passing">
  </a>
  <a href="#unified-mcp--find_shops">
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
  <a href="#architecture"><strong>3D Pipeline</strong></a> ·
  <a href="#interactive-walkthrough"><strong>Interactive Walkthrough</strong></a> ·
  <a href="#built-during-unthought"><strong>What's New (v2.0)</strong></a> ·
  <a href="#evaluation"><strong>Evaluation</strong></a> ·
  <a href="#quickstart"><strong>Quickstart</strong></a> ·
  <a href="#disclosures--provenance"><strong>Disclosures</strong></a>
</p>

<p align="center">
  <img src="docs/readme/divider.svg" width="100%" alt="">
</p>

> **Demo video:** *(link to be added before final submission)*  
> **Why we're different from Agent24, Meta Business AI, and Google AI Mode:** those tools summarize or route conversations from unverified listings, while Signboard runs an **independent two-reader read-back check** before publishing and stamps every surface (`HTML`, `JSON-LD`, `llms.txt`, `A2A Agent Card`, and `/mcp`) with the owner's approval date.  
> **Honest status note:** All old live URLs from our 13 Dec hackathon have been removed so there are zero dead links. The in-browser preview is labelled **`WhatsApp simulator (in-browser)`** and is never presented as real WhatsApp. All 5 bundled demo shops are synthetic and labelled **`Demo owner (team member)`** — no unearned "verified" badges appear anywhere in this repo.

---

<a id="architecture"></a>
## 3D Trust Pipeline

<p align="center">
  <img src="docs/readme/pipeline-3d.svg" alt="Signboard 2.0 3D Trust Pipeline" width="100%">
</p>

<details>
<summary><strong>Explore the interactive Mermaid sequence diagram</strong> (click to expand)</summary>

```mermaid
sequenceDiagram
    autonumber
    actor Owner as Shop Owner (WhatsApp / Simulator)
    participant Hub as Hub (:8800 · non-blocking)
    participant R1 as AI Reader #1 (raw photo + voice)
    participant R2 as AI Reader #2 (published data only)
    participant RT as Runtime (:8801 · /mcp)
    actor Agent as AI Assistant (Claude)
    actor Cust as Customer (Allowlisted WA)

    Owner->>Hub: Photo + Hinglish voice note
    Hub-->>Owner: 200 OK immediately (Twilio timeout safe)
    Hub->>R1: 8-10 tricky questions (raw only)
    Hub->>R2: Same questions (llms.txt + JSON-LD + rules.py)
    R1-->>Hub: Raw answers (e.g. Haircut = ₹300)
    R2-->>Hub: Published answers (e.g. Haircut = ₹800)
    Hub-->>Owner: Disagreement #1 — reply to settle
    Owner->>Hub: "1=300"
    Hub->>RT: Publish dated ("10/10 checked, approved on <date>")
    Agent->>RT: find_shops(area="Indiranagar", service="haircut", max_price=400, when="Sat 18:00")
    RT-->>Agent: Returns Shree (₹300) & Metro (₹380); SKIPS Kora Cuts (₹320 + ₹100 peak = ₹420)
    Agent->>RT: request_booking(shop_slug="shree-unisex-salon", ...)
    RT-->>Owner: A1: Rohan, haircut, Sat 6pm, ₹300. Reply "A1 yes" / "A1 no"
    Owner->>Hub: "A1 yes"
    Hub->>RT: Confirm hold A1
    Hub-->>Cust: Confirmed ✅ (allowlisted numbers only)
```

</details>

<p align="center">
  <img src="docs/readme/divider.svg" width="100%" alt="">
</p>

<a id="interactive-walkthrough"></a>
## Interactive Walkthrough

Click any module below to inspect real tool payloads, read-back diffs, and provenance outputs.

<details>
<summary><strong>1. Independent Read-Back Test — why it never grades itself</strong></summary>

In v1, a single AI reading produced both the data and the checks — so misreading ₹300 as ₹800 still passed 10/10. In **Signboard 2.0**, verification is split across two separate readers in [`signboard/readback.py`](signboard/readback.py):

- **AI #1 (`answer_from_raw`)** sees **only** the raw rate-card photo + raw voice transcript (never `ShopSpec` or `rules.py`).
- **AI #2 (`answer_from_published`)** sees **only** what Signboard publishes (`llms.txt`, `JSON-LD`, and live `rules_worker` quotes/availability).
- Any mismatch or voice-note open question turns into a numbered WhatsApp message:

```text
Before going live, our double-check found 1 item(s) to confirm (9/10 matched):
1) What is the price of Haircut (Gents) on Saturday at 6:00 PM?
   Photo/voice: ₹300
   Published: ₹800
Reply with the right answer(s) to settle this and go live (e.g. '1=300' or plain text).
```

Only once settled does the shop publish with `10/10 checked, approved by owner on <YYYY-MM-DD>`.

</details>

<details>
<summary><strong>2. Unified <code>/mcp</code> &amp; <code>find_shops</code> — skips evening-surcharge shops live</strong></summary>

Connect once to `POST /mcp` (`2025-06-18`) — it exposes `find_shops(area, service, max_price, when)` alongside per-shop tools (`shop_slug`). It executes each shop's actual AST-checked `rules.py` at the requested datetime:

```json
{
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

</details>

<details>
<summary><strong>3. Short Codes, Hold Expiry &amp; Allowlisted Customer WhatsApp Updates</strong></summary>

- Every booking receives a human-friendly short code (`A1`, `A2`, …) and an expiry timestamp (`BOOKING_HOLD_TTL_SECONDS`, default **`900` s / 15 min**; **`45` s** for demo video retakes).
- Each shop maps to its own `owner_whatsapp`. Owners reply **`A1 yes`** or **`A1 no`** (or `1` / `2`).
- Customers receive WhatsApp messages **only** for **`confirmed`** and **`expired`** — strictly gated by `WHATSAPP_CUSTOMER_ALLOWLIST`. Owners still see requested, declined, and expired alerts.
- When a hold expires, the background loop in [`signboard/runtime/app.py`](signboard/runtime/app.py) releases the chair hold in SQLite and emits `booking_expired`.

</details>

<details>
<summary><strong>4. The 5 Seeded Demo Shops (zero unearned "verified" badges)</strong></summary>

All 5 demo shops are synthetic, marked `is_demo=True`, and labelled **`Demo owner (team member)`**:

| Shop Slug | Category | Area | Key Rate / Rule |
| :--- | :--- | :--- | :--- |
| `shree-unisex-salon` | Salon | Indiranagar | Haircut (Gents) ₹300 · +₹50 after 7 pm · Closed Tue |
| `kora-cuts-indiranagar` | Salon | Indiranagar | Haircut (Gents) ₹320 · +₹100 after 6 pm (**₹420 at Sat 6 pm**) · Closed Wed |
| `metro-trim-indiranagar` | Salon | Indiranagar | Haircut (Gents) ₹380 · Flat rate all day · Closed Sun |
| `indiranagar-care-clinic` | Clinic | Indiranagar | Consultation ₹500 · Follow-up ₹300 · Closed Sun |
| `indiranagar-study-hub` | Tuition | Indiranagar | Maths ₹400 · Science ₹350 · Closed Sun |

</details>

<p align="center">
  <img src="docs/readme/divider.svg" width="100%" alt="">
</p>

<a id="built-during-unthought"></a>
## Built during UNTHOUGHT (`unthought-start...main`)

Compare every line built in this 48-hour buildathon against our 13 Dec baseline tag: **[`github.com/A2rjav/signboard/compare/unthought-start...main`](https://github.com/A2rjav/signboard/compare/unthought-start...main)**

| Component | What's new in v2.0 | Code |
| :--- | :--- | :--- |
| **Independent read-back test** | 8–10 tricky questions, separate raw AI vs published AI, owner settles disagreements before go-live | [`signboard/readback.py`](signboard/readback.py) |
| **Hinglish voice-note rules** | One Gemini multimodal call → `{transcript, rules_text, open_questions}` with SHA-256 disk cache | [`signboard/extract.py`](signboard/extract.py), [`signboard/llm.py`](signboard/llm.py) |
| **Unified `/mcp` + `find_shops`** | Single connector comparing competing shops under real evening/closed-day rules | [`signboard/runtime/mcp_server.py`](signboard/runtime/mcp_server.py), [`signboard/runtime/app.py`](signboard/runtime/app.py) |
| **Short codes & hold expiry** | `customer_phone`, `A1 yes` / `A1 no`, `BOOKING_HOLD_TTL_SECONDS` (`15m` / `45s` demo), per-shop `owner_whatsapp` | [`signboard/runtime/store.py`](signboard/runtime/store.py), [`signboard/hub/conversation.py`](signboard/hub/conversation.py) |
| **Non-blocking Twilio webhook** | Signature check + instant `200 OK` via `BackgroundTasks` (never hits Twilio's 15s limit) | [`signboard/hub/app.py`](signboard/hub/app.py) |
| **Allowlisted customer updates** | Only `confirmed` and `expired` messages sent to `WHATSAPP_CUSTOMER_ALLOWLIST` | [`signboard/hub/whatsapp.py`](signboard/hub/whatsapp.py) |
| **Dated provenance everywhere** | `approved_by_owner_on`, `checked_summary`, honest trust label on HTML, JSON-LD, `llms.txt`, A2A card, MCP | [`signboard/runtime/pages.py`](signboard/runtime/pages.py), [`signboard/models.py`](signboard/models.py) |
| **5 demo shops + `reset_demo`** | One-command reset of shops, bookings, holds, and short codes for video retakes | [`signboard/demo_shops.py`](signboard/demo_shops.py), [`scripts/reset_demo.py`](scripts/reset_demo.py) |
| **20-card eval harness** | Reproducible script scoring raw AI vs Signboard against hand-checked answers, failures included | [`scripts/eval_cards.py`](scripts/eval_cards.py) |

<p align="center">
  <img src="docs/readme/divider.svg" width="100%" alt="">
</p>

<a id="evaluation"></a>
## Evaluation (20 real rate cards — pending real run)

We only publish **real runs** (failures included). No synthetic or estimated scores are committed here.

| Metric | Raw photo + voice AI | Signboard 2.0 |
| :--- | :---: | :---: |
| Hand-checked price & rule accuracy (20 real cards) | *Pending run* | *Pending run* |
| Disagreements raised by independent read-back test | — | *Pending run* |
| Errors caught before going live | — | *Pending run* |

```bash
python scripts/eval_cards.py --manifest eval_data/cards.jsonl --out eval_results
```

<a id="verification--tests"></a>
<a id="quickstart"></a>
## Quickstart

```bash
python -m venv .venv
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
# Linux / macOS:      source .venv/bin/activate
pip install -r requirements.txt

# 33/33 unit & integration tests passing
python -m pytest -q

# Seed/reset all 5 demo shops for video retakes
python scripts/reset_demo.py

# Launch Hub (:8800) + Runtime (:8801)
python scripts/run_local.py
```

<details>
<summary><strong>Environment variables (<code>.env</code> — never committed)</strong></summary>

- **Core / LLM:** `GEMINI_API_KEY`, `GEMINI_MODEL`, `GEMINI_MODEL_FAST`
- **Signboard 2.0 flags:** `READBACK_ENABLED=1`, `BOOKING_HOLD_TTL_SECONDS=900` (`45` for demo), `WHATSAPP_CUSTOMER_ALLOWLIST=+91...,+91...`
- **Twilio WhatsApp:** `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_WHATSAPP_FROM`, `OWNER_WHATSAPP_TO`
- **Routing / tokens:** `HUB_URL`, `HUB_PUBLIC_URL`, `RUNTIME_URL`, `RUNTIME_PUBLIC_URL`, `RUNTIME_TOKEN`, `ADMIN_TOKEN`

</details>

<p align="center">
  <img src="docs/readme/divider.svg" width="100%" alt="">
</p>

<a id="disclosures--provenance"></a>
## Disclosures & Provenance

- **Pre-existing code (13 Dec 2026):** Core FastAPI Hub/Runtime, AST-checked `rules.py` execution, SQLite `BEGIN IMMEDIATE` holds, 7-check contract suite, and local/sandbox adapters existed at tag `unthought-start` (commit `8a49785`, built for Agent Stack 48).
- **New in UNTHOUGHT (22–24 Dec 2026):** Listed above — full diff at [`unthought-start...main`](https://github.com/A2rjav/signboard/compare/unthought-start...main).
- **Data & third-party files:** Synthetic demo rate card (`demo/shree_salon.png`), seeded shop configs ([`signboard/demo_shops.py`](signboard/demo_shops.py)), and vendor API reference docs (`docs/vendor/`).
- **AI coding agents:** Parts of this codebase were drafted with AI coding agents under human review and test verification.
- **No unearned verification:** Shops without explicit real-owner approval are anonymised and labelled `Demo owner (team member)`.

<a id="license"></a>
## License

MIT
