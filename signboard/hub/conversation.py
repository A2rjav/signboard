"""Per-owner WhatsApp/mirror conversation state machine."""

from __future__ import annotations

import logging
import os
import re
import threading
from dataclasses import dataclass, field
from typing import Any, Callable

from urllib.parse import urlparse

import httpx

from signboard import extract, state
from signboard.config import get_settings
from signboard.hub import pipeline, whatsapp
from signboard.hub.whatsapp import HubEventBus
from signboard.models import ShopSpec, StagingReport

logger = logging.getLogger(__name__)


def _is_local_url(url: str) -> bool:
    if not url:
        return True
    host = (urlparse(url).hostname or "").lower()
    return host in {"", "127.0.0.1", "localhost", "0.0.0.0", "::1"}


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
    return (
        f"New booking request 🔔 {booking.get('customer_name')} (via {via}) · "
        f"{svc} · {when_str} · ₹{booking.get('quote_inr')}. "
        "Reply 1 to confirm, 2 to decline."
    )


@dataclass
class OwnerSession:
    owner_id: str
    state: str = "new"
    spec: ShopSpec | None = None
    owner_rules_text: str = ""
    rules_source: str = ""
    last_report: StagingReport | None = None
    live_url: str | None = None
    runtime_url: str | None = None
    pending_questions: list[str] = field(default_factory=list)


class ConversationEngine:
    """State machine managing owner onboarding and live booking approvals."""

    def __init__(
        self,
        bus: HubEventBus,
        runtime_url: str | None = None,
        runtime_token: str | None = None,
        staging_fn: Callable[[ShopSpec, str], StagingReport] | None = None,
    ) -> None:
        self.bus = bus
        self._runtime_url = runtime_url
        self._runtime_token = runtime_token
        self._staging_fn = staging_fn
        self._lock = threading.RLock()
        self.sessions: dict[str, OwnerSession] = {}
        self._notified_booking_ids: set[str] = set()

    def _rt_url(self) -> str:
        return (
            self._runtime_url
            or os.environ.get("RUNTIME_URL")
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

    def find_owner_for_shop(self, shop_slug: str) -> str | None:
        with self._lock:
            for owner_id, sess in self.sessions.items():
                if sess.spec and sess.spec.slug == shop_slug:
                    return owner_id
            if self.sessions:
                return next(iter(self.sessions))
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
        owner_id = self.find_owner_for_shop(booking.get("shop_slug", "")) or "demo-owner"
        whatsapp.send(owner_id, format_booking_alert(booking), bus=self.bus)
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
                if sess.runtime_url and (force_poll or (hub_is_local and not _is_local_url(sess.runtime_url))):
                    if sess.runtime_url not in targets:
                        targets.append(sess.runtime_url)
        if (deploy_boxlite and hub_is_local) or force_poll:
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
                        if self.notify_booking_requested(booking) is not None:
                            notified += 1
            except Exception as exc:
                logger.debug("Polling runtime %s failed: %s", rt_url, exc)
        return notified

    def _reply(self, owner_id: str, text: str) -> str:
        whatsapp.send(owner_id, text, bus=self.bus)
        return text

    def _finalize_and_go_live(self, sess: OwnerSession, report: StagingReport) -> list[str]:
        assert sess.spec is not None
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
        msg = f"You're live ✅ Booking link: {sess.live_url}. {wk_note}{gap_note}"
        return [self._reply(sess.owner_id, msg)]

    def _decide_pending_booking(
        self,
        owner_id: str,
        clean_text: str,
        target: dict[str, Any],
        target_rt: str,
    ) -> str:
        """Send a confirm/decline decision to the shop runtime and reply to the owner."""
        decision = "confirm" if clean_text == "1" else "decline"
        resp = httpx.post(
            f"{target_rt.rstrip('/')}/internal/bookings/{target['id']}/decision",
            json={"decision": decision},
            headers={
                "X-Runtime-Token": self._rt_token(),
                "X-BoxLite-Skip-Preview-Warning": "true",
            },
            timeout=10.0,
        )
        resp.raise_for_status()
        updated = resp.json()["booking"]
        self.bus.upsert_booking(updated)
        verb = "Confirmed ✅" if decision == "confirm" else "Declined ❌"
        return self._reply(
            owner_id,
            f"{verb} {updated['customer_name']} · {updated['service_id']} · ₹{updated['quote_inr']} ({updated['id']}).",
        )

    def handle_message(
        self,
        owner_id: str,
        text: str = "",
        image_bytes: bytes | None = None,
        media_label: str | None = None,
        is_demo: bool = False,
    ) -> dict[str, Any]:
        """Process an inbound owner message (text and/or image) and return replies + state."""
        clean_text = (text or "").strip()
        self.bus.append_mirror(
            "in",
            owner_id,
            clean_text or "[Photo sent]",
            media_url=media_label,
        )
        sess = self.get_session(owner_id)
        replies: list[str] = []

        if image_bytes is not None:
            spec = extract.extract_shop_spec(image_bytes)
            if is_demo and not spec.is_demo:
                spec = spec.model_copy(update={"is_demo": True})
            sess.spec = spec
            sess.owner_rules_text = spec.owner_rules_text or ""
            sess.state = "confirm_reading"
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
            return {"state": sess.state, "replies": replies, "spec": spec.model_dump()}

        if sess.state in ("new", "awaiting_photo"):
            if clean_text in ("1", "2"):
                pending = [
                    b
                    for b in reversed(self.bus.snapshot()["bookings"])
                    if b.get("status") == "pending"
                ]
                if pending:
                    stored_rt = (state.load_state().get("RUNTIME_PUBLIC_URL") or "").strip()
                    target_rt = (sess.runtime_url or stored_rt or self._rt_url()).rstrip("/")
                    replies.append(
                        self._decide_pending_booking(owner_id, clean_text, pending[0], target_rt)
                    )
                    return {"state": sess.state, "replies": replies}
            sess.state = "awaiting_photo"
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
            rules_text = "" if clean_text in ("0", "none", "no") else clean_text
            sess.owner_rules_text = rules_text
            chairs_match = re.search(
                r"(?:chairs\s*[:=]\s*(\d+)|(\d+)\s*chairs?)",
                rules_text,
                flags=re.IGNORECASE,
            )
            new_chairs = int(chairs_match.group(1) or chairs_match.group(2)) if chairs_match else sess.spec.chairs
            sess.spec = sess.spec.model_copy(
                update={"owner_rules_text": rules_text, "chairs": max(1, new_chairs)}
            )

            rules_source, report = pipeline.run_rules_and_staging(
                sess.spec,
                rules_text,
                bus=self.bus,
                staging_fn=self._staging_fn,
            )
            sess.rules_source = rules_source
            sess.last_report = report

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
                        f"Quick questions before going live:\n{q_lines}\nReply with your answers, or 0 to skip.",
                    )
                )
                return {"state": sess.state, "replies": replies}

            replies.extend(self._finalize_and_go_live(sess, report))
            return {"state": sess.state, "replies": replies}

        if sess.state == "answering_questions":
            assert sess.spec is not None
            if clean_text in ("0", "skip"):
                report = sess.last_report
                assert report is not None
                replies.extend(self._finalize_and_go_live(sess, report))
                return {"state": sess.state, "replies": replies}

            combined_rules = (
                f"{sess.owner_rules_text}\nOwner answers: {clean_text}".strip()
                if sess.owner_rules_text
                else clean_text
            )
            sess.owner_rules_text = combined_rules
            sess.spec = sess.spec.model_copy(update={"owner_rules_text": combined_rules})
            rules_source, report = pipeline.run_rules_and_staging(
                sess.spec,
                combined_rules,
                bus=self.bus,
                staging_fn=self._staging_fn,
            )
            sess.rules_source = rules_source
            sess.last_report = report
            if report.failures:
                err_lines = "\n".join(f"- {f}" for f in report.failures[:5])
                replies.append(
                    self._reply(
                        owner_id,
                        f"Staging still found issues:\n{err_lines}\nReply with updated rules or 0 to skip.",
                    )
                )
                return {"state": sess.state, "replies": replies}

            replies.extend(self._finalize_and_go_live(sess, report))
            return {"state": sess.state, "replies": replies}

        if sess.state == "live":
            assert sess.spec is not None
            if clean_text in ("1", "2"):
                pending = [
                    b
                    for b in reversed(self.bus.snapshot()["bookings"])
                    if b.get("shop_slug") == sess.spec.slug and b.get("status") == "pending"
                ]
                if not pending:
                    replies.append(self._reply(owner_id, "No pending bookings right now."))
                    return {"state": sess.state, "replies": replies}

                target_rt = (sess.runtime_url or self._rt_url()).rstrip("/")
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
                sess.spec = new_spec
                rules_source, report = pipeline.run_rules_and_staging(
                    sess.spec,
                    sess.owner_rules_text,
                    bus=self.bus,
                    staging_fn=self._staging_fn,
                )
                sess.rules_source = rules_source
                sess.last_report = report
                if report.failures:
                    replies.append(
                        self._reply(owner_id, f"Price update failed staging: {'; '.join(report.failures[:3])}")
                    )
                    return {"state": sess.state, "replies": replies}
                pipeline.promote_to_runtime(
                    sess.spec,
                    sess.rules_source,
                    runtime_url=sess.runtime_url or self._rt_url(),
                    runtime_token=self._rt_token(),
                    bus=self.bus,
                )
                replies.append(
                    self._reply(owner_id, f"Updated {label} to ₹{amount} and re-published live ✅")
                )
                return {"state": sess.state, "replies": replies}

            replies.append(
                self._reply(
                    owner_id,
                    "Shop is live. Reply 1 to confirm or 2 to decline pending bookings, or `price <service> <amount>` to update a rate.",
                )
            )
            return {"state": sess.state, "replies": replies}

        return {"state": sess.state, "replies": replies}
