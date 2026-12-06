"""Tests for Phase 4: congestion-aware routing engine."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import networkx as nx
import pytest

from civiceye.extensions import db as _db
from civiceye.models import (
    RoadSegment, RoadReport, TrafficObservation, utcnow, REPORT_PENALTY_SECONDS,
    FULL_BLOCK_CONFIRMATIONS, Role, User,
)
from civiceye.services.routing.graph import RoadGraph, EdgeInfo, load_road_graph, road_graph
from civiceye.services.routing.cost import edge_cost, RoutingContext, CONGESTION_MULTIPLIER, build_routing_context
from civiceye.services.routing.planner import plan


def _utcnow_naive():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _make_graph() -> RoadGraph:
    """Build a simple synthetic graph: A -> B -> C, plus A -> C direct (longer)."""
    g = nx.MultiDiGraph()
    g.add_node(1, y=12.9081, x=77.5665)   # A
    g.add_node(2, y=12.9082, x=77.5666)   # B
    g.add_node(3, y=12.9083, x=77.5667)   # C
    # A->B: 500m, 20 kmph
    g.add_edge(1, 2, key=0, length=500, speed_kph=20, osmid=101, oneway=False)
    # B->C: 500m, 20 kmph
    g.add_edge(2, 3, key=0, length=500, speed_kph=20, osmid=102, oneway=False)
    # A->C direct: 1200m, 20 kmph (longer distance but avoids B)
    g.add_edge(1, 3, key=0, length=1200, speed_kph=20, osmid=103, oneway=False)

    rg = RoadGraph()
    rg._graph = g
    # Attach segment info manually
    rg._edges = {
        (1, 2, 0): EdgeInfo(1, 2, 0, 1, 500.0, 20.0, None, False),
        (2, 3, 0): EdgeInfo(2, 3, 0, 2, 500.0, 20.0, None, False),
        (1, 3, 0): EdgeInfo(1, 3, 0, 3, 1200.0, 20.0, None, False),
    }
    rg._loaded = True
    return rg


def _make_segment(app, seg_id, length_m=500.0, speed=20.0, osm_id=None):
    with app.app_context():
        seg = RoadSegment(
            id=seg_id, osm_way_id=osm_id, u_node=1, v_node=2,
            name=f"Seg {seg_id}", highway="residential",
            length_m=length_m, free_flow_kmph=speed,
            geometry_geojson=None, oneway=False, is_demo=False,
        )
        _db.session.add(seg)
        _db.session.commit()
        return seg_id


def _make_user(app, email, role="staff", is_demo=False):
    with app.app_context():
        r = Role.REVIEWER if role in ("staff", "reviewer") else Role.ADMIN
        u = User(email=email, display_name=email, role=r, is_demo=is_demo)
        u.set_password("correct-horse-1")
        _db.session.add(u)
        _db.session.commit()
        return u.id


class TestCost:
    def test_free_flow_cost(self, app):
        seg_id = _make_segment(app, 1, length_m=500.0, speed=20.0)
        with app.app_context():
            seg = _db.session.get(RoadSegment, seg_id)
            from civiceye.services.routing.graph import EdgeInfo
            ei = EdgeInfo(1, 2, 0, 1, 500.0, 20.0, None, False)
            ctx = RoutingContext(now=_utcnow_naive(), time_of_day="offpeak")
            ec = edge_cost(ei, ctx)
            assert ec is not None
            assert not ec.blocked
            # 500m / (20/3.6 m/s) = 90 seconds
            assert abs(ec.seconds - 90.0) < 1

    def test_congestion_multiplier(self, app):
        seg_id = _make_segment(app, 2)
        with app.app_context():
            seg = _db.session.get(RoadSegment, seg_id)
            from civiceye.services.routing.graph import EdgeInfo
            ei = EdgeInfo(2, 3, 0, 2, 500.0, 20.0, None, False)
            ctx = build_routing_context(now=_utcnow_naive(), time_of_day="peak")
            # No observation -> multiplier 1.0
            ec = edge_cost(ei, ctx)
            assert ec.seconds == 90.0

            # Add high congestion observation
            obs = TrafficObservation(
                segment_id=seg_id, observed_at=_utcnow_naive(),
                period="peak", pcu_per_min=80.0, stopped_ratio=0.6,
                level="high", source="video", is_demo=False,
            )
            _db.session.add(obs)
            _db.session.commit()

            # Rebuild context to pick up new observation
            ctx = build_routing_context(now=_utcnow_naive(), time_of_day="peak")
            ec2 = edge_cost(ei, ctx)
            assert ec2 is not None
            assert ec2.seconds > 90.0  # high congestion increases cost
            assert "high" in " ".join(ec2.reasons)

    def test_full_block_removes_edge(self, app):
        user_id = _make_user(app, "blocker@example.com")
        seg_id = _make_segment(app, 3)
        with app.app_context():
            seg = _db.session.get(RoadSegment, seg_id)
            from civiceye.services.routing.graph import EdgeInfo
            ei = EdgeInfo(1, 3, 0, 3, 1200.0, 20.0, None, False)
            ctx = build_routing_context(now=_utcnow_naive(), time_of_day="offpeak")

            # No reports -> not blocked
            ec = edge_cost(ei, ctx)
            assert ec is not None
            assert not ec.blocked

            # Add full_block report with enough confirmations
            report = RoadReport(
                reporter_id=user_id, segment_id=seg_id, type="full_block",
                latitude=12.9081, longitude=77.5665,
                expires_at=_utcnow_naive() + timedelta(hours=2),
                confirm_count=FULL_BLOCK_CONFIRMATIONS,
                is_demo=False,
            )
            _db.session.add(report)
            _db.session.commit()

            # Rebuild context to pick up new report
            ctx = build_routing_context(now=_utcnow_naive(), time_of_day="offpeak")
            ec2 = edge_cost(ei, ctx)
            assert ec2 is None  # fully blocked -> None


class TestPlanner:
    def test_plan_returns_routes(self, app):
        rg = _make_graph()
        ctx = RoutingContext(now=_utcnow_naive(), time_of_day="offpeak")
        routes = plan(12.9081, 77.5665, 12.9083, 77.5667, rg, ctx, k=3)
        assert len(routes) >= 1
        # At least the recommended route
        rec = [r for r in routes if r.recommended]
        assert len(rec) == 1
        assert rec[0].estimated_seconds > 0
        assert rec[0].distance_m > 0

    def test_baseline_route_present(self, app):
        rg = _make_graph()
        ctx = RoutingContext(now=_utcnow_naive(), time_of_day="offpeak")
        routes = plan(12.9081, 77.5665, 12.9083, 77.5667, rg, ctx, k=3)
        baselines = [r for r in routes if r.baseline]
        assert len(baselines) == 1
        assert baselines[0].penalty_seconds == 0.0

    def test_congestion_changes_route(self, app):
        """Adding high congestion on the A->B->C path should make A->C direct preferable."""
        # Create segment 1 in the DB so TrafficObservation FK works
        _make_segment(app, 1, length_m=500.0, speed=20.0, osm_id=101)
        _make_segment(app, 2, length_m=500.0, speed=20.0, osm_id=102)
        _make_segment(app, 3, length_m=1200.0, speed=20.0, osm_id=103)

        rg = _make_graph()
        ctx = RoutingContext(now=_utcnow_naive(), time_of_day="peak")

        # Without congestion: A->B->C = 90+90 = 180s, A->C = 1200m/(20/3.6) = 216s
        # A->B->C is faster
        routes = plan(12.9081, 77.5665, 12.9083, 77.5667, rg, ctx, k=3)
        rec = routes[0]
        assert rec.recommended

        # Now add high congestion on segment 1 (A->B)
        with app.app_context():
            obs = TrafficObservation(
                segment_id=1, observed_at=_utcnow_naive(),
                period="peak", pcu_per_min=80.0, stopped_ratio=0.6,
                level="high", source="video", is_demo=False,
            )
            _db.session.add(obs)
            _db.session.commit()

        routes2 = plan(12.9081, 77.5665, 12.9083, 77.5667, rg, ctx, k=3)
        rec2 = routes2[0]
        # With high congestion on A->B, A->B->C becomes more expensive
        # A->B free flow = 90s, with high mult 2.6 = 234s, + B->C 90s = 324s
        # A->C direct = 216s (free flow, no congestion)
        # So recommended should now be A->C direct (216s < 324s)
        assert rec2.estimated_seconds < 300  # A->C direct route


class TestGraphCoverage:
    def test_segment_coverage_zero_when_no_graph(self):
        rg = RoadGraph()
        assert rg.segment_coverage() == 0.0
        assert not rg.loaded


class TestCongestionMultipliers:
    def test_multiplier_values(self):
        assert CONGESTION_MULTIPLIER["low"] == 1.0
        assert CONGESTION_MULTIPLIER["medium"] == 1.6
        assert CONGESTION_MULTIPLIER["high"] == 2.6


class TestRouteAPI:
    def test_route_no_graph_returns_503(self, app, client):
        """When no road graph is loaded, /api/route returns 503."""
        # Ensure road_graph is not loaded
        from civiceye.services.routing.graph import road_graph
        road_graph._loaded = False
        resp = client.get("/api/route?from_lat=12.9081&from_lon=77.5665&to_lat=12.9120&to_lon=77.5710")
        assert resp.status_code == 503
        data = resp.get_json()
        assert "error" in data
        assert "graph" in data["error"].lower()
