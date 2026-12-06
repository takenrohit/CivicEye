"""Video counting pipeline: frame decode, ROI mask, detection, tracking, counting."""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Optional

import cv2
import numpy as np

from .detector import VehicleDetector, Detection
from .tracker import CentroidTracker, LineCounter, CountingResult

# PCU weights
PCU_WEIGHTS = {
    "motorcycle": 0.5,
    "car": 1.0,
    "auto": 0.8,
    "bus": 2.5,
    "truck": 2.5,
}


@dataclass
class CountingConfig:
    frame_stride: int = 6            # process every Nth frame (~5 fps at 30 fps)
    window_len_s: float = 60.0       # count window length in seconds
    conf_threshold: float = 0.25
    model_name: str = "yolov8n"
    stopped_threshold_px: float = 5.0
    max_distance: float = 50.0
    max_missed: int = 10


@dataclass
class WindowResult:
    window_start_s: float
    window_len_s: float
    per_class: dict[str, int]
    pcu: float
    stopped_ratio: float
    track_ids_seen: int


class CountingPipeline:
    """Runs detection + tracking + counting on a video file."""

    def __init__(self, detector: VehicleDetector, config: CountingConfig | None = None) -> None:
        self.detector = detector
        self.config = config or CountingConfig()

    def run(self, video_path: str,
            roi_polygon: Optional[list[tuple[float, float]]] = None,
            count_line: Optional[tuple[tuple[float, float], tuple[float, float]]] = None,
            fps: Optional[float] = None) -> list[WindowResult]:
        """Process the video and return per-window counting results."""
        cap = cv2.VideoCapture(video_path)
        if not cap.isOpened():
            raise RuntimeError(f"Cannot open video: {video_path}")

        if fps is None:
            fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) or 0

        tracker = CentroidTracker(max_distance=self.config.max_distance,
                                  max_missed=self.config.max_missed)
        counter: Optional[LineCounter] = None
        if count_line is not None:
            counter = LineCounter(count_line[0], count_line[1], pcu_weights=PCU_WEIGHTS)

        # Build ROI mask if polygon provided
        roi_mask: Optional[np.ndarray] = None

        results: list[WindowResult] = []
        frame_idx = 0
        window_start_s = 0.0

        # Accumulator for current window
        window_counts: dict[str, int] = {c: 0 for c in ("car", "motorcycle", "bus", "truck", "auto")}
        window_pcu = 0.0
        window_stopped = 0.0
        window_frames = 0
        last_counter_result: Optional[CountingResult] = None

        while True:
            ret, frame = cap.read()
            if not ret:
                break

            if frame_idx % self.config.frame_stride != 0:
                frame_idx += 1
                continue

            # Apply ROI mask
            if roi_polygon is not None:
                if roi_mask is None:
                    h, w = frame.shape[:2]
                    roi_mask = np.zeros((h, w), dtype=np.uint8)
                    pts = np.array(roi_polygon, dtype=np.int32)
                    cv2.fillPoly(roi_mask, [pts], 255)
                frame = cv2.bitwise_and(frame, frame, mask=roi_mask)

            # Detect
            try:
                detections = self.detector.detect(frame)
            except Exception:
                detections = []

            # Convert to centroids
            centroids = [( (d.x1 + d.x2) / 2, (d.y1 + d.y2) / 2 ) for d in detections]
            det_classes = {i: d.cls for i, d in enumerate(detections)}

            # Track
            tracks = tracker.update(centroids)
            # Build track->class mapping (nearest detection to track)
            track_cls: dict[int, str] = {}
            for tid, (tcx, tcy) in tracks.items():
                best_d = float('inf')
                best_cls = "car"
                for i, (dcx, dcy) in enumerate(centroids):
                    d = ((tcx - dcx) ** 2 + (tcy - dcy) ** 2) ** 0.5
                    if d < best_d:
                        best_d = d
                        best_cls = det_classes[i]
                track_cls[tid] = best_cls

            # Count
            if counter is not None:
                result = counter.update(tracks, track_cls, frame_idx,
                                        self.config.stopped_threshold_px)
                last_counter_result = result
            else:
                # No line: just accumulate PCU from current tracks
                pcu = sum(PCU_WEIGHTS.get(track_cls.get(tid, "car"), 1.0) for tid in tracks)
                window_pcu += pcu
                window_frames += 1

            # Emit window result every window_len_s seconds
            now_s = frame_idx / fps
            if now_s - window_start_s >= self.config.window_len_s:
                if counter is not None and last_counter_result is not None:
                    results.append(WindowResult(
                        window_start_s=window_start_s,
                        window_len_s=self.config.window_len_s,
                        per_class=dict(last_counter_result.per_class),
                        pcu=last_counter_result.pcu,
                        stopped_ratio=last_counter_result.stopped_ratio,
                        track_ids_seen=last_counter_result.track_ids_seen,
                    ))
                else:
                    results.append(WindowResult(
                        window_start_s=window_start_s,
                        window_len_s=self.config.window_len_s,
                        per_class=dict(window_counts),
                        pcu=window_pcu / max(window_frames, 1),
                        stopped_ratio=0.0,
                        track_ids_seen=len(tracks),
                    ))
                window_start_s = now_s
                window_counts = {c: 0 for c in window_counts}
                window_pcu = 0.0
                window_frames = 0
                last_counter_result = None

            frame_idx += 1

        cap.release()

        # Flush remaining partial window
        if counter is not None and last_counter_result is not None:
            results.append(WindowResult(
                window_start_s=window_start_s,
                window_len_s=min(self.config.window_len_s, total_frames / fps - window_start_s),
                per_class=dict(last_counter_result.per_class),
                pcu=last_counter_result.pcu,
                stopped_ratio=last_counter_result.stopped_ratio,
                track_ids_seen=last_counter_result.track_ids_seen,
            ))

        return results


def pcu_per_min(pcu: float, window_len_s: float) -> float:
    """Convert PCU per window to PCU per minute."""
    if window_len_s <= 0:
        return 0.0
    return pcu * 60.0 / window_len_s
