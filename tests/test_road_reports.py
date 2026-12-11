"""Tests for Phase 2: road-condition reports, segment snapping, expiry."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from civiceye.extensions import db as _db
from civiceye.models import (
    RoadReport, RoadSegment, ReportConfirmation, utcnow, REPORT_TTL_MIN, Role, User,
)
from civiceye.services.report_lifecycle import (
    compute_expires_at, extend_expiry, apply_expiry_on_read,
    record_vote, escalate_to_complaint,
)
from civiceye.services.segments import SegmentRef, segment_index, refresh_segment_index
from .conftest import login


def _make_segment(app, lat=12.9081, lon=77.5665, name="Test Road", is_demo=False):
    with app.app_context():
        seg = RoadSegment(
            osm_way_id=12345, u_node=1, v_node=2, name=name, highway="residential",
            length_m=100.0, free_flow_kmph=20.0,
            geometry_geojson='{"type":"LineString","coordinates":[[77.5665,12.9081],[77.5666,12.9082]]}',
            oneway=False, is_demo=is_demo,
        )
        _db.session.add(seg)
        _db.session.commit()
        return seg.id


def _make_user(app, email, role="citizen", is_demo=False):
    with app.app_context():
        r = Role.CITIZEN if role == "citizen" else (Role.REVIEWER if role == "reviewer" else Role.ADMIN)
        u = User(email=email, display_name=email, role=r, is_demo=is_demo)
        u.set_password("correct-horse-1")
        _db.session.add(u)
        _db.session.commit()
        return u.id


class TestReportLifecycle:
    def test_compute_expires_at_uses_type_ttl(self, app):
        with app.app_context():
            t1 = utcnow()
            exp = compute_expires_at("pothole")
            t2 = utcnow()
            expected_min = t1 + timedelta(minutes=REPORT_TTL_MIN["pothole"])
            expected_max = t2 + timedelta(minutes=REPORT_TTL_MIN["pothole"])
            assert expected_min <= exp <= expected_max

    def test_extend_expiry_adds_ttl(self, app):
        user_id = _make_user(app, "extender@example.com")
        seg_id = _make_segment(app)
        with app.app_context():
            report = RoadReport(
                reporter_id=user_id, segment_id=seg_id, type="pothole",
                latitude=12.9081, longitude=77.5665,
                expires_at=utcnow() + timedelta(minutes=30),
                is_demo=False,
            )
            _db.session.add(report)
            _db.session.commit()
            before = report.expires_at
            extend_expiry(report)
            assert report.expires_at > before

    def test_apply_expiry_on_read_marks_expired(self, app):
        user_id = _make_user(app, "expiry@example.com")
        seg_id = _make_segment(app)
        with app.app_context():
            expired = RoadReport(
                reporter_id=user_id, segment_id=seg_id, type="heavy_traffic",
                latitude=12.9081, longitude=77.5665,
                expires_at=utcnow() - timedelta(minutes=5),
                is_demo=False,
            )
            active = RoadReport(
                reporter_id=user_id, segment_id=seg_id, type="pothole",
                latitude=12.9082, longitude=77.5666,
                expires_at=utcnow() + timedelta(days=30),
                is_demo=False,
            )
            _db.session.add_all([expired, active])
            _db.session.commit()
            n = apply_expiry_on_read()
            assert n == 1
            assert _db.session.get(RoadReport, expired.id).status == "expired"
            assert _db.session.get(RoadReport, active.id).status == "active"

    def test_record_vote_confirm_and_dismiss(self, app):
        user_id = _make_user(app, "voter@example.com")
        voter2_id = _make_user(app, "voter2@example.com")
        voter3_id = _make_user(app, "voter3@example.com")
        seg_id = _make_segment(app)
        with app.app_context():
            report = RoadReport(
                reporter_id=user_id, segment_id=seg_id, type="pothole",
                latitude=12.9081, longitude=77.5665,
                expires_at=utcnow() + timedelta(days=30),
                is_demo=False,
            )
            _db.session.add(report)
            _db.session.commit()
            assert record_vote(report, voter2_id, "confirm") is True
            assert report.confirm_count == 1
            assert record_vote(report, voter3_id, "dismiss") is True
            assert report.dismiss_count == 1
            # Same user cannot vote twice
            assert record_vote(report, voter2_id, "confirm") is False


class TestReportAPI:
    def test_create_report_snaps_to_segment(self, app, client, citizen):
        _make_segment(app)
        login(client, "alice@example.com")
        resp = client.post("/api/reports", json={
            "type": "pothole",
            "latitude": 12.9081,
            "longitude": 77.5665,
            "description": "Deep pothole near the bus stop.",
        })
        assert resp.status_code == 201
        data = resp.get_json()
        assert data["type"] == "pothole"
        assert data["status"] == "active"
        assert data["segment_id"] is not None
        assert "expires_at" in data

    def test_create_report_invalid_type_rejected(self, app, client, citizen):
        _make_segment(app)
        login(client, "alice@example.com")
        resp = client.post("/api/reports", json={
            "type": "not_a_type",
            "latitude": 12.9081,
            "longitude": 77.5665,
        })
        assert resp.status_code == 400

    def test_list_reports_returns_active_only(self, app, client, citizen):
        user_id = _make_user(app, "lister@example.com")
        active_pid = expired_pid = None
        with app.app_context():
            seg_id = _make_segment(app)
            active = RoadReport(
                reporter_id=user_id, segment_id=seg_id, type="pothole",
                latitude=12.9081, longitude=77.5665,
                expires_at=utcnow() + timedelta(days=30),
                is_demo=False,
            )
            expired = RoadReport(
                reporter_id=user_id, segment_id=seg_id, type="heavy_traffic",
                latitude=12.9082, longitude=77.5666,
                expires_at=utcnow() - timedelta(minutes=5),
                is_demo=False,
            )
            _db.session.add_all([active, expired])
            _db.session.commit()
            active_pid = active.public_id
            expired_pid = expired.public_id
        login(client, "alice@example.com")
        resp = client.get("/api/reports")
        assert resp.status_code == 200
        data = resp.get_json()
        public_ids = [f["properties"]["public_id"] for f in data["features"]]
        assert active_pid in public_ids
        assert expired_pid not in public_ids

    def test_vote_report(self, app, client, citizen, citizen2):
        user_id = _make_user(app, "voteowner@example.com")
        with app.app_context():
            seg_id = _make_segment(app)
            report = RoadReport(
                reporter_id=user_id, segment_id=seg_id, type="pothole",
                latitude=12.9081, longitude=77.5665,
                expires_at=utcnow() + timedelta(days=30),
                is_demo=False,
            )
            _db.session.add(report)
            _db.session.commit()
            public_id = report.public_id
        login(client, "bob@example.com")
        resp = client.post(f"/api/reports/{public_id}/vote", json={"vote": "confirm"})
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["confirm_count"] == 1
        # Same user voting again returns conflict
        resp2 = client.post(f"/api/reports/{public_id}/vote", json={"vote": "confirm"})
        assert resp2.status_code == 409

    def test_escalate_pothole_to_complaint(self, app, client, citizen):
        user_id = _make_user(app, "escalator@example.com")
        with app.app_context():
            seg_id = _make_segment(app)
            report = RoadReport(
                reporter_id=user_id, segment_id=seg_id, type="pothole",
                latitude=12.9081, longitude=77.5665,
                expires_at=utcnow() + timedelta(days=30),
                is_demo=False,
            )
            _db.session.add(report)
            _db.session.commit()
            public_id = report.public_id
        login(client, "alice@example.com")
        resp = client.post(f"/api/reports/{public_id}/escalate", json={"category": "pothole"})
        assert resp.status_code == 200
        data = resp.get_json()
        assert "complaint_id" in data

    def test_escalate_non_escalatable_type_rejected(self, app, client, citizen):
        user_id = _make_user(app, "noescalate@example.com")
        with app.app_context():
            seg_id = _make_segment(app)
            report = RoadReport(
                reporter_id=user_id, segment_id=seg_id, type="heavy_traffic",
                latitude=12.9081, longitude=77.5665,
                expires_at=utcnow() + timedelta(days=30),
                is_demo=False,
            )
            _db.session.add(report)
            _db.session.commit()
            public_id = report.public_id
        login(client, "alice@example.com")
        resp = client.post(f"/api/reports/{public_id}/escalate", json={"category": "heavy_traffic"})
        assert resp.status_code == 400


class TestSegmentSnapping:
    def test_snap_returns_nearest_segment(self, app):
        with app.app_context():
            _make_segment(app, lat=12.9081, lon=77.5665, name="Road A")
            refresh_segment_index()
            result = segment_index.snap(12.9081, 77.5665)
            assert result is not None
            assert isinstance(result, SegmentRef)
            assert result.name == "Road A"
            assert result.distance_m < 50  # very close to the segment

    def test_snap_returns_none_when_no_segments(self, app):
        with app.app_context():
            refresh_segment_index()
            result = segment_index.snap(12.9081, 77.5665)
            assert result is None


class TestReportTTL:
    def test_ttl_values_are_reasonable(self):
        """TTLs from architecture.md: heavy_traffic 45min, pothole 30d, etc."""
        assert REPORT_TTL_MIN["heavy_traffic"] == 45
        assert REPORT_TTL_MIN["pothole"] == 43200  # 30 days
        assert REPORT_TTL_MIN["road_work"] == 10080  # 7 days
        assert REPORT_TTL_MIN["waterlogging"] == 360  # 6 hours


class TestDuplicateLinking:
    def test_create_report_group(self, app, client, citizen):
        user_id = _make_user(app, "grouper@example.com")
        seg_id = _make_segment(app)
        with app.app_context():
            reports = []
            for i in range(3):
                r = RoadReport(
                    reporter_id=user_id, segment_id=seg_id, type="pothole",
                    latitude=12.9081 + i * 0.0001, longitude=77.5665 + i * 0.0001,
                    expires_at=utcnow() + timedelta(days=30),
                    is_demo=False,
                )
                _db.session.add(r)
                _db.session.commit()
                reports.append(r.public_id)
        login(client, "alice@example.com")
        resp = client.post("/api/reports/groups", json={"report_ids": reports})
        assert resp.status_code == 201
        data = resp.get_json()
        assert data["group_id"] is not None
        assert data["report_count"] == 3

    def test_create_group_need_at_least_2(self, app, client, citizen):
        login(client, "alice@example.com")
        resp = client.post("/api/reports/groups", json={"report_ids": ["CE-AAAAAAAAAAAA"]})
        assert resp.status_code == 400

    def test_report_group_endpoint(self, app, client, citizen):
        user_id = _make_user(app, "groupmember@example.com")
        seg_id = _make_segment(app)
        with app.app_context():
            r1 = RoadReport(
                reporter_id=user_id, segment_id=seg_id, type="pothole",
                latitude=12.9081, longitude=77.5665,
                expires_at=utcnow() + timedelta(days=30),
                is_demo=False,
            )
            r2 = RoadReport(
                reporter_id=user_id, segment_id=seg_id, type="pothole",
                latitude=12.9082, longitude=77.5666,
                expires_at=utcnow() + timedelta(days=30),
                is_demo=False,
            )
            _db.session.add_all([r1, r2])
            _db.session.commit()
            pids = [r1.public_id, r2.public_id]
        login(client, "alice@example.com")
        # Create group
        resp = client.post("/api/reports/groups", json={"report_ids": pids})
        assert resp.status_code == 201
        group_id = resp.get_json()["group_id"]

        # Check group endpoint for first report
        resp = client.get(f"/api/reports/{pids[0]}/group")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["group_id"] == group_id
        assert data["is_representative"] is True  # first report is representative

        # Check group endpoint for second report
        resp = client.get(f"/api/reports/{pids[1]}/group")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["group_id"] == group_id
        assert data["is_representative"] is False

    def test_link_report_to_group(self, app, client, citizen):
        user_id = _make_user(app, "linker@example.com")
        seg_id = _make_segment(app)
        with app.app_context():
            r1 = RoadReport(
                reporter_id=user_id, segment_id=seg_id, type="pothole",
                latitude=12.9081, longitude=77.5665,
                expires_at=utcnow() + timedelta(days=30),
                is_demo=False,
            )
            r2 = RoadReport(
                reporter_id=user_id, segment_id=seg_id, type="pothole",
                latitude=12.9082, longitude=77.5666,
                expires_at=utcnow() + timedelta(days=30),
                is_demo=False,
            )
            _db.session.add_all([r1, r2])
            _db.session.commit()
            # Create group with r1 only... actually need 2 for group creation
            # Create group manually
            from civiceye.models import ReportGroup, ReportLink
            group = ReportGroup(
                name="Test group", representative_report_id=r1.id,
                segment_id=seg_id, is_demo=False,
            )
            _db.session.add(group)
            _db.session.commit()
            _db.session.add(ReportLink(
                group_id=group.id, report_id=r1.id, linked_by_id=user_id,
            ))
            _db.session.commit()
            group_id = group.id
            r2_pid = r2.public_id

        login(client, "alice@example.com")
        resp = client.post(f"/api/reports/{r2_pid}/link", json={"group_id": group_id})
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["group_id"] == group_id

    def test_unlink_report_from_group(self, app, client, citizen):
        user_id = _make_user(app, "unlinker@example.com")
        seg_id = _make_segment(app)
        with app.app_context():
            from civiceye.models import ReportGroup, ReportLink
            r1 = RoadReport(
                reporter_id=user_id, segment_id=seg_id, type="pothole",
                latitude=12.9081, longitude=77.5665,
                expires_at=utcnow() + timedelta(days=30),
                is_demo=False,
            )
            r2 = RoadReport(
                reporter_id=user_id, segment_id=seg_id, type="pothole",
                latitude=12.9082, longitude=77.5666,
                expires_at=utcnow() + timedelta(days=30),
                is_demo=False,
            )
            _db.session.add_all([r1, r2])
            _db.session.commit()
            group = ReportGroup(
                name="Test group", representative_report_id=r1.id,
                segment_id=seg_id, is_demo=False,
            )
            _db.session.add(group)
            _db.session.flush()
            _db.session.add_all([
                ReportLink(group_id=group.id, report_id=r1.id, linked_by_id=user_id),
                ReportLink(group_id=group.id, report_id=r2.id, linked_by_id=user_id),
            ])
            _db.session.commit()
            group_id = group.id
            r1_pid = r1.public_id
            r2_pid = r2.public_id

        login(client, "alice@example.com")
        resp = client.post(f"/api/reports/{r2_pid}/unlink")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["group_deleted"] is False  # r1 still in group

        # Unlink the last report -> group should be deleted
        resp = client.post(f"/api/reports/{r1_pid}/unlink")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["group_deleted"] is True


class TestPagesAndHtmlForms:
    def test_public_map_and_navigate_pages_render(self, client):
        assert client.get("/map").status_code == 200
        assert client.get("/navigate").status_code == 200

    def test_html_report_form_submission(self, app, client, citizen):
        _make_segment(app)
        login(client, "alice@example.com")
        resp = client.post("/reports/", data={
            "type": "pothole",
            "latitude": "12.9081",
            "longitude": "77.5665",
            "description": "Reported via HTML form",
        }, follow_redirects=True)
        assert resp.status_code == 200
        assert b"Road report submitted" in resp.data

    def test_segment_snap_ignores_none_geometries(self, app):
        with app.app_context():
            _db.session.add(RoadSegment(
                osm_way_id=999, u_node=1, v_node=2, name="No Geom", highway="residential",
                length_m=50.0, free_flow_kmph=20.0, geometry_geojson=None, oneway=False, is_demo=False,
            ))
            _db.session.commit()
            _make_segment(app, lat=12.9081, lon=77.5665, name="Valid Road")
            refresh_segment_index()
            res = segment_index.snap(12.9081, 77.5665)
            assert res is not None
            assert res.name == "Valid Road"
