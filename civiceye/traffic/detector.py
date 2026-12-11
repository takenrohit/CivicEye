"""Vehicle detection interface and YOLO implementation (Phase 3)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, Literal, Optional

import numpy as np


VehicleClass = Literal["car", "motorcycle", "bus", "truck", "auto"]


@dataclass(frozen=True)
class Detection:
    """A single detected vehicle in a frame."""
    x1: float
    y1: float
    x2: float
    y2: float
    cls: VehicleClass
    conf: float


class VehicleDetector(Protocol):
    """Interface for vehicle detectors. Swappable behind this protocol."""

    def detect(self, frame: np.ndarray) -> list[Detection]:
        """Run detection on a single BGR frame. Returns detections in pixel coords."""
        ...

    @property
    def model_name(self) -> str:
        ...


class YoloDetector:
    """Ultralytics YOLO nano detector wrapped behind VehicleDetector.

    COCO classes used: car (2), motorcycle (3), bus (5), truck (7).
    Auto-rickshaws are not a COCO class; callers may map nearby detections
    to "auto" via a local fine-tuned model or a documented heuristic.
    """

    COCO_TO_CLASS = {
        2: "car",
        3: "motorcycle",
        5: "bus",
        7: "truck",
    }

    def __init__(self, model_name: str = "yolov8n", conf: float = 0.25) -> None:
        self._model_name = model_name
        self._conf = conf
        self._model = None
        self._available = False
        self._init_error: Optional[str] = None
        self._load()

    def _load(self) -> None:
        try:
            from pathlib import Path
            from ultralytics import YOLO  # type: ignore

            model_ref = f"{self._model_name}.pt" if not self._model_name.endswith(".pt") else self._model_name
            weights_candidate = Path("weights") / model_ref
            if not Path(model_ref).exists() and weights_candidate.exists():
                model_ref = str(weights_candidate)
            self._model = YOLO(model_ref)
            self._available = True
        except Exception as exc:  # pragma: no cover - environment dependent
            self._available = False
            self._init_error = str(exc)

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def available(self) -> bool:
        return self._available

    @property
    def init_error(self) -> Optional[str]:
        return self._init_error

    def detect(self, frame: np.ndarray) -> list[Detection]:
        if not self._available:
            raise RuntimeError(f"YOLO detector unavailable: {self._init_error}")
        results = self._model(frame, conf=self._conf, verbose=False)
        detections: list[Detection] = []
        for r in results:
            if r.boxes is None:
                continue
            for box in r.boxes:
                cls_id = int(box.cls[0])
                if cls_id not in self.COCO_TO_CLASS:
                    continue
                x1, y1, x2, y2 = [float(v) for v in box.xyxy[0]]
                conf = float(box.conf[0])
                detections.append(Detection(
                    x1=x1, y1=y1, x2=x2, y2=y2,
                    cls=self.COCO_TO_CLASS[cls_id],
                    conf=conf,
                ))
        return detections


class FakeDetector:
    """Deterministic fake detector for development without YOLO installed.

    Returns a fixed set of detections in the centre of the frame.
    """

    def __init__(self, model_name: str = "fake", conf: float = 0.25) -> None:
        self._model_name = model_name

    @property
    def model_name(self) -> str:
        return self._model_name

    @property
    def available(self) -> bool:
        return True

    @property
    def init_error(self) -> None:
        return None

    def detect(self, frame: np.ndarray) -> list[Detection]:
        h, w = frame.shape[:2]
        cx, cy = w / 2, h / 2
        size = min(w, h) * 0.2
        return [
            Detection(cx - size / 2, cy - size / 2, cx + size / 2, cy + size / 2, "car", 0.9),
            Detection(cx - size * 0.6, cy - size * 0.6, cx - size * 0.2, cy - size * 0.2, "motorcycle", 0.85),
        ]
