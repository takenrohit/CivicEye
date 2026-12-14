"""Staff traffic video management (Phase 3): viewpoints, uploads, jobs, results."""
from __future__ import annotations

import json
import os
import secrets
from datetime import datetime, timezone

from flask import Blueprint, current_app, jsonify, render_template, request, redirect, url_for, flash, send_file
from flask_login import login_required, current_user
from werkzeug.utils import secure_filename

from ..extensions import db, limiter
from ..models import (DEFAULT_CONGESTION_THRESHOLDS, Role, User, Viewpoint, TrafficUpload, TrafficJob,
                      TrafficCount, TrafficObservation, RoadSegment, utcnow)
from ..services.report_lifecycle import apply_expiry_on_read

bp = Blueprint("traffic", __name__, url_prefix="/staff/traffic")

ALLOWED_VIDEO_EXTENSIONS = {"mp4", "mov", "avi", "mkv"}
MAX_VIDEO_MB = 500


def _utcnow_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _staff_required():
    if not current_user.is_authenticated or not current_user.is_staff:
        return jsonify({"error": "staff only"}), 403
    return None


def _allowed_file(filename: str) -> bool:
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_VIDEO_EXTENSIONS


# ---------------------------------------------------------------------------
# Viewpoints
# ---------------------------------------------------------------------------

@bp.route("/")
@login_required
def index():
    err = _staff_required()
    if err:
        return err
    viewpoints = db.session.execute(
        db.select(Viewpoint).order_by(Viewpoint.created_at.desc())
    ).scalars().all()
    jobs = db.session.execute(
        db.select(TrafficJob).order_by(TrafficJob.id.desc()).limit(20)
    ).scalars().all()
    job_ids = [j.id for j in jobs]
    # One reading per counting window is stored for every road segment the camera covers;
    # show each window once (the camera's own segment) plus how many segments it covers.
    obs_by_job: dict[int, list[TrafficObservation]] = {}
    coverage: dict[int, int] = {}
    if job_ids:
        primary = {j.id: (j.upload.viewpoint.segment_id if j.upload and j.upload.viewpoint else None) for j in jobs}
        seen_segs: dict[int, set] = {}
        for o in db.session.execute(
            db.select(TrafficObservation).where(TrafficObservation.job_id.in_(job_ids))
            .order_by(TrafficObservation.observed_at.asc())
        ).scalars().all():
            seen_segs.setdefault(o.job_id, set()).add(o.segment_id)
            if o.segment_id == primary.get(o.job_id):
                obs_by_job.setdefault(o.job_id, []).append(o)
        coverage = {jid: len(s) for jid, s in seen_segs.items()}
    upload_dir = current_app.config["UPLOAD_DIR"]
    has_preview = {
        j.id: os.path.isfile(os.path.join(upload_dir, f"job_{j.id}_preview.jpg"))
        for j in jobs
    }
    return render_template(
        "staff/traffic/index.html",
        viewpoints=viewpoints,
        jobs=jobs,
        obs_by_job=obs_by_job,
        coverage=coverage,
        has_preview=has_preview,
        thresholds=DEFAULT_CONGESTION_THRESHOLDS,
        cfg=current_app.config,
    )


@bp.route("/viewpoints", methods=["POST"])
@login_required
def create_viewpoint():
    err = _staff_required()
    if err:
        return err
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    lat = data.get("latitude")
    lon = data.get("longitude")
    segment_id = data.get("segment_id")
    roi = data.get("roi_polygon_json")
    line = data.get("count_line_json")
    direction = (data.get("direction_label") or "").strip() or None

    if not name or not valid_coordinates(lat, lon):
        return jsonify({"error": "name and valid coordinates required"}), 400

    resolved_seg_id = int(segment_id) if segment_id else None
    if resolved_seg_id is None:
        from ..services.segments import snap_to_segment
        from ..models import VIEWPOINT_MAX_SNAP_M
        snap = snap_to_segment(float(lat), float(lon))
        if snap is not None and snap.distance_m <= VIEWPOINT_MAX_SNAP_M:
            resolved_seg_id = snap.id

    vp = Viewpoint(
        name=name,
        latitude=float(lat),
        longitude=float(lon),
        segment_id=resolved_seg_id,
        roi_polygon_json=roi,
        count_line_json=line,
        direction_label=direction,
        is_demo=current_user.is_demo,
    )
    db.session.add(vp)
    db.session.commit()
    return jsonify({"id": vp.id, "name": vp.name}), 201


@bp.route("/viewpoints/<int:vp_id>", methods=["GET", "POST"])
@login_required
def viewpoint_detail(vp_id):
    err = _staff_required()
    if err:
        return err
    vp = db.session.get(Viewpoint, vp_id)
    if vp is None:
        return jsonify({"error": "not found"}), 404
    if request.method == "POST":
        data = request.get_json(silent=True) or {}
        vp.name = data.get("name", vp.name)
        vp.direction_label = data.get("direction_label", vp.direction_label)
        vp.roi_polygon_json = data.get("roi_polygon_json", vp.roi_polygon_json)
        vp.count_line_json = data.get("count_line_json", vp.count_line_json)
        db.session.commit()
        return jsonify({"id": vp.id})
    uploads = db.session.execute(
        db.select(TrafficUpload).where(TrafficUpload.viewpoint_id == vp_id)
        .order_by(TrafficUpload.uploaded_at.desc())
    ).scalars().all()
    return jsonify({
        "id": vp.id, "name": vp.name, "latitude": vp.latitude, "longitude": vp.longitude,
        "segment_id": vp.segment_id, "direction_label": vp.direction_label,
        "roi_polygon_json": vp.roi_polygon_json, "count_line_json": vp.count_line_json,
        "uploads": [{"id": u.id, "stored_name": u.stored_name, "period": u.period,
                     "recorded_at": u.recorded_at.isoformat() + "Z",
                     "uploaded_at": u.uploaded_at.isoformat() + "Z",
                     "status": u.jobs[0].status if u.jobs else "none"} for u in uploads],
    })


# ---------------------------------------------------------------------------
# Uploads
# ---------------------------------------------------------------------------

@bp.route("/uploads", methods=["POST"])
@login_required
@limiter.limit("10 per hour")
def upload_video():
    err = _staff_required()
    if err:
        return err
    if "video" not in request.files:
        return jsonify({"error": "no video file"}), 400
    file = request.files["video"]
    if file.filename == "":
        return jsonify({"error": "no file selected"}), 400
    if not _allowed_file(file.filename):
        return jsonify({"error": "unsupported video type"}), 400

    viewpoint_id = request.form.get("viewpoint_id")
    period = request.form.get("period", "offpeak")
    if period not in ("peak", "offpeak"):
        period = "offpeak"
    recorded_at = request.form.get("recorded_at")

    vp = db.session.get(Viewpoint, int(viewpoint_id)) if viewpoint_id else None
    if vp is None:
        return jsonify({"error": "viewpoint required"}), 400

    cfg = current_app.config
    ext = secure_filename(file.filename).rsplit(".", 1)[1].lower()
    stored_name = secrets.token_hex(16) + "." + ext
    save_path = os.path.join(cfg["UPLOAD_DIR"], stored_name)
    os.makedirs(cfg["UPLOAD_DIR"], exist_ok=True)
    file.save(save_path)

    # Validate the content: it must be a decodable video within the size and duration limits.
    problem, duration_s = _check_video(save_path, cfg)
    if problem:
        try:
            os.remove(save_path)
        except OSError:
            pass
        return jsonify({"error": problem}), 400

    # "When was it recorded" is entered in IST; stored as UTC. Defaults to now.
    recorded_dt = _utcnow_naive()
    if recorded_at:
        try:
            from zoneinfo import ZoneInfo
            local = datetime.strptime(recorded_at, "%Y-%m-%dT%H:%M").replace(tzinfo=ZoneInfo(cfg["DISPLAY_TZ"]))
            recorded_dt = local.astimezone(timezone.utc).replace(tzinfo=None)
        except ValueError:
            os.remove(save_path)
            return jsonify({"error": "invalid recording time"}), 400
        if recorded_dt > _utcnow_naive():
            os.remove(save_path)
            return jsonify({"error": "recording time cannot be in the future"}), 400

    upload = TrafficUpload(
        viewpoint_id=vp.id,
        stored_name=stored_name,
        recorded_at=recorded_dt,
        period=period,
        duration_s=duration_s,
        uploaded_by_id=current_user.id,
        is_demo=current_user.is_demo,
    )
    db.session.add(upload)
    db.session.flush()

    # Create a queued job
    job = TrafficJob(
        upload_id=upload.id,
        status="queued",
        model_name="yolov8n",
        conf_threshold=0.25,
        frame_stride=6,
    )
    db.session.add(job)
    db.session.commit()

    flash(f"Video uploaded and queued for counting (job {job.id}).", "success")
    return jsonify({"upload_id": upload.id, "job_id": job.id, "status": "queued"}), 201


@bp.route("/uploads/<int:upload_id>/jobs")
@login_required
def upload_jobs(upload_id):
    err = _staff_required()
    if err:
        return err
    jobs = db.session.execute(
        db.select(TrafficJob).where(TrafficJob.upload_id == upload_id)
        .order_by(TrafficJob.id.desc())
    ).scalars().all()
    return jsonify([{
        "id": j.id, "status": j.status, "model_name": j.model_name,
        "conf_threshold": j.conf_threshold, "frame_stride": j.frame_stride,
        "started_at": j.started_at.isoformat() + "Z" if j.started_at else None,
        "finished_at": j.finished_at.isoformat() + "Z" if j.finished_at else None,
        "error": j.error,
    } for j in jobs])


# ---------------------------------------------------------------------------
# Jobs / results
# ---------------------------------------------------------------------------

@bp.route("/jobs/<int:job_id>")
@login_required
def job_detail(job_id):
    err = _staff_required()
    if err:
        return err
    job = db.session.get(TrafficJob, job_id)
    if job is None:
        return jsonify({"error": "not found"}), 404
    counts = db.session.execute(
        db.select(TrafficCount).where(TrafficCount.job_id == job_id)
        .order_by(TrafficCount.window_start_s)
    ).scalars().all()
    obs = db.session.execute(
        db.select(TrafficObservation).where(TrafficObservation.job_id == job_id)
        .order_by(TrafficObservation.observed_at)
    ).scalars().all()
    return jsonify({
        "id": job.id, "status": job.status, "model_name": job.model_name,
        "conf_threshold": job.conf_threshold, "frame_stride": job.frame_stride,
        "started_at": job.started_at.isoformat() + "Z" if job.started_at else None,
        "finished_at": job.finished_at.isoformat() + "Z" if job.finished_at else None,
        "error": job.error,
        "counts": [{
            "window_start_s": c.window_start_s,
            "window_len_s": c.window_len_s,
            "per_class": c.per_class,
            "pcu": c.pcu,
            "stopped_ratio": c.stopped_ratio,
        } for c in counts],
        "observations": [{
            "observed_at": o.observed_at.isoformat() + "Z",
            "period": o.period,
            "pcu_per_min": o.pcu_per_min,
            "stopped_ratio": o.stopped_ratio,
            "level": o.level,
            "source": o.source,
        } for o in obs],
    })


@bp.route("/jobs/<int:job_id>/process", methods=["POST"])
@login_required
def process_job(job_id):
    """Manually trigger processing of a queued/failed job (runs inline with YOLO)."""
    err = _staff_required()
    if err:
        return err
    job = db.session.get(TrafficJob, job_id)
    app = current_app._get_current_object()
    # Never fall back to the fake detector here: its fixed detections would be stored
    # as real traffic observations and change routes. Fail visibly instead.
    try:
        from ..traffic.detector import YoloDetector
        from ..traffic.worker import run_once
        model_name = (job.model_name if job else None) or "yolov8n"
        conf = (job.conf_threshold if job else None) or 0.25
        detector = YoloDetector(model_name=model_name, conf=conf)
    except Exception as exc:  # e.g. opencv/ultralytics not installed
        return jsonify({"error": f"Vehicle detector unavailable: {exc}"}), 503
    if not detector.available:
        return jsonify({"error": "Vehicle detector unavailable (install ultralytics and opencv): "
                                 f"{detector.init_error}"}), 503
    if job is None:
        return jsonify({"error": "not found"}), 404
    n = run_once(app, detector, job_id=job_id)
    db.session.refresh(job)
    return jsonify({
        "processed": n,
        "job_id": job.id,
        "status": job.status,
        "detector": detector.model_name,
        "error": job.error,
    })


@bp.route("/jobs/<int:job_id>/preview")
@login_required
def job_preview(job_id):
    """Serve the OpenCV-annotated sample frame for a processed traffic job (staff only)."""
    err = _staff_required()
    if err:
        return err
    from ..services.storage import safe_path
    path = safe_path(current_app.config["UPLOAD_DIR"], f"job_{job_id}_preview.jpg")
    if not os.path.isfile(path):
        return jsonify({"error": "preview not available"}), 404
    resp = send_file(path, mimetype="image/jpeg")
    resp.headers["Cache-Control"] = "no-store"
    return resp


def _check_video(path: str, cfg) -> tuple[str | None, float | None]:
    """Return (error, duration_s). Opens the file with OpenCV; never executes it."""
    size_mb = os.path.getsize(path) / (1024 * 1024)
    if size_mb > cfg["TRAFFIC_MAX_VIDEO_MB"]:
        return f"video is {size_mb:.0f} MB; the limit is {cfg['TRAFFIC_MAX_VIDEO_MB']} MB", None
    try:
        import cv2
    except ImportError:
        return None, None  # OpenCV not installed: size check only; the worker reports decode errors
    cap = cv2.VideoCapture(path)
    try:
        if not cap.isOpened():
            return "file is not a readable video", None
        fps = cap.get(cv2.CAP_PROP_FPS) or 0
        frames = cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0
        ok, _ = cap.read()
        if not ok:
            return "file is not a readable video", None
    finally:
        cap.release()
    duration = frames / fps if fps > 0 else None
    if duration is not None and duration > cfg["TRAFFIC_MAX_DURATION_S"]:
        return (f"video is {duration:.0f} s long; the limit is {cfg['TRAFFIC_MAX_DURATION_S']} s. "
                "Trim it to a short clip from a fixed camera."), duration
    return None, round(duration, 1) if duration is not None else None


def valid_coordinates(lat, lon) -> bool:
    try:
        lat, lon = float(lat), float(lon)
    except (TypeError, ValueError):
        return False
    return -90 <= lat <= 90 and -180 <= lon <= 180
