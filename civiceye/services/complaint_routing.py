"""Bridge from reviewed complaints (photo + location) to the route planner.

When a reviewer confirms a pothole or waterlogging complaint (reviewed category
and reviewed risk set) and it is still open, a verified RoadReport is kept in
sync on the nearest road segment. When the complaint is resolved, rejected,
recategorised or its risk is cleared, the report is cleared. Routing reads only
road reports, so this is the single path from "citizen photo" to "route avoids it".
"""
from __future__ import annotations

from ..extensions import db
from ..models import ROUTING_CATEGORIES, Complaint, RoadReport, utcnow
from .report_lifecycle import compute_expires_at
from .segments import snap_to_segment
from .workflow import OPEN_STATUSES

MAX_SNAP_M = 25.0  # a complaint further than this from any mapped road does not affect routing


def routing_state(c: Complaint) -> dict:
    """Explain whether a complaint currently affects routing (for the review page)."""
    report = RoadReport.query.filter_by(complaint_id=c.id).order_by(RoadReport.id.desc()).first()
    rtype = ROUTING_CATEGORIES.get(c.reviewed_category or "")
    if rtype is None:
        why = ("Reviewed category is not set yet." if not c.reviewed_category
               else "Only potholes and waterlogging affect driving routes.")
        return {"active": False, "why": why, "report": report}
    if c.reviewed_risk is None:
        return {"active": False, "why": "Set the reviewed safety risk to make this affect routes.", "report": report}
    if c.status not in OPEN_STATUSES:
        return {"active": False, "why": "Closed complaints do not affect routes.", "report": report}
    if report is None or report.status != "active":
        return {"active": False, "why": "Not linked to a road yet (save the risk again, or the road graph is missing).",
                "report": report}
    if report.segment_id is None:
        return {"active": False, "why": f"More than {MAX_SNAP_M:g} m from any mapped road.", "report": report}
    return {"active": True, "why": "Route planner avoids this road segment.", "report": report}


def sync_complaint(c: Complaint) -> RoadReport | None:
    """Create, update or clear the road report mirroring complaint c. Caller commits."""
    report = RoadReport.query.filter_by(complaint_id=c.id).order_by(RoadReport.id.desc()).first()
    rtype = ROUTING_CATEGORIES.get(c.reviewed_category or "")
    eligible = rtype is not None and c.reviewed_risk is not None and c.status in OPEN_STATUSES

    if not eligible:
        if report is not None and report.status == "active":
            report.status = "cleared"
            report.expires_at = utcnow()
        return report

    snap = snap_to_segment(c.latitude, c.longitude)
    segment_id = snap.id if snap is not None and snap.distance_m <= MAX_SNAP_M else None
    if report is None:
        report = RoadReport(reporter_id=c.reporter_id, complaint_id=c.id, latitude=c.latitude,
                            longitude=c.longitude, is_demo=c.is_demo, type=rtype,
                            # Public text: no complaint ID, reporter or original description.
                            description="Confirmed by a project reviewer from a citizen photo report.",
                            expires_at=compute_expires_at(rtype))
        db.session.add(report)
    report.type = rtype
    report.segment_id = segment_id
    report.severity = c.reviewed_risk
    report.verified = True
    report.status = "active"
    report.expires_at = compute_expires_at(rtype)  # each confirmation renews the expiry
    return report
