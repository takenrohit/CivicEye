"""Traffic counting worker: polls traffic_jobs and runs the counting pipeline."""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from civiceye import create_app  # noqa: E402
from civiceye.extensions import db  # noqa: E402
from civiceye.models import (  # noqa: E402
    TrafficJob, TrafficUpload, TrafficCount, TrafficObservation, Viewpoint,
    utcnow,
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
    if pcu_per_min >= thresholds.get("high_min", 60.0):
        return "high"
    if pcu_per_min > thresholds.get("low_max", 20.0):
        return "medium"
    return "low"


def run_once(app, detector, threshold_version: str = "v1") -> int:
    """Process one queued job. Returns number of jobs processed."""
    with app.app_context():
        job = db.session.execute(
            db.select(TrafficJob).where(TrafficJob.status == "queued")
            .order_by(TrafficJob.id).limit(1)
        ).scalar_one_or_none()
        if job is None:
            return 0

        job.status = "running"
        job.started_at = _utcnow_naive()
        db.session.commit()

        try:
            upload = db.session.get(TrafficUpload, job.upload_id)
            if upload is None:
                raise RuntimeError("Upload not found")

            # Storage path
            upload_dir = app.config["UPLOAD_DIR"]
            video_path = os.path.join(upload_dir, upload.stored_name)

            # Viewpoint config
            vp = db.session.get(Viewpoint, upload.viewpoint_id) if upload.viewpoint_id else None
            roi = None
            count_line = None
            if vp and vp.roi_polygon_json:
                roi = [(p["lat"], p["lon"]) for p in json.loads(vp.roi_polygon_json)]
            if vp and vp.count_line_json:
                line = json.loads(vp.count_line_json)
                count_line = ((line[0]["lat"], line[0]["lon"]),
                              (line[1]["lat"], line[1]["lon"]))

            cfg = CountingConfig(
                frame_stride=job.frame_stride,
                conf_threshold=job.conf_threshold,
                model_name=job.model_name,
            )
            pipeline = CountingPipeline(detector, config=cfg)
            window_results = pipeline.run(video_path, roi_polygon=roi, count_line=count_line)

            # Determine period from upload
            period = upload.period or "offpeak"

            # Store counts + observations
            segment_id = vp.segment_id if vp else None
            thresholds = {
                "low_max": 20.0,
                "high_min": 60.0,
                "stopped_high": 0.5,
            }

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

                obs_level = _classify(
                    pcu_per_min(wr.pcu, wr.window_len_s),
                    wr.stopped_ratio,
                    thresholds,
                )
                obs = TrafficObservation(
                    segment_id=segment_id,
                    observed_at=_utcnow_naive(),
                    period=period,
                    pcu_per_min=pcu_per_min(wr.pcu, wr.window_len_s),
                    stopped_ratio=wr.stopped_ratio,
                    level=obs_level,
                    # Fake-detector runs are test data: routing reads only source="video".
                    source="fake_test" if detector.model_name == "fake" else "video",
                    job_id=job.id,
                    threshold_version=threshold_version,
                    is_demo=upload.is_demo,
                )
                db.session.add(obs)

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

    if args.once:
        n = run_once(app, detector)
        print(f"Processed {n} job(s).")
    else:
        run_worker(app, detector, poll_interval=args.poll)


if __name__ == "__main__":
    main()
