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
            fps: Optional[float] = None,
            preview_path: Optional[str] = None) -> list[WindowResult]:
        """Process the video and return per-window counting results.

        Optionally writes one OpenCV-annotated preview image to ``preview_path``
        from the first sampled frame that yields detections (or the first sampled frame).
        """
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

        roi_mask: Optional[np.ndarray] = None
        results: list[WindowResult] = []
        frame_idx = 0
        window_start_s = 0.0
        window_frames = 0
        last_counter_result: Optional[CountingResult] = None
        prev_line_counts: dict[str, int] = {c: 0 for c in ("car", "motorcycle", "bus", "truck", "auto")}
        prev_line_pcu = 0.0
        seen_track_cls: dict[int, str] = {}
        track_positions: dict[int, list[tuple[float, float]]] = {}
        preview_saved = False
        fallback_preview: Optional[tuple[np.ndarray, list[Detection], dict[int, tuple[float, float]]]] = None

        def _emit_window(end_s: float) -> None:
            nonlocal window_start_s, window_frames, last_counter_result, prev_line_counts, prev_line_pcu
            nonlocal seen_track_cls, track_positions
            actual_len = max(end_s - window_start_s, 1.0 / max(fps, 1.0))
            if counter is not None and last_counter_result is not None:
                delta_counts = {
                    c: max(0, last_counter_result.per_class.get(c, 0) - prev_line_counts.get(c, 0))
                    for c in ("car", "motorcycle", "bus", "truck", "auto")
                }
                delta_pcu = max(0.0, last_counter_result.pcu - prev_line_pcu)
                results.append(WindowResult(
                    window_start_s=window_start_s,
                    window_len_s=min(self.config.window_len_s, actual_len),
                    per_class=delta_counts,
                    pcu=delta_pcu,
                    stopped_ratio=last_counter_result.stopped_ratio,
                    track_ids_seen=last_counter_result.track_ids_seen,
                ))
                prev_line_counts = dict(last_counter_result.per_class)
                prev_line_pcu = last_counter_result.pcu
            else:
                per_class = {c: 0 for c in ("car", "motorcycle", "bus", "truck", "auto")}
                for cls in seen_track_cls.values():
                    per_class[cls] = per_class.get(cls, 0) + 1
                total_pcu = sum(PCU_WEIGHTS.get(c, 1.0) * n for c, n in per_class.items())
                stopped_tracks = 0
                # Judge only tracks seen in >= 3 sampled frames (brief tracks are noise).
                judged = {tid: pts for tid, pts in track_positions.items() if len(pts) >= 3}
                for pts in judged.values():
                    if len(pts) >= 2:
                        step_dists = [
                            ((pts[i][0] - pts[i - 1][0]) ** 2 + (pts[i][1] - pts[i - 1][1]) ** 2) ** 0.5
                            for i in range(1, len(pts))
                        ]
                        if sum(1 for d in step_dists if d < self.config.stopped_threshold_px) > len(step_dists) / 2:
                            stopped_tracks += 1
                stopped_ratio = stopped_tracks / len(judged) if judged else 0.0
                results.append(WindowResult(
                    window_start_s=window_start_s,
                    window_len_s=min(self.config.window_len_s, actual_len),
                    per_class=per_class,
                    pcu=total_pcu,
                    stopped_ratio=round(stopped_ratio, 3),
                    track_ids_seen=len(seen_track_cls),
                ))
                seen_track_cls = {}
                track_positions = {}
            window_start_s = end_s
            window_frames = 0
            last_counter_result = None

        while True:
            ret, frame = cap.read()
            if not ret:
                break

            if frame_idx % self.config.frame_stride != 0:
                frame_idx += 1
                continue

            # Apply ROI mask
            proc_frame = frame
            if roi_polygon is not None and len(roi_polygon) >= 3:
                if roi_mask is None:
                    h, w = frame.shape[:2]
                    roi_mask = np.zeros((h, w), dtype=np.uint8)
                    pts = np.array(roi_polygon, dtype=np.int32)
                    cv2.fillPoly(roi_mask, [pts], 255)
                proc_frame = cv2.bitwise_and(frame, frame, mask=roi_mask)

            # Detect (propagate detector errors rather than silently saving zero counts)
            detections = self.detector.detect(proc_frame)

            # Convert to centroids
            centroids = [((d.x1 + d.x2) / 2, (d.y1 + d.y2) / 2) for d in detections]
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
                seen_track_cls[tid] = best_cls
                track_positions.setdefault(tid, []).append((tcx, tcy))

            if preview_path and not preview_saved:
                if detections:
                    annotated = annotate_frame(frame, detections, tracks=tracks,
                                               roi_polygon=roi_polygon, count_line=count_line)
                    cv2.imwrite(preview_path, annotated)
                    preview_saved = True
                elif fallback_preview is None:
                    fallback_preview = (frame.copy(), detections, dict(tracks))

            window_frames += 1

            # Count
            if counter is not None:
                last_counter_result = counter.update(
                    tracks, track_cls, frame_idx, self.config.stopped_threshold_px
                )

            # Emit window result every window_len_s seconds
            now_s = frame_idx / fps
            if now_s - window_start_s >= self.config.window_len_s:
                _emit_window(now_s)

            frame_idx += 1

        cap.release()

        if preview_path and not preview_saved and fallback_preview is not None:
            fb_frame, fb_dets, fb_tracks = fallback_preview
            annotated = annotate_frame(fb_frame, fb_dets, tracks=fb_tracks,
                                       roi_polygon=roi_polygon, count_line=count_line)
            cv2.imwrite(preview_path, annotated)

        # Flush remaining partial window if any sampled frames were processed
        if window_frames > 0:
            end_s = max(total_frames / fps, window_start_s + 1.0 / max(fps, 1.0))
            _emit_window(end_s)

        return results


def annotate_frame(frame: np.ndarray,
                   detections: list[Detection],
                   tracks: Optional[dict[int, tuple[float, float]]] = None,
                   roi_polygon: Optional[list[tuple[float, float]]] = None,
                   count_line: Optional[tuple[tuple[float, float], tuple[float, float]]] = None) -> np.ndarray:
    """Draw OpenCV bounding boxes, labels, tracks, ROI polygon, and counting line on a frame copy."""
    out = frame.copy()
    colors = {
        "car": (0, 200, 0),
        "motorcycle": (255, 180, 0),
        "auto": (0, 220, 220),
        "bus": (0, 100, 255),
        "truck": (200, 50, 200),
    }
    if roi_polygon is not None and len(roi_polygon) >= 3:
        pts = np.array(roi_polygon, dtype=np.int32).reshape((-1, 1, 2))
        cv2.polylines(out, [pts], True, (255, 255, 0), 2)
    if count_line is not None:
        p1 = (int(count_line[0][0]), int(count_line[0][1]))
        p2 = (int(count_line[1][0]), int(count_line[1][1]))
        cv2.line(out, p1, p2, (0, 255, 255), 2)
    for d in detections:
        col = colors.get(d.cls, (255, 255, 255))
        p1, p2 = (int(d.x1), int(d.y1)), (int(d.x2), int(d.y2))
        cv2.rectangle(out, p1, p2, col, 2)
        cv2.putText(out, f"{d.cls} {d.conf:.2f}", (p1[0], max(15, p1[1] - 6)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, col, 2, cv2.LINE_AA)
    if tracks:
        for tid, (cx, cy) in tracks.items():
            cv2.circle(out, (int(cx), int(cy)), 4, (0, 0, 255), -1)
            cv2.putText(out, f"#{tid}", (int(cx) + 6, int(cy) - 4),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 0, 255), 1, cv2.LINE_AA)
    return out


def pcu_per_min(pcu: float, window_len_s: float) -> float:
    """Convert PCU per window to PCU per minute."""
    if window_len_s <= 0:
        return 0.0
    return pcu * 60.0 / window_len_s
