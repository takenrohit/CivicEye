"""Confirmed potholes (from photo complaints or road reports) change routes."""
from __future__ import annotations

import json
from datetime import timedelta

import networkx as nx

from civiceye.extensions import db
from civiceye.models import Complaint, RoadReport, RoadSegment, TrafficObservation, utcnow
from civiceye.services.complaint_routing import routing_state, sync_complaint
from civiceye.services.routing.cost import build_routing_context, report_penalty
from civiceye.services.routing.graph import EdgeInfo, RoadGraph
from civiceye.services.routing.planner import plan
from civiceye.services.segments import refresh_segment_index

from .conftest import login, logout, make_user, submit

A, B, C = (12.9081, 77.5665), (12.9082, 77.5666), (12.9083, 77.5667)


def _segments():
    """Segments 1: A->B, 2: B->C, 3: A->C (direct, longer), 4: B->A (reverse of 1)."""
    def line(p, q):
        return json.dumps({"type": "LineString", "coordinates": [[p[1], p[0]], [q[1], q[0]]]})
    rows = [(1, 1, 2, 500.0, line(A, B)), (2, 2, 3, 500.0, line(B, C)), (3, 1, 3, 1200.0, line(A, C)),
            (4, 2, 1, 500.0, line(B, A))]
    for sid, u, v, length, geom in rows:
        db.session.add(RoadSegment(id=sid, u_node=u, v_node=v, name=f"Road {sid}", highway="residential",
                                   length_m=length, free_flow_kmph=20.0, geometry_geojson=geom, oneway=False))
    db.session.commit()
    refresh_segment_index()


def _graph() -> RoadGraph:
    g = nx.MultiDiGraph()
    for n, (lat, lon) in {1: A, 2: B, 3: C}.items():
        g.add_node(n, y=lat, x=lon)
    g.add_edge(1, 2, key=0, length=500, speed_kph=20)
    g.add_edge(2, 3, key=0, length=500, speed_kph=20)
    g.add_edge(1, 3, key=0, length=1200, speed_kph=20)
    rg = RoadGraph()
    rg._graph = g
    rg._edges = {(1, 2, 0): EdgeInfo(1, 2, 0, 1, 500.0, 20.0, None, False),
                 (2, 3, 0): EdgeInfo(2, 3, 0, 2, 500.0, 20.0, None, False),
                 (1, 3, 0): EdgeInfo(1, 3, 0, 3, 1200.0, 20.0, None, False)}
    rg._loaded = True
    return rg


def _report(user, segment_id, **kw):
    r = RoadReport(reporter_id=user.id, segment_id=segment_id, type=kw.pop("type", "pothole"),
                   latitude=A[0], longitude=A[1], expires_at=utcnow() + timedelta(days=30), **kw)
    db.session.add(r)
    db.session.commit()
    return r


def _recommended(rg):
    routes = plan(*A, *C, rg, build_routing_context(), k=1)
    return next(r for r in routes if r.recommended)


def test_verified_severe_pothole_reroutes(app, citizen):
    _segments()
    rg = _graph()
    assert _recommended(rg).nodes == [1, 2, 3]  # 180 s via B beats 216 s direct
    _report(citizen, 1, severity=5, verified=True)
    assert _recommended(rg).nodes == [1, 3]
    from civiceye.services.routing.planner import avoided_reasons
    routes = plan(*A, *C, rg, build_routing_context(), k=1)
    base = next(r for r in routes if r.baseline)
    rec = next(r for r in routes if r.recommended)
    assert any("reviewed risk 5/5" in a for a in avoided_reasons(base, rec, build_routing_context(), rg))


def test_low_risk_pothole_does_not_force_detour(app, citizen):
    _segments()
    _report(citizen, 1, severity=1, verified=True)  # +30 s: 210 s still beats 216 s
    assert _recommended(_graph()).nodes == [1, 2, 3]


def test_pothole_penalty_does_not_fade(app, citizen):
    _segments()
    r = _report(citizen, 1, severity=5, verified=True)
    r.created_at = utcnow() - timedelta(hours=10)
    db.session.commit()
    assert report_penalty(r, utcnow())[0] == 300


def test_transient_reports_fade(app, citizen):
    _segments()
    r = _report(citizen, 1, type="heavy_traffic", verified=True)
    r.created_at = utcnow() - timedelta(hours=3)
    db.session.commit()
    assert report_penalty(r, utcnow())[0] == 0


def test_unverified_quick_report_half_weight(app, citizen):
    _segments()
    r = _report(citizen, 1, type="waterlogging")
    assert report_penalty(r, utcnow())[0] == 60  # 120 s x 0.5
    r.confirm_count = 1
    assert report_penalty(r, utcnow())[0] == 120


def test_heavily_dismissed_report_ignored(app, citizen):
    _segments()
    r = _report(citizen, 1, severity=5, verified=True, dismiss_count=3, confirm_count=1)
    assert report_penalty(r, utcnow())[0] == 0


def test_repeated_reports_counted_once(app, citizen):
    _segments()
    for _ in range(3):
        _report(citizen, 1, severity=5, verified=True)
    from civiceye.services.routing.cost import edge_cost
    ec = edge_cost(EdgeInfo(1, 2, 0, 1, 500.0, 20.0, None, False), build_routing_context())
    assert ec.penalty_seconds == 300  # not 900
    assert "3 reports, counted once" in ec.reasons[0]


def test_report_applies_to_both_directions(app, citizen):
    _segments()
    _report(citizen, 4, severity=5, verified=True)  # reported on B->A
    ctx = build_routing_context()
    assert 1 in ctx.reports and 4 in ctx.reports  # also applies to A->B


def test_demo_reports_do_not_affect_real_routes(app, citizen):
    _segments()
    _report(citizen, 1, severity=5, verified=True, is_demo=True)
    assert build_routing_context(is_demo=False).reports == {}
    assert 1 in build_routing_context(is_demo=True).reports


def test_fake_detector_observations_ignored(app):
    _segments()
    db.session.add(TrafficObservation(segment_id=1, observed_at=utcnow(), period="peak", pcu_per_min=90.0,
                                      stopped_ratio=0.7, level="high", source="fake_test", is_demo=False))
    db.session.commit()
    assert build_routing_context().observations == {}


def test_confirmed_photo_complaint_feeds_routing(app, client, citizen, reviewer):
    _segments()
    login(client, citizen.email)
    submit(client, latitude=str(A[0] + 0.00005), longitude=str(A[1] + 0.00005))  # on road A->B
    logout(client)
    c = Complaint.query.one()
    assert RoadReport.query.count() == 0  # unreviewed complaints never affect routing
    login(client, reviewer.email)
    client.post(f"/staff/complaints/{c.public_id}/category", data={"category": "pothole"})
    assert RoadReport.query.count() == 0  # risk not reviewed yet
    r = client.post(f"/staff/complaints/{c.public_id}/risk", data={"reviewed_risk": "4"}, follow_redirects=True)
    assert b"now avoids this road" in r.data
    rr = RoadReport.query.one()
    assert (rr.type, rr.severity, rr.verified, rr.status, rr.complaint_id) == ("pothole", 4, True, "active", c.id)
    assert rr.segment_id is not None
    assert c.public_id not in (rr.description or "")
    assert routing_state(c)["active"]
    assert b"Affects routing" in client.get(f"/staff/complaints/{c.public_id}").data

    client.post(f"/staff/complaints/{c.public_id}/status", data={"status": "under_review"})
    client.post(f"/staff/complaints/{c.public_id}/status", data={"status": "rejected", "public_note": "Duplicate"})
    assert db.session.get(RoadReport, rr.id).status == "cleared"


def test_non_road_categories_do_not_affect_routing(app, citizen):
    _segments()
    c = Complaint(reporter_id=citizen.id, description="x" * 20, observed_at=utcnow(), latitude=A[0], longitude=A[1],
                  submitted_category="garbage", reviewed_category="garbage", reviewed_risk=5,
                  consent_given_at=utcnow())
    db.session.add(c)
    db.session.commit()
    sync_complaint(c)
    db.session.commit()
    assert RoadReport.query.count() == 0
    assert "Only potholes and waterlogging" in routing_state(c)["why"]


def test_far_from_road_does_not_affect_routing(app, citizen):
    _segments()
    c = Complaint(reporter_id=citizen.id, description="x" * 20, observed_at=utcnow(),
                  latitude=A[0] + 0.01, longitude=A[1], submitted_category="pothole",  # ~1.1 km away
                  reviewed_category="pothole", reviewed_risk=5, consent_given_at=utcnow())
    db.session.add(c)
    db.session.commit()
    sync_complaint(c)
    db.session.commit()
    assert RoadReport.query.one().segment_id is None
    assert not routing_state(c)["active"]


def test_quick_report_form_submits(app, client, citizen):
    _segments()
    login(client, citizen.email)
    page = client.get("/reports/").get_data(as_text=True)
    assert 'name="csrf_token"' in page and 'name="location"' in page
    r = client.post("/reports/", data={"type": "pothole", "location": f"{A[0] + 0.00005}, {A[1] + 0.00005}",
                                       "description": "Big pothole"}, follow_redirects=True)
    assert b"Report submitted" in r.data
    rr = RoadReport.query.one()
    assert rr.segment_id is not None and not rr.verified
    client.post("/reports/", data={"type": "pothole", "location": f"{A[0] + 0.02}, {A[1]}"})  # ~2 km from roads
    far = RoadReport.query.order_by(RoadReport.id.desc()).first()
    assert far.segment_id is None
    r = client.post("/reports/", data={"type": "pothole", "location": "not a place"}, follow_redirects=True)
    assert b"Set the location" in r.data


def test_quick_report_form_requires_csrf(tmp_path):
    from civiceye import create_app
    from civiceye.config import TestConfig

    class Cfg(TestConfig):
        WTF_CSRF_ENABLED = True
        UPLOAD_DIR = str(tmp_path)
    app = create_app(Cfg)
    with app.app_context():
        db.create_all()
        u = make_user("csrf.user@example.com")
        c = app.test_client()
        with c.session_transaction() as s:
            s["_user_id"] = str(u.id)
            s["_fresh"] = True
        assert c.post("/reports/", data={"type": "pothole", "location": "12.9, 77.5"}).status_code == 400
        db.drop_all()


def test_traffic_processing_refuses_fake_fallback(app, client, monkeypatch):
    from civiceye.traffic import detector as det_mod

    class _UnavailableYolo:
        available = False
        init_error = "weights not installed"
        model_name = "yolov8n"

        def __init__(self, *args, **kwargs):
            pass

    monkeypatch.setattr(det_mod, "YoloDetector", _UnavailableYolo)
    staff = make_user("traffic.staff@example.com", role="reviewer")
    login(client, staff.email)
    r = client.post("/staff/traffic/jobs/1/process")
    assert r.status_code == 503
    assert "unavailable" in r.get_json()["error"]
