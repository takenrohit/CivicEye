"""Road-report lifecycle: active/expired/cleared states, TTL per type, reconfirm."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from ..extensions import db
from ..models import RoadReport, ReportConfirmation, utcnow


def compute_expires_at(report_type: str, ttl_map: dict[str, int] | None = None) -> datetime:
    """Compute the expiry timestamp for a new report of the given type."""
    from ..models import REPORT_TTL_MIN
    ttl_map = ttl_map or REPORT_TTL_MIN
    minutes = ttl_map.get(report_type, 60)
    return utcnow() + timedelta(minutes=minutes)


def extend_expiry(report: RoadReport, ttl_map: dict[str, int] | None = None) -> datetime:
    """Extend a report's expiry by its type's reconfirm TTL."""
    ttl_map = ttl_map or {}
    minutes = ttl_map.get(report.type, 30)
    report.expires_at = report.expires_at + timedelta(minutes=minutes)
    return report.expires_at


def apply_expiry_on_read() -> int:
    """Mark reports whose expires_at is in the past as 'expired' (no scheduler needed).

    Returns the number of rows updated. Safe to call on every request.
    """
    now = utcnow()
    rows = db.session.execute(
        db.select(RoadReport).where(
            RoadReport.status == "active",
            RoadReport.expires_at <= now,
        )
    ).scalars().all()
    for r in rows:
        r.status = "expired"
    if rows:
        db.session.commit()
    return len(rows)


def record_vote(report: RoadReport, user_id: int, vote: str) -> bool:
    """Record a confirm/dismiss vote. Returns False if user already voted."""
    if vote not in ("confirm", "dismiss"):
        raise ValueError("vote must be 'confirm' or 'dismiss'")
    existing = db.session.execute(
        db.select(ReportConfirmation).where(
            ReportConfirmation.report_id == report.id,
            ReportConfirmation.user_id == user_id,
        )
    ).scalar_one_or_none()
    if existing is not None:
        return False
    db.session.add(ReportConfirmation(report_id=report.id, user_id=user_id, vote=vote))
    if vote == "confirm":
        report.confirm_count += 1
    else:
        report.dismiss_count += 1
    db.session.commit()
    return True


def escalate_to_complaint(report: RoadReport, category: str, description: str,
                          reporter_id: int, consent_given_at: datetime,
                          observed_at: datetime | None = None) -> int | None:
    """Escalate a pothole/waterlogging report into a Phase 1 Complaint.

    Returns the new complaint id, or None if already escalated.
    """
    if report.complaint_id is not None:
        return None
    from ..models import Complaint  # local import to avoid circularity
    obs = observed_at or report.created_at
    complaint = Complaint(
        reporter_id=reporter_id,
        description=description or f"Escalated from road report {report.public_id}.",
        landmark=None,
        observed_at=obs,
        latitude=report.latitude,
        longitude=report.longitude,
        location_source="manual",
        submitted_category=category,
        consent_given_at=consent_given_at,
        is_demo=report.is_demo,
        created_at=utcnow(),
    )
    db.session.add(complaint)
    db.session.flush()
    report.complaint_id = complaint.id
    db.session.commit()
    return complaint.id