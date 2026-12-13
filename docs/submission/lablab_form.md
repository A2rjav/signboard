# Lablab.build Submission Form — Signboard

Copy-paste ready fields for Agent Stack 48. All metrics, URLs, and limitations below come directly from verified runs.

---

## Title
```
Signboard: AI agents book, not ring
```

## Short Description (140 / 150 characters)
```
One WhatsApp photo of a salon price list becomes a live booking page and Wellknown MCP/A2A endpoint—staged on Sandcovery, hosted on BoxLite.
```

## Track
```
Track 01: Specialized AI Agents
Special Award: Human+Tech Week (Future of Work & Human Agency)
```

## Technology Tags
```
Wellknown, Sandcovery, BoxLite, Gemini, MCP, A2A, FastAPI, Twilio
```

## Category Tags
```
Local Commerce, SMB Automation, Booking & Scheduling, WhatsApp, Agent Infrastructure
```

## Long Description (~335 words including inline URLs)
```
Small shops are being hit from two sides: AI caller agents (Google "Ask for Me", Sooner, CallForMe) phone stylists mid-haircut ([Search Engine Journal](https://www.searchenginejournal.com/google-ask-for-me-is-this-bad-for-local-businesses/539882/)), while AI summaries invent fake deals or closing dates—as Stefanina's Pizzeria reported ("Google AI is not accurate and is telling people specials that do not exist, which is causing angry customers to yell at our employees", [Live 5 News](https://www.live5news.com/2025/08/20/restaurant-battles-fake-deals-offered-by-google-ai-its-coming-back-us/)). In India, directory and aggregator commissions squeeze margins—owners report paying Justdial with zero leads ([r/india](https://www.reddit.com/r/india/comments/pufj4a/ive_been_getting_these_spam_calls_literally/ktml1ui/)) or 23k/month plus 50% fees on Practo ([r/india](https://www.reddit.com/r/india/comments/1q10czm/practo_is_a_scam/nx2jxqc/)). Existing booking endpoints in Wellknown's index require developers, dashboards, or prior software; none serve a shop owner who only has a laminated rate card and WhatsApp.

Signboard turns one WhatsApp rate-card photo into a verified storefront and AI endpoint without dashboards or code:
1. Gemini (`gemini-3.5-flash`) reads the photo and replies on WhatsApp/phone mirror for `1` approval (or `2=200` fixes).
2. The owner texts plain-language rules ("Tuesday closed, after 7pm ₹50 extra, 2 chairs"). Signboard generates `rules.py` and runs a 7-check contract suite inside **Sandcovery** (`sandcovery (ec2)`, our Sandcovery account, 49.8s): schema/injection fuzzing, cross-surface price equality, closed-day refusal, and a 20-parallel slot race test (`2` holds, `18` `slot_full`).
3. **BoxLite** hosts the multi-tenant runtime (`wvlfjmrWADrq`, `auto_stop=0`) serving `/s/{slug}` (HTML, schema.org JSON-LD, `llms.txt`), an A2A Agent Card, and stateless MCP (`2025-06-18`) at `https://8801-d-77766c666a6d725741447271.proxy.boxlite.ai/s/shree-unisex-salon`.
4. **Wellknown** registers and claims `shree-unisex-salon` (`ag_3aduuu33ppjz`, `claimVerified=true`, `status=live`, 5 MCP tools observed) so caller agents resolve and book instead of ringing.

Human agency is mandatory: `request_booking` only creates a `pending_owner_approval` hold. The owner approves (`1`) or declines (`2`) every booking by text. Today a shop puts the link in its WhatsApp bio to stop "price?" chats; tomorrow Wellknown and ONDC bring agent traffic with zero commission.

Honest scope: `SHREE UNISEX SALON` is a fictional demo shop (`is_demo=True`), WhatsApp runs via the Hub's in-browser phone mirror (the Twilio trial number only allows pre-approved templates for outbound messages), Sandcovery runs on our Sandcovery account (provider `ec2`), and two-party Ed25519 receipts (`rc_gx32b4dqu2d3`) verify locally (`local_requester_sig_ok=True`, `local_provider_sig_ok=True`) while Wellknown `POST /receipts/verify` reports `verified=False` (`keysOnRecord=0`) because its REST API has no key-registration endpoint.
```

## Architecture Explanation (204 words)
```
Signboard separates an owner control plane from an untrusted shop runtime:

1. **Control-Plane Hub (`signboard/hub/app.py`, port 8800, BoxLite box `gEtzY00i3my1`, `auto_stop=0`)**: Holds the Gemini API key and owner conversation state (`new -> awaiting_photo -> confirm_reading -> awaiting_rules -> answering_questions -> live`). Both Twilio webhooks (`/twilio/whatsapp`) and the browser phone mirror (`/api/mirror/send`) drive the same state machine. Gemini (`gemini-3.5-flash` with SHA-256 disk caching) extracts `ShopSpec` and generates `rules.py`, which passes an AST whitelist allowing only `datetime` and `math` imports.

2. **Sandcovery Staging (`signboard/staging/sandcovery.py`)**: Before promotion, the Hub boots the generated `rules.py` and template server inside a Sandcovery sandbox (`ec2/2x4` with `sandcovery/1x2:cheapest` fallback) and runs 7 real HTTP/MCP checks; failures trigger one automatic rule regeneration.

3. **BoxLite Shop Runtime (`signboard/runtime/app.py`, port 8801, BoxLite `wvlfjmrWADrq`, `auto_stop=0`)**: Holds zero Hub, LLM, or Twilio keys. Serves `/s/{slug}`, JSON-LD, `llms.txt`, A2A `.well-known/agent-card.json`, and stateless `POST /s/{slug}/mcp`. Quotes execute in `rules_worker.py` inside an empty-environment subprocess (3s timeout); slot holds use SQLite `BEGIN IMMEDIATE`. The Hub polls `GET /internal/bookings?status=pending` every 2s and posts owner `1`/`2` decisions back; Hub and runtime authenticate with a private admin token.

4. **Wellknown & Caller Loop (`signboard/wellknown.py`, `caller_agent.py`)**: Submits an inline manifest (`ag_3aduuu33ppjz`), verifies via `/.well-known/wellknown-verify.txt` (`cl_capnbhx3bdjz`), resolves endpoints via `POST /resolve`, and submits Ed25519-signed receipts (`POST /receipts`, `rc_gx32b4dqu2d3`; `keysOnRecord=0` on `/receipts/verify`).
```

---

## Reference Links (Verified Live)
- **Demo Video (YouTube)**: https://youtu.be/J-WqEUYWy8o
- **GitHub Repository**: https://github.com/A2rjav/signboard
- **Live Demo / Judge Dashboard (Hub on BoxLite)**: https://8800-d-6745747a59303069336d7931.proxy.boxlite.ai/
- **Live Demo Booking Page (BoxLite)**: https://8801-d-77766c666a6d725741447271.proxy.boxlite.ai/s/shree-unisex-salon
- **Live MCP Endpoint**: https://8801-d-77766c666a6d725741447271.proxy.boxlite.ai/s/shree-unisex-salon/mcp
- **Live A2A Agent Card**: https://8801-d-77766c666a6d725741447271.proxy.boxlite.ai/s/shree-unisex-salon/.well-known/agent-card.json
- **Wellknown Agent Listing**: https://wellknown.network/agents/shree-unisex-salon (`ag_3aduuu33ppjz`, `cl_capnbhx3bdjz`, `rc_gx32b4dqu2d3`)
- **Community Evidence**:
  - Stefanina's Pizzeria (Live 5 News, 2025-08-20): https://www.live5news.com/2025/08/20/restaurant-battles-fake-deals-offered-by-google-ai-its-coming-back-us/
  - Anna Mae's Bakery (PPC Land, 2026-07): https://ppc.land/google-ai-overview-forces-anna-maes-bakery-to-deny-fake-july-31-closing/
  - Mike Blumenthal on Google "Ask for Me" (Search Engine Journal, 2025-02): https://www.searchenginejournal.com/google-ask-for-me-is-this-bad-for-local-businesses/539882/
  - Justdial complaint (r/india, 2024-03): https://www.reddit.com/r/india/comments/pufj4a/ive_been_getting_these_spam_calls_literally/ktml1ui/
  - Practo fee complaint (r/india, 2026-01): https://www.reddit.com/r/india/comments/1q10czm/practo_is_a_scam/nx2jxqc/
