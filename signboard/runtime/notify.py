"""Runtime -> Hub event notification helper."""

from __future__ import annotations

import logging
import os

import httpx

from signboard.models import Booking

logger = logging.getLogger(__name__)


def notify_event(event_type: str, booking: Booking) -> bool:
    """POST {type: event_type, booking} to HUB_URL/api/runtime-event."""
    hub_url = os.environ.get("HUB_URL", "").strip().rstrip("/")
    if not hub_url:
        logger.debug("HUB_URL not set; skipping runtime notification %s for %s", event_type, booking.id)
        return False

    token = os.environ.get("RUNTIME_TOKEN", "signboard-dev-token")
    url = f"{hub_url}/api/runtime-event"
    payload = {
        "type": event_type,
        "booking": booking.model_dump(),
    }
    try:
        with httpx.Client(timeout=5.0, follow_redirects=True) as client:
            resp = client.post(
                url,
                json=payload,
                headers={
                    "X-Runtime-Token": token,
                    "X-BoxLite-Skip-Preview-Warning": "true",
                },
            )
            if resp.status_code >= 400:
                logger.warning("Hub rejected runtime event (%s): %s", resp.status_code, resp.text)
                return False
            return True
    except Exception as exc:
        logger.warning("Could not notify hub at %s: %s", url, exc)
        return False


def notify_booking_requested(booking: Booking) -> bool:
    """POST {type: 'booking_requested', booking} to HUB_URL/api/runtime-event."""
    return notify_event("booking_requested", booking)


def notify_booking_expired(booking: Booking) -> bool:
    """POST {type: 'booking_expired', booking} to HUB_URL/api/runtime-event."""
    return notify_event("booking_expired", booking)
