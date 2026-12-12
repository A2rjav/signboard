"""Per-owner WhatsApp/mirror conversation state machine."""

from __future__ import annotations

import logging
import os
import re
import threading
from dataclasses import dataclass, field
from typing import Any, Callable

import httpx

from signboard import extract
from signboard.config import get_settings
from signboard.hub import pipeline, whatsapp
from signboard.hub.whatsapp import HubEventBus
from signboard.models import ShopSpec, StagingReport

logger = logging.getLogger(__name__)


@dataclass
class OwnerSession:
    owner_id: str
    state: str = "new"
    spec: ShopSpec | None = None
    owner_rules_text: str = ""
    rules_source: str = ""
    last_report: StagingReport | None = None
    live_url: str | None = None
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

    def _reply(self, owner_id: str, text: str) -> str:
        whatsapp.send(owner_id, text, bus=self.bus)
        return text

    def _finalize_and_go_live(self, sess: OwnerSession, report: StagingReport) -> list[str]:
        assert sess.spec is not None
        promoted = pipeline.promote_to_runtime(
            spec=sess.spec,
            rules_source=sess.rules_source,
            runtime_url=self._rt_url(),
            runtime_token=self._rt_token(),
            bus=self.bus,
        )
        sess.live_url = promoted["live_url"]
        sess.state = "live"
        gap_note = ""
        if report.demand_gaps:
            gap_note = f"\nTip: Customers often ask for {', '.join(report.demand_gaps[:3])} — add prices anytime."
        msg = (
            f"You're live ✅ Booking link: {sess.live_url}. "
            f"AI assistants can now find you via MCP ({promoted['mcp_url']}).{gap_note}"
        )
        return [self._reply(sess.owner_id, msg)]

    def handle_message(
        self,
        owner_id: str,
        text: str = "",
        image_bytes: bytes | None = None,
        media_label: str | None = None,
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
                decision = "confirm" if clean_text == "1" else "decline"
                pending = [
                    b
                    for b in reversed(self.bus.snapshot()["bookings"])
                    if b.get("shop_slug") == sess.spec.slug and b.get("status") == "pending"
                ]
                if not pending:
                    replies.append(self._reply(owner_id, "No pending bookings right now."))
                    return {"state": sess.state, "replies": replies}

                target = pending[0]
                resp = httpx.post(
                    f"{self._rt_url()}/internal/bookings/{target['id']}/decision",
                    json={"decision": decision},
                    headers={"X-Runtime-Token": self._rt_token()},
                    timeout=10.0,
                )
                resp.raise_for_status()
                updated = resp.json()["booking"]
                self.bus.upsert_booking(updated)
                verb = "Confirmed ✅" if decision == "confirm" else "Declined ❌"
                replies.append(
                    self._reply(
                        owner_id,
                        f"{verb} {updated['customer_name']} · {updated['service_id']} · ₹{updated['quote_inr']} ({updated['id']}).",
                    )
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
                    runtime_url=self._rt_url(),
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
