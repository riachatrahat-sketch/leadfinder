"""Request validation (pydantic). Anything not matching is rejected with 422."""
from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

_EMAIL = re.compile(r"^[a-z0-9._%+\-]+@[a-z0-9.\-]+\.[a-z]{2,24}$")
_DOMAIN = re.compile(r"^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}$")


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class SearchIn(Strict):
    niche: str = Field(min_length=2, max_length=120)
    location: str = Field(min_length=2, max_length=160)
    source: str = Field(default="google_maps", max_length=40)
    limit: int = Field(default=100, ge=1, le=500)
    find_emails: bool = True
    require_relevance: bool = True
    idempotency_key: str | None = Field(default=None, max_length=100)


class LeadFilterIn(Strict):
    niche: str | None = Field(default=None, max_length=120)
    location: str | None = Field(default=None, max_length=160)
    source: str | None = Field(default=None, max_length=40)
    temperature: Literal["cold", "warm", "hot"] | None = None
    email_status: Literal["verified", "likely_valid", "risky", "invalid", "unknown", "suppressed",
                          "unverified", "none"] | None = None
    min_score: int | None = Field(default=None, ge=0, le=100)
    max_score: int | None = Field(default=None, ge=0, le=100)
    q: str | None = Field(default=None, max_length=120)
    job_id: str | None = Field(default=None, max_length=40)


class EmailCheckIn(Strict):
    lead_ids: list[str] = Field(default_factory=list, max_length=2000)
    filters: LeadFilterIn | None = None
    force: bool = False


class LeadPatchIn(Strict):
    business_name: str | None = Field(default=None, min_length=1, max_length=300)
    niche: str | None = Field(default=None, max_length=120)
    phone: str | None = Field(default=None, max_length=40)
    do_not_contact: bool | None = None


class RuleIn(Strict):
    name: str = Field(min_length=1, max_length=80)
    metric: str
    operator: str
    value: Any = None
    points: int = Field(ge=-100, le=100)
    is_active: bool = True


class ScoringIn(Strict):
    rules: list[RuleIn] = Field(max_length=100)
    hot_min_score: int = Field(ge=1, le=100)
    warm_min_score: int = Field(ge=0, le=99)

    @field_validator("rules")
    @classmethod
    def unique_names(cls, rules: list[RuleIn]) -> list[RuleIn]:
        names = [r.name.lower() for r in rules]
        if len(names) != len(set(names)):
            raise ValueError("Rule names must be unique")
        return rules


class SuppressionIn(Strict):
    value: str = Field(min_length=3, max_length=254)
    type: Literal["email", "domain"] | None = None
    reason: Literal["unsubscribe", "bounce", "complaint", "manual", "legal_request"] = "manual"
    note: str | None = Field(default=None, max_length=500)

    @field_validator("value")
    @classmethod
    def clean(cls, v: str) -> str:
        v = v.strip().lower()
        if v.startswith("@"):
            v = v[1:]
        if not (_EMAIL.match(v) or _DOMAIN.match(v)):
            raise ValueError("Enter an e-mail address or a domain like example.com")
        return v


class WebhookIn(Strict):
    platform: Literal["instantly", "smartlead", "generic"]
    name: str = Field(default="main", min_length=1, max_length=80)


class InviteIn(Strict):
    email: str = Field(max_length=254)
    role: Literal["admin", "client"] = "client"

    @field_validator("email")
    @classmethod
    def valid_email(cls, v: str) -> str:
        v = v.strip().lower()
        if not _EMAIL.match(v):
            raise ValueError("Enter a valid e-mail address")
        return v


class MemberPatchIn(Strict):
    role: Literal["admin", "client"]


class WorkspaceIn(Strict):
    name: str = Field(min_length=1, max_length=120)
    default_country: str | None = Field(default=None, min_length=2, max_length=2)


class WorkspacePatchIn(Strict):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    default_country: str | None = Field(default=None, min_length=2, max_length=2)
    log_retention_days: int | None = Field(default=None, ge=7, le=730)
