"""Security assessment freshness. Operational policy, not a validated safety threshold."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from app.config import Settings
from app.timeutil import as_utc

CONFIRMED_CURRENT = "CONFIRMED_CURRENT"
CONFIRMED_STALE = "CONFIRMED_STALE"
UNCONFIRMED = "UNCONFIRMED"
UNAVAILABLE = "UNAVAILABLE"

REASON_MISSING_TIMESTAMP = "MISSING_TIMESTAMP"
REASON_INVALID_TIMESTAMP = "INVALID_TIMESTAMP"
REASON_SECURITY_STALE = "SECURITY_STALE"

SECURITY_STALE_STATUSES = frozenset({CONFIRMED_STALE})
FRESH_COVERAGE_STATUSES = frozenset({CONFIRMED_CURRENT, UNCONFIRMED})


@dataclass(frozen=True)
class SecurityFreshness:
    current: bool
    stale: bool
    age_hours: float | None
    assessed_at: datetime | None
    reason: str | None
    detail: str
    window_hours: float

    def as_metrics(self) -> dict[str, Any]:
        return {
            "age_hours": self.age_hours,
            "assessed_at": self.assessed_at.isoformat() if self.assessed_at is not None else None,
            "stale": self.stale,
            "current": self.current,
            "reason": self.reason,
            "window_hours": self.window_hours,
            "detail": self.detail,
        }


def security_assessment_time(risk: Any | None) -> datetime | None:
    """Evidence observation time only. Do not use ingest scanned_at as a substitute."""

    if risk is None:
        return None
    return as_utc(getattr(risk, "observed_at", None))


def is_reliable_high_critical(classified: Any, settings: Settings) -> bool:
    """True when a reliable classification is high or critical. Floors are not changed here."""

    if classified is None or not getattr(classified, "classification_reliable", False):
        return False
    band = str(getattr(classified, "risk_band", None) or getattr(classified, "observed_risk_band", None) or "").lower()
    if band in {"high", "critical"}:
        return True
    score = getattr(classified, "risk_score", None)
    if score is None:
        score = getattr(classified, "observed_risk", None)
    try:
        return score is not None and float(score) >= float(settings.security_high_risk_threshold)
    except (TypeError, ValueError):
        return False


def evaluate_security_freshness(
    risk: Any | None,
    settings: Settings,
    now: datetime,
) -> SecurityFreshness:
    window = float(settings.security_freshness_hours)
    cutoff = as_utc(now)
    if cutoff is None:
        return SecurityFreshness(
            current=False,
            stale=True,
            age_hours=None,
            assessed_at=None,
            reason=REASON_INVALID_TIMESTAMP,
            detail="Evaluation clock is missing or invalid. Security freshness fails closed.",
            window_hours=window,
        )
    if risk is None:
        return SecurityFreshness(
            current=False,
            stale=False,
            age_hours=None,
            assessed_at=None,
            reason=None,
            detail="No stored security assessment.",
            window_hours=window,
        )
    stamp = security_assessment_time(risk)
    if stamp is None:
        return SecurityFreshness(
            current=False,
            stale=True,
            age_hours=None,
            assessed_at=None,
            reason=REASON_MISSING_TIMESTAMP,
            detail="Security assessment timestamp is missing. Freshness fails closed.",
            window_hours=window,
        )
    age_hours = (cutoff - stamp).total_seconds() / 3600.0
    if age_hours < 0:
        return SecurityFreshness(
            current=False,
            stale=True,
            age_hours=round(age_hours, 4),
            assessed_at=stamp,
            reason=REASON_INVALID_TIMESTAMP,
            detail="Security assessment timestamp is after the evaluation clock. Freshness fails closed.",
            window_hours=window,
        )
    if age_hours > window:
        return SecurityFreshness(
            current=False,
            stale=True,
            age_hours=round(age_hours, 4),
            assessed_at=stamp,
            reason=REASON_SECURITY_STALE,
            detail=(
                f"Security assessment is {age_hours:.2f}h old, older than the "
                f"{window:.1f}h operational freshness window. This window is an initial "
                f"policy, not a validated market-safety threshold."
            ),
            window_hours=window,
        )
    return SecurityFreshness(
        current=True,
        stale=False,
        age_hours=round(age_hours, 4),
        assessed_at=stamp,
        reason=None,
        detail=(
            f"Security assessment is {age_hours:.2f}h old, within the "
            f"{window:.1f}h operational freshness window."
        ),
        window_hours=window,
    )
