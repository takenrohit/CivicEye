"""Quick road-condition report UI (HTML form + list view)."""
from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from ..extensions import db, limiter
from ..models import REPORT_TTL_MIN, REPORT_TYPES, RoadReport, utcnow
from ..services.complaint_routing import MAX_SNAP_M
from ..services.geo import valid_coordinates
from ..services.report_lifecycle import apply_expiry_on_read, compute_expires_at
from ..services.segments import snap_to_segment

bp = Blueprint("reports", __name__, url_prefix="/reports")


def _ttl_text(minutes: int) -> str:
    if minutes < 120:
        return f"{minutes} min"
    if minutes < 2880:
        return f"{minutes // 60} h"
    return f"{minutes // 1440} days"


def _parse_location(form):
    """Accept a single 'lat, lon' field, or separate latitude/longitude fields."""
    lat, lon = form.get("latitude"), form.get("longitude")
    loc = form.get("location", "")
    if (lat is None or lon is None) and "," in loc:
        lat, lon = (p.strip() for p in loc.split(",", 1))
    if not valid_coordinates(lat, lon):
        return None
    return float(lat), float(lon)


@bp.route("/", methods=["GET", "POST"])
@login_required
@limiter.limit("10 per hour", methods=["POST"])
def index():
    apply_expiry_on_read()
    if request.method == "POST":
        rtype = request.form.get("type")
        point = _parse_location(request.form)
        description = request.form.get("description", "").strip()
        if rtype not in REPORT_TYPES:
            flash("Choose a report type.", "danger")
            return redirect(url_for("reports.index"))
        if point is None:
            flash("Set the location by clicking the map, or enter it as: latitude, longitude.", "danger")
            return redirect(url_for("reports.index"))
        lat, lon = point
        snap = snap_to_segment(lat, lon)
        # Only attach to a road when the point is actually on it; otherwise a far-away
        # point would penalise some unrelated road.
        on_road = snap is not None and snap.distance_m <= MAX_SNAP_M
        report = RoadReport(reporter_id=current_user.id, segment_id=snap.id if on_road else None, type=rtype,
                            latitude=lat, longitude=lon, description=description[:1000] or None,
                            expires_at=compute_expires_at(rtype), is_demo=current_user.is_demo)
        db.session.add(report)
        db.session.commit()
        label = rtype.replace("_", " ")
        if on_road:
            flash(f"Report submitted ({label}) on {snap.name or 'a mapped road'}. It appears on the map and route "
                  "planner; it counts at half weight until another user confirms it.", "success")
        else:
            flash(f"Report submitted ({label}), but it is more than {MAX_SNAP_M:g} m from any mapped road, "
                  "so it does not affect routes.", "warning")
        return redirect(url_for("reports.index"))

    reports = db.session.execute(
        db.select(RoadReport).where(RoadReport.is_demo == current_user.is_demo, RoadReport.status == "active",
                                    RoadReport.expires_at > utcnow())
        .order_by(RoadReport.created_at.desc()).limit(200)
    ).scalars().all()
    return render_template("reports/index.html", reports=reports, report_types=REPORT_TYPES,
                           expires={t: _ttl_text(REPORT_TTL_MIN.get(t, 60)) for t in REPORT_TYPES})
