"""Independent read-back verification before a shop goes live.

Unlike self-grading checks, Signboard 2.0 splits verification across two separate readers:
1. Raw reader AI: sees ONLY the raw rate-card photo + raw voice transcript (never ShopSpec or rules.py).
2. Published reader AI: sees ONLY what Signboard publishes (llms.txt, JSON-LD, MCP quotes/availability).

Disagreements or gaps become numbered WhatsApp questions for the owner, whose reply settles them.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from signboard import llm
from signboard.models import (
    ReadbackAnswer,
    ReadbackDisagreement,
    ReadbackQuestion,
    ReadbackReport,
    Service,
    ShopSpec,
    slugify,
)
from signboard.runtime import rules_worker
from signboard.runtime.pages import build_json_ld, render_llms_txt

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


class _AnswerBatch(BaseModel):
    answers: list[ReadbackAnswer] = Field(default_factory=list)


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

    prompt = f"""Pick {cap} concrete booking test slots to verify a local shop's published booking rules and prices BEFORE going live.

Shop: {spec.name}
Card printed hours: {spec.hours.open} to {spec.hours.close} (24h)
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
    """Independent AI #1: answers questions strictly from the raw photo + raw voice transcript."""
    q_payload = json.dumps([q.model_dump() for q in questions], indent=2, ensure_ascii=False)
    prompt = f"""You are an INDEPENDENT auditor checking a shop's raw price-list photo and owner's raw voice transcript.
You have NOT seen Signboard's database, rules code, or booking page.
Answer each question below strictly from the attached photo (if provided) and the raw owner notes/transcript below.
If the photo or transcript does not clearly specify an answer, set price_inr=null and available=null and explain the gap in `answer`.

RAW VOICE TRANSCRIPT:
{voice_transcript or '(none provided)'}

RAW OWNER RULES TEXT:
{owner_rules_text or '(none provided)'}

QUESTIONS:
{q_payload}
"""
    batch = llm.json_call(prompt=prompt, schema=_AnswerBatch, image=image_bytes, fast=False)
    by_id = {a.question_id: a.model_copy(update={"source": "raw"}) for a in batch.answers}
    return [
        by_id.get(
            q.id,
            ReadbackAnswer(
                question_id=q.id,
                answer="Not clearly stated on the raw photo or voice note.",
                price_inr=None,
                available=None,
                source="raw",
            ),
        )
        for q in questions
    ]


def _extract_int_inr(text: str) -> int | None:
    """Extract an integer INR amount ONLY from explicitly currency-marked phrases (never clock times or bare prose numbers)."""
    if not text:
        return None
    m = re.search(r"(?:₹|rs\.?|inr)\s*(\d+(?:,\d+)*)(?!\s*:)", text, flags=re.IGNORECASE)
    if m:
        return int(m.group(1).replace(",", ""))
    m2 = re.search(r"\b(\d+(?:,\d+)*)\s*(?:rupees?|rs\.?|inr)\b", text, flags=re.IGNORECASE)
    if m2:
        return int(m2.group(1).replace(",", ""))
    return None


_UNKNOWN_TEXT_RE = re.compile(
    r"\b(?:unknown|not clearly stated|not stated|not found|not specified|not mentioned|"
    r"unclear|unable to|cannot determine|can't tell|no information|n/a|don't know|dont know|"
    r"see published catalog)\b|\(missing\)",
    flags=re.IGNORECASE,
)


def _is_unknown_text(text: str | None) -> bool:
    return bool(_UNKNOWN_TEXT_RE.search(text or ""))


def answer_from_published(
    questions: list[ReadbackQuestion],
    spec: ShopSpec,
    rules_path: str | Path | None = None,
    *,
    base_url: str = "http://127.0.0.1:8801",
    use_llm: bool = True,
) -> list[ReadbackAnswer]:
    """Independent AI #2: answers strictly from Signboard's published outputs (llms.txt, JSON-LD, rules quotes)."""
    llms_txt = render_llms_txt(spec, base_url)
    json_ld = json.dumps(build_json_ld(spec, base_url), indent=2, ensure_ascii=False)

    # Run deterministic published quotes/availability via rules_worker when rules_path exists
    tool_observations: dict[str, dict[str, Any]] = {}
    if rules_path is not None and Path(rules_path).is_file():
        for q in questions:
            obs: dict[str, Any] = {}
            if q.when_iso:
                dur = 30
                if q.service_id:
                    svc = next((s for s in spec.services if s.id == q.service_id), None)
                    if svc:
                        dur = svc.duration_min
                try:
                    obs["is_open"] = rules_worker.is_open(rules_path, q.when_iso, dur)
                except Exception as exc:
                    obs["is_open"] = {"ok": False, "reason": str(exc)}
                if q.category == "capacity":
                    try:
                        obs["capacity"] = rules_worker.capacity(rules_path, q.when_iso)
                    except Exception:
                        pass
            if q.service_id and q.when_iso:
                try:
                    obs["quote"] = rules_worker.quote(rules_path, q.service_id, q.variant, q.when_iso, [])
                except Exception as exc:
                    obs["quote"] = {"ok": False, "reason": str(exc)}
            if obs:
                tool_observations[q.id] = obs

    if not use_llm:
        out: list[ReadbackAnswer] = []
        for q in questions:
            obs = tool_observations.get(q.id) or {}
            quote = obs.get("quote")
            open_res = obs.get("is_open")
            if isinstance(quote, dict):
                if quote.get("ok") and quote.get("price_inr") is not None:
                    price = int(quote["price_inr"])
                    out.append(
                        ReadbackAnswer(
                            question_id=q.id,
                            answer=f"₹{price} ({'; '.join(quote.get('breakdown') or [])})",
                            price_inr=price,
                            available=True,
                            source="published",
                        )
                    )
                    continue
                out.append(
                    ReadbackAnswer(
                        question_id=q.id,
                        answer=str(quote.get("reason") or "Unavailable"),
                        price_inr=None,
                        available=False,
                        source="published",
                    )
                )
                continue
            if isinstance(open_res, dict) and q.category in ("hours", "last_slot"):
                ok = bool(open_res.get("ok"))
                out.append(
                    ReadbackAnswer(
                        question_id=q.id,
                        answer="Open" if ok else str(open_res.get("reason") or "Closed"),
                        price_inr=None,
                        available=ok,
                        source="published",
                    )
                )
                continue
            if "capacity" in obs:
                out.append(
                    ReadbackAnswer(
                        question_id=q.id,
                        answer=f"{obs['capacity']} chairs",
                        price_inr=None,
                        available=True,
                        source="published",
                    )
                )
                continue
            out.append(
                ReadbackAnswer(
                    question_id=q.id,
                    answer="See published catalog.",
                    price_inr=None,
                    available=None,
                    source="published",
                )
            )
        return out

    q_payload = json.dumps([q.model_dump() for q in questions], indent=2, ensure_ascii=False)
    obs_payload = json.dumps(tool_observations, indent=2, ensure_ascii=False)
    prompt = f"""You are an INDEPENDENT customer-side AI that sees ONLY what Signboard publishes for this shop.
Answer every question strictly using the published llms.txt, JSON-LD, and live MCP quote/availability outputs below.
Do NOT guess missing prices or rules.

PUBLISHED llms.txt:
{llms_txt}

PUBLISHED JSON-LD:
{json_ld}

LIVE MCP / RULES OUTPUTS:
{obs_payload}

QUESTIONS:
{q_payload}
"""
    batch = llm.json_call(prompt=prompt, schema=_AnswerBatch, image=None, fast=False)
    by_id = {a.question_id: a.model_copy(update={"source": "published"}) for a in batch.answers}
    return [
        by_id.get(
            q.id,
            ReadbackAnswer(
                question_id=q.id,
                answer="Not found in published data.",
                price_inr=None,
                available=None,
                source="published",
            ),
        )
        for q in questions
    ]


def compare_readback_answers(
    questions: list[ReadbackQuestion],
    raw_answers: list[ReadbackAnswer],
    published_answers: list[ReadbackAnswer],
) -> ReadbackReport:
    """Compare raw AI answers against published AI answers; any disagreement or gap flags the owner."""
    raw_map = {a.question_id: a for a in raw_answers}
    pub_map = {a.question_id: a for a in published_answers}
    disagreements: list[ReadbackDisagreement] = []
    checked_count = 0

    for q in questions:
        raw = raw_map.get(q.id)
        pub = pub_map.get(q.id)
        if raw is None or pub is None:
            disagreements.append(
                ReadbackDisagreement(
                    question_id=q.id,
                    question=q.question,
                    raw_answer=raw.answer if raw else "(missing)",
                    published_answer=pub.answer if pub else "(missing)",
                    reason="Missing answer from one reader.",
                )
            )
            continue

        raw_price = raw.price_inr if raw.price_inr is not None else _extract_int_inr(raw.answer)
        pub_price = pub.price_inr if pub.price_inr is not None else _extract_int_inr(pub.answer)

        # Open question / explicit gap from raw reader
        if q.category == "voice_open_question" and (
            (raw.price_inr is None and raw.available is None) or _is_unknown_text(raw.answer)
        ):
            disagreements.append(
                ReadbackDisagreement(
                    question_id=q.id,
                    question=q.question,
                    raw_answer=raw.answer,
                    published_answer=pub.answer,
                    reason="Open question from owner voice note needs confirmation.",
                )
            )
            continue

        # Availability mismatch or unknown availability
        if raw.available is not None and pub.available is not None and raw.available != pub.available:
            disagreements.append(
                ReadbackDisagreement(
                    question_id=q.id,
                    question=q.question,
                    raw_answer=raw.answer,
                    published_answer=pub.answer,
                    reason=f"Availability mismatch: raw={raw.available} vs published={pub.available}",
                )
            )
            continue
        if q.category in ("hours", "last_slot"):
            if (raw.available is None) != (pub.available is None):
                disagreements.append(
                    ReadbackDisagreement(
                        question_id=q.id,
                        question=q.question,
                        raw_answer=raw.answer,
                        published_answer=pub.answer,
                        reason="One reader could not determine availability; owner confirmation needed.",
                    )
                )
                continue
            if raw.available is None and pub.available is None:
                disagreements.append(
                    ReadbackDisagreement(
                        question_id=q.id,
                        question=q.question,
                        raw_answer=raw.answer,
                        published_answer=pub.answer,
                        reason="Both readers returned unknown availability; owner confirmation needed.",
                    )
                )
                continue

        # Explicit unknown/gap phrases from either or both readers
        raw_unk = _is_unknown_text(raw.answer)
        pub_unk = _is_unknown_text(pub.answer)
        if raw_unk or pub_unk:
            reason = (
                "Both readers returned unknown; owner confirmation needed."
                if (raw_unk and pub_unk)
                else "One reader returned unknown while the other gave an answer."
            )
            disagreements.append(
                ReadbackDisagreement(
                    question_id=q.id,
                    question=q.question,
                    raw_answer=raw.answer,
                    published_answer=pub.answer,
                    reason=reason,
                )
            )
            continue

        # Price mismatch or missing price (catches e.g. ₹300 misread as ₹800, or both unknown)
        if q.category in ("pricing", "evening_rule", "combo") or (raw_price is not None or pub_price is not None):
            if raw_price is not None and pub_price is not None:
                if raw_price != pub_price:
                    disagreements.append(
                        ReadbackDisagreement(
                            question_id=q.id,
                            question=q.question,
                            raw_answer=raw.answer,
                            published_answer=pub.answer,
                            reason=f"Price mismatch: raw photo/voice says ₹{raw_price}, published says ₹{pub_price}.",
                        )
                    )
                    continue
            elif (raw_price is None) != (pub_price is None):
                disagreements.append(
                    ReadbackDisagreement(
                        question_id=q.id,
                        question=q.question,
                        raw_answer=raw.answer,
                        published_answer=pub.answer,
                        reason="One reader found a price while the other found a gap.",
                    )
                )
                continue
            elif q.category in ("pricing", "evening_rule", "combo"):
                if not (raw.available is False and pub.available is False):
                    disagreements.append(
                        ReadbackDisagreement(
                            question_id=q.id,
                            question=q.question,
                            raw_answer=raw.answer,
                            published_answer=pub.answer,
                            reason="Both readers returned unknown price; owner confirmation needed.",
                        )
                    )
                    continue

        # Catch-all for both-unknown unstructured answers (neither price nor availability known)
        if (
            raw.price_inr is None
            and raw_price is None
            and raw.available is None
            and pub.price_inr is None
            and pub_price is None
            and pub.available is None
        ):
            if q.category == "capacity":
                raw_cnt = re.search(r"\b(\d+)\b(?!\s*:)", raw.answer or "")
                pub_cnt = re.search(r"\b(\d+)\b(?!\s*:)", pub.answer or "")
                if not (raw_cnt and pub_cnt and int(raw_cnt.group(1)) == int(pub_cnt.group(1))):
                    disagreements.append(
                        ReadbackDisagreement(
                            question_id=q.id,
                            question=q.question,
                            raw_answer=raw.answer,
                            published_answer=pub.answer,
                            reason="Capacity mismatch or unknown; owner confirmation needed.",
                        )
                    )
                    continue
            else:
                disagreements.append(
                    ReadbackDisagreement(
                        question_id=q.id,
                        question=q.question,
                        raw_answer=raw.answer,
                        published_answer=pub.answer,
                        reason="Both readers returned unknown; owner confirmation needed.",
                    )
                )
                continue

        checked_count += 1

    total = len(questions)
    return ReadbackReport(
        questions=questions,
        raw_answers=raw_answers,
        published_answers=published_answers,
        disagreements=disagreements,
        checked_count=checked_count,
        checked_total=total,
        passed=(len(disagreements) == 0 and total > 0),
    )


def _truncate_field(text: str, limit: int) -> str:
    s = (text or "").strip()
    if len(s) <= limit:
        return s
    return s[: max(1, limit - 3)].rstrip() + "..."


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
    batch: list[ReadbackDisagreement] = []

    def _render(items: list[ReadbackDisagreement]) -> str:
        if len(items) < total_rem:
            header = (
                f"{prefix}Double-check found {total_rem} item(s) to confirm "
                f"(showing 1-{len(items)} of {total_rem}, {checked_count}/{checked_total} matched):"
            )
            footer = "Reply with the right answer(s) for these items (e.g. '1=300' or plain text)."
        else:
            header = (
                f"{prefix}Before going live, our double-check found {total_rem} item(s) to confirm "
                f"({checked_count}/{checked_total} matched):"
            )
            footer = "Reply with the right answer(s) to settle this and go live (e.g. '1=300' or plain text)."
        lines = [header]
        for idx, d in enumerate(items, start=1):
            lines.append(
                f"{idx}) {_truncate_field(d.question, 180)}\n"
                f"   Photo/voice: {_truncate_field(d.raw_answer, 140)}\n"
                f"   Published: {_truncate_field(d.published_answer, 140)}"
            )
        lines.append(footer)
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
