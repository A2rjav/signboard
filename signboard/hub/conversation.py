"""Per-owner WhatsApp/mirror conversation state machine."""

from __future__ import annotations

import inspect
import logging
import os
import re
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

import httpx

from signboard import demo_shops, extract, readback, state
from signboard.config import PROJECT_ROOT, get_settings
from signboard.hub import pipeline, whatsapp
from signboard.hub.whatsapp import HubEventBus
from signboard.models import (
    ReadbackAnswer,
    ReadbackDisagreement,
    ReadbackQuestion,
    ReadbackReport,
    ShopSpec,
    StagingReport,
)

logger = logging.getLogger(__name__)
IST = timezone(timedelta(hours=5, minutes=30))

_UNUSABLE_REPLY_WORDS = {
    "0",
    "skip",
    "pass",
    "later",
    "ignore",
    "idk",
    "i don't know",
    "dont know",
    "n/a",
    "na",
    "none",
    "nothing",
    "nil",
    "?",
}


_GREETING_WORDS = {"hi", "hello", "hey", "hii", "namaste", "start", "menu", "help", "ok"}

_WEEKDAY_NAMES_FULL = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]

_WEEKDAY_WORD_MAP: list[tuple[str, int]] = [
    (r"\b(?:monday|mon)\b", 0),
    (r"\b(?:tuesday|tues?|tue)\b", 1),
    (r"\b(?:wednesday|wed)\b", 2),
    (r"\b(?:thursday|thurs?|thu)\b", 3),
    (r"\b(?:friday|fri)\b", 4),
    (r"\b(?:saturday|sat)\b", 5),
    (r"\b(?:sunday|sun)\b", 6),
]


def _is_pricing_disagreement(
    d: ReadbackDisagreement,
    q_obj: ReadbackQuestion | None = None,
) -> bool:
    if d.raw is not None and d.published is not None:
        if d.raw.available is not None and d.published.available is not None and d.raw.available != d.published.available:
            return False
        if d.raw.available is True and d.published.available is True:
            return True
    if q_obj is not None and q_obj.category in ("pricing", "combo"):
        return True
    hay = f"{d.question} {d.reason}".lower()
    if re.search(
        r"\bopen\b|\bclosed\b|\bclose\b|\bclosing\b|\bbook at\b|\bchairs?\b|\bslots?\b|"
        r"\bafter\s+\d+\s*(?:am|pm)\b|\bsurcharge\b|\bevening\b",
        hay,
    ):
        return False
    return bool(re.search(r"₹|price|mismatch|how much|rs\.?|inr", hay))


def _parse_owner_avail_answer(text: str) -> bool | None:
    low = (text or "").strip().lower()
    if low in ("closed", "band", "unavailable", "no", "off"):
        return False
    if low in ("open", "available", "khula", "yes"):
        return True
    return None


def _is_unusable_answer(val: str, *, is_pricing: bool = False) -> bool:
    v = (val or "").strip()
    low = v.lower()
    if not v or low in _UNUSABLE_REPLY_WORDS or not re.search(r"[a-z0-9]", low):
        return True
    if is_pricing:
        if _parse_owner_price_answer(v) is not None or _parse_owner_avail_answer(v) is not None:
            return False
        # Allow multi-word explanations that mention an amount or pricing/rule terms,
        # while still rejecting gibberish like "1=abc".
        words = re.findall(r"[a-z0-9]+", low)
        if len(words) >= 2 and (
            re.search(r"\d", low)
            or re.search(
                r"\b(?:rs|inr|rupee|extra|surcharge|free|same|closed|open|band|price|cost|charge|discount|after|before|pm|am|only|until|till)\b",
                low,
            )
        ):
            return False
        return True
    return False


def parse_numbered_answers(
    text: str,
    total: int,
    *,
    disagreements: list[ReadbackDisagreement] | None = None,
    questions: list[ReadbackQuestion] | None = None,
) -> tuple[dict[int, str], list[int]]:
    """Parse owner replies to numbered questions; returns ({item_number: answer}, remaining_numbers)."""
    stripped = (text or "").strip()
    if disagreements:
        valid_nums = [
            d.item_number if d.item_number is not None else i
            for i, d in enumerate(disagreements, start=1)
        ]
        d_by_num = {num: d for num, d in zip(valid_nums, disagreements)}
    else:
        if total <= 0:
            return {}, []
        valid_nums = list(range(1, total + 1))
        d_by_num = {}

    if not valid_nums:
        return {}, []
    if not stripped:
        return {}, list(valid_nums)

    valid_set = set(valid_nums)
    q_by_id = {q.id: q for q in (questions or [])}

    def _is_pricing(num: int) -> bool:
        d = d_by_num.get(num)
        if d is not None:
            return _is_pricing_disagreement(d, q_by_id.get(d.question_id))
        return False

    # Match explicit numbered markers like '1=300', '2=500' or line-start '1) ...', '2: ...'
    eq_matches = list(re.finditer(r"(?:^|[\s,;])(\d+)\s*=\s*", stripped))
    line_matches = list(re.finditer(r"(?:^|\n)\s*(\d+)\s*(?:\)|:|\.)\s*", stripped))
    matches = eq_matches if eq_matches else line_matches

    if matches:
        answered: dict[int, str] = {}
        for i, m in enumerate(matches):
            idx = int(m.group(1))
            start = m.end()
            end = matches[i + 1].start() if i + 1 < len(matches) else len(stripped)
            val = stripped[start:end].strip().rstrip(",;").strip()
            if idx in valid_set and not _is_unusable_answer(val, is_pricing=_is_pricing(idx)):
                answered[idx] = val
        remaining = [n for n in valid_nums if n not in answered]
        return answered, remaining

    if _is_unusable_answer(stripped, is_pricing=(len(valid_nums) == 1 and _is_pricing(valid_nums[0]))):
        return {}, list(valid_nums)

    if len(valid_nums) == 1:
        return {valid_nums[0]: stripped}, []

    parts = [p.strip() for p in re.split(r"[\n;]+", stripped) if p.strip()]
    if len(parts) == len(valid_nums):
        answered = {}
        for num, part in zip(valid_nums, parts):
            if not _is_unusable_answer(part, is_pricing=_is_pricing(num)):
                answered[num] = part
        remaining = [n for n in valid_nums if n not in answered]
        return answered, remaining

    return {}, list(valid_nums)


def _merge_text_lines(existing: str, addition: str) -> str:
    """Merge non-empty rule/transcript snippets without overwriting or duplicating lines."""
    cur = (existing or "").strip()
    add = (addition or "").strip()
    if not add:
        return cur
    if not cur:
        return add
    if add in cur:
        return cur
    return f"{cur}\n{add}"


def _truncate_words(text: str, limit: int = 160) -> str:
    """Trim text to at most `limit` chars, cutting at a word boundary with '...' when longer."""
    clean = re.sub(r"\s*\n+\s*", "; ", (text or "").strip())
    if len(clean) <= limit:
        return clean
    head = clean[: max(1, limit - 3)]
    if limit - 3 < len(clean) and not clean[limit - 3].isspace():
        last_ws = head.rfind(" ")
        if last_ws > 0:
            head = head[:last_ws]
    return head.rstrip(" ,;.") + "..."


def _parse_owner_price_answer(text: str) -> int | None:
    """Parse an INR amount from an owner's direct answer to a price question (never from free-text rules)."""
    m = re.fullmatch(
        r"\s*(?:₹|rs\.?|inr)?\s*(\d+(?:,\d+)*)\s*(?:rupees?|rs\.?|inr)?\s*",
        text or "",
        flags=re.IGNORECASE,
    )
    if m:
        return int(m.group(1).replace(",", ""))
    return None


def _parse_clock_hhmm(text: str) -> str | None:
    """Parse a clock time like '9pm', '9:30 pm', '21:00' into 24h 'HH:MM'."""
    m12 = re.search(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b", text, flags=re.IGNORECASE)
    if m12:
        h = int(m12.group(1))
        m = int(m12.group(2) or 0)
        if 1 <= h <= 12 and 0 <= m < 60:
            hh = h % 12 + (12 if m12.group(3).lower() == "pm" else 0)
            return f"{hh:02d}:{m:02d}"
    m24 = re.search(r"\b([01]?\d|2[0-3]):([0-5]\d)\b", text)
    if m24:
        return f"{int(m24.group(1)):02d}:{int(m24.group(2)):02d}"
    return None


def _update_spec_hours_from_rule_answer(spec: ShopSpec, answer_text: str, is_closing_q: bool) -> ShopSpec:
    """Update ShopSpec hours (closing time / closed days) when owner answers a closing/hours rule question."""
    low = (answer_text or "").lower()
    hours = spec.hours
    updated_hours = False

    if re.search(r"\bopen\s+all\s+days\b|\bno\s+closed\s+day\b", low):
        hours = hours.model_copy(update={"closed_days": []})
        updated_hours = True
    elif re.search(r"\b(?:closed|off)\b", low):
        days = [wd for pat, wd in _WEEKDAY_WORD_MAP if re.search(pat, low)]
        if days:
            merged_days = sorted(set(hours.closed_days) | set(days))
            hours = hours.model_copy(update={"closed_days": merged_days})
            updated_hours = True

    if is_closing_q or re.search(r"\b(?:close|closes|closing|till|until)\b", low):
        m_close = re.search(
            r"(?:close|closes|closing|till|until)\s*(?:at|by)?\s*(\d{1,2}(?::\d{2})?\s*(?:am|pm)|(?:[01]?\d|2[0-3]):[0-5]\d)",
            low,
        )
        hhmm = _parse_clock_hhmm(m_close.group(1)) if m_close else (_parse_clock_hhmm(low) if is_closing_q else None)
        if hhmm:
            hours = hours.model_copy(update={"close": hhmm})
            updated_hours = True

    if updated_hours:
        return spec.model_copy(update={"hours": hours})
    return spec


def _normalize_owner_id(owner_id: str | None) -> str:
    s = (owner_id or "").strip()
    if s.lower().startswith("whatsapp:"):
        s = s.split(":", 1)[1].strip()
    return s.lower()


def _is_local_url(url: str) -> bool:
    if not url:
        return True
    host = (urlparse(url).hostname or "").lower()
    return host in {"", "127.0.0.1", "localhost", "0.0.0.0", "::1"}


def parse_short_code_decision(text: str) -> tuple[str, str] | None:
    """Parse owner replies like 'A1 yes', 'a1 no', 'A2 confirm', 'A2 decline'."""
    m = re.match(r"^\s*([A-Za-z]\d{1,3})\s+(yes|no|confirm|decline|ok|y|n)\s*$", text or "", flags=re.IGNORECASE)
    if not m:
        return None
    code = m.group(1).upper()
    word = m.group(2).lower()
    decision = "confirm" if word in ("yes", "confirm", "ok", "y") else "decline"
    return code, decision


def format_booking_alert(booking: dict[str, Any]) -> str:
    """Format an inbound booking request into the owner WhatsApp alert message."""
    from signboard.runtime.store import parse_iso_ist

    via = booking.get("agent_name") or ("Web" if booking.get("channel") == "web" else "AI")
    svc = booking.get("service_id", "")
    if booking.get("variant"):
        svc = f"{svc} ({booking['variant']})"
    try:
        dt = parse_iso_ist(booking["start"])
        hour_str = dt.strftime("%I:%M %p").lstrip("0")
        when_str = f"{dt.strftime('%a %d %b')} {hour_str}"
    except Exception:
        when_str = str(booking.get("start", ""))
    code = booking.get("short_code")
    if code:
        return (
            f"{code}: New booking request 🔔 {booking.get('customer_name')} (via {via}) · "
            f"{svc} · {when_str} · ₹{booking.get('quote_inr')}. "
            f"Reply '{code} yes' to confirm, '{code} no' to decline (or 1/2)."
        )
    return (
        f"New booking request 🔔 {booking.get('customer_name')} (via {via}) · "
        f"{svc} · {when_str} · ₹{booking.get('quote_inr')}. "
        "Reply 1 to confirm, 2 to decline."
    )


def format_expired_alert(booking: dict[str, Any]) -> str:
    """Format an expired hold alert for the shop owner."""
    code = booking.get("short_code") or booking.get("id") or ""
    return (
        f"{code}: Hold expired ⏰ {booking.get('customer_name', 'Customer')} · "
        f"{booking.get('service_id', '')} · ₹{booking.get('quote_inr', '')}. Slot released."
    )


@dataclass
class OwnerSession:
    owner_id: str
    state: str = "new"
    spec: ShopSpec | None = None
    image_bytes: bytes | None = None
    voice_transcript: str = ""
    open_questions: list[str] = field(default_factory=list)
    owner_rules_text: str = ""
    raw_owner_text: str = ""
    rules_source: str = ""
    last_report: StagingReport | None = None
    last_readback: ReadbackReport | None = None
    live_url: str | None = None
    runtime_url: str | None = None
    pending_questions: list[str] = field(default_factory=list)
    pending_readback: list[ReadbackDisagreement] = field(default_factory=list)
    pending_readback_batch: list[ReadbackDisagreement] = field(default_factory=list)
    retry_readback_pending: bool = False
    retry_staging_pending: bool = False
    touched_readback_ids: set[str] = field(default_factory=set)
    settled_readback_ids: set[str] = field(default_factory=set)
    readback_item_numbers: dict[str, int] = field(default_factory=dict)
    pending_requote_targets: dict[str, tuple[int | None, bool | None, str]] = field(default_factory=dict)
    pending_regen_needed: bool = False
    pending_live_update: tuple[str, int] | None = None
    lock: threading.RLock = field(default_factory=threading.RLock, repr=False, compare=False)


class ConversationEngine:
    """State machine managing owner onboarding and live booking approvals."""

    def __init__(
        self,
        bus: HubEventBus,
        runtime_url: str | None = None,
        runtime_token: str | None = None,
        staging_fn: Callable[[ShopSpec, str], StagingReport] | None = None,
        readback_fn: Callable[..., ReadbackReport] | None = None,
    ) -> None:
        self.bus = bus
        self._runtime_url = runtime_url
        self._runtime_token = runtime_token
        self._staging_fn = staging_fn
        self._readback_fn = readback_fn
        self._lock = threading.RLock()
        self.sessions: dict[str, OwnerSession] = {}
        self._shop_owners: dict[str, str] = {}
        self._notified_booking_ids: set[str] = set()
        self._notified_expired_ids: set[str] = set()

    def _is_boxlite_mode(self) -> bool:
        return os.environ.get("DEPLOY", "local").strip().lower() == "boxlite"

    def _stored_runtime_url(self) -> str:
        if not self._is_boxlite_mode():
            return ""
        return (state.load_state().get("RUNTIME_PUBLIC_URL") or "").strip()

    def _rt_url(self) -> str:
        return (
            self._runtime_url
            or os.environ.get("RUNTIME_PUBLIC_URL")
            or os.environ.get("PUBLIC_BASE_URL")
            or os.environ.get("RUNTIME_URL")
            or self._stored_runtime_url()
            or get_settings().runtime_url
        ).rstrip("/")

    def _rt_token(self) -> str:
        return (
            self._runtime_token
            or os.environ.get("RUNTIME_TOKEN")
            or get_settings().runtime_token
        )

    def get_session(self, owner_id: str) -> OwnerSession:
        with self._lock:
            if owner_id not in self.sessions:
                self.sessions[owner_id] = OwnerSession(owner_id=owner_id)
            return self.sessions[owner_id]

    def register_shop_owner(self, shop_slug: str, owner_id: str) -> None:
        """Explicitly map a shop slug to its owner WhatsApp/mirror ID."""
        with self._lock:
            self._shop_owners[shop_slug] = owner_id

    def _allocate_slug_for_owner(self, base_slug: str, owner_id: str) -> str:
        """Return base_slug if unowned or owned by owner_id, else append a numeric suffix (-2, -3, ...)."""
        from signboard.models import slugify

        clean_base = slugify(base_slug)
        with self._lock:
            candidate = clean_base
            suffix = 2
            while True:
                existing = self.find_owner_for_shop(candidate)
                if existing is None or _normalize_owner_id(existing) == _normalize_owner_id(owner_id):
                    return candidate
                candidate = f"{clean_base}-{suffix}"
                suffix += 1

    def find_owner_for_shop(self, shop_slug: str) -> str | None:
        with self._lock:
            if shop_slug in self._shop_owners:
                return self._shop_owners[shop_slug]
            for owner_id, sess in self.sessions.items():
                if sess.spec and sess.spec.slug == shop_slug:
                    return sess.spec.owner_whatsapp or owner_id
        return None

    def notify_booking_requested(self, booking: dict[str, Any]) -> str | None:
        """Record a pending booking and send one WhatsApp alert to its shop owner (deduped)."""
        booking_id = str(booking.get("id") or "")
        with self._lock:
            self.bus.upsert_booking(booking)
            if booking_id and booking_id in self._notified_booking_ids:
                return None
            if booking_id:
                self._notified_booking_ids.add(booking_id)
        owner_id = self.find_owner_for_shop(booking.get("shop_slug", "")) or demo_shops.get_demo_owner_id()
        whatsapp.send(owner_id, format_booking_alert(booking), bus=self.bus)
        return owner_id

    def notify_booking_expired(self, booking: dict[str, Any]) -> str | None:
        """Mark booking expired, notify owner, and send customer WhatsApp if allowlisted."""
        booking_id = str(booking.get("id") or "")
        with self._lock:
            self.bus.upsert_booking(booking)
            if booking_id and booking_id in self._notified_expired_ids:
                return None
            if booking_id:
                self._notified_expired_ids.add(booking_id)
        owner_id = self.find_owner_for_shop(booking.get("shop_slug", "")) or demo_shops.get_demo_owner_id()
        whatsapp.send(owner_id, format_expired_alert(booking), bus=self.bus)
        whatsapp.send_customer_update(booking, "expired", bus=self.bus)
        return owner_id

    def _poll_targets(self) -> list[str]:
        """Return runtime URLs that the hub should poll when hub is local or DEPLOY=boxlite."""
        hub_url = os.environ.get("HUB_URL", get_settings().hub_url)
        force_poll = os.environ.get("HUB_POLL_RUNTIME", "0").strip() == "1"
        deploy_boxlite = os.environ.get("DEPLOY", "local").strip().lower() == "boxlite"
        hub_is_local = _is_local_url(hub_url)

        targets: list[str] = []
        with self._lock:
            for sess in self.sessions.values():
                if sess.runtime_url and (
                    force_poll
                    or deploy_boxlite
                    or (hub_is_local and not _is_local_url(sess.runtime_url))
                ):
                    if sess.runtime_url not in targets:
                        targets.append(sess.runtime_url)
        if deploy_boxlite or force_poll:
            env_rt = (os.environ.get("RUNTIME_PUBLIC_URL") or "").strip().rstrip("/")
            if env_rt and env_rt not in targets:
                targets.append(env_rt)
            stored_url = (state.load_state().get("RUNTIME_PUBLIC_URL") or "").strip().rstrip("/")
            if stored_url and stored_url not in targets:
                targets.append(stored_url)
        if force_poll:
            rt = self._rt_url()
            if rt and rt not in targets:
                targets.append(rt)
        return targets

    def poll_pending_bookings_once(self) -> int:
        """Poll GET /internal/bookings?status=pending on remote/BoxLite runtimes; return new alert count."""
        targets = self._poll_targets()
        if not targets:
            return 0
        notified = 0
        headers = {
            "X-Runtime-Token": self._rt_token(),
            "X-BoxLite-Skip-Preview-Warning": "true",
        }
        for rt_url in targets:
            try:
                resp = httpx.get(
                    f"{rt_url.rstrip('/')}/internal/bookings",
                    params={"status": "pending"},
                    headers=headers,
                    timeout=5.0,
                    follow_redirects=True,
                )
                resp.raise_for_status()
                data = resp.json()
                for booking in data.get("bookings", []):
                    if isinstance(booking, dict) and booking.get("status") == "pending":
                        slug = str(booking.get("shop_slug") or "")
                        if slug and self.find_owner_for_shop(slug) is None:
                            self.register_shop_owner(slug, demo_shops.get_demo_owner_id())
                        if self.notify_booking_requested(booking) is not None:
                            notified += 1
            except Exception as exc:
                logger.debug("Polling runtime %s failed: %s", rt_url, exc)
        return notified

    def _reply(self, owner_id: str, text: str) -> str:
        whatsapp.send(owner_id, text, bus=self.bus)
        return text

    def _stamp_approval(self, sess: OwnerSession, rb: ReadbackReport | None = None) -> None:
        assert sess.spec is not None
        today = datetime.now(IST).date().isoformat()
        updates: dict[str, Any] = {"approved_by_owner_on": today}
        if sess.spec.is_demo:
            if not sess.spec.verification_label:
                updates["verification_label"] = "Demo owner (team member)"
        else:
            updates["verification_label"] = f"Approved by owner on {today}"
        if rb is not None:
            updates["checked_count"] = rb.checked_count
            updates["checked_total"] = rb.checked_total
        sess.spec = sess.spec.model_copy(update=updates)

    def _record_touched_for_disagreement(
        self, sess: OwnerSession, d: ReadbackDisagreement
    ) -> None:
        """Record which read-back question IDs were touched by answering disagreement `d`."""
        sess.touched_readback_ids.add(d.question_id)
        if not sess.last_readback or not sess.last_readback.questions:
            return
        qs = sess.last_readback.questions
        q_obj = next((q for q in qs if q.id == d.question_id), None)
        if q_obj is None:
            return
        if q_obj.service_id and q_obj.category in ("pricing", "combo"):
            for q in qs:
                if q.service_id == q_obj.service_id:
                    if not q_obj.variant or not q.variant or q.variant == q_obj.variant:
                        sess.touched_readback_ids.add(q.id)
                elif q.category == "combo":
                    sess.touched_readback_ids.add(q.id)
        elif q_obj.category == "evening_rule":
            for q in qs:
                if q.category == "evening_rule":
                    sess.touched_readback_ids.add(q.id)
        elif q_obj.category == "hours":
            for q in qs:
                if q.category in ("hours", "last_slot"):
                    sess.touched_readback_ids.add(q.id)

    def _run_readback_if_configured(
        self,
        sess: OwnerSession,
        *,
        touched_ids: set[str] | None = None,
    ) -> ReadbackReport | None:
        assert sess.spec is not None
        if self._readback_fn is not None:
            kwargs: dict[str, Any] = {
                "image_bytes": sess.image_bytes,
                "voice_transcript": sess.voice_transcript,
                "owner_rules_text": sess.raw_owner_text,
                "open_questions": sess.open_questions,
            }
            sig = inspect.signature(self._readback_fn)
            has_var_kw = any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            )
            if touched_ids is not None and (
                has_var_kw or "touched_question_ids" in sig.parameters
            ):
                kwargs["previous_report"] = sess.last_readback
                kwargs["touched_question_ids"] = touched_ids
            return self._readback_fn(sess.spec, **kwargs)
        if get_settings().readback_enabled:
            rules_files = sorted(
                get_settings().shop_dir(sess.spec.slug).glob("rules_v*.py"),
                key=lambda p: int(m.group(1)) if (m := re.search(r"(\d+)", p.stem)) else 0,
            )
            rpath = rules_files[-1] if rules_files else None
            return readback.run_readback_test(
                sess.spec,
                rules_path=rpath,
                image_bytes=sess.image_bytes,
                voice_transcript=sess.voice_transcript,
                owner_rules_text=sess.raw_owner_text,
                open_questions=sess.open_questions,
                previous_report=sess.last_readback if touched_ids is not None else None,
                touched_question_ids=touched_ids,
            )
        return None

    def _run_staging_safe(
        self,
        sess: OwnerSession,
        owner_id: str,
        rules_text: str,
    ) -> tuple[str, StagingReport] | None:
        """Run rules generation + staging, catching model outages without 500s."""
        assert sess.spec is not None
        try:
            rules_source, report = pipeline.run_rules_and_staging(
                sess.spec,
                rules_text,
                bus=self.bus,
                staging_fn=self._staging_fn,
            )
        except Exception as exc:
            logger.warning("Rules/staging failed for %s: %s", owner_id, exc)
            sess.retry_staging_pending = True
            self._reply(owner_id, "The check could not finish just now. Reply RETRY in a minute.")
            return None
        sess.retry_staging_pending = False
        sess.rules_source = rules_source
        sess.last_report = report
        return rules_source, report

    @staticmethod
    def _assign_stable_readback_numbers(
        sess: OwnerSession,
        disagreements: list[ReadbackDisagreement],
        *,
        reset: bool = False,
    ) -> list[ReadbackDisagreement]:
        """Assign or preserve each disagreement's original 1-based number until read-back ends."""
        if reset:
            sess.readback_item_numbers.clear()
        used = set(sess.readback_item_numbers.values())
        next_num = max(used, default=0) + 1
        numbered: list[ReadbackDisagreement] = []
        for d in disagreements:
            num = sess.readback_item_numbers.get(d.question_id)
            if num is None:
                if d.item_number is not None and d.item_number not in used:
                    num = d.item_number
                else:
                    num = next_num
                    next_num += 1
                sess.readback_item_numbers[d.question_id] = num
                used.add(num)
                if num >= next_num:
                    next_num = num + 1
            numbered.append(d.model_copy(update={"item_number": num}))
        return numbered

    @staticmethod
    def _current_checked_count(sess: OwnerSession) -> int:
        if not sess.last_readback:
            return 0
        if sess.last_readback.items:
            return sum(
                1
                for it in sess.last_readback.items
                if it.verdict == "match" or it.question_id in sess.settled_readback_ids
            )
        return sess.last_readback.checked_count

    def _send_next_readback_batch(
        self,
        sess: OwnerSession,
        owner_id: str,
        *,
        prefix: str = "",
    ) -> str:
        batch, msg = readback.select_disagreement_batch(
            sess.pending_readback,
            checked_count=self._current_checked_count(sess),
            checked_total=sess.last_readback.checked_total if sess.last_readback else len(sess.pending_readback),
            max_items=4,
            max_chars=1480,
            prefix=prefix,
        )
        sess.pending_readback_batch = list(batch)
        return self._reply(owner_id, msg)

    _CHECKING_NOTICE = (
        "Checking your prices and rules against the card and your voice note. This can take a minute."
    )

    def _send_checking_notice_once(self, owner_id: str, *, already_sent: bool = False) -> bool:
        if already_sent:
            return True
        if self._readback_fn is not None or get_settings().readback_enabled:
            self._reply(owner_id, self._CHECKING_NOTICE)
            return True
        return False

    def _finish_after_staging(
        self,
        sess: OwnerSession,
        owner_id: str,
        report: StagingReport,
        *,
        touched_ids: set[str] | None = None,
        live_update: tuple[str, int] | None = None,
        notice_sent: bool = False,
    ) -> dict[str, Any]:
        """Run read-back (catching outages for RETRY) and either ask disagreements or promote live."""
        assert sess.spec is not None
        self._send_checking_notice_once(owner_id, already_sent=notice_sent)
        try:
            rb = self._run_readback_if_configured(sess, touched_ids=touched_ids)
        except Exception as exc:
            logger.warning("Read-back failed for %s: %s", owner_id, exc)
            sess.retry_readback_pending = True
            sess.pending_live_update = live_update
            msg = self._reply(
                owner_id,
                "The check could not finish just now. Reply RETRY in a minute.",
            )
            return {"state": sess.state, "replies": [msg]}

        sess.retry_readback_pending = False
        sess.touched_readback_ids.clear()
        sess.pending_live_update = None

        if rb is not None:
            sess.last_readback = rb
            self.bus.update_pipeline("readback", rb.model_dump())
            if rb.disagreements:
                reset_numbers = sess.state != "answering_readback"
                sess.state = "answering_readback"
                sess.settled_readback_ids = {
                    it.question_id for it in rb.items if it.verdict == "settled"
                }
                sess.pending_readback = self._assign_stable_readback_numbers(
                    sess,
                    list(rb.disagreements),
                    reset=reset_numbers,
                )
                sess.pending_requote_targets.clear()
                sess.pending_regen_needed = False
                msg = self._send_next_readback_batch(sess, owner_id)
                return {"state": sess.state, "replies": [msg]}
            sess.readback_item_numbers.clear()
            self._stamp_approval(sess, rb)
        elif live_update is not None or sess.state == "live":
            self._stamp_approval(sess, None)

        if live_update is not None or sess.state == "live":
            promoted = pipeline.promote_to_runtime(
                sess.spec,
                sess.rules_source,
                runtime_url=sess.runtime_url or self._rt_url(),
                runtime_token=self._rt_token(),
                bus=self.bus,
            )
            if not promoted.get("ok"):
                err = promoted.get("error") or "Deployment failed"
                msg = self._reply(owner_id, f"Could not re-publish shop runtime: {err}")
                return {"state": sess.state, "replies": [msg]}
            checked_note = sess.spec.checked_summary()
            suffix = f" ({checked_note})" if checked_note else ""
            if live_update is not None:
                lbl, amt = live_update
                text = f"Updated {lbl} to ₹{amt} and re-published live ✅{suffix}"
            else:
                text = f"Updated and re-published live ✅{suffix}"
            msg = self._reply(owner_id, text)
            return {"state": sess.state, "replies": [msg]}

        replies = self._finalize_and_go_live(sess, report)
        return {"state": sess.state, "replies": replies}

    def _handle_retry(self, sess: OwnerSession, owner_id: str) -> dict[str, Any]:
        """Rerun staging/read-back from saved session inputs after a transient model outage."""
        assert sess.spec is not None
        live_update = sess.pending_live_update
        notice_sent = self._send_checking_notice_once(owner_id)
        if sess.retry_staging_pending or sess.last_report is None or not sess.rules_source:
            res = self._run_staging_safe(sess, owner_id, sess.owner_rules_text)
            if res is None:
                return {"state": sess.state, "replies": [self.bus.snapshot()["mirror_log"][-1]["text"]]}
            _, report = res
            if report.failures:
                err_lines = "\n".join(f"- {f}" for f in report.failures[:5])
                msg = self._reply(
                    owner_id,
                    f"Staging checks found issues:\n{err_lines}\nPlease clarify your rules and try again.",
                )
                return {"state": sess.state, "replies": [msg]}
            if report.owner_questions:
                sess.pending_questions = list(report.owner_questions)
                sess.state = "answering_questions"
                q_lines = "\n".join(
                    f"{i}) {q}" for i, q in enumerate(sess.pending_questions, start=1)
                )
                msg = self._reply(
                    owner_id,
                    f"Quick questions before going live:\n{q_lines}\nReply with your answers.",
                )
                return {"state": sess.state, "replies": [msg]}

        assert sess.last_report is not None
        touched = (
            set(sess.touched_readback_ids)
            if (sess.last_readback is not None and sess.touched_readback_ids)
            else None
        )
        return self._finish_after_staging(
            sess,
            owner_id,
            sess.last_report,
            touched_ids=touched,
            live_update=live_update,
            notice_sent=notice_sent,
        )

    def _latest_rules_path(self, slug: str) -> Path | None:
        rules_files = sorted(
            get_settings().shop_dir(slug).glob("rules_v*.py"),
            key=lambda p: int(m.group(1)) if (m := re.search(r"(\d+)", p.stem)) else 0,
        )
        return rules_files[-1] if rules_files else None

    @staticmethod
    def _build_rule_sentence(
        spec: ShopSpec,
        q_obj: ReadbackQuestion | None,
        ans_val: str,
        parsed_price: int | None,
        parsed_avail: bool | None,
    ) -> str:
        """Build one clear rule sentence from the owner's reply (or return their own sentence)."""
        if q_obj is not None and q_obj.when_iso:
            try:
                dt = datetime.fromisoformat(q_obj.when_iso)
                weekday = _WEEKDAY_NAMES_FULL[dt.weekday()]
                time_str = readback.format_time_12h(dt)
                if parsed_price is not None and q_obj.service_id:
                    svc = next((s for s in spec.services if s.id.lower() == q_obj.service_id.lower()), None)
                    svc_name = svc.name if svc else q_obj.service_id
                    svc_lbl = f"{svc_name} ({q_obj.variant})" if q_obj.variant else svc_name
                    return f"{svc_lbl} on {weekday} at {time_str} costs Rs {parsed_price} in total."
                if parsed_avail is False:
                    if spec.hours.latest_booking and dt.weekday() not in spec.hours.closed_days:
                        return (
                            f"No bookings are accepted on {weekday} at or after {time_str} "
                            f"(latest booking {spec.hours.latest_booking})."
                        )
                    open_h, _ = readback._parse_hhmm(spec.hours.open, (10, 0))
                    close_h, _ = readback._parse_hhmm(spec.hours.close, (20, 0))
                    if open_h <= dt.hour < close_h:
                        return f"The shop is closed on {weekday} (no bookings on {weekday} at {time_str})."
                    return f"No bookings are accepted on {weekday} at {time_str} (shop is closed then)."
                if parsed_avail is True:
                    lb_note = f" (latest booking {spec.hours.latest_booking})" if spec.hours.latest_booking else ""
                    return f"The shop is open for bookings on {weekday} at {time_str}{lb_note}."
            except ValueError:
                pass
        return ans_val.strip()

    @staticmethod
    def _update_spec_hours_from_disagreement(
        spec: ShopSpec,
        q_obj: ReadbackQuestion,
        pub_ans: ReadbackAnswer | None,
        raw_ans: ReadbackAnswer | None,
        *,
        want_open: bool,
        ans_val: str = "",
    ) -> ShopSpec:
        """Update ShopSpec hours (latest_booking, open, breaks, closed_days) when owner settles open/closed."""
        if not q_obj.when_iso:
            return spec
        try:
            dt = datetime.fromisoformat(q_obj.when_iso)
        except ValueError:
            return spec

        hours = spec.hours
        dt_hm = (dt.hour, dt.minute)
        dt_str = f"{dt.hour:02d}:{dt.minute:02d}"
        open_hm = readback._parse_hhmm(hours.open, (10, 0))
        close_hm = readback._parse_hhmm(hours.close, (20, 0))
        lb_hm = readback._parse_hhmm(hours.latest_booking, close_hm) if hours.latest_booking else None
        svc_dur = next(
            (s.duration_min for s in spec.services if q_obj.service_id and s.id.lower() == q_obj.service_id.lower()),
            30,
        )

        if want_open:
            new_closed = [wd for wd in hours.closed_days if wd != dt.weekday()]
            new_breaks = []
            end_dt = dt + timedelta(minutes=svc_dur)
            for brk in hours.breaks:
                bh, bm = readback._parse_hhmm(brk.start, (0, 0))
                eh, em = readback._parse_hhmm(brk.end, (0, 0))
                b_start = dt.replace(hour=bh, minute=bm, second=0, microsecond=0)
                b_end = dt.replace(hour=eh, minute=em, second=0, microsecond=0)
                if not (dt < b_end and end_dt > b_start):
                    new_breaks.append(brk)

            new_open = dt_str if dt_hm < open_hm else hours.open
            end_hm = (end_dt.hour, end_dt.minute) if end_dt.date() == dt.date() else (24, 0)
            pub_reason_low = (pub_ans.reason if pub_ans else "").lower()
            hours_blocked = (
                dt_hm >= close_hm
                or end_hm > close_hm
                or (lb_hm is not None and dt_hm >= lb_hm)
                or bool(
                    re.search(
                        r"hours|operating|close|closing|outside|duration|extends|past|beyond|latest|last booking",
                        pub_reason_low,
                    )
                )
            )
            new_latest = hours.latest_booking
            if hours_blocked:
                target_lb = max(lb_hm, dt_hm) if lb_hm is not None else dt_hm
                new_latest = f"{target_lb[0]:02d}:{target_lb[1]:02d}"

            updated_hours = hours.model_copy(
                update={
                    "open": new_open,
                    "latest_booking": new_latest,
                    "closed_days": new_closed,
                    "breaks": new_breaks,
                }
            )
            if updated_hours != hours:
                return spec.model_copy(update={"hours": updated_hours})
            return spec

        # Symmetric case: owner settles as "closed" where published says open
        raw_reason_low = (raw_ans.reason if raw_ans else "").lower()
        ans_low = (ans_val or "").lower()
        why_low = (q_obj.why or "").lower()
        mentions_weekday = bool(
            any(re.search(pat, txt) for pat, _ in _WEEKDAY_WORD_MAP for txt in (raw_reason_low, ans_low))
            or re.search(r"\b(?:all day|full day)\b", f"{raw_reason_low} {ans_low}")
        )
        eff_close_hm = lb_hm or close_hm
        dt_mins = dt.hour * 60 + dt.minute
        eff_close_mins = eff_close_hm[0] * 60 + eff_close_hm[1]
        is_closing_cutoff = (not mentions_weekday) and (
            bool(re.search(r"last booking|latest|close|closing|hours|after\s+\d|late", raw_reason_low))
            or bool(re.search(r"closing|last half|after closing", why_low))
            or dt_mins >= eff_close_mins - 120
        )
        if is_closing_cutoff:
            jb_dt = dt - timedelta(minutes=1) if dt_mins > 0 else dt
            jb_hm = (jb_dt.hour, jb_dt.minute)
            target_lb = min(lb_hm, jb_hm) if lb_hm is not None else jb_hm
            new_latest = f"{target_lb[0]:02d}:{target_lb[1]:02d}"
            updated_hours = hours.model_copy(update={"latest_booking": new_latest})
            return spec.model_copy(update={"hours": updated_hours})

        if dt.weekday() not in hours.closed_days:
            updated_hours = hours.model_copy(update={"closed_days": sorted(list(hours.closed_days) + [dt.weekday()])})
            return spec.model_copy(update={"hours": updated_hours})
        return spec

    @staticmethod
    def _extract_explicit_target_from_words(text: str) -> tuple[int | None, bool | None]:
        """Extract an unambiguous target total price or open/closed intent from an owner's explanation."""
        low = (text or "").strip().lower()
        m_price = re.search(
            r"(?:costs?|total|is|at|rs\.?|inr|₹)\s*(\d+(?:,\d+)*)\b|\b(\d+(?:,\d+)*)\s*(?:rs\.?|inr|rupees?|in total)\b",
            low,
        )
        price = int((m_price.group(1) or m_price.group(2)).replace(",", "")) if m_price else None
        has_closed = bool(re.search(r"\b(?:closed|band|unavailable)\b", low))
        has_open = bool(re.search(r"\b(?:open|available|khula)\b", low))
        avail: bool | None = None
        if has_closed and not has_open:
            avail = False
        elif has_open and not has_closed:
            avail = True
        return price, avail

    def _apply_readback_answers(
        self,
        sess: OwnerSession,
        pending_rb: list[ReadbackDisagreement],
        answered: dict[int, str],
    ) -> tuple[str, bool]:
        """Apply owner read-back answers; returns (rules_clarification_notes, needs_regeneration)."""
        assert sess.spec is not None
        q_by_id = {
            q.id: q for q in (sess.last_readback.questions if sess.last_readback else [])
        }
        pub_by_id = {
            a.question_id: a for a in (sess.last_readback.published_answers if sess.last_readback else [])
        }
        rule_sentences: list[str] = []
        needs_regen = False

        d_by_num = {
            (item.item_number if item.item_number is not None else i): item
            for i, item in enumerate(pending_rb, start=1)
        }
        for idx in sorted(answered):
            d = d_by_num[idx]
            ans_val = answered[idx].strip()
            q_obj = q_by_id.get(d.question_id)
            pub_ans = d.published or pub_by_id.get(d.question_id)
            parsed_price = _parse_owner_price_answer(ans_val)
            parsed_avail = _parse_owner_avail_answer(ans_val)

            # 1. Owner picked the published value -> settled immediately, nothing changes
            picked_published = False
            if pub_ans is not None:
                if parsed_price is not None and pub_ans.available is True and pub_ans.total_price_inr == parsed_price:
                    picked_published = True
                elif parsed_avail is not None and pub_ans.available == parsed_avail:
                    picked_published = True
            if picked_published:
                sess.settled_readback_ids.add(d.question_id)
                continue

            # 2. Owner picked another value or explained in words -> update spec base price or append rule
            needs_regen = True
            sess.pending_regen_needed = True
            self._record_touched_for_disagreement(sess, d)

            if parsed_price is not None and readback.is_base_price_only(sess.spec, q_obj, pub_ans):
                # Base price only (no rule adjustment in breakdown): fix base price in spec instead of adding a rule
                if q_obj is not None and q_obj.service_id:
                    new_spec, lbl = extract.set_service_price(
                        sess.spec, q_obj.service_id, q_obj.variant, parsed_price
                    )
                else:
                    new_spec, lbl = extract.update_service_price_from_question(
                        sess.spec, d.question, parsed_price
                    )
                if lbl is not None:
                    sess.spec = new_spec
                sess.pending_requote_targets[d.question_id] = (parsed_price, True, ans_val)
                continue

            # Legacy pricing question without when_iso or with missing pub breakdown
            if parsed_price is not None and q_obj is not None and q_obj.category in ("pricing", "combo") and not q_obj.when_iso:
                if q_obj.service_id:
                    new_spec, lbl = extract.set_service_price(
                        sess.spec, q_obj.service_id, q_obj.variant, parsed_price
                    )
                else:
                    new_spec, lbl = extract.update_service_price_from_question(
                        sess.spec, d.question, parsed_price
                    )
                if lbl is not None:
                    sess.spec = new_spec
                sess.pending_requote_targets[d.question_id] = (parsed_price, True, ans_val)
                continue

            eff_avail = parsed_avail
            if eff_avail is None and parsed_price is None:
                _, eff_avail = self._extract_explicit_target_from_words(ans_val)

            if eff_avail is not None and q_obj is not None and q_obj.when_iso:
                sess.spec = self._update_spec_hours_from_disagreement(
                    sess.spec,
                    q_obj,
                    pub_ans,
                    d.raw,
                    want_open=eff_avail,
                    ans_val=ans_val,
                )
            elif parsed_price is None and parsed_avail is None:
                is_closing_q = bool(
                    (q_obj is not None and q_obj.category in ("hours", "last_slot"))
                    or re.search(r"\b(?:close|closing|last slot|open on)\b", d.question, flags=re.IGNORECASE)
                )
                sess.spec = _update_spec_hours_from_rule_answer(sess.spec, ans_val, is_closing_q)

            sentence = self._build_rule_sentence(sess.spec, q_obj, ans_val, parsed_price, eff_avail if parsed_avail is not None else None)
            if sentence:
                rule_sentences.append(sentence)
            if parsed_price is not None:
                sess.pending_requote_targets[d.question_id] = (parsed_price, True, ans_val)
            elif parsed_avail is not None:
                sess.pending_requote_targets[d.question_id] = (None, parsed_avail, ans_val)
            else:
                sess.pending_requote_targets[d.question_id] = (None, None, ans_val)

        return "\n".join(rule_sentences), needs_regen

    def _finalize_and_go_live(self, sess: OwnerSession, report: StagingReport) -> list[str]:
        assert sess.spec is not None
        sess.readback_item_numbers.clear()
        if not sess.spec.approved_by_owner_on:
            self._stamp_approval(sess, sess.last_readback)
        promoted = pipeline.promote_to_runtime(
            spec=sess.spec,
            rules_source=sess.rules_source,
            runtime_url=sess.runtime_url or self._rt_url(),
            runtime_token=self._rt_token(),
            bus=self.bus,
        )
        if not promoted.get("ok"):
            err = promoted.get("error") or "Deployment failed"
            return [self._reply(sess.owner_id, f"Could not deploy shop runtime: {err}")]

        self.register_shop_owner(sess.spec.slug, sess.spec.owner_whatsapp or sess.owner_id)
        sess.live_url = promoted["live_url"]
        sess.runtime_url = promoted.get("runtime_url") or self._rt_url()
        sess.state = "live"
        gap_note = ""
        if report.demand_gaps:
            gap_note = f"\nTip: Customers often ask for {', '.join(report.demand_gaps[:3])} — add prices anytime."
        wk = promoted.get("wellknown") or {}
        if wk.get("ok"):
            wk_note = f"AI assistants can now find you on Wellknown ({wk.get('handle') or wk.get('agent_id')}) and via MCP ({promoted['mcp_url']})."
        else:
            wk_note = f"AI assistants can now find you via MCP ({promoted['mcp_url']})."
        checked_note = sess.spec.checked_summary()
        suffix = f" ({checked_note})" if checked_note else ""
        msg = f"You're live ✅{suffix} Booking link: {sess.live_url}. {wk_note}{gap_note}"
        return [self._reply(sess.owner_id, msg)]

    def _decide_pending_booking(
        self,
        owner_id: str,
        decision_or_digit: str,
        target: dict[str, Any],
        target_rt: str,
    ) -> str:
        """Send a confirm/decline decision to the shop runtime, notify owner, and update allowlisted customer."""
        if decision_or_digit in ("confirm", "decline"):
            decision = decision_or_digit
        else:
            decision = "confirm" if decision_or_digit == "1" else "decline"
        booking_ref = target.get("id") or target.get("short_code")
        resp = httpx.post(
            f"{target_rt.rstrip('/')}/internal/bookings/{booking_ref}/decision",
            json={"decision": decision},
            headers={
                "X-Runtime-Token": self._rt_token(),
                "X-BoxLite-Skip-Preview-Warning": "true",
            },
            timeout=10.0,
        )
        if resp.status_code == 409:
            try:
                detail = str(resp.json().get("detail") or "").strip()
            except Exception:
                detail = ""
            code_label = target.get("short_code") or booking_ref
            msg = detail or f"{code_label} already settled"
            for st_name in ("expired", "confirmed", "declined"):
                if st_name in msg.lower():
                    self.bus.upsert_booking({**target, "status": st_name})
                    break
            return self._reply(owner_id, msg if msg.endswith(".") else f"{msg}.")
        resp.raise_for_status()
        updated = resp.json()["booking"]
        self.bus.upsert_booking(updated)
        if decision == "confirm":
            whatsapp.send_customer_update(updated, "confirmed", bus=self.bus)
        verb = "Confirmed ✅" if decision == "confirm" else "Declined ❌"
        code_part = f"{updated.get('short_code')}: " if updated.get("short_code") else ""
        return self._reply(
            owner_id,
            f"{code_part}{verb} {updated['customer_name']} · {updated['service_id']} · ₹{updated['quote_inr']} ({updated['id']}).",
        )

    def handle_message(
        self,
        owner_id: str,
        text: str = "",
        image_bytes: bytes | None = None,
        audio_bytes: bytes | None = None,
        audio_mime: str | None = None,
        media_label: str | None = None,
        is_demo: bool = False,
        slug_override: str | None = None,
    ) -> dict[str, Any]:
        """Process an inbound owner message (text, image, and/or voice note) and return replies + state."""
        clean_text = (text or "").strip()
        fallback_label = "[Voice note sent]" if audio_bytes is not None else "[Photo sent]"
        self.bus.append_mirror(
            "in",
            owner_id,
            clean_text or fallback_label,
            media_url=media_label,
        )
        sess = self.get_session(owner_id)
        with sess.lock:
            return self._handle_message_locked(
                sess,
                owner_id=owner_id,
                clean_text=clean_text,
                image_bytes=image_bytes,
                audio_bytes=audio_bytes,
                audio_mime=audio_mime,
                is_demo=is_demo,
                slug_override=slug_override,
            )

    def _handle_message_locked(
        self,
        sess: OwnerSession,
        *,
        owner_id: str,
        clean_text: str,
        image_bytes: bytes | None,
        audio_bytes: bytes | None,
        audio_mime: str | None,
        is_demo: bool,
        slug_override: str | None,
    ) -> dict[str, Any]:
        replies: list[str] = []
        checking_notice_sent = False

        # Allow short-code booking approval/decline ('A1 yes' / 'A1 no') from any state
        sc_parsed = parse_short_code_decision(clean_text) if (clean_text and image_bytes is None and audio_bytes is None) else None
        if sc_parsed is not None:
            code, decision = sc_parsed
            matches = [
                b
                for b in reversed(self.bus.snapshot()["bookings"])
                if str(b.get("short_code") or "").upper() == code
            ]
            if not matches:
                replies.append(self._reply(owner_id, f"No booking found for code {code}."))
                return {"state": sess.state, "replies": replies}
            target = next((b for b in matches if b.get("status") == "pending"), matches[0])
            expected_owner = self.find_owner_for_shop(str(target.get("shop_slug") or ""))
            if expected_owner is None or _normalize_owner_id(owner_id) != _normalize_owner_id(expected_owner):
                replies.append(
                    self._reply(
                        owner_id,
                        f"Refused: only the owner of {target.get('shop_slug') or code} can decide {code}.",
                    )
                )
                return {"state": sess.state, "replies": replies}
            if target.get("status") != "pending":
                replies.append(self._reply(owner_id, f"{code} already {target.get('status')}."))
                return {"state": sess.state, "replies": replies}
            stored_rt = (
                os.environ.get("RUNTIME_PUBLIC_URL")
                or self._stored_runtime_url()
                or ""
            ).strip()
            target_rt = (sess.runtime_url or stored_rt or self._rt_url()).rstrip("/")
            replies.append(self._decide_pending_booking(owner_id, decision, target, target_rt))
            return {"state": sess.state, "replies": replies}

        if (
            clean_text.strip().upper() == "RETRY"
            and image_bytes is None
            and audio_bytes is None
            and sess.spec is not None
            and (sess.retry_readback_pending or sess.retry_staging_pending)
        ):
            return self._handle_retry(sess, owner_id)

        vn_result = None
        if audio_bytes is not None:
            if sess.spec is not None and sess.state in ("awaiting_rules", "answering_questions"):
                checking_notice_sent = self._send_checking_notice_once(owner_id, already_sent=checking_notice_sent)
            try:
                vn_result = extract.extract_voice_rules(audio_bytes, mime_type=audio_mime)
            except Exception as exc:
                logger.warning("Voice rules extraction failed for %s: %s", owner_id, exc)
                replies.append(
                    self._reply(
                        owner_id,
                        "Could not process your voice note just now because the AI service is busy. Please resend it in a minute.",
                    )
                )
                return {"state": sess.state, "replies": replies}
            sess.voice_transcript = _merge_text_lines(sess.voice_transcript, vn_result.transcript)
            for oq in vn_result.open_questions:
                if oq and oq not in sess.open_questions:
                    sess.open_questions.append(oq)
            voice_rules = vn_result.rules_text.strip() or vn_result.transcript.strip()
            sess.owner_rules_text = _merge_text_lines(sess.owner_rules_text, voice_rules)

        if image_bytes is not None:
            try:
                spec = extract.extract_shop_spec(image_bytes)
            except Exception as exc:
                logger.warning("Shop spec extraction failed for %s: %s", owner_id, exc)
                replies.append(
                    self._reply(
                        owner_id,
                        "Could not read your price-list photo just now because the AI service is busy. Please resend it in a minute.",
                    )
                )
                return {"state": sess.state, "replies": replies}
            merged_rules = _merge_text_lines(sess.owner_rules_text, spec.owner_rules_text or "")
            updates: dict[str, Any] = {
                "owner_whatsapp": owner_id,
                "owner_rules_text": merged_rules,
                "voice_transcript": sess.voice_transcript,
            }
            if is_demo and not spec.is_demo:
                updates["is_demo"] = True
            requested_slug = slug_override.strip() if (slug_override and slug_override.strip()) else spec.slug
            updates["slug"] = self._allocate_slug_for_owner(requested_slug, owner_id)
            spec = spec.model_copy(update=updates)
            sess.spec = spec
            sess.image_bytes = image_bytes
            sess.owner_rules_text = merged_rules
            if clean_text:
                sess.raw_owner_text = _merge_text_lines(sess.raw_owner_text, clean_text)
            sess.state = "confirm_reading"
            self.register_shop_owner(spec.slug, owner_id)
            self.bus.update_pipeline(
                "extract",
                {
                    "status": "done",
                    "shop_name": spec.name,
                    "slug": spec.slug,
                    "service_count": len(spec.services),
                },
            )
            replies.append(self._reply(owner_id, extract.reading_message(spec)))
            out: dict[str, Any] = {"state": sess.state, "replies": replies, "spec": spec.model_dump()}
            if vn_result is not None:
                out["voice_rules"] = vn_result.model_dump()
            return out

        if audio_bytes is not None:
            assert vn_result is not None
            combined = vn_result.rules_text.strip() or vn_result.transcript.strip()
            if sess.spec is not None:
                sess.spec = sess.spec.model_copy(
                    update={
                        "voice_transcript": sess.voice_transcript,
                        "owner_rules_text": sess.owner_rules_text,
                    }
                )
                if sess.state in ("awaiting_rules", "answering_questions"):
                    sess.state = "awaiting_rules"
                    clean_text = sess.owner_rules_text
                elif sess.state == "confirm_reading":
                    replies.append(
                        self._reply(
                            owner_id,
                            f"Heard voice note: {vn_result.transcript}\nRules saved. Reply 1 to approve the price list reading (or e.g. 2=200 to fix).",
                        )
                    )
                    return {"state": sess.state, "replies": replies, "voice_rules": vn_result.model_dump()}
                else:
                    replies.append(
                        self._reply(owner_id, f"Heard voice note: {vn_result.transcript}\nRules: {combined}")
                    )
                    return {"state": sess.state, "replies": replies, "voice_rules": vn_result.model_dump()}
            else:
                replies.append(
                    self._reply(
                        owner_id,
                        f"Heard your rules: {combined}\nNow send one photo of your price list to continue.",
                    )
                )
                return {"state": sess.state, "replies": replies, "voice_rules": vn_result.model_dump()}

        if sess.state in ("new", "awaiting_photo"):
            if clean_text in ("1", "2"):
                pending = [
                    b
                    for b in reversed(self.bus.snapshot()["bookings"])
                    if b.get("status") == "pending"
                    and (
                        (shop_owner := self.find_owner_for_shop(str(b.get("shop_slug") or ""))) is not None
                        and _normalize_owner_id(shop_owner) == _normalize_owner_id(owner_id)
                    )
                ]
                if pending:
                    stored_rt = self._stored_runtime_url()
                    target_rt = (sess.runtime_url or stored_rt or self._rt_url()).rstrip("/")
                    replies.append(
                        self._decide_pending_booking(owner_id, clean_text, pending[0], target_rt)
                    )
                    return {"state": sess.state, "replies": replies}
            sess.state = "awaiting_photo"
            if (
                clean_text
                and clean_text.lower() not in _GREETING_WORDS
                and not re.fullmatch(r"\d+", clean_text)
            ):
                sess.raw_owner_text = _merge_text_lines(sess.raw_owner_text, clean_text)
                sess.owner_rules_text = _merge_text_lines(sess.owner_rules_text, clean_text)
                replies.append(
                    self._reply(
                        owner_id,
                        f"Saved your rules: {clean_text}\nNow send one photo of your shop's price list to get started.",
                    )
                )
            else:
                replies.append(
                    self._reply(
                        owner_id,
                        "Welcome to Signboard! Send one photo of your shop's price list to get started.",
                    )
                )
            return {"state": sess.state, "replies": replies}

        if sess.state == "confirm_reading":
            assert sess.spec is not None
            if clean_text.lower() in ("1", "ok", "yes", "approve"):
                sess.state = "awaiting_rules"
                self.bus.update_pipeline("owner_check", {"status": "approved", "spec_version": sess.spec.spec_version})
                saved_rules = _merge_text_lines(sess.voice_transcript, sess.raw_owner_text).strip()
                if saved_rules:
                    preview = _truncate_words(saved_rules, 160)
                    sep = "" if preview.endswith("...") else "."
                    replies.append(
                        self._reply(
                            owner_id,
                            f"I have your rules: {preview}{sep} Reply 1 to keep them, or send more.",
                        )
                    )
                else:
                    replies.append(
                        self._reply(
                            owner_id,
                            "Any rules? e.g. closed Tuesday, after 7pm ₹50 extra, chairs: 2. Or reply 0 for none.",
                        )
                    )
            elif re.search(r"\d+\s*=\s*\d+", clean_text):
                sess.spec = extract.apply_corrections(sess.spec, clean_text)
                self.bus.update_pipeline("extract", {"status": "corrected", "spec_version": sess.spec.spec_version})
                replies.append(self._reply(owner_id, extract.reading_message(sess.spec)))
            else:
                replies.append(
                    self._reply(owner_id, "Reply 1 to approve, or e.g. 2=200 to fix.")
                )
            return {"state": sess.state, "replies": replies}

        if sess.state == "awaiting_rules":
            assert sess.spec is not None
            sess.retry_readback_pending = False
            sess.retry_staging_pending = False
            if audio_bytes is None:
                has_saved_rules = bool((sess.raw_owner_text or sess.voice_transcript or "").strip())
                if clean_text.lower() in ("0", "none", "no") or (
                    has_saved_rules and clean_text.lower() in ("1", "ok", "yes", "keep")
                ):
                    typed_rule = ""
                else:
                    typed_rule = clean_text
                if typed_rule:
                    sess.raw_owner_text = _merge_text_lines(sess.raw_owner_text, typed_rule)
                    sess.owner_rules_text = _merge_text_lines(sess.owner_rules_text, typed_rule)
            rules_text = sess.owner_rules_text
            chairs_match = re.search(
                r"(?:chairs\s*[:=]\s*(\d+)|(\d+)\s*chairs?)",
                rules_text,
                flags=re.IGNORECASE,
            )
            new_chairs = int(chairs_match.group(1) or chairs_match.group(2)) if chairs_match else sess.spec.chairs
            sess.spec = sess.spec.model_copy(
                update={"owner_rules_text": rules_text, "chairs": max(1, new_chairs)}
            )

            checking_notice_sent = self._send_checking_notice_once(owner_id, already_sent=checking_notice_sent)
            staged = self._run_staging_safe(sess, owner_id, rules_text)
            if staged is None:
                return {"state": sess.state, "replies": [self.bus.snapshot()["mirror_log"][-1]["text"]]}
            _, report = staged

            if report.failures:
                err_lines = "\n".join(f"- {f}" for f in report.failures[:5])
                replies.append(
                    self._reply(
                        owner_id,
                        f"Staging checks found issues:\n{err_lines}\nPlease clarify your rules and try again.",
                    )
                )
                return {"state": sess.state, "replies": replies}

            if report.owner_questions:
                sess.pending_questions = list(report.owner_questions)
                sess.state = "answering_questions"
                q_lines = "\n".join(
                    f"{i}) {q}" for i, q in enumerate(sess.pending_questions, start=1)
                )
                replies.append(
                    self._reply(
                        owner_id,
                        f"Quick questions before going live:\n{q_lines}\nReply with your answers.",
                    )
                )
                return {"state": sess.state, "replies": replies}

            return self._finish_after_staging(sess, owner_id, report, notice_sent=checking_notice_sent)

        if sess.state == "answering_readback":
            assert sess.spec is not None
            sess.retry_readback_pending = False
            sess.retry_staging_pending = False
            all_pending_rb = list(sess.pending_readback) or (
                list(sess.last_readback.disagreements) if sess.last_readback else []
            )
            active_batch = list(sess.pending_readback_batch) or all_pending_rb[:4]
            if active_batch:
                answered, remaining_idxs = parse_numbered_answers(
                    clean_text,
                    len(active_batch),
                    disagreements=active_batch,
                    questions=sess.last_readback.questions if sess.last_readback else None,
                )
                if not answered or remaining_idxs:
                    if answered:
                        clarification, _ = self._apply_readback_answers(sess, active_batch, answered)
                        if clarification:
                            sess.owner_rules_text = _merge_text_lines(sess.owner_rules_text, clarification)
                            sess.raw_owner_text = _merge_text_lines(sess.raw_owner_text, clarification)
                            sess.spec = sess.spec.model_copy(update={"owner_rules_text": sess.owner_rules_text})
                        if sess.last_readback is not None and not sess.pending_regen_needed:
                            sess.last_readback = readback.compare_readback_answers(
                                sess.last_readback.questions,
                                sess.last_readback.raw_answers,
                                sess.last_readback.published_answers,
                                settled_ids=sess.settled_readback_ids,
                            )
                            self.bus.update_pipeline("readback", sess.last_readback.model_dump())
                        remaining_set = set(remaining_idxs)
                        remaining_batch = [
                            d
                            for i, d in enumerate(active_batch, start=1)
                            if (d.item_number if d.item_number is not None else i) in remaining_set
                        ]
                        tail_pending = all_pending_rb[len(active_batch) :]
                        sess.pending_readback = remaining_batch + tail_pending
                    else:
                        sess.pending_readback = all_pending_rb

                    prefix = (
                        "Please answer every remaining item (cannot skip):\n"
                        if not answered
                        else "Thanks! Please answer the remaining item(s):\n"
                    )
                    replies.append(self._send_next_readback_batch(sess, owner_id, prefix=prefix))
                    return {"state": sess.state, "replies": replies}

                clarification, _ = self._apply_readback_answers(sess, active_batch, answered)
                if clarification:
                    sess.owner_rules_text = _merge_text_lines(sess.owner_rules_text, clarification)
                    sess.raw_owner_text = _merge_text_lines(sess.raw_owner_text, clarification)
                    sess.spec = sess.spec.model_copy(update={"owner_rules_text": sess.owner_rules_text})
                sess.pending_readback = all_pending_rb[len(active_batch) :]
                sess.pending_readback_batch = []
            else:
                if _is_unusable_answer(clean_text):
                    replies.append(
                        self._reply(owner_id, "Please provide a clear answer to settle the read-back check.")
                    )
                    return {"state": sess.state, "replies": replies}
                sess.pending_regen_needed = True
                sess.owner_rules_text = _merge_text_lines(sess.owner_rules_text, clean_text)
                sess.raw_owner_text = _merge_text_lines(sess.raw_owner_text, clean_text)
                sess.spec = sess.spec.model_copy(update={"owner_rules_text": sess.owner_rules_text})
                sess.pending_readback = []
                sess.pending_readback_batch = []

            if sess.pending_readback:
                replies.append(
                    self._send_next_readback_batch(
                        sess,
                        owner_id,
                        prefix="Thanks! Next item(s):\n",
                    )
                )
                return {"state": sess.state, "replies": replies}

            # All items in the batch(es) have been answered.
            # If every item was settled by picking the published value, nothing changes — go live directly.
            if not sess.pending_regen_needed and sess.last_readback is not None:
                rb_settled = readback.compare_readback_answers(
                    sess.last_readback.questions,
                    sess.last_readback.raw_answers,
                    sess.last_readback.published_answers,
                    settled_ids=sess.settled_readback_ids,
                )
                sess.last_readback = rb_settled
                self.bus.update_pipeline("readback", rb_settled.model_dump())
                sess.pending_requote_targets.clear()
                sess.touched_readback_ids.clear()
                if rb_settled.disagreements:
                    sess.pending_readback = self._assign_stable_readback_numbers(
                        sess,
                        list(rb_settled.disagreements),
                        reset=False,
                    )
                    replies.append(self._send_next_readback_batch(sess, owner_id))
                    return {"state": sess.state, "replies": replies}
                self._stamp_approval(sess, rb_settled)
                assert sess.last_report is not None
                return {"state": "live", "replies": self._finalize_and_go_live(sess, sess.last_report)}

            # Clear open questions once the owner answers them, regenerate rules, and re-quote ONLY touched items
            sess.open_questions = []
            checking_notice_sent = self._send_checking_notice_once(owner_id, already_sent=checking_notice_sent)
            staged = self._run_staging_safe(sess, owner_id, sess.owner_rules_text)
            if staged is None:
                return {"state": sess.state, "replies": [self.bus.snapshot()["mirror_log"][-1]["text"]]}
            _, report = staged
            if report.failures:
                err_lines = "\n".join(f"- {f}" for f in report.failures[:5])
                replies.append(
                    self._reply(
                        owner_id,
                        f"Staging found issues after your clarification:\n{err_lines}\nPlease reply again to fix.",
                    )
                )
                return {"state": sess.state, "replies": replies}

            if self._readback_fn is not None or sess.last_readback is None or not sess.last_readback.questions:
                sess.pending_regen_needed = False
                sess.pending_requote_targets.clear()
                touched = (
                    set(sess.touched_readback_ids)
                    if (sess.last_readback is not None and sess.last_readback.questions)
                    else None
                )
                return self._finish_after_staging(
                    sess,
                    owner_id,
                    report,
                    touched_ids=touched,
                    notice_sent=checking_notice_sent,
                )

            # Re-quote ONLY the changed questions against the regenerated rules
            rpath = self._latest_rules_path(sess.spec.slug)
            requote_ids = set(sess.pending_requote_targets.keys()) or set(sess.touched_readback_ids)
            recheck_qs = [q for q in sess.last_readback.questions if q.id in requote_ids]
            new_pubs = readback.answer_from_published(
                recheck_qs,
                sess.spec,
                rules_path=rpath,
                rules_source=sess.rules_source if rpath is None else None,
            )
            pub_by_id = {a.question_id: a for a in sess.last_readback.published_answers}
            for new_pub in new_pubs:
                pub_by_id[new_pub.question_id] = new_pub

            still_open_notes: list[str] = []
            for q in recheck_qs:
                new_pub = pub_by_id.get(q.id)
                target_price, target_avail, ans_val = sess.pending_requote_targets.get(q.id, (None, None, ""))
                if new_pub is None:
                    still_open_notes.append(f"Could not re-quote {q.id} after updating rules.")
                    continue
                if target_price is not None:
                    matched_owner = new_pub.available is True and new_pub.total_price_inr == target_price
                    expected_str = f"Rs {target_price}"
                elif target_avail is not None:
                    matched_owner = new_pub.available == target_avail
                    expected_str = "closed" if target_avail is False else "open"
                else:
                    exp_price, exp_avail = self._extract_explicit_target_from_words(ans_val)
                    if exp_price is not None:
                        matched_owner = new_pub.available is True and new_pub.total_price_inr == exp_price
                        expected_str = f"Rs {exp_price}"
                    elif exp_avail is not None:
                        matched_owner = new_pub.available == exp_avail
                        expected_str = "closed" if exp_avail is False else "open"
                    else:
                        matched_owner = new_pub.available is not None
                        expected_str = ans_val
                if matched_owner:
                    sess.settled_readback_ids.add(q.id)
                else:
                    got_str = readback._format_answer_summary(new_pub)
                    item_num = sess.readback_item_numbers.get(q.id, 1)
                    if new_pub.available is False:
                        keep_hint = f" Reply {item_num}=closed to keep it as published."
                    elif target_avail is False and new_pub.available is True:
                        keep_hint = f" Reply {item_num}=open to keep it as published."
                    elif new_pub.total_price_inr is not None:
                        keep_hint = f" Reply {item_num}={new_pub.total_price_inr} to keep it as published."
                    else:
                        keep_hint = ""
                    still_open_notes.append(
                        f"After updating rules, published quote is still {got_str} ({new_pub.reason}) instead of {expected_str}.{keep_hint}"
                    )

            merged_pubs = [pub_by_id[q.id] for q in sess.last_readback.questions if q.id in pub_by_id]
            rb_after = readback.compare_readback_answers(
                sess.last_readback.questions,
                sess.last_readback.raw_answers,
                merged_pubs,
                settled_ids=sess.settled_readback_ids,
            )
            sess.last_readback = rb_after
            self.bus.update_pipeline("readback", rb_after.model_dump())
            sess.pending_regen_needed = False
            sess.pending_requote_targets.clear()
            sess.touched_readback_ids.clear()

            if rb_after.disagreements:
                sess.state = "answering_readback"
                sess.pending_readback = self._assign_stable_readback_numbers(
                    sess,
                    list(rb_after.disagreements),
                    reset=False,
                )
                prefix = ("\n".join(still_open_notes) + "\n") if still_open_notes else ""
                replies.append(self._send_next_readback_batch(sess, owner_id, prefix=prefix))
                return {"state": sess.state, "replies": replies}

            self._stamp_approval(sess, rb_after)
            return {"state": "live", "replies": self._finalize_and_go_live(sess, report)}

        if sess.state == "answering_questions":
            assert sess.spec is not None
            sess.retry_readback_pending = False
            sess.retry_staging_pending = False
            pending_qs = list(sess.pending_questions)
            if pending_qs:
                answered, remaining_idxs = parse_numbered_answers(clean_text, len(pending_qs))
                if not answered or remaining_idxs:
                    if answered:
                        qa_text = "; ".join(
                            f"{pending_qs[idx - 1]} -> {answered[idx]}"
                            for idx in sorted(answered)
                        )
                        combined_rules = (
                            f"{sess.owner_rules_text}\nOwner answers: {qa_text}".strip()
                            if sess.owner_rules_text
                            else qa_text
                        )
                        sess.owner_rules_text = combined_rules
                        sess.raw_owner_text = _merge_text_lines(sess.raw_owner_text, qa_text)
                        sess.spec = sess.spec.model_copy(update={"owner_rules_text": combined_rules})
                        sess.pending_questions = [pending_qs[idx - 1] for idx in remaining_idxs]
                    q_lines = "\n".join(
                        f"{i}) {q}" for i, q in enumerate(sess.pending_questions, start=1)
                    )
                    msg_prefix = (
                        "Please answer every remaining question (cannot skip):\n"
                        if not answered
                        else "Thanks! Please answer the remaining question(s):\n"
                    )
                    replies.append(self._reply(owner_id, f"{msg_prefix}{q_lines}"))
                    return {"state": sess.state, "replies": replies}

                qa_text = "; ".join(
                    f"{pending_qs[idx - 1]} -> {answered[idx]}" for idx in sorted(answered)
                )
            else:
                if _is_unusable_answer(clean_text):
                    replies.append(self._reply(owner_id, "Please reply with your answer to continue."))
                    return {"state": sess.state, "replies": replies}
                qa_text = clean_text

            sess.pending_questions = []
            combined_rules = (
                f"{sess.owner_rules_text}\nOwner answers: {qa_text}".strip()
                if sess.owner_rules_text
                else qa_text
            )
            sess.owner_rules_text = combined_rules
            sess.raw_owner_text = _merge_text_lines(sess.raw_owner_text, qa_text)
            sess.spec = sess.spec.model_copy(update={"owner_rules_text": combined_rules})
            checking_notice_sent = self._send_checking_notice_once(owner_id, already_sent=checking_notice_sent)
            staged = self._run_staging_safe(sess, owner_id, combined_rules)
            if staged is None:
                return {"state": sess.state, "replies": [self.bus.snapshot()["mirror_log"][-1]["text"]]}
            _, report = staged
            if report.failures:
                err_lines = "\n".join(f"- {f}" for f in report.failures[:5])
                replies.append(
                    self._reply(
                        owner_id,
                        f"Staging still found issues:\n{err_lines}\nReply with updated rules to fix.",
                    )
                )
                return {"state": sess.state, "replies": replies}

            return self._finish_after_staging(sess, owner_id, report, notice_sent=checking_notice_sent)

        if sess.state == "live":
            assert sess.spec is not None
            sess.retry_readback_pending = False
            sess.retry_staging_pending = False
            if clean_text in ("1", "2"):
                pending = [
                    b
                    for b in reversed(self.bus.snapshot()["bookings"])
                    if b.get("status") == "pending"
                    and (
                        (
                            (shop_owner := self.find_owner_for_shop(str(b.get("shop_slug") or ""))) is not None
                            and _normalize_owner_id(shop_owner) == _normalize_owner_id(owner_id)
                        )
                        or (
                            b.get("shop_slug") == sess.spec.slug
                            and self.find_owner_for_shop(sess.spec.slug) is None
                        )
                    )
                ]
                if not pending:
                    replies.append(self._reply(owner_id, "No pending bookings right now."))
                    return {"state": sess.state, "replies": replies}

                stored_rt = (
                    os.environ.get("RUNTIME_PUBLIC_URL")
                    or state.load_state().get("RUNTIME_PUBLIC_URL")
                    or ""
                ).strip()
                target_rt = (sess.runtime_url or stored_rt or self._rt_url()).rstrip("/")
                replies.append(
                    self._decide_pending_booking(owner_id, clean_text, pending[0], target_rt)
                )
                return {"state": sess.state, "replies": replies}

            m = re.match(r"^price\s+(.+?)\s+(\d+)$", clean_text, flags=re.IGNORECASE)
            if m:
                query, amount = m.group(1), int(m.group(2))
                new_spec, label = extract.update_service_price(sess.spec, query, amount)
                if label is None:
                    replies.append(self._reply(owner_id, f"Could not find service matching '{query}'."))
                    return {"state": sess.state, "replies": replies}
                new_spec = new_spec.model_copy(
                    update={
                        "approved_by_owner_on": None,
                        "checked_count": 0,
                        "checked_total": 0,
                    }
                )
                prev_spec = sess.spec
                sess.spec = new_spec
                checking_notice_sent = self._send_checking_notice_once(owner_id, already_sent=checking_notice_sent)
                staged = self._run_staging_safe(sess, owner_id, sess.owner_rules_text)
                if staged is None:
                    sess.spec = prev_spec
                    return {"state": sess.state, "replies": [self.bus.snapshot()["mirror_log"][-1]["text"]]}
                _, report = staged
                if report.failures:
                    sess.spec = prev_spec
                    replies.append(
                        self._reply(owner_id, f"Price update failed staging: {'; '.join(report.failures[:3])}")
                    )
                    return {"state": sess.state, "replies": replies}
                sess.raw_owner_text = _merge_text_lines(sess.raw_owner_text, clean_text)
                touched: set[str] | None = None
                if sess.last_readback and sess.last_readback.questions:
                    q_low = query.strip().lower()
                    matched_ids = {
                        q.id
                        for q in sess.last_readback.questions
                        if (q.service_id and (q_low in q.service_id or q.service_id in q_low or q_low in q.question.lower()))
                        or q.category == "combo"
                    }
                    if matched_ids:
                        sess.touched_readback_ids.update(matched_ids)
                        touched = set(sess.touched_readback_ids)
                return self._finish_after_staging(
                    sess,
                    owner_id,
                    report,
                    touched_ids=touched,
                    live_update=(label, amount),
                    notice_sent=checking_notice_sent,
                )

            replies.append(
                self._reply(
                    owner_id,
                    "Shop is live. Reply 1 to confirm or 2 to decline pending bookings, or `price <service> <amount>` to update a rate.",
                )
            )
            return {"state": sess.state, "replies": replies}

        return {"state": sess.state, "replies": replies}

    def _load_seeded_demo_bundle(self) -> tuple[ShopSpec, str, StagingReport | None]:
        """Load the seeded demo ShopSpec, rules source, and StagingReport."""
        demo_dir = PROJECT_ROOT / "demo"
        spec_path = demo_dir / "seeded_spec.json"
        if spec_path.is_file():
            spec = ShopSpec.model_validate_json(spec_path.read_text(encoding="utf-8"))
        else:
            png_path = demo_dir / "shree_salon.png"
            spec = extract.extract_shop_spec(png_path, is_demo=True).model_copy(
                update={
                    "chairs": 2,
                    "owner_rules_text": "Tuesday closed, after 7pm ₹50 extra, 2 chairs",
                }
            )
        demo_owner = demo_shops.get_demo_owner_id()
        spec = spec.model_copy(
            update={
                "is_demo": True,
                "owner_whatsapp": demo_owner,
                "verification_label": "Demo owner (team member)",
            }
        )

        rules_path = demo_dir / "seeded_rules.py"
        if rules_path.is_file():
            rules_source = rules_path.read_text(encoding="utf-8")
        else:
            rules_files = sorted(get_settings().shop_dir(spec.slug).glob("rules_v*.py"))
            rules_source = rules_files[-1].read_text(encoding="utf-8") if rules_files else ""

        report = state.load_staging_report(spec.slug)
        if report is None:
            rep_seed = demo_dir / "seeded_staging_report.json"
            if rep_seed.is_file():
                report = StagingReport.model_validate_json(rep_seed.read_text(encoding="utf-8"))
                state.save_staging_report(spec.slug, report)
        return spec, rules_source, report

    def seed_demo_shop(self, *, clear_existing: bool = False) -> dict[str, Any]:
        """Populate the hub bus and demo-owner session with the seeded demo shop and Sandcovery report."""
        spec, rules_source, report = self._load_seeded_demo_bundle()
        st_data = state.load_state() if self._is_boxlite_mode() else {}
        rt_url = (
            os.environ.get("RUNTIME_PUBLIC_URL")
            or st_data.get("RUNTIME_PUBLIC_URL")
            or self._rt_url()
        ).strip().rstrip("/")
        live_url = f"{rt_url}/s/{spec.slug}"
        mcp_url = f"{rt_url}/s/{spec.slug}/mcp"

        demo_owner = spec.owner_whatsapp or demo_shops.get_demo_owner_id()
        with self._lock:
            if clear_existing:
                self.sessions.clear()
                self._shop_owners.clear()
                self._notified_booking_ids.clear()
                self._notified_expired_ids.clear()
                with self.bus._lock:
                    self.bus.mirror_log.clear()
                    self.bus.bookings.clear()
                    self.bus.caller_log.clear()
                    self.bus.pipeline["stages"].clear()
                    self.bus.pipeline["live_url"] = None
                    self.bus.pipeline["stage"] = "idle"

            for demo_spec, _ in demo_shops.get_demo_shop_bundles():
                self._shop_owners[demo_spec.slug] = demo_spec.owner_whatsapp or demo_owner

            sess = self.get_session(demo_owner)
            sess.state = "live"
            sess.spec = spec
            sess.owner_rules_text = spec.owner_rules_text
            sess.rules_source = rules_source
            sess.last_report = report
            sess.live_url = live_url
            sess.runtime_url = rt_url

        self.bus.update_pipeline(
            "extract",
            {
                "status": "done",
                "shop_name": spec.name,
                "slug": spec.slug,
                "service_count": len(spec.services),
            },
        )
        self.bus.update_pipeline(
            "owner_check",
            {"status": "approved", "spec_version": spec.spec_version},
        )
        self.bus.update_pipeline(
            "rules_generated",
            {"status": "done", "attempt": 1, "spec_version": spec.spec_version},
        )
        if report is not None:
            self.bus.update_pipeline("staging", report.model_dump())

        box_info = st_data.get("boxlite") or {}
        if self._is_boxlite_mode() and (box_info.get("runtime_box_id") or not _is_local_url(rt_url)):
            self.bus.update_pipeline(
                "boxlite",
                {
                    "status": "done",
                    "box_id": box_info.get("runtime_box_id") or "signboard-runtime",
                    "name": "signboard-runtime",
                    "public_url": rt_url,
                    "auto_stop": box_info.get("auto_stop", 0),
                },
            )

        self.bus.update_pipeline(
            "promoted",
            {
                "ok": True,
                "slug": spec.slug,
                "live_url": live_url,
                "mcp_url": mcp_url,
                "runtime_url": rt_url,
            },
        )

        wk_shop = ((st_data.get("wellknown") or {}).get("shops") or {}).get(spec.slug) if self._is_boxlite_mode() else None
        if isinstance(wk_shop, dict) and wk_shop.get("agent_id"):
            self.bus.update_pipeline(
                "wellknown",
                {
                    "ok": True,
                    "agent_id": wk_shop.get("agent_id"),
                    "handle": wk_shop.get("handle") or spec.slug,
                    "status": wk_shop.get("status") or "live",
                    "claimVerified": bool(wk_shop.get("claimVerified", True)),
                    "card_url": wk_shop.get("card_url"),
                },
            )

        if not self.bus.snapshot()["mirror_log"]:
            self.bus.append_mirror(
                "out",
                demo_owner,
                (
                    f"Demo shop {spec.name} is live ✅\n"
                    f"Booking link: {live_url}\n"
                    "Try clicking 'Ask an AI agent to book' above, or send a price-list photo here."
                ),
            )
        return {"ok": True, "slug": spec.slug, "live_url": live_url}

    def reset_demo_shop(self, *, sync_runtime: bool = True) -> dict[str, Any]:
        """Restore the seeded demo shop state on the Hub and optionally reset bookings on Runtime."""
        if not self._is_boxlite_mode():
            state.clear_remote_deployment_state()
            import shutil

            seed_slugs = {s.slug for s, _ in demo_shops.get_demo_shop_bundles()}
            shops_dir = get_settings().shops_dir
            if shops_dir.is_dir():
                for child in sorted(shops_dir.iterdir()):
                    if child.is_dir() and child.name not in seed_slugs:
                        shutil.rmtree(child, ignore_errors=True)
        res = self.seed_demo_shop(clear_existing=True)
        spec, rules_source, _ = self._load_seeded_demo_bundle()
        rt_url = (
            os.environ.get("RUNTIME_PUBLIC_URL")
            or self._stored_runtime_url()
            or self._rt_url()
        ).strip().rstrip("/")
        runtime_synced = False
        if sync_runtime and rt_url and rules_source:
            headers = {
                "X-Runtime-Token": self._rt_token(),
                "X-BoxLite-Skip-Preview-Warning": "true",
            }
            try:
                bundles = demo_shops.get_demo_shop_bundles()
                for d_spec, d_rules in bundles:
                    httpx.put(
                        f"{rt_url}/internal/shops/{d_spec.slug}",
                        json={"spec": d_spec.model_dump(), "rules_source": d_rules},
                        headers=headers,
                        timeout=10.0,
                        follow_redirects=True,
                    ).raise_for_status()
                    httpx.post(
                        f"{rt_url}/internal/shops/{d_spec.slug}/reset-bookings",
                        headers=headers,
                        timeout=10.0,
                        follow_redirects=True,
                    ).raise_for_status()
                runtime_synced = True
            except Exception as exc:
                logger.warning("Runtime reset during demo reset failed (%s): %s", rt_url, exc)
        self.bus.emit("demo_reset", {"slug": spec.slug, "runtime_synced": runtime_synced})
        return {**res, "runtime_synced": runtime_synced}

    def delete_shop(self, slug: str, *, sync_runtime: bool = True) -> dict[str, Any]:
        """Remove a shop's session, hub files, and runtime record (used to clean up test shops)."""
        import shutil

        with self._lock:
            to_drop = [
                oid
                for oid, sess in self.sessions.items()
                if sess.spec and sess.spec.slug == slug
            ]
            for oid in to_drop:
                del self.sessions[oid]
            with self.bus._lock:
                self.bus.bookings = [b for b in self.bus.bookings if b.get("shop_slug") != slug]
                self.bus.mirror_log = [m for m in self.bus.mirror_log if m.get("owner_id") not in to_drop]

        shop_dir = get_settings().shops_dir / slug
        hub_deleted = False
        if shop_dir.is_dir():
            shutil.rmtree(shop_dir, ignore_errors=True)
            hub_deleted = True

        runtime_deleted = False
        rt_url = (
            os.environ.get("RUNTIME_PUBLIC_URL")
            or self._stored_runtime_url()
            or self._rt_url()
        ).strip().rstrip("/")
        if sync_runtime and rt_url:
            headers = {
                "X-Runtime-Token": self._rt_token(),
                "X-BoxLite-Skip-Preview-Warning": "true",
            }
            try:
                resp = httpx.delete(
                    f"{rt_url}/internal/shops/{slug}",
                    headers=headers,
                    timeout=10.0,
                    follow_redirects=True,
                )
                resp.raise_for_status()
                runtime_deleted = bool(resp.json().get("deleted", True))
            except Exception as exc:
                logger.warning("Runtime delete for %s failed (%s): %s", slug, rt_url, exc)

        return {
            "ok": True,
            "slug": slug,
            "hub_deleted": hub_deleted,
            "runtime_deleted": runtime_deleted,
            "sessions_removed": len(to_drop),
        }
