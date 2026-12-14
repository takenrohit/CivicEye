"""Make a SYNTHETIC test clip for rehearsing the traffic pipeline. Not real traffic data.

It pastes the Ultralytics sample bus photo onto a plain background and moves it, so the
real YOLO detector, tracker and line counter can be exercised without filming a road.

    .\\.venv\\Scripts\\python scripts\\make_test_clip.py --mode flow --out instance\\test_clip_flow.mp4
    .\\.venv\\Scripts\\python scripts\\make_test_clip.py --mode jam  --out instance\\test_clip_jam.mp4

flow: buses drive left to right across a vertical count line at x = 640 (count line JSON
      [[640,0],[640,720]]). jam: buses stand still (high stopped ratio -> "high").

Upload these ONLY with a demo account (e.g. the demo reviewer) so the results are
labelled DEMO and never mix with pilot data.
"""
from __future__ import annotations

import argparse
import glob
import os

import cv2
import numpy as np


def bus_sprite(height: int = 260):
    import ultralytics
    path = glob.glob(os.path.join(os.path.dirname(ultralytics.__file__), "**", "bus.jpg"), recursive=True)[0]
    img = cv2.imread(path)
    crop = img[230:900, 0:810]  # the bus in the sample photo
    scale = height / crop.shape[0]
    return cv2.resize(crop, (int(crop.shape[1] * scale), height))


def make(out: str, mode: str, seconds: int = 20, fps: int = 30, w: int = 1280, h: int = 720) -> str:
    sprite = bus_sprite()
    sh, sw = sprite.shape[:2]
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    vw = cv2.VideoWriter(out, cv2.VideoWriter_fourcc(*"mp4v"), fps, (w, h))
    bg = np.full((h, w, 3), 120, np.uint8)
    cv2.putText(bg, "SYNTHETIC TEST CLIP - NOT REAL TRAFFIC", (20, 40), cv2.FONT_HERSHEY_SIMPLEX, 1.0,
                (255, 255, 255), 2, cv2.LINE_AA)
    speed = 6  # px per frame (36 px per sampled frame at stride 6, inside the tracker's 50 px limit)
    for f in range(seconds * fps):
        frame = bg.copy()
        if mode == "flow":
            # A new bus enters every 4 s; each takes ~6 s to cross the frame.
            for start in range(0, seconds * fps, 4 * fps):
                x = -sw + (f - start) * speed
                if f >= start and -sw < x < w:
                    _paste(frame, sprite, x, (h - sh) // 2)
        else:  # jam: three buses that barely move
            for i, x0 in enumerate((40, 460, 880)):
                _paste(frame, cv2.resize(sprite, (sw * 2 // 3, sh * 2 // 3)), x0 + (f // 60) % 2, 260 + 0 * i)
        vw.write(frame)
    vw.release()
    return out


def _paste(frame, sprite, x, y):
    h, w = frame.shape[:2]
    sh, sw = sprite.shape[:2]
    x0, x1 = max(x, 0), min(x + sw, w)
    if x1 <= x0:
        return
    frame[y:y + sh, x0:x1] = sprite[:, x0 - x:x1 - x]


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["flow", "jam"], default="flow")
    ap.add_argument("--seconds", type=int, default=20)
    ap.add_argument("--out", default=os.path.join("instance", "test_clip_flow.mp4"))
    a = ap.parse_args()
    print("wrote", make(a.out, a.mode, a.seconds))
