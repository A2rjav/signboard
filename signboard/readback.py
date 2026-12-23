"""Independent read-back verification before a shop goes live.

Unlike self-grading checks, Signboard 2.0 splits verification across two separate readers:
1. Raw reader AI: sees ONLY the raw rate-card photo + raw voice transcript (never ShopSpec or rules.py).
2. Published reader AI: sees ONLY what Signboard publishes (llms.txt, JSON-LD, MCP quotes/availability).

Disagreements or gaps become numbered WhatsApp questions for the owner, whose reply settles them.
"""

from __future__ import annotations

import json
import re
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from signboard import llm
from signboard.models import (
    ReadbackAnswer,
    ReadbackDisagreement,
    ReadbackItem,
    ReadbackQuestion,
    ReadbackReport,
    Service,
    ShopSpec,
    slugify,
)
from signboard.runtime import rules_worker
from signboard.runtime.mcp_server import check_booking_hours, quote_service_booking
from signboard.runtime.store import parse_iso_ist

IST = timezone(timedelta(hours=5, minutes=30))
_WEEKDAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
_WEEKDAY_SHORT_MAP: dict[str, int] = {
    "mon": 0,
    "monday": 0,
    "tue": 1,
    "tues": 1,
    "tuesday": 1,
    "wed": 2,
    "wednesday": 2,
    "thu": 3,
    "thur": 3,
    "thurs": 3,
    "thursday": 3,
    "fri": 4,
    "friday": 4,
    "sat": 5,
    "saturday": 5,
    "sun": 6,
    "sunday": 6,
}


class _PickedBookingSlot(BaseModel):
    service_id: str
    variant: str | None = None
    weekday: str
    time: str
    why: str = ""


class _PickedSlotBatch(BaseModel):
    picks: list[_PickedBookingSlot] = Field(default_factory=list)


class _RawAnswerItem(BaseModel):
    question_id: str
    available: bool | None = None
    total_price_inr: int | None = None
    reason: str = ""


class _AnswerBatch(BaseModel):
    answers: list[_RawAnswerItem] = Field(default_factory=list)


def _next_weekday_dt(weekday: int, hour: int, minute: int = 0) -> datetime:
    now = datetime.now(IST)
    ahead = (weekday - now.weekday()) % 7
    if ahead == 0:
        ahead = 7
    day = (now + timedelta(days=ahead)).date()
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=IST)


def _parse_hhmm(value: str, fallback: tuple[int, int]) -> tuple[int, int]:
    m = re.match(r"^(\d{1,2}):(\d{2})$", (value or "").strip())
    if not m:
        return fallback
    return int(m.group(1)), int(m.group(2))


def format_time_12h(dt: datetime) -> str:
    """Format a datetime's time as 'h:mm am/pm' (e.g. '6:00 pm')."""
    return dt.strftime("%I:%M %p").lstrip("0").lower()


def render_booking_question(service_name: str, variant: str | None, when_dt: datetime) -> str:
    """Render a concrete booking request question in the fixed Item 1 form."""
    svc_label = f"{service_name} ({variant})" if variant else service_name
    weekday = _WEEKDAY_NAMES[when_dt.weekday()]
    time_str = format_time_12h(when_dt)
    return f"Can I book {svc_label} on {weekday} at {time_str}, and what is the total price?"


def _parse_weekday(raw_weekday: str) -> int | None:
    key = (raw_weekday or "").strip().lower()
    if key in _WEEKDAY_SHORT_MAP:
        return _WEEKDAY_SHORT_MAP[key]
    for name, idx in _WEEKDAY_SHORT_MAP.items():
        if name in key:
            return idx
    return None


def _parse_time_hm(raw_time: str) -> tuple[int, int] | None:
    txt = (raw_time or "").strip().lower()
    m12 = re.match(r"^(\d{1,2})(?::(\d{2}))?\s*(am|pm)$", txt)
    if m12:
        h = int(m12.group(1))
        m = int(m12.group(2) or 0)
        if not (1 <= h <= 12 and 0 <= m < 60):
            return None
        hh = h % 12 + (12 if m12.group(3) == "pm" else 0)
        return hh, m
    m24 = re.match(r"^(\d{1,2}):(\d{2})$", txt)
    if m24:
        h = int(m24.group(1))
        m = int(m24.group(2))
        if not (0 <= h <= 23 and 0 <= m < 60):
            return None
        return h, m
    return None


def _match_spec_service(spec: ShopSpec, raw_service_id: str) -> Service | None:
    key = (raw_service_id or "").strip().lower()
    if not key:
        return None
    slug_key = slugify(key)
    for svc in spec.services:
        if svc.id.lower() == key or svc.id.lower() == slug_key or svc.name.lower() == key:
            return svc
    return None


def _match_service_variant(svc: Service, raw_variant: str | None) -> tuple[bool, str | None]:
    cleaned = (raw_variant or "").strip()
    if cleaned.lower() in ("", "none", "null", "n/a"):
        cleaned = ""
    if not svc.variants:
        return True, None
    if not cleaned:
        return True, svc.variants[0].name
    c_low = cleaned.lower()
    for var in svc.variants:
        if var.name.lower() == c_low:
            return True, var.name
    for var in svc.variants:
        if c_low in var.name.lower() or var.name.lower() in c_low:
            return True, var.name
    return False, None


def _build_question_from_slot(
    spec: ShopSpec,
    service_id: str,
    variant: str | None,
    weekday: int,
    hour: int,
    minute: int,
    *,
    why: str = "",
) -> ReadbackQuestion | None:
    svc = _match_spec_service(spec, service_id)
    if svc is None:
        return None
    ok_var, canon_var = _match_service_variant(svc, variant)
    if not ok_var:
        return None
    when_dt = _next_weekday_dt(weekday, hour, minute)
    q_text = render_booking_question(svc.name, canon_var, when_dt)
    if _has_price_or_surcharge_leak(q_text):
        return None
    return ReadbackQuestion(
        id="q",
        question=q_text,
        service_id=svc.id,
        variant=canon_var,
        when_iso=when_dt.isoformat(),
        category="booking",
        why=why,
    )


def _deterministic_anchor_and_fallback_questions(
    spec: ShopSpec,
) -> tuple[list[ReadbackQuestion], list[ReadbackQuestion]]:
    """Build mandatory anchor questions (closed days, opening, last half hour) and fallback extras."""
    if not spec.services:
        return [], []

    open_h, open_m = _parse_hhmm(spec.hours.open, (10, 0))
    close_h, close_m = _parse_hhmm(spec.hours.close, (20, 0))
    open_day_wd = 5 if 5 not in spec.hours.closed_days else next(
        (wd for wd in range(7) if wd not in spec.hours.closed_days),
        5,
    )
    alt_open_wd = next(
        (wd for wd in (0, 2, 3, 4, 6, 1) if wd not in spec.hours.closed_days and wd != open_day_wd),
        open_day_wd,
    )

    s0 = spec.services[0]
    v0 = s0.variants[0].name if s0.variants else None

    anchors: list[ReadbackQuestion] = []
    # 1. One question per closed day found in spec's hours
    for cd in spec.hours.closed_days:
        if 0 <= cd < 7:
            q = _build_question_from_slot(
                spec,
                s0.id,
                v0,
                cd,
                min(open_h + 1, 12),
                0,
                why="Card closed day",
            )
            if q:
                anchors.append(q)

    # 2. One at opening time
    q_open = _build_question_from_slot(
        spec,
        s0.id,
        v0,
        open_day_wd,
        open_h,
        open_m,
        why="Opening time",
    )
    if q_open:
        anchors.append(q_open)

    # 3. One in the last half hour before closing
    base_day = datetime(2026, 1, 1, close_h, close_m, tzinfo=IST)
    last_half_dt = base_day - timedelta(minutes=30)
    if last_half_dt.date() != base_day.date():
        last_half_dt = datetime(2026, 1, 1, 0, 0, tzinfo=IST)
    q_last_half = _build_question_from_slot(
        spec,
        s0.id,
        v0,
        open_day_wd,
        last_half_dt.hour,
        last_half_dt.minute,
        why="Last half hour before closing",
    )
    if q_last_half:
        anchors.append(q_last_half)

    # Fallback extras (so deterministic questions alone always produce >= 5 and cover key boundaries)
    extras: list[ReadbackQuestion] = []

    def _add_extra(
        service_id: str,
        variant: str | None,
        weekday: int,
        hour: int,
        minute: int,
        why: str,
    ) -> None:
        q = _build_question_from_slot(spec, service_id, variant, weekday, hour, minute, why=why)
        if q:
            extras.append(q)

    # 15 minutes after printed closing
    after_close_dt = base_day + timedelta(minutes=15)
    if after_close_dt.date() == base_day.date():
        _add_extra(s0.id, v0, open_day_wd, after_close_dt.hour, after_close_dt.minute, "15 min after closing")

    # Second variant (or second service) at 6:00 pm
    if len(s0.variants) > 1:
        _add_extra(s0.id, s0.variants[1].name, open_day_wd, 18, 0, "Second variant at 6:00 pm")
    _add_extra(s0.id, v0, open_day_wd, 18, 0, "Evening boundary 6:00 pm")
    _add_extra(s0.id, v0, open_day_wd, 18, 30, "Evening boundary 6:30 pm")

    # Combo service if present
    combo = next((s for s in spec.services if "combo" in s.name.lower() or "+" in s.name), None)
    if combo is not None:
        _add_extra(
            combo.id,
            combo.variants[0].name if combo.variants else None,
            open_day_wd,
            14,
            0,
            "Combo service",
        )

    # Sunday check if Sunday wasn't in card's closed_days
    if 6 not in spec.hours.closed_days:
        _add_extra(s0.id, v0, 6, 11, 0, "Sunday daytime check")

    # Other services / variants
    daytime_slots = [(11, 0), (15, 0), (16, 0), (19, 0), (12, 0), (17, 0)]
    slot_idx = 0
    for svc in spec.services[1:]:
        vars_to_check = [v.name for v in svc.variants] if svc.variants else [None]
        for vname in vars_to_check:
            h, m = daytime_slots[slot_idx % len(daytime_slots)]
            wd = open_day_wd if slot_idx % 2 == 0 else alt_open_wd
            _add_extra(svc.id, vname, wd, h, m, f"Service coverage: {svc.name}")
            slot_idx += 1

    # Additional time slots on primary service in case shop has only 1 service
    for h, m in ((12, 0), (14, 30), (16, 30), (19, 0), (19, 15)):
        _add_extra(s0.id, v0, alt_open_wd, h, m, "Additional time slot")

    return anchors, extras


def _dedupe_and_finalize_questions(
    questions: list[ReadbackQuestion],
    cap: int,
) -> list[ReadbackQuestion]:
    seen: set[tuple[str, str, str]] = set()
    out: list[ReadbackQuestion] = []
    for q in questions:
        key = (
            (q.service_id or "").lower(),
            (q.variant or "").lower(),
            (q.when_iso or ""),
        )
        if key in seen:
            continue
        seen.add(key)
        out.append(q.model_copy(update={"id": f"q{len(out) + 1}"}))
        if len(out) >= cap:
            break
    return out


def _has_price_or_surcharge_leak(text: str) -> bool:
    """Return True if generated question text leaks any rupee amount or surcharge figure."""
    if not text:
        return False
    if re.search(r"₹\s*\d+", text):
        return True
    if re.search(r"\b(?:rs\.?|inr)\s*\d+", text, flags=re.IGNORECASE):
        return True
    if re.search(r"\b\d+(?:,\d+)*\s*(?:rupees?|rs\.?|inr)\b", text, flags=re.IGNORECASE):
        return True
    if re.search(
        r"(?:\+\s*\d+|\b(?:extra|surcharge|add|plus|fee|charge|cost|price|worth)\s*(?:of\s*)?\d+|\b\d+\s*(?:extra|surcharge)\b)",
        text,
        flags=re.IGNORECASE,
    ):
        return True
    return False


def generate_readback_questions(
    spec: ShopSpec,
    owner_rules_text: str = "",
    voice_transcript: str = "",
    open_questions: list[str] | None = None,
    *,
    count: int = 10,
    use_llm: bool = True,
) -> list[ReadbackQuestion]:
    """Generate 8-10 concrete booking request questions (bounded 8..10 when LLM runs, >=5 on fallback)."""
    cap = max(1, min(int(count), 10))
    anchors, extras = _deterministic_anchor_and_fallback_questions(spec)
    min_deterministic = min(cap, max(5, min(8, cap)))

    if not use_llm or not spec.services:
        return _dedupe_and_finalize_questions(anchors + extras, cap=max(len(anchors), min_deterministic))[:cap]

    services_no_prices = [
        {
            "service_id": s.id,
            "name": s.name,
            "variants": [v.name for v in s.variants],
        }
        for s in spec.services
    ]
    closed_names = [_WEEKDAY_NAMES[d] for d in spec.hours.closed_days if 0 <= d < 7]
    owner_words_parts = [p.strip() for p in (voice_transcript, owner_rules_text) if p and p.strip()]
    owner_words = "\n".join(owner_words_parts) or "(none provided)"

    latest_note = f", latest booking {spec.hours.latest_booking}" if spec.hours.latest_booking else ""
    prompt = f"""Pick {cap} concrete booking test slots to verify a local shop's published booking rules and prices BEFORE going live.

Shop: {spec.name}
Card printed hours: {spec.hours.open} to {spec.hours.close} (24h){latest_note}
Card printed closed days: {closed_names or ['None']}
Services and variants (names only, NO prices):
{json.dumps(services_no_prices, indent=2, ensure_ascii=False)}

Owner's own words (voice transcript / typed rules):
{owner_words}

Instructions:
Return a list of tuples `(service_id, variant, weekday, time, why)` where `service_id` is from the list above, `variant` is one of that service's variants (or null if none), `weekday` is e.g. "Saturday", and `time` is 24h "HH:MM" (e.g. "18:00").
Do NOT write question prose or rupee amounts. Pick boundary cases:
1. Exactly at any time the owner mentioned AND just after it (for example, "6 baje" / "after 6 pm" -> pick 18:00 AND 18:30).
2. The last booking / closing slot the owner mentioned (e.g. 20:30 if owner mentioned 8:30 pm).
3. 15 minutes after the card's printed closing time ({spec.hours.close}).
4. Every day named as closed by the card OR by the owner.
5. A combo service (if listed) and a variant pair (both variants of a multi-variant service).
"""
    picked_qs: list[ReadbackQuestion] = []
    try:
        batch = llm.json_call(prompt=prompt, schema=_PickedSlotBatch, fast=True)
        for pick in batch.picks:
            wd = _parse_weekday(pick.weekday)
            hm = _parse_time_hm(pick.time)
            if wd is None or hm is None:
                continue
            q = _build_question_from_slot(
                spec,
                pick.service_id,
                pick.variant,
                wd,
                hm[0],
                hm[1],
                why=(pick.why or "").strip(),
            )
            if q is not None:
                picked_qs.append(q)
    except Exception:
        picked_qs = []

    combined = _dedupe_and_finalize_questions(anchors + picked_qs, cap=cap)
    target_min = min(cap, 8 if picked_qs else max(5, min(8, cap)))
    if len(combined) < target_min:
        combined = _dedupe_and_finalize_questions(combined + extras, cap=cap)
    return combined[:cap]


def answer_from_raw(
    questions: list[ReadbackQuestion],
    *,
    image_bytes: bytes | None = None,
    voice_transcript: str = "",
    owner_rules_text: str = "",
) -> list[ReadbackAnswer]:
    """Independent AI #1: answers all questions in one call strictly from the raw photo + owner's words."""
    q_payload = json.dumps([q.model_dump() for q in questions], indent=2, ensure_ascii=False)
    prompt = f"""You are an INDEPENDENT auditor checking a shop's raw rate-card photo and owner's own words.
You have NOT seen Signboard's catalog, rules code, or booking page.
Answer each booking question below strictly from the attached photo (if provided) and the owner's raw voice transcript / typed notes below.

For EACH question, return structured JSON with:
- `question_id`: matching id from QUESTIONS
- `available`: true if the shop is open and can accept that booking at that day and time (fitting within open hours / last booking time), false if closed or outside hours, or null if the photo and owner's words do not settle it.
- `total_price_inr`: integer TOTAL PAYABLE in INR that the customer pays at that moment (base price plus any applicable surcharge, or minus any discount). NEVER put just a surcharge (like 50) or a price difference here — always the full total payable. MUST be null when `available` is false, or when the photo and owner's words do not settle the total price (do NOT guess!).
- `reason`: one short sentence explaining how you got your answer, or what is missing if null.

RAW VOICE TRANSCRIPT:
{voice_transcript or '(none provided)'}

RAW OWNER RULES TEXT:
{owner_rules_text or '(none provided)'}

QUESTIONS:
{q_payload}
"""
    batch = llm.json_call(prompt=prompt, schema=_AnswerBatch, image=image_bytes, fast=False)
    by_id: dict[str, ReadbackAnswer] = {}
    for item in batch.answers:
        total = None if item.available is False else item.total_price_inr
        by_id[item.question_id] = ReadbackAnswer(
            question_id=item.question_id,
            available=item.available,
            total_price_inr=total,
            reason=(item.reason or "").strip(),
            source="raw",
        )
    return [
        by_id.get(
            q.id,
            ReadbackAnswer(
                question_id=q.id,
                available=None,
                total_price_inr=None,
                reason="Not clearly stated on the raw photo or voice note.",
                source="raw",
            ),
        )
        for q in questions
    ]


def _quote_with_rules_path(
    questions: list[ReadbackQuestion],
    spec: ShopSpec,
    rules_path: Path,
) -> list[ReadbackAnswer]:
    out: list[ReadbackAnswer] = []
    for q in questions:
        if q.service_id:
            res = quote_service_booking(
                spec,
                rules_path,
                q.service_id,
                q.variant,
                q.when_iso,
                [],
                check_past=False,
            )
            if res.get("ok") and res.get("price_inr") is not None:
                total = int(res["price_inr"])
                bd = [str(line).strip() for line in (res.get("breakdown") or []) if str(line).strip()]
                reason = "; ".join(bd) if bd else f"Total Rs {total}."
                out.append(
                    ReadbackAnswer(
                        question_id=q.id,
                        available=True,
                        total_price_inr=total,
                        reason=reason,
                        source="published",
                        breakdown=bd,
                    )
                )
            else:
                out.append(
                    ReadbackAnswer(
                        question_id=q.id,
                        available=False,
                        total_price_inr=None,
                        reason=str(res.get("reason") or "Unavailable at requested time."),
                        source="published",
                        breakdown=[],
                    )
                )
            continue

        if q.when_iso:
            try:
                start_dt = parse_iso_ist(q.when_iso)
                open_res = check_booking_hours(spec, rules_path, start_dt, 30)
                ok = bool(open_res.get("ok"))
                out.append(
                    ReadbackAnswer(
                        question_id=q.id,
                        available=ok,
                        total_price_inr=None,
                        reason="Open at requested time." if ok else str(open_res.get("reason") or "Closed."),
                        source="published",
                        breakdown=[],
                    )
                )
            except Exception as exc:
                out.append(
                    ReadbackAnswer(
                        question_id=q.id,
                        available=None,
                        total_price_inr=None,
                        reason=str(exc),
                        source="published",
                        breakdown=[],
                    )
                )
            continue

        out.append(
            ReadbackAnswer(
                question_id=q.id,
                available=None,
                total_price_inr=None,
                reason="Question has no service_id or time to quote.",
                source="published",
                breakdown=[],
            )
        )
    return out


def answer_from_published(
    questions: list[ReadbackQuestion],
    spec: ShopSpec,
    rules_path: str | Path | None = None,
    *,
    rules_source: str | None = None,
    base_url: str = "http://127.0.0.1:8801",
    use_llm: bool = False,
) -> list[ReadbackAnswer]:
    """Evaluate every question directly through the real MCP quote/rules engine (no LLM)."""
    if rules_path is not None and Path(rules_path).is_file():
        return _quote_with_rules_path(questions, spec, Path(rules_path))

    if rules_source:
        with tempfile.TemporaryDirectory(prefix="signboard_rb_") as tmpdir:
            tmp_rules = Path(tmpdir) / "rules.py"
            tmp_rules.write_text(rules_source, encoding="utf-8")
            return _quote_with_rules_path(questions, spec, tmp_rules)

    return [
        ReadbackAnswer(
            question_id=q.id,
            available=None,
            total_price_inr=None,
            reason="No published rules module available to quote.",
            source="published",
            breakdown=[],
        )
        for q in questions
    ]


def _format_answer_summary(ans: ReadbackAnswer | None, *, include_open_with_price: bool = False) -> str:
    if ans is None:
        return "(missing)"
    if ans.available is False:
        return "closed"
    if ans.available is True and ans.total_price_inr is not None:
        return f"open, Rs {ans.total_price_inr}" if include_open_with_price else f"Rs {ans.total_price_inr}"
    if ans.available is True and ans.total_price_inr is None:
        return "open, price unclear"
    if ans.available is None and ans.total_price_inr is not None:
        return f"Rs {ans.total_price_inr}"
    return "not stated"


def compare_readback_answers(
    questions: list[ReadbackQuestion],
    raw_answers: list[ReadbackAnswer],
    published_answers: list[ReadbackAnswer],
    *,
    settled_ids: set[str] | None = None,
) -> ReadbackReport:
    """Compare structured raw answers against structured published answers without text heuristics."""
    raw_map = {a.question_id: a for a in raw_answers}
    pub_map = {a.question_id: a for a in published_answers}
    settled = set(settled_ids or set())
    disagreements: list[ReadbackDisagreement] = []
    items: list[ReadbackItem] = []
    checked_count = 0

    for q in questions:
        raw = raw_map.get(q.id)
        pub = pub_map.get(q.id)
        raw_obj = raw or ReadbackAnswer(
            question_id=q.id,
            available=None,
            total_price_inr=None,
            reason="Missing raw answer.",
            source="raw",
        )
        pub_obj = pub or ReadbackAnswer(
            question_id=q.id,
            available=None,
            total_price_inr=None,
            reason="Missing published answer.",
            source="published",
        )

        if q.id in settled:
            verdict = "settled"
            reason = "Confirmed by owner."
            checked_count += 1
            items.append(
                ReadbackItem(
                    question_id=q.id,
                    question=q.question,
                    raw=raw_obj,
                    published=pub_obj,
                    verdict="settled",
                    reason=reason,
                )
            )
            continue

        if raw is None or pub is None:
            verdict = "gap"
            reason = "Missing answer from one reader."
        elif raw.available is False and pub.available is False:
            verdict = "match"
            reason = "Both closed / unavailable."
        elif raw.available is not None and pub.available is not None and raw.available != pub.available:
            verdict = "disagreement"
            reason = (
                f"Availability differs: card/voice says {'open' if raw.available else 'closed'}, "
                f"published says {'open' if pub.available else 'closed'}."
            )
        elif raw.available is None and pub.available is not None:
            verdict = "gap"
            reason = "Card and voice note do not settle availability; owner confirmation needed."
        elif pub.available is None:
            verdict = "gap"
            reason = "Published quote could not determine availability; owner confirmation needed."
        else:
            # Both available is True
            if raw.total_price_inr is None and pub.total_price_inr is not None:
                verdict = "gap"
                reason = "Card and voice note do not settle the total price; owner confirmation needed."
            elif raw.total_price_inr is not None and pub.total_price_inr is None:
                verdict = "gap"
                reason = "Published quote did not return a total price; owner confirmation needed."
            elif raw.total_price_inr is None and pub.total_price_inr is None:
                verdict = "gap"
                reason = "Neither reader settled the total price; owner confirmation needed."
            elif raw.total_price_inr != pub.total_price_inr:
                verdict = "disagreement"
                reason = (
                    f"Total price differs: card/voice says Rs {raw.total_price_inr}, "
                    f"published says Rs {pub.total_price_inr}."
                )
            else:
                verdict = "match"
                reason = f"Both available at Rs {pub.total_price_inr}."

        items.append(
            ReadbackItem(
                question_id=q.id,
                question=q.question,
                raw=raw_obj,
                published=pub_obj,
                verdict=verdict,
                reason=reason,
            )
        )
        if verdict == "match":
            checked_count += 1
        else:
            avail_diff = raw_obj.available is not None and pub_obj.available is not None and raw_obj.available != pub_obj.available
            raw_lbl = _format_answer_summary(raw, include_open_with_price=avail_diff)
            pub_lbl = _format_answer_summary(pub, include_open_with_price=avail_diff or raw_obj.available is False)
            disagreements.append(
                ReadbackDisagreement(
                    question_id=q.id,
                    question=q.question,
                    raw_answer=raw_lbl,
                    published_answer=pub_lbl,
                    reason=reason,
                    raw=raw_obj,
                    published=pub_obj,
                    verdict=verdict,
                )
            )

    total = len(questions)
    return ReadbackReport(
        questions=questions,
        raw_answers=raw_answers,
        published_answers=published_answers,
        disagreements=disagreements,
        items=items,
        checked_count=checked_count,
        checked_total=total,
        passed=(len(disagreements) == 0 and total > 0),
    )


def _truncate_field(text: str, limit: int) -> str:
    s = (text or "").strip()
    if len(s) <= limit:
        return s
    return s[: max(1, limit - 3)].rstrip() + "..."


def _format_item_headline(d: ReadbackDisagreement) -> str:
    """Format 'Haircut (Ladies), Sat 6:00 pm' from a canonical booking question."""
    m = re.match(
        r"^Can I book (.+?) on ([A-Za-z]+) at (\d{1,2}:\d{2}\s*(?:am|pm)), and what is the total price\?$",
        (d.question or "").strip(),
        flags=re.IGNORECASE,
    )
    if m:
        svc_lbl = m.group(1).strip()
        day_short = m.group(2).strip()[:3].capitalize()
        time_str = re.sub(r"\s+", " ", m.group(3).strip().lower())
        return f"{svc_lbl}, {day_short} {time_str}"
    return _truncate_field(d.question, 100)


def _format_item_reply_hint(idx: int, d: ReadbackDisagreement) -> str:
    raw = d.raw
    pub = d.published
    if raw is not None and pub is not None:
        if raw.available is not None and pub.available is not None and raw.available != pub.available:
            first, second = ("closed", "open") if raw.available is False else ("open", "closed")
            return f"Reply {idx}={first} or {idx}={second}, or explain in words."
        if raw.available is None and pub.available is not None:
            first, second = ("open", "closed") if pub.available is True else ("closed", "open")
            return f"Reply {idx}={first} or {idx}={second}, or explain in words."
        if raw.available is True and pub.available is True:
            if raw.total_price_inr is not None and pub.total_price_inr is not None:
                return f"Reply {idx}={raw.total_price_inr} or {idx}={pub.total_price_inr}, or explain in words."
            if pub.total_price_inr is not None:
                return f"Reply {idx}={pub.total_price_inr} to confirm, or explain in words."
    return f"Reply {idx}=<answer>, or explain in words."


def select_disagreement_batch(
    disagreements: list[ReadbackDisagreement],
    *,
    checked_count: int = 0,
    checked_total: int = 0,
    max_items: int = 4,
    max_chars: int = 1480,
    prefix: str = "",
) -> tuple[list[ReadbackDisagreement], str]:
    """Select up to 4 disagreements and format one WhatsApp message strictly under 1,500 chars."""
    if not disagreements:
        msg = f"{prefix}Read-back check passed ({checked_count}/{checked_total} checked)."
        return [], msg[:max_chars]

    total_rem = len(disagreements)
    total_q = checked_total or (checked_count + total_rem)
    batch: list[ReadbackDisagreement] = []

    def _render(items: list[ReadbackDisagreement]) -> str:
        if len(items) < total_rem:
            nums = [d.item_number if d.item_number is not None else i for i, d in enumerate(items, start=1)]
            if nums == list(range(nums[0], nums[0] + len(nums))):
                showing_note = f" (showing {nums[0]}-{nums[-1]})"
            else:
                showing_note = f" (showing {', '.join(map(str, nums))})"
        else:
            showing_note = ""
        header = (
            f"{prefix}Checked {total_q} bookings against your card and voice note: "
            f"{checked_count} match, {total_rem} to confirm{showing_note}."
        )
        lines = [header]
        for idx, d in enumerate(items, start=1):
            num = d.item_number if d.item_number is not None else idx
            headline = _format_item_headline(d)
            raw_txt = _truncate_field(d.raw_answer, 80)
            pub_txt = _truncate_field(d.published_answer, 80)
            hint = _format_item_reply_hint(num, d)
            lines.append(
                f"{num}) {headline}\n"
                f"   Card + your words: {raw_txt} · Published: {pub_txt}\n"
                f"   {hint}"
            )
        return "\n".join(lines)

    for d in disagreements[:max_items]:
        candidate = [*batch, d]
        rendered = _render(candidate)
        if len(rendered) <= max_chars or not batch:
            batch = candidate
        else:
            break

    final_msg = _render(batch)
    if len(final_msg) > max_chars:
        final_msg = final_msg[: max_chars - 3].rstrip() + "..."
    return batch, final_msg


def is_base_price_only(
    spec: ShopSpec,
    q: ReadbackQuestion | None,
    pub: ReadbackAnswer | None,
) -> bool:
    """Return True if the published quote has no rule adjustment (matches spec base price only)."""
    if q is None or not q.service_id or pub is None:
        return False
    if pub.available is not True or pub.total_price_inr is None:
        return False
    svc = next((s for s in spec.services if s.id.lower() == q.service_id.lower()), None)
    if svc is None:
        return False
    base_price: int | None = None
    if svc.variants:
        v_target = (q.variant or "").strip().lower()
        for var in svc.variants:
            if var.name.lower() == v_target:
                base_price = var.price_inr
                break
    else:
        base_price = svc.price_inr
    if base_price is None or pub.total_price_inr != base_price:
        return False
    if len(pub.breakdown) > 1:
        return False
    reason_low = (pub.reason or "").lower()
    if any(tok in reason_low for tok in ("surcharge", "extra", "discount", "peak", "off-peak")):
        return False
    return True


def format_disagreements_message(
    report: ReadbackReport,
    *,
    max_items: int = 4,
    max_chars: int = 1480,
) -> str:
    """Format read-back disagreements into numbered WhatsApp questions (max 4, < 1,500 chars)."""
    _, msg = select_disagreement_batch(
        list(report.disagreements),
        checked_count=report.checked_count,
        checked_total=report.checked_total,
        max_items=max_items,
        max_chars=max_chars,
    )
    return msg


def run_readback_test(
    spec: ShopSpec,
    *,
    rules_path: str | Path | None = None,
    image_bytes: bytes | None = None,
    voice_transcript: str = "",
    owner_rules_text: str = "",
    open_questions: list[str] | None = None,
    count: int = 10,
    previous_report: ReadbackReport | None = None,
    touched_question_ids: set[str] | None = None,
) -> ReadbackReport:
    """Run the full independent read-back check (or re-check only touched questions)."""
    if previous_report is not None and touched_question_ids is not None and previous_report.questions:
        if not touched_question_ids:
            return previous_report
        touched_qs = [q for q in previous_report.questions if q.id in touched_question_ids]
        if not touched_qs:
            return previous_report
        new_raw = answer_from_raw(
            touched_qs,
            image_bytes=image_bytes,
            voice_transcript=voice_transcript,
            owner_rules_text=owner_rules_text,
        )
        new_pub = answer_from_published(
            touched_qs,
            spec,
            rules_path=rules_path,
        )
        raw_by_id = {a.question_id: a for a in previous_report.raw_answers}
        pub_by_id = {a.question_id: a for a in previous_report.published_answers}
        for a in new_raw:
            raw_by_id[a.question_id] = a
        for a in new_pub:
            pub_by_id[a.question_id] = a
        merged_raw = [raw_by_id[q.id] for q in previous_report.questions if q.id in raw_by_id]
        merged_pub = [pub_by_id[q.id] for q in previous_report.questions if q.id in pub_by_id]
        return compare_readback_answers(previous_report.questions, merged_raw, merged_pub)

    questions = generate_readback_questions(
        spec,
        owner_rules_text=owner_rules_text,
        voice_transcript=voice_transcript,
        open_questions=open_questions,
        count=count,
    )
    raw_answers = answer_from_raw(
        questions,
        image_bytes=image_bytes,
        voice_transcript=voice_transcript,
        owner_rules_text=owner_rules_text,
    )
    published_answers = answer_from_published(
        questions,
        spec,
        rules_path=rules_path,
    )
    return compare_readback_answers(questions, raw_answers, published_answers)
