"""Rule-based lead scoring. Pure functions — no hard-coded weights.

A rule is: metric + operator (+ value) → points. Rules and the Cold/Warm/Hot
thresholds come from each workspace's `scoring_rules` / `scoring_settings`.

Example rule rows:
    website              exists              → +10
    primary_email_status eq "verified"       → +30
    reply_count          gte 1               → +30
    website              not_exists          → +20
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterable

METRICS = {
    "website", "phone", "email", "primary_email_status", "rating", "reviews_count", "reply_count",
    "click_count", "site_visit_count", "days_since_last_engagement", "niche", "source",
}
OPERATORS = {"exists", "not_exists", "eq", "neq", "gte", "lte", "in"}
NUMERIC = {"rating", "reviews_count", "reply_count", "click_count", "site_visit_count", "days_since_last_engagement"}
TEXT = {"primary_email_status", "niche", "source"}
UNUSABLE_EMAIL = {"invalid", "suppressed"}


class RuleError(ValueError):
    pass


@dataclass(frozen=True)
class Rule:
    name: str
    metric: str
    operator: str
    value: Any
    points: int


@dataclass
class ScoreResult:
    score: int
    temperature: str
    breakdown: list[dict[str, Any]] = field(default_factory=list)


def validate_rule(metric: str, operator: str, value: Any, points: Any) -> None:
    """Raises RuleError with a plain-language message."""
    if metric not in METRICS:
        raise RuleError(f"Unknown metric '{metric}'")
    if operator not in OPERATORS:
        raise RuleError(f"Unknown operator '{operator}'")
    if not isinstance(points, int) or isinstance(points, bool) or not -100 <= points <= 100:
        raise RuleError("Points must be a whole number between -100 and 100")
    if operator in ("exists", "not_exists"):
        return
    if value is None or value == "" or value == []:
        raise RuleError("This operator needs a value")
    if operator in ("gte", "lte"):
        if metric not in NUMERIC:
            raise RuleError(f"'{metric}' is not a number; use eq/neq/in")
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            raise RuleError("Value must be a number")
    if operator == "in" and not (isinstance(value, list) and all(isinstance(v, (str, int, float)) for v in value)):
        raise RuleError("Value must be a list")
    if metric in NUMERIC and operator in ("eq", "neq") and not isinstance(value, (int, float)):
        raise RuleError("Value must be a number")


def metrics_for(lead: dict[str, Any], now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    last = lead.get("last_engaged_at")
    status = lead.get("primary_email_status")
    return {
        "website": lead.get("website") or None,
        "phone": lead.get("phone") or None,
        "email": lead.get("primary_email") if status not in UNUSABLE_EMAIL else None,
        "primary_email_status": status,
        "rating": lead.get("rating"),
        "reviews_count": lead.get("reviews_count"),
        "reply_count": lead.get("reply_count") or 0,
        "click_count": lead.get("click_count") or 0,
        "site_visit_count": lead.get("site_visit_count") or 0,
        "days_since_last_engagement": (now - last).days if isinstance(last, datetime) else None,
        "niche": lead.get("niche"),
        "source": lead.get("source"),
    }


def _norm(v: Any) -> Any:
    return v.strip().lower() if isinstance(v, str) else v


def matches(rule: Rule, metrics: dict[str, Any]) -> bool:
    actual = metrics.get(rule.metric)
    op = rule.operator
    if op == "exists":
        return actual not in (None, "")
    if op == "not_exists":
        return actual in (None, "")
    if actual is None:
        return False
    if op in ("gte", "lte"):
        try:
            a, v = float(actual), float(rule.value)
        except (TypeError, ValueError):
            return False
        return a >= v if op == "gte" else a <= v
    if op == "in":
        return _norm(actual) in {_norm(x) for x in (rule.value or [])}
    if rule.metric in NUMERIC:
        try:
            equal = float(actual) == float(rule.value)
        except (TypeError, ValueError):
            return False
    else:
        equal = _norm(actual) == _norm(rule.value)
    return equal if op == "eq" else not equal


def score_lead(lead: dict[str, Any], rules: Iterable[Rule], hot_min: int, warm_min: int,
               now: datetime | None = None) -> ScoreResult:
    m = metrics_for(lead, now)
    breakdown = [{"rule": r.name, "points": r.points} for r in rules if matches(r, m)]
    score = max(0, min(100, sum(b["points"] for b in breakdown)))
    if lead.get("do_not_contact"):
        return ScoreResult(score, "cold", breakdown + [{"rule": "Do not contact", "points": 0}])
    temperature = "hot" if score >= hot_min else "warm" if score >= warm_min else "cold"
    return ScoreResult(score, temperature, breakdown)


def rules_from_rows(rows: Iterable[dict[str, Any]]) -> list[Rule]:
    return [Rule(r["name"], r["metric"], r["operator"], r.get("value"), int(r["points"]))
            for r in rows if r.get("is_active", True)]
