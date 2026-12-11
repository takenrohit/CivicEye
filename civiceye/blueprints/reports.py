"""Road-condition report UI (HTML form + list view)."""
from flask import Blueprint, render_template, request, redirect, url_for, flash, current_app
from flask_login import login_required, current_user

from ..extensions import db
from ..models import RoadReport, REPORT_TYPES
from ..services.report_lifecycle import apply_expiry_on_read, compute_expires_at
from ..services.geo import valid_coordinates
from ..services.segments import snap_to_segment
import json as _json

bp = Blueprint("reports", __name__, url_prefix="/reports")


@bp.route("/", methods=["GET", "POST"])
@login_required
def index():
    apply_expiry_on_read()
    if request.method == "POST":
        rtype = request.form.get("type")
        lat = request.form.get("latitude")
        lon = request.form.get("longitude")
        if lat and not lon and "," in lat:
            parts = [p.strip() for p in lat.split(",", 1)]
            if len(parts) == 2:
                lat, lon = parts[0], parts[1]
        description = request.form.get("description", "").strip()

        if rtype not in REPORT_TYPES:
            flash("Invalid report type.", "danger")
            return redirect(url_for("reports.index"))
        if not valid_coordinates(lat, lon):
            flash("Invalid coordinates.", "danger")
            return redirect(url_for("reports.index"))
        lat, lon = float(lat), float(lon)

        snap = snap_to_segment(lat, lon)
        segment_id = snap.id if snap else None

        report = RoadReport(
            reporter_id=current_user.id,
            segment_id=segment_id,
            type=rtype,
            latitude=lat,
            longitude=lon,
            description=description[:1000] if description else None,
            expires_at=compute_expires_at(rtype),
            is_demo=current_user.is_demo,
        )
        db.session.add(report)
        db.session.commit()
        flash(f"Road report submitted ({rtype}). It will appear on the public map.", "success")
        return redirect(url_for("reports.index"))

    is_demo = current_user.is_demo
    reports = db.session.execute(
        db.select(RoadReport).where(
            RoadReport.is_demo == is_demo,
            RoadReport.status == "active",
        ).order_by(RoadReport.created_at.desc())
    ).scalars().all()
    return render_template("reports/index.html", reports=reports, report_types=REPORT_TYPES)
