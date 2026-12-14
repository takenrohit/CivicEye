"""Simple centroid tracker for vehicle counting (Phase 3)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

import numpy as np


@dataclass
class Track:
    """A single tracked vehicle."""
    id: int
    cx: float
    cy: float
    age: int = 0
    hits: int = 0
    missed: int = 0
    crossed: bool = False
    first_cx: Optional[float] = None


class CentroidTracker:
    """Tracks vehicle centroids across frames using nearest-neighbour matching.

    Not a full ByteTrack, but sufficient for counting line crossings and
    stopped-ratio estimation on recorded clips.
    """

    def __init__(self, max_distance: float = 50.0, max_missed: int = 10) -> None:
        self.max_distance = max_distance
        self.max_missed = max_missed
        self._tracks: dict[int, Track] = {}
        self._next_id = 0

    def update(self, detections: list[tuple[float, float]]) -> dict[int, tuple[float, float]]:
        """Match detections to existing tracks. Returns {track_id: (cx, cy)}."""
        if not self._tracks:
            for cx, cy in detections:
                self._tracks[self._next_id] = Track(id=self._next_id, cx=cx, cy=cy, first_cx=cx)
                self._next_id += 1
            return self._visible()

        # Compute distance matrix
        track_ids = list(self._tracks.keys())
        if not detections:
            for tid in track_ids:
                self._tracks[tid].missed += 1
            self._prune()
            return self._visible()

        det_array = np.array(detections, dtype=float)
        trk_array = np.array([[t.cx, t.cy] for t in self._tracks.values()], dtype=float)

        # Simple greedy nearest-neighbour assignment
        used_det = set()
        used_trk = set()
        matches: list[tuple[int, int]] = []  # (track_idx, det_idx)

        if len(trk_array) > 0 and len(det_array) > 0:
            dists = np.linalg.norm(trk_array[:, None, :] - det_array[None, :, :], axis=2)
            # Greedy: repeatedly pick smallest distance
            while True:
                ti, di = np.unravel_index(np.argmin(dists), dists.shape)
                if dists[ti, di] > self.max_distance:
                    break
                matches.append((int(ti), int(di)))
                dists[ti, :] = np.inf
                dists[:, di] = np.inf
                if len(used_trk) >= len(track_ids) or len(used_det) >= len(detections):
                    break
                used_trk.add(ti)
                used_det.add(di)

        matched_trk = set()
        matched_det = set()
        for ti, di in matches:
            tid = track_ids[ti]
            cx, cy = detections[di]
            self._tracks[tid].cx = cx
            self._tracks[tid].cy = cy
            self._tracks[tid].missed = 0
            self._tracks[tid].hits += 1
            matched_trk.add(ti)
            matched_det.add(di)

        # New tracks for unmatched detections
        for di, (cx, cy) in enumerate(detections):
            if di not in matched_det:
                self._tracks[self._next_id] = Track(id=self._next_id, cx=cx, cy=cy, first_cx=cx)
                self._next_id += 1

        # Increment missed for unmatched tracks
        for ti in range(len(track_ids)):
            if ti not in matched_trk:
                self._tracks[track_ids[ti]].missed += 1

        self._prune()
        return self._visible()

    def _visible(self) -> dict[int, tuple[float, float]]:
        """Tracks seen in the current frame. Missed tracks are kept internally so a vehicle can be
        re-associated after a brief occlusion, but are not reported: their stale position would
        otherwise make vehicles that left the frame look stopped."""
        return {t.id: (t.cx, t.cy) for t in self._tracks.values() if t.missed == 0}

    def _prune(self) -> None:
        dead = [tid for tid, t in self._tracks.items() if t.missed > self.max_missed]
        for tid in dead:
            del self._tracks[tid]

    def active_tracks(self) -> dict[int, Track]:
        return dict(self._tracks)


MIN_FRAMES_FOR_STOPPED = 3


@dataclass
class CountingResult:
    """Result of counting over a video window."""
    per_class: dict[str, int]
    pcu: float
    stopped_ratio: float
    track_ids_seen: int


class LineCounter:
    """Counts vehicles crossing a directed line and estimates stopped ratio."""

    def __init__(self, p1: tuple[float, float], p2: tuple[float, float],
                 pcu_weights: dict[str, float] | None = None) -> None:
        self.p1 = np.array(p1, dtype=float)
        self.p2 = np.array(p2, dtype=float)
        self.pcu_weights = pcu_weights or {
            "motorcycle": 0.5, "car": 1.0, "auto": 0.8, "bus": 2.5, "truck": 2.5,
        }
        self._line_dir = self.p2 - self.p1
        self._line_len = np.linalg.norm(self._line_dir)
        if self._line_len > 0:
            self._line_dir = self._line_dir / self._line_len
        # Track state: id -> {cls, last_cx, last_cy, crossed, frames_stopped, total_frames}
        self._state: dict[int, dict] = {}
        self.counts: dict[str, int] = {c: 0 for c in ("car", "motorcycle", "bus", "truck", "auto")}
        self._track_cls: dict[int, str] = {}

    def _side(self, point: np.ndarray) -> float:
        """Signed side of point relative to the directed line."""
        v = point - self.p1
        cross = self._line_dir[0] * v[1] - self._line_dir[1] * v[0]
        return cross

    def update(self, tracks: dict[int, tuple[float, float]],
               track_classes: dict[int, str],
               frame_idx: int,
               stopped_threshold_px: float = 5.0) -> CountingResult:
        """Update with new frame tracks. Returns cumulative counting result."""
        for tid, (cx, cy) in tracks.items():
            cls = track_classes.get(tid, "car")
            self._track_cls[tid] = cls
            st = self._state.setdefault(tid, {
                "cls": cls,
                "last_cx": cx,
                "last_cy": cy,
                "crossed": False,
                "stopped_frames": 0,
                "total_frames": 0,
                "last_side": None,
            })
            st["cls"] = cls
            first_frame = st["total_frames"] == 0 and st["last_side"] is None
            st["total_frames"] += 1

            # Stopped detection: displacement below threshold. A track's first frame has no
            # previous position, so it is not evidence of being stopped.
            dx = cx - st["last_cx"]
            dy = cy - st["last_cy"]
            if not first_frame and dx * dx + dy * dy < stopped_threshold_px * stopped_threshold_px:
                st["stopped_frames"] += 1
            st["last_cx"] = cx
            st["last_cy"] = cy

            # Line crossing detection
            pt = np.array([cx, cy], dtype=float)
            side = self._side(pt)
            if not st["crossed"]:
                # Check if we crossed from one side to the other
                if st["last_side"] is not None:
                    if st["last_side"] * side < 0:
                        st["crossed"] = True
                        self.counts[cls] = self.counts.get(cls, 0) + 1
                st["last_side"] = side

        # Compute PCU
        pcu = sum(self.pcu_weights.get(c, 1.0) * n for c, n in self.counts.items())

        # Stopped ratio: fraction of tracks that are mostly stopped
        # Only tracks seen in at least MIN_FRAMES_FOR_STOPPED frames are judged (brief tracks are noise).
        judged = [st for st in self._state.values() if st["total_frames"] >= MIN_FRAMES_FOR_STOPPED]
        if judged:
            stopped = sum(1 for st in judged if st["stopped_frames"] / (st["total_frames"] - 1) > 0.5)
            stopped_ratio = stopped / len(judged)
        else:
            stopped_ratio = 0.0

        return CountingResult(
            per_class=dict(self.counts),
            pcu=pcu,
            stopped_ratio=stopped_ratio,
            track_ids_seen=len(self._state),
        )
