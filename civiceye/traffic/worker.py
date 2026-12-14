"""Traffic counting worker: polls traffic_jobs and runs the counting pipeline."""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dotenv import load_dotenv

load_dotenv()

from civiceye import create_app  # noqa: E402
from civiceye.extensions import db  # noqa: E402
from datetime import timedelta  # noqa: E402

from civiceye.models import (  # noqa: E402
    DEFAULT_CONGESTION_THRESHOLDS, VIEWPOINT_MAX_SNAP_M, TrafficJob, TrafficUpload, TrafficCount,
    TrafficObservation, Viewpoint, utcnow,
)
from civiceye.traffic.detector import YoloDetector, FakeDetector  # noqa: E402
from civiceye.traffic.counting import CountingPipeline, CountingConfig, pcu_per_min  # noqa: E402

POLL_INTERVAL_S = 3


def _utcnow_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _classify(level_pcu_per_min: float, stopped_ratio: float,
              thresholds: dict) -> str:
    """Classify congestion level from PCU/min and stopped ratio."""
    if stopped_ratio >= thresholds.get("stopped_high", 0.5):
        return "high"
    if level_pcu_per_min >= thresholds.get("high_min", 60.0):
        return "high"
    if level_pcu_per_min > thresholds.get("low_max", 20.0):
        return "medium"
    return "low"


def _parse_pixel_roi(raw_json: str | None) -> list[tuple[float, float]] | None:
    """Parse ROI polygon in pixel coords `[[x, y], ...]` or `[{'x': ..., 'y': ...}]`."""
    if not raw_json:
        return None
    try:
        items = json.loads(raw_json)
    except (ValueError, TypeError):
        return None
    if not isinstance(items, list) or len(items) < 3:
        return None
    pts: list[tuple[float, float]] = []
    for p in items:
        if isinstance(p, (list, tuple)) and len(p) >= 2:
            pts.append((float(p[0]), float(p[1])))
        elif isinstance(p, dict) and "x" in p and "y" in p:
            pts.append((float(p["x"]), float(p["y"])))
        else:
            return None
    return pts if len(pts) >= 3 else None


def _parse_pixel_line(raw_json: str | None) -> tuple[tuple[float, float], tuple[float, float]] | None:
    """Parse a 2-point counting line in pixel coords `[[x1, y1], [x2, y2]]` or `[{'x':..,'y':..}, ...]`."""
    if not raw_json:
        return None
    try:
        items = json.loads(raw_json)
    except (ValueError, TypeError):
        return None
    if not isinstance(items, list) or len(items) != 2:
        return None
    pts: list[tuple[float, float]] = []
    for p in items:
        if isinstance(p, (list, tuple)) and len(p) >= 2:
            pts.append((float(p[0]), float(p[1])))
        elif isinstance(p, dict) and "x" in p and "y" in p:
            pts.append((float(p["x"]), float(p["y"])))
        else:
            return None
    return (pts[0], pts[1])


def run_once(app, detector, threshold_version: str = "v1", job_id: int | None = None) -> int:
    """Process one queued job (or the specified job_id). Returns number of jobs processed."""
    with app.app_context():
        query = db.select(TrafficJob)
        if job_id is not None:
            query = query.where(TrafficJob.id == job_id)
        else:
            query = query.where(TrafficJob.status == "queued").order_by(TrafficJob.id)
        job = db.session.execute(query.limit(1)).scalar_one_or_none()
        if job is None:
            return 0
        if job_id is not None and job.status not in ("queued", "failed"):
            return 0

        job.status = "running"
        job.error = None
        job.started_at = _utcnow_naive()
        db.session.commit()

        try:
            if not getattr(detector, "available", True):
                err = getattr(detector, "init_error", None) or "detector unavailable"
                raise RuntimeError(f"Detector unavailable: {err}")

            upload = db.session.get(TrafficUpload, job.upload_id)
            if upload is None:
                raise RuntimeError("Upload not found")

            # Storage path
            upload_dir = app.config["UPLOAD_DIR"]
            video_path = os.path.join(upload_dir, upload.stored_name)
            preview_path = os.path.join(upload_dir, f"job_{job.id}_preview.jpg")

            # Viewpoint config (pixel ROI + pixel count line if configured)
            vp = db.session.get(Viewpoint, upload.viewpoint_id) if upload.viewpoint_id else None
            roi = _parse_pixel_roi(vp.roi_polygon_json) if vp else None
            count_line = _parse_pixel_line(vp.count_line_json) if vp else None

            cfg = CountingConfig(
                frame_stride=job.frame_stride,
                conf_threshold=job.conf_threshold,
                model_name=job.model_name,
            )
            pipeline = CountingPipeline(detector, config=cfg)
            window_results = pipeline.run(
                video_path, roi_polygon=roi, count_line=count_line, preview_path=preview_path
            )

            # Determine period from upload
            period = upload.period or "offpeak"

            # Resolve segment_id (auto-snap viewpoint if unmapped)
            segment_id = vp.segment_id if vp else None
            if vp is not None and segment_id is None:
                from civiceye.services.segments import snap_to_segment
                snap = snap_to_segment(vp.latitude, vp.longitude)
                if snap is not None and snap.distance_m <= VIEWPOINT_MAX_SNAP_M:
                    segment_id = snap.id
                    vp.segment_id = segment_id

            # The reading represents the same named road near the camera, both directions.
            from civiceye.services.viewpoint_coverage import covered_segments
            covered = (covered_segments(vp.latitude, vp.longitude, segment_id,
                                        app.config.get("TRAFFIC_COVERAGE_M", 150))
                       if vp is not None and segment_id is not None else [])

            thresholds = dict(DEFAULT_CONGESTION_THRESHOLDS)
            # Observations are timestamped with when the video was RECORDED (plus the
            # window offset), not when it was processed, so routing ages them correctly.
            now = _utcnow_naive()
            recorded = min(upload.recorded_at or now, now)

            for wr in window_results:
                tc = TrafficCount(
                    job_id=job.id,
                    window_start_s=wr.window_start_s,
                    window_len_s=wr.window_len_s,
                    per_class=wr.per_class,
                    pcu=wr.pcu,
                    stopped_ratio=wr.stopped_ratio,
                )
                db.session.add(tc)
                db.session.flush()

                rate = pcu_per_min(wr.pcu, wr.window_len_s)
                obs_level = _classify(rate, wr.stopped_ratio, thresholds)
                observed_at = min(recorded + timedelta(seconds=wr.window_start_s + wr.window_len_s), now)
                for sid in covered:
                    db.session.add(TrafficObservation(
                        segment_id=sid,
                        observed_at=observed_at,
                        period=period,
                        pcu_per_min=rate,
                        stopped_ratio=wr.stopped_ratio,
                        level=obs_level,
                        # Fake-detector runs are test data: routing reads only source="video".
                        source="fake_test" if detector.model_name == "fake" else "video",
                        job_id=job.id,
                        threshold_version=threshold_version,
                        is_demo=upload.is_demo,
                    ))
            if vp is not None and segment_id is None:
                job.error = ("Counted, but the viewpoint is not within "
                             f"{VIEWPOINT_MAX_SNAP_M} m of a mapped road, so routing is not affected.")

            job.status = "done"
            job.finished_at = _utcnow_naive()
            db.session.commit()
            return 1

        except Exception as exc:  # pragma: no cover - runtime errors
            job.status = "failed"
            job.finished_at = _utcnow_naive()
            job.error = str(exc)[:2000]
            db.session.commit()
            return 0


def run_worker(app, detector, threshold_version: str = "v1", poll_interval: float = POLL_INTERVAL_S) -> None:
    """Run the worker loop until interrupted."""
    print(f"Traffic worker started (poll {poll_interval}s). Ctrl-C to stop.")
    while True:
        try:
            processed = run_once(app, detector, threshold_version)
            if processed == 0:
                time.sleep(poll_interval)
        except KeyboardInterrupt:
            print("\nWorker stopped.")
            break


def main() -> None:
    parser = argparse.ArgumentParser(description="CivicEye traffic counting worker")
    parser.add_argument("--model", default="yolov8n", help="YOLO model name")
    parser.add_argument("--fake", action="store_true",
                        help="Use fake detector (no YOLO required)")
    parser.add_argument("--once", action="store_true",
                        help="Process one job and exit")
    parser.add_argument("--poll", type=float, default=POLL_INTERVAL_S,
                        help="Poll interval in seconds")
    args = parser.parse_args()

    app = create_app()
    if args.fake:
        detector = FakeDetector(model_name="fake")
    else:
        detector = YoloDetector(model_name=args.model)
        if not detector.available:
            # Exit instead of marking every queued job as failed.
            print(f"YOLO detector unavailable: {detector.init_error}\n"
                  "Install with: pip install -r requirements-traffic.txt", file=sys.stderr)
            sys.exit(2)

    if args.once:
        n = run_once(app, detector)
        print(f"Processed {n} job(s).")
    else:
        run_worker(app, detector, poll_interval=args.poll)


if __name__ == "__main__":
    main()
