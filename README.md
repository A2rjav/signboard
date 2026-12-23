# Signboard 2.0

**One photo and a voice note become prices and rules that AI can trust: checked before going live, approved by the owner, and dated.**

Built for **UNTHOUGHT Round 2** (48-hour buildathon, 22 Dec – 24 Dec 2026 IST) on top of our 13 Dec 2026 Agent Stack 48 prototype (baseline tag [`unthought-start`](../../compare/unthought-start...main)).

- **Demo video:** *(link to be added before final submission)*
- **Diff built during UNTHOUGHT:** [`unthought-start...main`](../../compare/unthought-start...main)
- **How we differ from Agent24, Meta Business AI, and Google AI Mode:** those tools summarize or route conversations from unverified listings, while Signboard runs an **independent read-back check** (two separate AI readers compared against each other) and publishes dated, owner-settled prices and rules that any AI assistant can query over MCP.

> **Honest status note:** All live URLs from the 13 Dec hackathon have been removed so there are zero dead links in this submission. The in-browser phone preview is labelled **WhatsApp simulator** and is never presented as real WhatsApp. All 5 bundled demo shops are synthetic and labelled **`Demo owner (team member)`** — no unearned "verified" badges appear anywhere in this repo.

---

## Evaluation (20 real rate cards — pending real run)

The evaluation harness is ready in [`scripts/eval_cards.py`](scripts/eval_cards.py). We report real runs only (failures included) — no synthetic or estimated numbers are committed here.

| Metric | Raw photo + voice AI | Signboard 2.0 |
| :--- | :---: | :---: |
| Hand-checked price & rule accuracy (20 real cards) | *Pending run* | *Pending run* |
| Disagreements raised by independent read-back test | — | *Pending run* |
| Errors caught before going live | — | *Pending run* |

Run against a hand-checked JSONL manifest:

```bash
python scripts/eval_cards.py --manifest eval_data/cards.jsonl --out eval_results
```

---

## Built during UNTHOUGHT (`unthought-start...main`)

| Feature | What changed | Where |
| :--- | :--- | :--- |
| **Independent read-back test** | AI writes 8–10 tricky customer questions (Sat 6 pm price, evening surcharge boundary, combo vs single, closed day, last slot). AI #1 reads **only** the raw photo + voice transcript; AI #2 reads **only** what Signboard publishes. Disagreements become numbered WhatsApp questions for the owner; go-live stamps `N/N checked, approved by owner on <date>`. | [`signboard/readback.py`](signboard/readback.py) |
| **Hinglish voice-note rules** | One Gemini multimodal call turns a WhatsApp voice note into `{transcript, rules_text, open_questions}`; open questions flow into the read-back test. Typed text still works. | [`signboard/extract.py`](signboard/extract.py), [`signboard/llm.py`](signboard/llm.py) |
| **Unified `/mcp` + `find_shops`** | Single MCP connector (`POST /mcp`) exposing `find_shops(area, service, max_price, when)` alongside per-shop tools (`shop_slug`). Evaluates real shop rules so evening surcharges automatically filter out shops over budget. | [`signboard/runtime/mcp_server.py`](signboard/runtime/mcp_server.py), [`signboard/runtime/app.py`](signboard/runtime/app.py) |
| **Booking fixes & expiry** | `customer_phone`, short codes (`A1 yes` / `A1 no`), configurable hold expiry (`BOOKING_HOLD_TTL_SECONDS`, default `900` s / 15 min, demo `45` s), background expiry loop releasing chair holds, per-shop `owner_whatsapp` mapping. | [`signboard/runtime/store.py`](signboard/runtime/store.py), [`signboard/hub/conversation.py`](signboard/hub/conversation.py) |
| **Non-blocking Twilio webhook** | `POST /twilio/whatsapp` validates signature, replies `200` immediately via `BackgroundTasks`, and processes photos/voice notes in the background so Twilio's 15 s timeout is never hit. | [`signboard/hub/app.py`](signboard/hub/app.py) |
| **Allowlisted customer updates** | Customers receive WhatsApp messages **only** for `confirmed` and `expired`, strictly gated by `WHATSAPP_CUSTOMER_ALLOWLIST`. Owners still see requested, declined, and expired alerts. | [`signboard/hub/whatsapp.py`](signboard/hub/whatsapp.py) |
| **Provenance everywhere** | `approved_by_owner_on`, `checked_summary`, and honest `verification_label` (`Demo owner (team member)` for demos) across HTML, JSON-LD, `llms.txt`, A2A Agent Card, and MCP outputs. | [`signboard/runtime/pages.py`](signboard/runtime/pages.py), [`signboard/models.py`](signboard/models.py) |
| **5 demo shops + `reset_demo`** | 3 competing Indiranagar salons (`shree-unisex-salon` ₹300 + ₹50 after 7 pm, `kora-cuts-indiranagar` ₹320 + ₹100 after 6 pm, `metro-trim-indiranagar` ₹380 flat), 1 clinic, 1 tuition centre — plus one-command reset. | [`signboard/demo_shops.py`](signboard/demo_shops.py), [`signboard/reset_demo.py`](signboard/reset_demo.py) |
| **20-card eval harness** | Reproducible script scoring raw AI vs Signboard against hand-checked answers and reporting failures. | [`scripts/eval_cards.py`](scripts/eval_cards.py) |

---

## How it works

1. **Owner sends one photo + a Hinglish voice note** on WhatsApp (or the in-browser WhatsApp simulator).
2. **Extract & synthesize:** Gemini reads the rate card and voice note, generates AST-checked `rules.py`, and runs the 7-check contract suite.
3. **Independent read-back check:** Two separate AI readers answer 8–10 tricky customer questions — one from the **raw photo + voice transcript**, one from **Signboard's published data**. Disagreements go to the owner as numbered WhatsApp questions.
4. **Go live, dated:** Once settled, the shop publishes with `"10/10 checked, approved by owner on <date>"` on the booking page, JSON-LD, `llms.txt`, A2A Agent Card, and MCP connector.
5. **AI assistant searches & books:** Over a single `/mcp` endpoint, an assistant calls `find_shops(area, service, max_price, when)` (skipping shops whose evening surcharge pushes them over budget) and submits `request_booking`.
6. **Owner confirms with a short code:** Owner gets `A1: ... Reply 'A1 yes' to confirm, 'A1 no' to decline`. Confirmed and expired messages go to allowlisted customers; unconfirmed holds expire automatically (`15 min` default, `45 s` demo setting).

---

## Run locally

```bash
python -m venv .venv
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
# Linux / macOS:      source .venv/bin/activate
pip install -r requirements.txt

# Run tests
python -m pytest -q

# Seed/reset the 5 demo shops for video retakes
python scripts/reset_demo.py

# Launch Hub (:8800) + Runtime (:8801)
python scripts/run_local.py
```

Key environment variables (`.env`, never committed):

- `GEMINI_API_KEY`, `GEMINI_MODEL`, `GEMINI_MODEL_FAST`
- `READBACK_ENABLED=1` (turns on the live two-reader read-back gate during onboarding)
- `BOOKING_HOLD_TTL_SECONDS=900` (`45` for demo video retakes)
- `WHATSAPP_CUSTOMER_ALLOWLIST=+91...,+91...`
- `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_WHATSAPP_FROM`, `OWNER_WHATSAPP_TO`
- `HUB_URL`, `HUB_PUBLIC_URL`, `RUNTIME_URL`, `RUNTIME_PUBLIC_URL`, `RUNTIME_TOKEN`, `ADMIN_TOKEN`

---

## Disclosures & provenance

- **Pre-existing code (13 Dec 2026):** Core FastAPI Hub/Runtime, AST-checked `rules.py` execution, SQLite `BEGIN IMMEDIATE` holds, 7-check contract suite, and local/sandbox adapters existed at tag `unthought-start` (commit `8a49785`, built for Agent Stack 48).
- **New in UNTHOUGHT (22–24 Dec 2026):** Everything listed in the table above — see [`unthought-start...main`](../../compare/unthought-start...main).
- **Data & third-party files:** Synthetic demo rate card (`demo/shree_salon.png`), seeded shop configs (`signboard/demo_shops.py`), and vendor API reference docs (`docs/vendor/`).
- **AI coding agents:** Parts of this codebase were drafted with AI coding agents under human review and test verification.
- **No unearned verification:** Shops without explicit real-owner sign-off are anonymised and labelled `Demo owner (team member)`.

## License

MIT
