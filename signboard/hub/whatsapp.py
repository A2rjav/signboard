"""WhatsApp mirror + optional Twilio sender and SSE event bus."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

logger = logging.getLogger(__name__)
IST = timezone(timedelta(hours=5, minutes=30))


class HubEventBus:
    """Thread-safe mirror log and SSE broadcast bus."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.mirror_log: list[dict[str, Any]] = []
        self.pipeline: dict[str, Any] = {
            "stage": "idle",
            "stages": {},
            "live_url": None,
        }
        self.bookings: list[dict[str, Any]] = []
        self.caller_log: list[dict[str, Any]] = []
        self.caller_running: bool = False
        self._subscribers: list[tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]]]] = []

    def subscribe(self) -> tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]]]:
        loop = asyncio.get_running_loop()
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=200)
        with self._lock:
            self._subscribers.append((loop, q))
        return loop, q

    def unsubscribe(self, sub: tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]]]) -> None:
        with self._lock:
            if sub in self._subscribers:
                self._subscribers.remove(sub)

    def emit(self, event_type: str, data: Any) -> None:
        payload = {"type": event_type, "data": data, "ts": datetime.now(IST).isoformat()}
        with self._lock:
            subs = list(self._subscribers)
        for loop, q in subs:
            if loop.is_closed():
                continue
            try:
                loop.call_soon_threadsafe(q.put_nowait, payload)
            except Exception:
                pass

    def append_mirror(
        self,
        direction: str,
        owner_id: str,
        text: str,
        media_url: str | None = None,
    ) -> dict[str, Any]:
        entry = {
            "id": uuid.uuid4().hex[:10],
            "direction": direction,
            "owner_id": owner_id,
            "text": text,
            "media_url": media_url,
            "ts": datetime.now(IST).isoformat(),
        }
        with self._lock:
            self.mirror_log.append(entry)
        self.emit("mirror_message", entry)
        return entry

    def update_pipeline(self, stage: str, detail: dict[str, Any]) -> None:
        with self._lock:
            self.pipeline["stage"] = stage
            self.pipeline["stages"][stage] = detail
            if "live_url" in detail and detail["live_url"]:
                self.pipeline["live_url"] = detail["live_url"]
            snapshot = json.loads(json.dumps(self.pipeline))
        self.emit("pipeline_update", snapshot)

    def upsert_booking(self, booking: dict[str, Any]) -> None:
        with self._lock:
            idx = next((i for i, b in enumerate(self.bookings) if b.get("id") == booking.get("id")), None)
            if idx is None:
                self.bookings.insert(0, booking)
            else:
                self.bookings[idx] = booking
        self.emit("booking_updated", booking)

    def append_caller_step(self, step: dict[str, Any]) -> dict[str, Any]:
        entry = {"ts": datetime.now(IST).isoformat(), **step}
        with self._lock:
            self.caller_log.append(entry)
        self.emit("caller_step", entry)
        return entry

    def set_caller_running(self, running: bool) -> None:
        with self._lock:
            self.caller_running = running
        self.emit("caller_status", {"running": running})

    def clear_caller_log(self) -> None:
        with self._lock:
            self.caller_log.clear()
        self.emit("caller_cleared", {})

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "mirror_log": list(self.mirror_log),
                "pipeline": json.loads(json.dumps(self.pipeline)),
                "bookings": list(self.bookings),
                "caller_log": list(self.caller_log),
                "caller_running": self.caller_running,
            }


MAX_WHATSAPP_CHARS = 1480


def split_whatsapp_message(text: str, max_chars: int = MAX_WHATSAPP_CHARS) -> list[str]:
    """Split an outgoing WhatsApp message into chunks strictly under 1,500 chars."""
    if len(text) <= max_chars:
        return [text]
    chunks: list[str] = []
    cur = ""
    for line in text.splitlines(keepends=True):
        if len(line) > max_chars:
            if cur:
                chunks.append(cur.rstrip("\n"))
                cur = ""
            start = 0
            while start < len(line):
                chunks.append(line[start : start + max_chars].rstrip("\n"))
                start += max_chars
            continue
        if len(cur) + len(line) > max_chars:
            if cur:
                chunks.append(cur.rstrip("\n"))
            cur = line
        else:
            cur += line
    if cur:
        chunks.append(cur.rstrip("\n"))
    return [c for c in chunks if c] or [text[:max_chars]]


def send(
    to: str,
    text: str,
    media_url: str | None = None,
    bus: HubEventBus | None = None,
) -> dict[str, Any]:
    """Send an outbound WhatsApp message (mirror log + Twilio if configured), kept under 1,500 chars."""
    sid = os.environ.get("TWILIO_ACCOUNT_SID", "").strip()
    token = os.environ.get("TWILIO_AUTH_TOKEN", "").strip()
    from_num = os.environ.get("TWILIO_WHATSAPP_FROM", "").strip()

    chunks = split_whatsapp_message(text, max_chars=MAX_WHATSAPP_CHARS)
    twilio_sid: str | None = None
    last_entry: dict[str, Any] = {}
    for idx, chunk in enumerate(chunks):
        chunk_media = media_url if idx == 0 else None
        if sid and token and from_num and to.startswith("whatsapp:"):
            try:
                from twilio.rest import Client

                client = Client(sid, token)
                kwargs: dict[str, Any] = {"from_": from_num, "to": to, "body": chunk}
                if chunk_media:
                    kwargs["media_url"] = [chunk_media]
                msg = client.messages.create(**kwargs)
                twilio_sid = msg.sid
            except Exception as exc:
                logger.warning("Twilio send failed (mirror still recorded): %s", exc)

        last_entry = (
            bus.append_mirror("out", to, chunk, media_url=chunk_media)
            if bus
            else {
                "direction": "out",
                "owner_id": to,
                "text": chunk,
                "media_url": chunk_media,
            }
        )
    return {"ok": True, "twilio_sid": twilio_sid, "entry": last_entry, "chunks": len(chunks)}


def _normalize_phone(phone: str | None) -> str:
    if not phone:
        return ""
    cleaned = phone.strip()
    if cleaned.lower().startswith("whatsapp:"):
        cleaned = cleaned.split(":", 1)[1].strip()
    return "".join(ch for ch in cleaned if ch.isdigit() or ch == "+")


def is_customer_phone_allowlisted(phone: str | None) -> bool:
    """Check whether a customer phone number is on WHATSAPP_CUSTOMER_ALLOWLIST."""
    from signboard.config import get_settings

    normalized = _normalize_phone(phone)
    if not normalized:
        return False
    allowlist = get_settings().whatsapp_customer_allowlist
    if not allowlist:
        return False
    return normalized in allowlist


def send_customer_update(
    booking: dict[str, Any],
    status: str,
    bus: HubEventBus | None = None,
) -> dict[str, Any]:
    """Send customer WhatsApp message ONLY for 'confirmed' and 'expired' statuses, allowlist-gated."""
    if status not in ("confirmed", "expired"):
        return {"ok": True, "sent": False, "reason": f"Customer notifications disabled for status '{status}'."}

    phone = _normalize_phone(booking.get("customer_phone"))
    if not phone:
        return {"ok": True, "sent": False, "reason": "No customer_phone on booking."}
    if not is_customer_phone_allowlisted(phone):
        return {"ok": True, "sent": False, "reason": "Customer phone not in WHATSAPP_CUSTOMER_ALLOWLIST."}

    code = booking.get("short_code") or booking.get("id") or ""
    svc = booking.get("service_id") or "service"
    if booking.get("variant"):
        svc = f"{svc} ({booking['variant']})"
    if status == "confirmed":
        text = (
            f"Confirmed ✅ ({code}): {svc} at {booking.get('shop_slug', 'shop')} "
            f"· {booking.get('start', '')} · ₹{booking.get('quote_inr', '')}."
        )
    else:
        text = (
            f"Expired ⏰ ({code}): your temporary hold for {svc} at {booking.get('shop_slug', 'shop')} "
            "expired before the owner confirmed. The slot has been released — please request again anytime."
        )

    res = send(f"whatsapp:{phone}", text, bus=bus)
    return {**res, "sent": True, "status": status, "to": f"whatsapp:{phone}"}
