"""Recorded video -> vehicle counts -> relative density -> route planner."""
from __future__ import annotations

import io
import json
import os
from datetime import timedelta

import networkx as nx
import pytest

from civiceye.extensions import db
from civiceye.models import RoadSegment, TrafficJob, TrafficObservation, TrafficUpload, Viewpoint, utcnow
from civiceye.services.routing.cost import build_routing_context, edge_cost
from civiceye.services.routing.graph import EdgeInfo, RoadGraph
from civiceye.services.routing.planner import avoided_reasons, plan
from civiceye.services.segments import refresh_segment_index
from civiceye.services.viewpoint_coverage import covered_segments

from .conftest import login, make_user

A, B, C = (12.9081, 77.5665), (12.9090, 77.5665), (12.9099, 77.5665)  # ~100 m apart, north-south


def _line(p, q):
    return json.dumps({"type": "LineString", "coordinates": [[p[1], p[0]], [q[1], q[0]]]})


def _roads():
    """Main Rd: 1 A->B, 2 B->C (+ reverses 5, 6). Side Rd: 3 A->C (longer). Far Main Rd segment 4."""
    far = (12.9200, 77.5665)
    rows = [(1, 1, 2, 100.0, "Main Rd", A, B), (2, 2, 3, 100.0, "Main Rd", B, C),
            (3, 1, 3, 260.0, "Side Rd", A, C), (4, 8, 9, 100.0, "Main Rd", far, far),
            (5, 2, 1, 100.0, "Main Rd", B, A), (6, 3, 2, 100.0, "Main Rd", C, B)]
    for sid, u, v, length, name, p, q in rows:
        db.session.add(RoadSegment(id=sid, u_node=u, v_node=v, name=name, highway="residential", length_m=length,
                                   free_flow_kmph=20.0, geometry_geojson=_line(p, q), oneway=False))
    db.session.commit()
    refresh_segment_index()


def _graph():
    g = nx.MultiDiGraph()
    for n, (lat, lon) in {1: A, 2: B, 3: C}.items():
        g.add_node(n, y=lat, x=lon)
    rg = RoadGraph()
    rg._graph = g
    for (u, v, sid, length) in [(1, 2, 1, 100.0), (2, 3, 2, 100.0), (1, 3, 3, 260.0)]:
        g.add_edge(u, v, key=0, length=length, speed_kph=20)
        rg._edges[(u, v, 0)] = EdgeInfo(u, v, 0, sid, length, 20.0, None, False)
    rg._loaded = True
    return rg


def _job(user, recorded_at=None, name="Main Rd camera", demo=False):
    vp = Viewpoint(name=name, segment_id=1, latitude=A[0] + 0.0004, longitude=A[1], is_demo=demo)
    db.session.add(vp)
    db.session.flush()
    up = TrafficUpload(viewpoint_id=vp.id, stored_name=f"clip_{vp.id}.mp4", recorded_at=recorded_at or utcnow(),
                       period="peak", uploaded_by_id=user.id, is_demo=demo)
    db.session.add(up)
    db.session.flush()
    job = TrafficJob(upload_id=up.id, status="done", model_name="yolov8n")
    db.session.add(job)
    db.session.commit()
    return vp, job


def _obs(job, sid, level, minutes_ago=5, source="video", demo=False):
    db.session.add(TrafficObservation(segment_id=sid, observed_at=utcnow() - timedelta(minutes=minutes_ago),
                                      period="peak", pcu_per_min=70.0, stopped_ratio=0.6, level=level,
                                      source=source, job_id=job.id, is_demo=demo))
    db.session.commit()


def test_camera_covers_same_named_road_nearby_both_directions(app):
    _roads()
    ids = covered_segments(A[0] + 0.0004, A[1], 1, 150)
    assert ids == [1, 2, 5, 6]  # not Side Rd (3), not the far Main Rd segment (4)


def test_high_density_reroutes_and_is_explained(app, citizen):
    _roads()
    rg = _graph()
    assert next(r for r in plan(*A, *C, rg, build_routing_context(), k=1) if r.recommended).nodes == [1, 2, 3]
    _, job = _job(citizen)
    for sid in covered_segments(A[0] + 0.0004, A[1], 1, 150):
        _obs(job, sid, "high")
    ctx = build_routing_context()
    routes = plan(*A, *C, rg, ctx, k=1)
    rec = next(r for r in routes if r.recommended)
    base = next(r for r in routes if r.baseline)
    assert rec.nodes == [1, 3]  # Main Rd 2 x 18 s x 2.6 = 94 s > Side Rd 47 s (36 s < 47 s before)
    why = avoided_reasons(base, rec, ctx, rg)
    assert any("high relative traffic density" in w and "Main Rd camera" in w for w in why)


def test_old_readings_do_not_affect_routing(app, citizen):
    _roads()
    _, job = _job(citizen)
    _obs(job, 1, "high", minutes_ago=200)  # older than the 3 h horizon
    assert build_routing_context().observations == {}


def test_reading_fades_with_age(app, citizen):
    _roads()
    _, job = _job(citizen)
    _obs(job, 1, "high", minutes_ago=120)  # halfway between 60 and 180 min
    ec = edge_cost(EdgeInfo(1, 2, 0, 1, 100.0, 20.0, None, False), build_routing_context())
    assert ec.seconds == pytest.approx(18 * 1.8, rel=0.01)  # 100 m at 20 km/h = 18 s; x(1 + 1.6 * 0.5)


def test_demo_and_fake_readings_kept_out_of_pilot_routing(app, citizen):
    _roads()
    _, job = _job(citizen)
    _obs(job, 1, "high", demo=True)
    _obs(job, 2, "high", source="fake_test")
    assert build_routing_context(is_demo=False).observations == {}
    assert 1 in build_routing_context(is_demo=True).observations


def test_segments_api_congestion_layer(app, client, citizen):
    _roads()
    _, job = _job(citizen)
    _obs(job, 1, "medium")
    _obs(job, 2, "high", minutes_ago=300)
    feats = client.get("/api/segments?observed=1&data=real").get_json()["features"]
    by_id = {f["properties"]["id"]: f["properties"] for f in feats}
    assert set(by_id) == {1, 2}
    assert by_id[1]["level"] == "medium" and by_id[1]["used_in_routing"] is True
    assert by_id[2]["used_in_routing"] is False
    assert client.get("/api/segments?observed=1&data=demo").get_json()["features"] == []


def test_upload_rejects_non_video_and_long_video(app, client, tmp_path):
    cv2 = pytest.importorskip("cv2")
    import numpy as np
    _roads()
    staff = make_user("cam.staff@example.com", role="reviewer")
    vp = Viewpoint(name="Gate", segment_id=1, latitude=A[0], longitude=A[1])
    db.session.add(vp)
    db.session.commit()
    login(client, staff.email)
    r = client.post("/staff/traffic/uploads", data={"viewpoint_id": str(vp.id), "video": (io.BytesIO(b"not a video"), "x.mp4")},
                    content_type="multipart/form-data")
    assert r.status_code == 400 and "not a readable video" in r.get_json()["error"]

    path = tmp_path / "long.mp4"
    w = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), 1.0, (64, 48))
    for _ in range(app.config["TRAFFIC_MAX_DURATION_S"] + 5):  # 1 fps -> longer than the limit
        w.write(np.zeros((48, 64, 3), np.uint8))
    w.release()
    with open(path, "rb") as fh:
        r = client.post("/staff/traffic/uploads", data={"viewpoint_id": str(vp.id), "video": (fh, "long.mp4")},
                        content_type="multipart/form-data")
    assert r.status_code == 400 and "limit" in r.get_json()["error"]
    assert TrafficUpload.query.count() == 0
    leftovers = [f for f in os.listdir(app.config["UPLOAD_DIR"]) if f.endswith(".mp4")]
    assert leftovers == []


def test_upload_stores_recording_time_in_utc(app, client, tmp_path):
    cv2 = pytest.importorskip("cv2")
    import numpy as np
    _roads()
    staff = make_user("cam2.staff@example.com", role="reviewer")
    vp = Viewpoint(name="Gate", segment_id=1, latitude=A[0], longitude=A[1])
    db.session.add(vp)
    db.session.commit()
    path = tmp_path / "ok.mp4"
    w = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), 10.0, (64, 48))
    for _ in range(20):
        w.write(np.zeros((48, 64, 3), np.uint8))
    w.release()
    login(client, staff.email)
    with open(path, "rb") as fh:
        r = client.post("/staff/traffic/uploads", data={"viewpoint_id": str(vp.id), "recorded_at": "2026-01-10T09:30",
                                                        "video": (fh, "ok.mp4")}, content_type="multipart/form-data")
    assert r.status_code == 201
    up = TrafficUpload.query.one()
    assert up.recorded_at.strftime("%Y-%m-%d %H:%M") == "2026-01-10 04:00"  # 09:30 IST = 04:00 UTC
    assert up.duration_s == 2.0


def test_worker_uses_recording_time_and_coverage(app):
    """Full worker run with the fake detector: observations dated from the recording, on all covered segments."""
    cv2 = pytest.importorskip("cv2")
    import numpy as np
    from civiceye.traffic.detector import FakeDetector
    from civiceye.traffic.worker import run_once
    _roads()
    staff = make_user("worker.staff@example.com", role="reviewer")
    recorded = utcnow() - timedelta(minutes=30)
    vp, job = _job(staff, recorded_at=recorded)
    job.status, job.frame_stride = "queued", 2
    db.session.commit()
    os.makedirs(app.config["UPLOAD_DIR"], exist_ok=True)
    w = cv2.VideoWriter(os.path.join(app.config["UPLOAD_DIR"], job.upload.stored_name),
                        cv2.VideoWriter_fourcc(*"mp4v"), 10.0, (320, 240))
    for _ in range(20):
        w.write(np.zeros((240, 320, 3), np.uint8))
    w.release()
    assert run_once(app, FakeDetector(), job_id=job.id) == 1
    obs = TrafficObservation.query.filter_by(job_id=job.id).all()
    assert sorted({o.segment_id for o in obs}) == [1, 2, 5, 6]
    assert all(abs((o.observed_at - recorded).total_seconds() - 2) < 1.5 for o in obs)  # end of the 2 s window
    assert all(o.source == "fake_test" for o in obs)


def test_purge_demo_removes_demo_traffic_only(app, citizen):
    _roads()
    _, real_job = _job(citizen)
    _obs(real_job, 1, "low")
    demo_user = make_user("demo.cam@demo.civiceye.invalid")
    demo_user.is_demo = True
    db.session.commit()
    _, demo_job = _job(demo_user, demo=True)
    _obs(demo_job, 2, "high", demo=True)
    res = app.test_cli_runner().invoke(args=["purge-demo", "--yes"])
    assert res.exit_code == 0, res.output
    assert Viewpoint.query.count() == 1 and not Viewpoint.query.one().is_demo
    assert [o.is_demo for o in TrafficObservation.query.all()] == [False]


def test_real_yolo_counts_buses_crossing_line(app):
    """Real YOLOv8n on a synthetic clip (moving sample bus photo). Skipped without weights."""
    pytest.importorskip("ultralytics")
    if not os.path.exists(os.path.join("weights", "yolov8n.pt")):
        pytest.skip("weights/yolov8n.pt not present")
    from civiceye.traffic.counting import CountingConfig, CountingPipeline
    from civiceye.traffic.detector import YoloDetector
    from scripts.make_test_clip import make
    clip = make(os.path.join(app.config["UPLOAD_DIR"], "flow.mp4"), "flow", seconds=12)
    res = CountingPipeline(YoloDetector("yolov8n"), CountingConfig(frame_stride=6, window_len_s=12)).run(
        clip, count_line=((640, 0), (640, 720)))
    assert sum(r.per_class["bus"] for r in res) == 2  # buses enter at 0 s and 4 s and cross by 12 s
    assert all(r.stopped_ratio == 0 for r in res)
