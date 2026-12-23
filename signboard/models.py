"""Pydantic data models for Signboard."""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator


def slugify(text: str) -> str:
    """Convert arbitrary text to a lowercase URL-safe slug."""
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s or "item"


class Variant(BaseModel):
    name: str
    price_inr: int = Field(ge=0)


class Service(BaseModel):
    id: str
    name: str
    category: str = "General"
    price_inr: int | None = Field(default=None, ge=0)
    variants: list[Variant] = Field(default_factory=list)
    duration_min: int = Field(default=30, ge=1)
    notes: str | None = None
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)

    @field_validator("id", mode="before")
    @classmethod
    def _normalize_id(cls, v: str) -> str:
        return slugify(str(v))


class Break(BaseModel):
    start: str
    end: str


class Hours(BaseModel):
    open: str = "10:00"
    close: str = "20:00"
    latest_booking: str | None = None
    closed_days: list[int] = Field(default_factory=list)
    breaks: list[Break] = Field(default_factory=list)


class ShopSpec(BaseModel):
    slug: str
    name: str
    area: str = ""
    city: str = "Bengaluru"
    category_type: Literal["salon", "clinic", "tuition", "other"] = "salon"
    phone_display: str | None = None
    owner_whatsapp: str | None = None
    services: list[Service] = Field(default_factory=list)
    hours: Hours = Field(default_factory=Hours)
    chairs: int = Field(default=2, ge=1)
    owner_rules_text: str = ""
    voice_transcript: str = ""
    currency: str = "INR"
    spec_version: int = Field(default=1, ge=1)
    is_demo: bool = False
    approved_by_owner_on: str | None = None
    checked_count: int = Field(default=0, ge=0)
    checked_total: int = Field(default=0, ge=0)
    verification_label: str | None = None

    @field_validator("slug", mode="before")
    @classmethod
    def _normalize_slug(cls, v: str) -> str:
        return slugify(str(v))

    def checked_summary(self) -> str | None:
        """Return e.g. '10/10 checked, approved by owner on 2026-12-23' when approved, or demo notice when unrun."""
        parts: list[str] = []
        if self.checked_total > 0:
            parts.append(f"{self.checked_count}/{self.checked_total} checked")
        if self.approved_by_owner_on:
            parts.append(f"approved by owner on {self.approved_by_owner_on}")
        if parts:
            return ", ".join(parts)
        if self.is_demo:
            return "Seeded demo data: read-back test not run"
        return None

    def display_trust_label(self) -> str:
        """Return an honest ownership label — never an unearned 'verified' badge."""
        if self.verification_label:
            return self.verification_label
        if self.is_demo:
            return "Demo owner (team member)"
        if self.approved_by_owner_on:
            return f"Approved by owner on {self.approved_by_owner_on}"
        return "Pending owner approval"


class Booking(BaseModel):
    id: str
    shop_slug: str
    service_id: str
    variant: str | None = None
    start: str
    customer_name: str
    customer_phone: str | None = None
    customer_note: str = ""
    short_code: str | None = None
    expires_at: str | None = None
    channel: Literal["web", "agent"] = "agent"
    agent_name: str | None = None
    status: Literal["pending", "confirmed", "declined", "expired"] = "pending"
    quote_inr: int = Field(ge=0)
    created_at: str


class ReadbackQuestion(BaseModel):
    id: str
    question: str = ""
    service_id: str | None = None
    variant: str | None = None
    when_iso: str | None = None
    category: str = "booking"
    why: str = ""


class ReadbackAnswer(BaseModel):
    question_id: str
    available: bool | None = None
    total_price_inr: int | None = None
    reason: str = ""
    source: str = ""
    breakdown: list[str] = Field(default_factory=list)


class ReadbackDisagreement(BaseModel):
    question_id: str
    question: str
    raw_answer: str
    published_answer: str
    reason: str
    raw: ReadbackAnswer | None = None
    published: ReadbackAnswer | None = None
    verdict: str = "disagreement"
    item_number: int | None = None


class ReadbackItem(BaseModel):
    question_id: str
    question: str
    raw: ReadbackAnswer
    published: ReadbackAnswer
    verdict: Literal["match", "disagreement", "gap", "settled"]
    reason: str = ""


class ReadbackReport(BaseModel):
    questions: list[ReadbackQuestion] = Field(default_factory=list)
    raw_answers: list[ReadbackAnswer] = Field(default_factory=list)
    published_answers: list[ReadbackAnswer] = Field(default_factory=list)
    disagreements: list[ReadbackDisagreement] = Field(default_factory=list)
    items: list[ReadbackItem] = Field(default_factory=list)
    checked_count: int = 0
    checked_total: int = 0
    passed: bool = False
    mode: str = "gemini"


class CheckResult(BaseModel):
    name: str
    passed: bool
    detail: str = ""


class StagingReport(BaseModel):
    provider: str
    route: dict[str, Any] | None = None
    estimate: dict[str, Any] | None = None
    attempts: list[dict[str, Any]] = Field(default_factory=list)
    duration_s: float = 0.0
    fallback_reason: str | None = None
    checks: list[CheckResult] = Field(default_factory=list)
    failures: list[str] = Field(default_factory=list)
    owner_questions: list[str] = Field(default_factory=list)
    demand_gaps: list[str] = Field(default_factory=list)
