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

    is_demo = current_user.is_demo if current_user.is_authenticated else False
    segments = db.session.scalars(
        select(RoadSegment).where(RoadSegment.is_demo == is_demo)
    ).all()
    if is_demo and not segments:
        segments = db.session.scalars(
            select(RoadSegment).where(RoadSegment.is_demo.is_(False))
        ).all()

    # Bulk-load latest observation per segment in one query
    obs_rows = db.session.execute(
        select(TrafficObservation)
        .where(TrafficObservation.is_demo == is_demo)
        .order_by(TrafficObservation.observed_at.asc())
    ).scalars().all()
    latest_by_seg: dict[int, TrafficObservation] = {}
    for o in obs_rows:
        latest_by_seg[o.segment_id] = o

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
            props["level"] = latest.level
            props["observed_at"] = latest.observed_at.isoformat() + "Z"
            props["period"] = latest.period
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

    is_demo = current_user.is_demo if current_user.is_authenticated else False
    query = select(RoadReport).where(
        RoadReport.is_demo == is_demo,
        RoadReport.status == "active",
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

    snap = snap_to_segment(lat, lon)
    segment_id = snap.id if snap else None

    report = RoadReport(
        reporter_id=current_user.id,
        segment_id=segment_id,
        type=rtype,
        latitude=lat,
        longitude=lon,
        description=(str(payload.get("description") or "").strip()[:1000]) or None,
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

    k = min(int(request.args.get("k", 3)), 5)
    ctx = build_routing_context(now=_utcnow_naive(), time_of_day="peak")
    routes = plan(from_lat, from_lon, to_lat, to_lon, road_graph, ctx, k=k)

    def _route_coords(r) -> list[list[float]]:
        import json as _json
        g = road_graph.graph()
        coords: list[list[float]] = []
        for u, v, key in r.edges:
            seg = road_graph.edge(u, v, key)
            edge_pts: list[list[float]] = []
            if seg and seg.geometry_geojson:
                try:
                    gj = _json.loads(seg.geometry_geojson)
                    if gj.get("type") == "LineString" and gj.get("coordinates"):
                        edge_pts = [[float(p[0]), float(p[1])] for p in gj["coordinates"]]
                except (ValueError, TypeError):
                    edge_pts = []
            if not edge_pts and g is not None:
                for nid in (u, v):
                    ndata = g.nodes.get(str(nid)) or g.nodes.get(nid)
                    if ndata and ("x" in ndata or "lon" in ndata) and ("y" in ndata or "lat" in ndata):
                        lon = float(ndata.get("x", ndata.get("lon")))
                        lat = float(ndata.get("y", ndata.get("lat")))
                        edge_pts.append([lon, lat])
            if edge_pts:
                if coords and coords[-1] == edge_pts[0]:
                    coords.extend(edge_pts[1:])
                else:
                    coords.extend(edge_pts)
        return coords

    serialized = []
    all_lons: list[float] = []
    all_lats: list[float] = []
    for r in routes:
        coords = _route_coords(r)
        for lon, lat in coords:
            all_lons.append(lon)
            all_lats.append(lat)
        serialized.append({
            "recommended": r.recommended,
            "baseline": r.baseline,
            "distance_m": r.distance_m,
            "estimated_seconds": r.estimated_seconds,
            "estimated_minutes": round(r.estimated_seconds / 60, 1),
            "free_flow_seconds": r.free_flow_seconds,
            "penalty_seconds": r.penalty_seconds,
            "explanation": r.explanation,
            "nodes": r.nodes,
            "edges": r.edges,
            "geometry": {"type": "LineString", "coordinates": coords},
        })

    bounds = (
        [[min(all_lons), min(all_lats)], [max(all_lons), max(all_lats)]]
        if all_lons and all_lats else None
    )

    return jsonify({
        "routes": serialized,
        "bounds": bounds,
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
