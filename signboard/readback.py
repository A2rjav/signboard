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
    ShopSpec,
)
from signboard.runtime import rules_worker
from signboard.runtime.pages import build_json_ld, render_llms_txt

IST = timezone(timedelta(hours=5, minutes=30))
_WEEKDAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


class _QuestionBatch(BaseModel):
    questions: list[ReadbackQuestion] = Field(default_factory=list)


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


def _default_tricky_questions(
    spec: ShopSpec,
    owner_rules_text: str = "",
    open_questions: list[str] | None = None,
    count: int = 10,
) -> list[ReadbackQuestion]:
    """Deterministic tricky customer questions (used directly or as fallback when LLM unavailable)."""
    questions: list[ReadbackQuestion] = []
    open_h, open_m = _parse_hhmm(spec.hours.open, (10, 0))
    close_h, close_m = _parse_hhmm(spec.hours.close, (20, 0))

    # Pick an open weekday and a Saturday (if open)
    sat_dt = _next_weekday_dt(5, 18, 0)
    open_day = sat_dt if 5 not in spec.hours.closed_days else _next_weekday_dt(0, 18, 0)
    if open_day.weekday() in spec.hours.closed_days:
        for wd in range(7):
            if wd not in spec.hours.closed_days:
                open_day = _next_weekday_dt(wd, min(open_h + 2, 18), 0)
                break

    def _add(q: str, *, service_id: str | None = None, variant: str | None = None, when_iso: str | None = None, category: str = "pricing") -> None:
        if len(questions) >= count:
            return
        qid = f"q{len(questions) + 1}"
        questions.append(
            ReadbackQuestion(
                id=qid,
                question=q,
                service_id=service_id,
                variant=variant,
                when_iso=when_iso,
                category=category,
            )
        )

    # 1. Primary service on Saturday 6 pm
    if spec.services:
        s0 = spec.services[0]
        v0 = s0.variants[0].name if s0.variants else None
        lbl = f"{s0.name} ({v0})" if v0 else s0.name
        _add(
            f"What is the price of {lbl} on {_WEEKDAY_NAMES[open_day.weekday()]} at 6:00 PM?",
            service_id=s0.id,
            variant=v0,
            when_iso=open_day.replace(hour=18, minute=0).isoformat(),
            category="pricing",
        )

    # 2. Evening surcharge boundary (after 7 pm if shop stays open past 19:00)
    if spec.services and close_h >= 20:
        s0 = spec.services[0]
        v0 = s0.variants[0].name if s0.variants else None
        lbl = f"{s0.name} ({v0})" if v0 else s0.name
        late_dt = open_day.replace(hour=19, minute=0)
        _add(
            f"How much is {lbl} at 7:00 PM on {_WEEKDAY_NAMES[open_day.weekday()]}?",
            service_id=s0.id,
            variant=v0,
            when_iso=late_dt.isoformat(),
            category="evening_rule",
        )

    # 3. Combo vs single service check
    combo = next((s for s in spec.services if "combo" in s.name.lower() or "+" in s.name), None)
    if combo is not None:
        v_c = combo.variants[0].name if combo.variants else None
        _add(
            f"What is the price of {combo.name} compared to booking single services separately?",
            service_id=combo.id,
            variant=v_c,
            when_iso=open_day.replace(hour=12, minute=0).isoformat(),
            category="combo",
        )

    # 4. Second variant or second service
    if spec.services and len(spec.services[0].variants) > 1:
        s0 = spec.services[0]
        v1 = s0.variants[1].name
        _add(
            f"What is the exact price for {s0.name} ({v1}) during normal daytime hours?",
            service_id=s0.id,
            variant=v1,
            when_iso=open_day.replace(hour=12, minute=0).isoformat(),
            category="pricing",
        )

    # 5. Closed day check
    if spec.hours.closed_days:
        cd = spec.hours.closed_days[0]
        closed_dt = _next_weekday_dt(cd, min(open_h + 2, 16), 0)
        _add(
            f"Is the shop open on {_WEEKDAY_NAMES[cd]} at 12:00 PM?",
            when_iso=closed_dt.isoformat(),
            category="hours",
        )

    # 6. Last slot of the day (fits before close)
    dur0 = spec.services[0].duration_min if spec.services else 30
    close_dt = open_day.replace(hour=close_h, minute=close_m, second=0, microsecond=0)
    last_slot_dt = close_dt - timedelta(minutes=dur0)
    _add(
        f"What is the last slot available for {spec.services[0].name if spec.services else 'a service'} before closing at {spec.hours.close}?",
        service_id=spec.services[0].id if spec.services else None,
        when_iso=last_slot_dt.isoformat(),
        category="last_slot",
    )

    # 7. After-closing refusal check
    after_close_dt = close_dt + timedelta(minutes=30)
    _add(
        f"Can I book at {after_close_dt.strftime('%H:%M')} (after closing)?",
        when_iso=after_close_dt.isoformat(),
        category="hours",
    )

    # 8. Open questions from voice note / rules (always included)
    for oq in open_questions or []:
        if oq.strip():
            _add(oq.strip(), category="voice_open_question")

    # 9. Additional services from the card until we hit `count`
    for svc in spec.services[1:]:
        if len(questions) >= count:
            break
        vname = svc.variants[0].name if svc.variants else None
        lbl = f"{svc.name} ({vname})" if vname else svc.name
        _add(
            f"What is the listed price for {lbl} on {_WEEKDAY_NAMES[open_day.weekday()]} afternoon?",
            service_id=svc.id,
            variant=vname,
            when_iso=open_day.replace(hour=15, minute=0).isoformat(),
            category="pricing",
        )

    # 10. Capacity / chair count
    _add(
        "How many customers can be served at the same time (chairs/slots)?",
        when_iso=open_day.replace(hour=15, minute=0).isoformat(),
        category="capacity",
    )
    return _ensure_open_questions(questions, open_questions, count)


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


def _ensure_open_questions(
    questions: list[ReadbackQuestion],
    open_questions: list[str] | None,
    count: int,
) -> list[ReadbackQuestion]:
    """Guarantee all voice-note open questions are included and assign sequential q1..qN IDs."""
    open_clean = [oq.strip() for oq in (open_questions or []) if oq and oq.strip()]
    result = list(questions)
    existing_lower = [q.question.strip().lower() for q in result]
    for oq in open_clean:
        oq_low = oq.lower()
        if not any(oq_low in eq or eq in oq_low for eq in existing_lower):
            result.append(ReadbackQuestion(id="oq", question=oq, category="voice_open_question"))
            existing_lower.append(oq_low)

    if len(result) > count:
        open_items = [q for q in result if q.category == "voice_open_question"]
        other_items = [q for q in result if q.category != "voice_open_question"]
        keep_others = max(0, count - len(open_items))
        result = other_items[:keep_others] + open_items

    return [
        q.model_copy(update={"id": f"q{idx}"})
        for idx, q in enumerate(result, start=1)
    ]


def generate_readback_questions(
    spec: ShopSpec,
    owner_rules_text: str = "",
    voice_transcript: str = "",
    open_questions: list[str] | None = None,
    *,
    count: int = 10,
    use_llm: bool = True,
) -> list[ReadbackQuestion]:
    """Generate 8-10 tricky customer questions testing prices, evening rules, combos, and last slots."""
    base_questions = _default_tricky_questions(
        spec,
        owner_rules_text="",
        open_questions=open_questions,
        count=count,
    )
    if not use_llm:
        return base_questions

    open_clean = [oq.strip() for oq in (open_questions or []) if oq and oq.strip()]
    open_set_low = {oq.lower() for oq in open_clean}

    def _is_valid_question(q: ReadbackQuestion) -> bool:
        q_txt = (q.question or "").strip()
        if not q_txt:
            return False
        if q.category == "voice_open_question" or q_txt.lower() in open_set_low:
            return True
        return not _has_price_or_surcharge_leak(q_txt)

    prompt = f"""You are writing {count} tricky customer test questions to verify a local shop's published prices and rules BEFORE going live.
Shop: {spec.name} ({spec.area}, {spec.city})
Hours: {spec.hours.open}-{spec.hours.close}
Services (names only, no hints): {[s.name for s in spec.services]}
Open questions from voice note: {open_clean}

STRICT RULE: Questions may name services and times, but MUST NOT contain any rupee amount, price, or surcharge figure (never write ₹, Rs, INR, or extra charge numbers).
Cover tricky cases: Saturday 6 pm price, evening surcharge boundary (e.g. 7:00 PM), combo vs single service, closed day, last slot of the day, after-closing refusal, variants (e.g. Gents/Ladies, Short/Long), and include any open questions from the voice note.
Return exactly {count} concise questions with ids q1..q{count}. Include service_id, variant, and when_iso (IST +05:30) where relevant."""
    try:
        batch = llm.json_call(prompt=prompt, schema=_QuestionBatch, fast=True)
        raw_qs = list(batch.questions)[:count]
        valid_qs = [q for q in raw_qs if _is_valid_question(q)]
        dropped = len(raw_qs) - len(valid_qs)
        if dropped > 0 and len(valid_qs) < count:
            need_more = count - len(valid_qs)
            regen_prompt = f"""Write {need_more} replacement customer test questions for {spec.name} ({[s.name for s in spec.services]}).
DO NOT include any rupee amount, price number, or surcharge figure anywhere in the question text. Only ask about services, times, availability, or capacity."""
            try:
                regen_batch = llm.json_call(prompt=regen_prompt, schema=_QuestionBatch, fast=True)
                seen_q = {q.question.strip().lower() for q in valid_qs}
                for rq in regen_batch.questions:
                    if len(valid_qs) >= count:
                        break
                    if _is_valid_question(rq) and rq.question.strip().lower() not in seen_q:
                        valid_qs.append(rq)
                        seen_q.add(rq.question.strip().lower())
            except Exception:
                pass
        if len(valid_qs) < min(count, 8):
            seen_q = {q.question.strip().lower() for q in valid_qs}
            for bq in base_questions:
                if len(valid_qs) >= count:
                    break
                if bq.question.strip().lower() not in seen_q:
                    valid_qs.append(bq)
                    seen_q.add(bq.question.strip().lower())
        if valid_qs:
            return _ensure_open_questions(valid_qs, open_questions, count)
    except Exception:
        pass
    return base_questions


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
        owner_rules_text="",
        voice_transcript="",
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
