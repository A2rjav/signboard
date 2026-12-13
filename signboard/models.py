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
    closed_days: list[int] = Field(default_factory=list)
    breaks: list[Break] = Field(default_factory=list)


class ShopSpec(BaseModel):
    slug: str
    name: str
    area: str = ""
    city: str = "Bengaluru"
    phone_display: str | None = None
    services: list[Service] = Field(default_factory=list)
    hours: Hours = Field(default_factory=Hours)
    chairs: int = Field(default=2, ge=1)
    owner_rules_text: str = ""
    currency: str = "INR"
    spec_version: int = Field(default=1, ge=1)
    is_demo: bool = False

    @field_validator("slug", mode="before")
    @classmethod
    def _normalize_slug(cls, v: str) -> str:
        return slugify(str(v))


class Booking(BaseModel):
    id: str
    shop_slug: str
    service_id: str
    variant: str | None = None
    start: str
    customer_name: str
    customer_note: str = ""
    channel: Literal["web", "agent"] = "agent"
    agent_name: str | None = None
    status: Literal["pending", "confirmed", "declined", "expired"] = "pending"
    quote_inr: int = Field(ge=0)
    created_at: str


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
