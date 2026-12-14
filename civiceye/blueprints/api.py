"""Small JSON endpoints used by the complaint form and the navigation layer."""
from __future__ import annotations

from datetime import datetime, timezone

from flask import Blueprint, current_app, jsonify, request
from flask_login import current_user, login_required

from ..ai import text as text_ai
from ..categories import CATEGORIES
from ..extensions import db, limiter
from ..models import RoadReport, REPORT_TYPES
from ..services.report_lifecycle import apply_expiry_on_read, compute_expires_at, escalate_to_complaint, record_vote
from ..services.geo import approximate, valid_coordinates
from ..services.nearby import find_nearby
from ..services.segments import snap_to_segment
from ..services.workflow import STATUS_LABELS

bp = Blueprint("api", __name__, url_prefix="/api")


def _utcnow_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


@bp.route("/suggest-category", methods=["POST"])
@login_required
@limiter.limit("60 per minute")
def suggest_category():
    payload = request.get_json(silent=True) or {}
    text = str(payload.get("text", ""))[:2000]
    s = text_ai.suggest(text)
    return jsonify({
        **s.to_dict(),
        "category_label": CATEGORIES.get(s.category) if s.category else None,
        "disclaimer": "Keyword rule, not a trained AI model. The score is not a probability.",
    })


@bp.route("/nearby")
@login_required
@limiter.limit("60 per minute")
def nearby():
    lat, lon = request.args.get("lat"), request.args.get("lon")
    if not valid_coordinates(lat, lon):
        return jsonify({"error": "invalid coordinates"}), 400
    cfg = current_app.config
    cat = request.args.get("category")
    rows = find_nearby(float(lat), float(lon), radius_m=cfg["DUPLICATE_RADIUS_M"],
                       window_days=cfg["DUPLICATE_WINDOW_DAYS"], is_demo=current_user.is_demo,
                       category=cat if cat in CATEGORIES else None, include_rejected=False)
    return jsonify({
        "radius_m": cfg["DUPLICATE_RADIUS_M"], "window_days": cfg["DUPLICATE_WINDOW_DAYS"],
        "results": [{"distance_m": round(r["distance_m"]), "category": CATEGORIES.get(r["complaint"].effective_category),
                      "status": STATUS_LABELS[r["complaint"].status], "same_category": r["same_category"]}
                     for r in rows],
    })


# ---- Phase 2: road segments ----

@bp.route("/segments")
def segments():
    """GeoJSON of road segments with latest congestion level and observation time."""
    apply_expiry_on_read()
    from ..models import RoadSegment, TrafficObservation
    from sqlalchemy import select
    import json as _json

    if request.args.get("data") in ("demo", "real"):
        is_demo = request.args.get("data") == "demo"
    else:
        is_demo = current_user.is_demo if current_user.is_authenticated else False
    only_observed = request.args.get("observed") == "1"  # congestion layer: only roads with video readings

    obs_rows = db.session.execute(
        select(TrafficObservation)
        .where(TrafficObservation.source == "video", TrafficObservation.is_demo == is_demo)
        .order_by(TrafficObservation.observed_at.asc())
    ).scalars().all()
    latest_by_seg: dict[int, TrafficObservation] = {}
    for o in obs_rows:
        latest_by_seg[o.segment_id] = o

    if only_observed:
        segments = (db.session.scalars(select(RoadSegment).where(RoadSegment.id.in_(list(latest_by_seg)))).all()
                    if latest_by_seg else [])
    else:
        # Road segments come from build-graph and are shared by demo and pilot data.
        segments = db.session.scalars(select(RoadSegment).where(RoadSegment.is_demo == is_demo)).all()
        if is_demo and not segments:
            segments = db.session.scalars(select(RoadSegment).where(RoadSegment.is_demo.is_(False))).all()

    from ..services.routing.cost import RoutingContext
    horizon_min = RoutingContext.freshness_horizon_min
    now = _utcnow_naive()
    features = []
    for seg in segments:
        latest = latest_by_seg.get(seg.id)
        props = {
            "id": seg.id,
            "name": seg.name,
            "highway": seg.highway,
            "length_m": round(seg.length_m, 1),
            "free_flow_kmph": seg.free_flow_kmph,
        }
        if latest:
            age_min = (now - latest.observed_at).total_seconds() / 60
            props["level"] = latest.level
            props["observed_at"] = latest.observed_at.isoformat() + "Z"
            props["period"] = latest.period
            props["age_minutes"] = round(age_min)
            props["pcu_per_min"] = round(latest.pcu_per_min, 1)
            props["stopped_ratio"] = round(latest.stopped_ratio, 2)
            props["used_in_routing"] = 0 <= age_min < horizon_min
        else:
            props["level"] = None
            props["observed_at"] = None
            props["period"] = None
        try:
            geom = _json.loads(seg.geometry_geojson) if seg.geometry_geojson else None
        except Exception:
            geom = None
        features.append({
            "type": "Feature",
            "properties": props,
            "geometry": geom or {"type": "LineString", "coordinates": []},
        })
    return jsonify({"type": "FeatureCollection", "features": features})


# ---- Phase 2: road reports ----

@bp.route("/reports")
def reports():
    """Active road-condition reports (aggregated, no reporter identity)."""
    apply_expiry_on_read()
    from ..models import RoadSegment
    from sqlalchemy import select

    if request.args.get("data") in ("demo", "real"):
        is_demo = request.args.get("data") == "demo"
    else:
        is_demo = current_user.is_demo if current_user.is_authenticated else False
    query = select(RoadReport).where(
        RoadReport.is_demo == is_demo,
        RoadReport.status == "active",
        RoadReport.expires_at > _utcnow_naive(),
    )
    bbox = request.args.get("bbox")
    if bbox:
        try:
            min_lat, min_lon, max_lat, max_lon = (float(v) for v in bbox.split(","))
            query = query.where(
                RoadReport.latitude.between(min_lat, max_lat),
                RoadReport.longitude.between(min_lon, max_lon),
            )
        except (ValueError, TypeError):
            return jsonify({"error": "invalid bbox"}), 400
    rows = db.session.scalars(query).all()
    results = []
    for r in rows:
        seg = db.session.get(RoadSegment, r.segment_id) if r.segment_id else None
        results.append({
            "public_id": r.public_id,
            "type": r.type,
            "latitude": round(r.latitude, 4),
            "longitude": round(r.longitude, 4),
            "segment_name": seg.name if seg else None,
            "created_at": r.created_at.isoformat() + "Z",
            "expires_at": r.expires_at.isoformat() + "Z",
            "age_minutes": round((_utcnow_naive() - r.created_at).total_seconds() / 60),
            "confirm_count": r.confirm_count,
            "dismiss_count": r.dismiss_count,
            "description": r.description,
            "severity": r.severity,
            "verified": bool(r.verified),
            "from_photo_complaint": r.complaint_id is not None and bool(r.verified),
            "affects_routing": r.segment_id is not None,
        })
    return jsonify({"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": x,
         "geometry": {"type": "Point", "coordinates": [x["longitude"], x["latitude"]]}}
        for x in results
    ]})


@bp.route("/reports", methods=["POST"])
@login_required
@limiter.limit("10 per hour")
def create_report():
    """Create a road-condition report; snaps to nearest segment."""
    apply_expiry_on_read()
    from ..models import RoadReport

    payload = request.get_json(silent=True) or {}
    rtype = payload.get("type")
    if rtype not in REPORT_TYPES:
        return jsonify({"error": f"invalid type; must be one of {REPORT_TYPES}"}), 400
    lat, lon = payload.get("latitude"), payload.get("longitude")
    if not valid_coordinates(lat, lon):
        return jsonify({"error": "invalid coordinates"}), 400
    lat, lon = float(lat), float(lon)

    from ..services.complaint_routing import MAX_SNAP_M
    snap = snap_to_segment(lat, lon)
    segment_id = snap.id if snap is not None and snap.distance_m <= MAX_SNAP_M else None

    report = RoadReport(
        reporter_id=current_user.id,
        segment_id=segment_id,
        type=rtype,
        latitude=lat,
        longitude=lon,
        description=str(payload.get("description", ""))[:1000],
        expires_at=compute_expires_at(rtype),
        is_demo=current_user.is_demo,
    )
    db.session.add(report)
    db.session.commit()
    return jsonify({
        "public_id": report.public_id,
        "type": report.type,
        "status": report.status,
        "expires_at": report.expires_at.isoformat() + "Z",
        "segment_id": report.segment_id,
    }), 201


@bp.route("/reports/<public_id>/vote", methods=["POST"])
@login_required
@limiter.limit("30 per hour")
def vote_report(public_id):
    """Confirm or dismiss a road report."""
    from ..models import RoadReport
    report = db.session.execute(
        db.select(RoadReport).where(RoadReport.public_id == public_id)
    ).scalar_one_or_none()
    if report is None:
        return jsonify({"error": "not found"}), 404
    payload = request.get_json(silent=True) or {}
    vote = payload.get("vote")
    if vote not in ("confirm", "dismiss"):
        return jsonify({"error": "vote must be 'confirm' or 'dismiss'"}), 400
    ok = record_vote(report, current_user.id, vote)
    if not ok:
        return jsonify({"error": "already voted"}), 409
    return jsonify({
        "public_id": report.public_id,
        "confirm_count": report.confirm_count,
        "dismiss_count": report.dismiss_count,
    })


# ---- Phase 4: routing engine ----

@bp.route("/route")
def route():
    """Congestion-aware route: Dijkstra + k alternatives + distance-only baseline."""
    from ..services.routing.graph import road_graph
    from ..services.routing.planner import plan
    from ..services.routing.cost import build_routing_context

    try:
        from_lat = float(request.args.get("from_lat", ""))
        from_lon = float(request.args.get("from_lon", ""))
        to_lat = float(request.args.get("to_lat", ""))
        to_lon = float(request.args.get("to_lon", ""))
    except (TypeError, ValueError):
        # Support "from=lat,lon" format
        frm = request.args.get("from", "")
        to = request.args.get("to", "")
        try:
            from_lat, from_lon = (float(v) for v in frm.split(","))
            to_lat, to_lon = (float(v) for v in to.split(","))
        except (ValueError, AttributeError):
            return jsonify({"error": "provide from_lat,from_lon,to_lat,to_lon or from=lat,lon&to=lat,lon"}), 400

    if not road_graph.loaded:
        return jsonify({"error": "road graph not loaded. Run flask build-graph first."}), 503
    if not (valid_coordinates(from_lat, from_lon) and valid_coordinates(to_lat, to_lon)):
        return jsonify({"error": "invalid coordinates"}), 400

    from ..services.routing.planner import avoided_reasons
    try:
        k = max(1, min(int(request.args.get("k", 3)), 5))
    except ValueError:
        k = 3
    is_demo = request.args.get("data") == "demo"
    ctx = build_routing_context(now=_utcnow_naive(), time_of_day="peak", is_demo=is_demo)
    routes = plan(from_lat, from_lon, to_lat, to_lon, road_graph, ctx, k=k)
    if not routes:
        return jsonify({"error": "No route found. Choose two different points on roads inside the study area "
                                 "(about 1.5 km around DSCE)."}), 400

    recommended = next((r for r in routes if r.recommended), None)
    baseline = next((r for r in routes if r.baseline), None)
    avoided = avoided_reasons(baseline, recommended, ctx, road_graph) if baseline and recommended else []
    all_pts = [p for r in routes for p in road_graph.path_latlons(r.edges)]
    bounds = ([[min(p[0] for p in all_pts), min(p[1] for p in all_pts)],
               [max(p[0] for p in all_pts), max(p[1] for p in all_pts)]] if all_pts else None)

    return jsonify({
        "data_label": "DEMO (synthetic)" if is_demo else "Pilot data",
        "avoided": avoided,
        "same_as_shortest": bool(baseline and recommended and baseline.nodes == recommended.nodes),
        "bounds": bounds,
        "note": "Times are estimates from assumed road speeds plus report penalties, not live traffic.",
        "routes": [
            {
                "recommended": r.recommended,
                "baseline": r.baseline,
                "distance_m": r.distance_m,
                "estimated_seconds": r.estimated_seconds,
                "estimated_minutes": round(r.estimated_seconds / 60, 1),
                "free_flow_seconds": r.free_flow_seconds,
                "penalty_seconds": r.penalty_seconds,
                "explanation": r.explanation,
                "reasons": list(r.reasons),
                "coords": road_graph.path_latlons(r.edges),
                "nodes": r.nodes,
                "edges": r.edges,
            }
            for r in routes
        ],
    })


@bp.route("/reports/<public_id>/escalate", methods=["POST"])
@login_required
@limiter.limit("5 per hour")
def escalate_report(public_id):
    """Escalate a pothole/waterlogging report to a Phase 1 complaint."""
    from ..models import RoadReport, Complaint
    report = db.session.execute(
        db.select(RoadReport).where(RoadReport.public_id == public_id)
    ).scalar_one_or_none()
    if report is None:
        return jsonify({"error": "not found"}), 404
    if report.type not in ("pothole", "waterlogging"):
        return jsonify({"error": "only pothole and waterlogging reports can be escalated"}), 400
    payload = request.get_json(silent=True) or {}
    category = payload.get("category", report.type)
    complaint_id = escalate_to_complaint(
        report=report,
        category=category,
        description=payload.get("description", report.description),
        reporter_id=current_user.id,
        consent_given_at=_utcnow_naive(),
    )
    if complaint_id is None:
        return jsonify({"error": "already escalated"}), 409
    return jsonify({"complaint_id": complaint_id, "public_id": complaint_id})


# ---- Phase 2 extension: duplicate linking / incident groups ----

@bp.route("/reports/<public_id>/group", methods=["GET"])
@login_required
def report_group(public_id):
    """Get the incident group a report belongs to."""
    from ..models import RoadReport, ReportGroup, ReportLink
    report = db.session.execute(
        db.select(RoadReport).where(RoadReport.public_id == public_id)
    ).scalar_one_or_none()
    if report is None:
        return jsonify({"error": "not found"}), 404

    link = db.session.execute(
        db.select(ReportLink).where(ReportLink.report_id == report.id)
    ).scalar_one_or_none()
    if link is None:
        return jsonify({"group_id": None, "group_name": None, "is_representative": False})

    group = db.session.get(ReportGroup, link.group_id)
    is_rep = (group.representative_report_id == report.id) if group else False
    return jsonify({
        "group_id": group.id,
        "group_name": group.name,
        "is_representative": is_rep,
        "segment_id": group.segment_id,
    })


@bp.route("/reports/groups", methods=["POST"])
@login_required
@limiter.limit("10 per hour")
def create_report_group():
    """Create a new incident group (for duplicate linking)."""
    from ..models import ReportGroup, ReportLink, RoadReport
    payload = request.get_json(silent=True) or {}
    report_ids = payload.get("report_ids", [])
    name = payload.get("name", "").strip() or None

    if not report_ids or len(report_ids) < 2:
        return jsonify({"error": "need at least 2 report IDs to create a group"}), 400

    reports = []
    for pid in report_ids:
        r = db.session.execute(
            db.select(RoadReport).where(RoadReport.public_id == pid)
        ).scalar_one_or_none()
        if r is None:
            return jsonify({"error": f"report {pid} not found"}), 404
        reports.append(r)

    group = ReportGroup(
        name=name,
        representative_report_id=reports[0].id,
        segment_id=reports[0].segment_id,
        is_demo=current_user.is_demo,
    )
    db.session.add(group)
    db.session.flush()

    for r in reports:
        db.session.add(ReportLink(
            group_id=group.id,
            report_id=r.id,
            linked_by_id=current_user.id,
        ))

    db.session.commit()
    return jsonify({
        "group_id": group.id,
        "name": group.name,
        "report_count": len(reports),
    }), 201


@bp.route("/reports/<public_id>/link", methods=["POST"])
@login_required
@limiter.limit("10 per hour")
def link_report_to_group(public_id):
    """Link a report to an existing incident group (mark as duplicate)."""
    from ..models import RoadReport, ReportGroup, ReportLink
    report = db.session.execute(
        db.select(RoadReport).where(RoadReport.public_id == public_id)
    ).scalar_one_or_none()
    if report is None:
        return jsonify({"error": "not found"}), 404

    # Already in a group?
    existing = db.session.execute(
        db.select(ReportLink).where(ReportLink.report_id == report.id)
    ).scalar_one_or_none()
    if existing:
        return jsonify({"error": "report already in a group"}), 409

    payload = request.get_json(silent=True) or {}
    group_id = payload.get("group_id")
    if group_id is None:
        return jsonify({"error": "group_id required"}), 400

    group = db.session.get(ReportGroup, group_id)
    if group is None:
        return jsonify({"error": "group not found"}), 404

    db.session.add(ReportLink(
        group_id=group.id,
        report_id=report.id,
        linked_by_id=current_user.id,
    ))
    db.session.commit()
    return jsonify({
        "group_id": group.id,
        "group_name": group.name,
        "report_id": report.public_id,
    })


@bp.route("/reports/<public_id>/unlink", methods=["POST"])
@login_required
@limiter.limit("10 per hour")
def unlink_report_from_group(public_id):
    """Remove a report from its incident group."""
    from ..models import RoadReport, ReportGroup, ReportLink
    report = db.session.execute(
        db.select(RoadReport).where(RoadReport.public_id == public_id)
    ).scalar_one_or_none()
    if report is None:
        return jsonify({"error": "not found"}), 404

    link = db.session.execute(
        db.select(ReportLink).where(ReportLink.report_id == report.id)
    ).scalar_one_or_none()
    if link is None:
        return jsonify({"error": "report not in a group"}), 404

    group_id = link.group_id
    db.session.delete(link)
    db.session.commit()

    # If group is now empty, delete it
    remaining = db.session.execute(
        db.select(ReportLink).where(ReportLink.group_id == group_id)
    ).scalars().all()
    if not remaining:
        group = db.session.get(ReportGroup, group_id)
        db.session.delete(group)
        db.session.commit()
        return jsonify({"group_id": group_id, "group_deleted": True})

    return jsonify({"group_id": group_id, "group_deleted": False})
