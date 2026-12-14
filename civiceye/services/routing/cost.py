"""Edge cost model for report- and congestion-aware routing.

cost(edge) = free-flow time x congestion multiplier + report penalty

Report penalty (seconds):
  * reports with a reviewed risk (mirrored from a reviewer-confirmed complaint):
    SEVERITY_PENALTY_SECONDS[risk] x SEVERITY_TYPE_MULTIPLIER[type]
  * other quick reports: REPORT_PENALTY_SECONDS[type]
  * unverified quick reports (no reviewer, no other user confirming) count at
    UNVERIFIED_WEIGHT; reports dismissed by 2+ more users than confirmed are ignored
  * only short-lived types (heavy traffic, blocked lane) fade over 2 hours;
    potholes and waterlogging count fully until they expire or are resolved
  * several reports on one road count once (the largest), so repeated
    submissions cannot dominate
  * a report applies to both directions of a two-way road

Congestion comes only from real video observations (source="video").
All weights are project design choices, not validated values.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from ...extensions import db
from ...models import (FULL_BLOCK_CONFIRMATIONS, REPORT_PENALTY_SECONDS, SEVERITY_PENALTY_SECONDS,
                       SEVERITY_TYPE_MULTIPLIER, TRANSIENT_REPORT_TYPES, UNVERIFIED_WEIGHT, RoadReport,
                       RoadSegment, TrafficJob, TrafficObservation, TrafficUpload, Viewpoint)
from ...services.report_lifecycle import apply_expiry_on_read

CONGESTION_MULTIPLIER = {"low": 1.0, "medium": 1.6, "high": 2.6}
TRANSIENT_FADE_MIN = 120.0
LABELS = {"pothole": "pothole", "waterlogging": "waterlogging", "heavy_traffic": "heavy traffic",
          "blocked_lane": "blocked lane", "road_work": "road work", "full_block": "road blocked"}


@dataclass(frozen=True)
class RoutingContext:
    """Pre-loaded observations and reports, so Dijkstra does no per-edge DB queries."""
    now: datetime
    time_of_day: str  # "peak" or "offpeak"
    freshness_horizon_min: int = 180
    freshness_full_min: int = 60
    observations: dict[int, TrafficObservation] = field(default_factory=dict)  # segment_id -> latest
    reports: dict[int, list[RoadReport]] = field(default_factory=dict)  # segment_id -> active reports
    camera_names: dict[int, str] = field(default_factory=dict)  # job_id -> viewpoint name


@dataclass(frozen=True)
class EdgeCost:
    seconds: float
    blocked: bool
    reasons: list[str]
    penalty_seconds: float = 0.0
    report_ids: tuple = ()


def _utcnow_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _freshness_weight(observed_at: datetime, ctx: RoutingContext) -> float:
    if observed_at is None:
        return 0.0
    age_min = (ctx.now - observed_at).total_seconds() / 60.0
    if age_min <= ctx.freshness_full_min:
        return 1.0
    if age_min >= ctx.freshness_horizon_min:
        return 0.0
    return 1.0 - (age_min - ctx.freshness_full_min) / (ctx.freshness_horizon_min - ctx.freshness_full_min)


def build_routing_context(now: datetime | None = None, time_of_day: str = "peak",
                          is_demo: bool = False) -> RoutingContext:
    """Bulk-load the latest real observations and active reports for one data set (demo or real)."""
    now = now or _utcnow_naive()
    apply_expiry_on_read()

    observations: dict[int, TrafficObservation] = {}
    horizon = now - timedelta(minutes=RoutingContext.freshness_horizon_min)
    obs_rows = db.session.scalars(
        db.select(TrafficObservation)
        .where(TrafficObservation.source == "video", TrafficObservation.is_demo.is_(bool(is_demo)),
               TrafficObservation.observed_at > horizon, TrafficObservation.observed_at <= now)
        .order_by(TrafficObservation.observed_at)
    ).all()
    for o in obs_rows:  # ordered ascending, so the last one per segment wins
        observations[o.segment_id] = o
    camera_names: dict[int, str] = {}
    job_ids = {o.job_id for o in observations.values() if o.job_id}
    if job_ids:
        rows = db.session.execute(
            db.select(TrafficJob.id, Viewpoint.name).join(TrafficUpload, TrafficJob.upload_id == TrafficUpload.id)
            .join(Viewpoint, TrafficUpload.viewpoint_id == Viewpoint.id).where(TrafficJob.id.in_(job_ids))
        ).all()
        camera_names = {jid: name for jid, name in rows}

    report_rows = db.session.scalars(
        db.select(RoadReport).where(RoadReport.status == "active", RoadReport.expires_at > now,
                                    RoadReport.is_demo.is_(bool(is_demo)), RoadReport.segment_id.isnot(None))
    ).all()
    reports: dict[int, list[RoadReport]] = {}
    if report_rows:
        seg_ids = {r.segment_id for r in report_rows}
        segs = {s.id: s for s in RoadSegment.query.filter(RoadSegment.id.in_(seg_ids)).all()}
        # The reverse direction of a two-way road is a separate segment: apply the report there too.
        pairs = {(s.v_node, s.u_node) for s in segs.values()}
        reverse: dict[tuple, list[int]] = {}
        if pairs:
            for s in RoadSegment.query.filter(RoadSegment.u_node.in_([p[0] for p in pairs])).all():
                if (s.u_node, s.v_node) in pairs:
                    reverse.setdefault((s.u_node, s.v_node), []).append(s.id)
        for r in report_rows:
            reports.setdefault(r.segment_id, []).append(r)
            s = segs.get(r.segment_id)
            if s is not None:
                for rid in reverse.get((s.v_node, s.u_node), []):
                    if rid != r.segment_id:
                        reports.setdefault(rid, []).append(r)

    return RoutingContext(now=now, time_of_day=time_of_day, observations=observations, reports=reports,
                          camera_names=camera_names)


def _age_text(minutes: float) -> str:
    return f"{round(minutes)} min" if minutes < 120 else f"{round(minutes / 60, 1)} h"


def report_penalty(r: RoadReport, now: datetime) -> tuple[float, str]:
    """Penalty in seconds for one report, and a human-readable reason. (0, "") if ignored."""
    if r.dismiss_count >= r.confirm_count + 2:
        return 0.0, ""
    if r.severity is not None and r.type in SEVERITY_TYPE_MULTIPLIER:
        base = SEVERITY_PENALTY_SECONDS.get(r.severity, 120) * SEVERITY_TYPE_MULTIPLIER[r.type]
        basis = f"reviewed risk {r.severity}/5"
    else:
        base = float(REPORT_PENALTY_SECONDS.get(r.type) or 0)
        basis = "quick report"
    verified = r.verified or r.confirm_count >= 1
    weight = 1.0 if verified else UNVERIFIED_WEIGHT
    age_min = max((now - r.created_at).total_seconds() / 60.0, 0.0)
    if r.type in TRANSIENT_REPORT_TYPES:
        weight *= max(0.0, 1.0 - age_min / TRANSIENT_FADE_MIN)
    penalty = base * weight
    if penalty <= 0:
        return 0.0, ""
    age = f"{round(age_min)} min" if age_min < 120 else (f"{round(age_min / 60)} h" if age_min < 2880
                                                        else f"{round(age_min / 1440)} days")
    status = "reviewer-verified" if r.verified else ("confirmed by another user" if verified else "unverified")
    return penalty, f"{LABELS.get(r.type, r.type)} ({basis}, {status}, reported {age} ago): +{round(penalty)} s"


def edge_cost(seg, ctx: RoutingContext) -> EdgeCost | None:
    """Traversal cost (seconds) for a graph edge. None means the edge is blocked."""
    from .graph import EdgeInfo
    if not isinstance(seg, EdgeInfo):
        return _edge_cost_from_model(seg, ctx)

    t0 = seg.length_m / (seg.free_flow_kmph / 3.6) if seg.free_flow_kmph > 0 else float("inf")
    reasons: list[str] = []

    cong_mult = 1.0
    if seg.segment_id is not None:
        obs = ctx.observations.get(seg.segment_id)
        if obs is not None:
            w = _freshness_weight(obs.observed_at, ctx)
            cong_mult = 1.0 + (CONGESTION_MULTIPLIER.get(obs.level, 1.0) - 1.0) * w
            if w > 0 and cong_mult > 1.0:
                age = _age_text((ctx.now - obs.observed_at).total_seconds() / 60)
                camera = ctx.camera_names.get(obs.job_id)
                where = f"camera '{camera}'" if camera else "video count"
                reasons.append(f"{obs.level} relative traffic density ({where}, recorded {age} ago): "
                               f"travel time x{cong_mult:.1f}")

    best_penalty, best_reason, ids = 0.0, "", []
    if seg.segment_id is not None:
        for r in ctx.reports.get(seg.segment_id, []):
            if r.type == "full_block":
                if r.confirm_count >= FULL_BLOCK_CONFIRMATIONS or r.verified:
                    return None
                continue
            p, why = report_penalty(r, ctx.now)
            if p > 0:
                ids.append(r.public_id)
                if p > best_penalty:
                    best_penalty, best_reason = p, why
    if best_reason:
        reasons.append(best_reason + (f" ({len(ids)} reports, counted once)" if len(ids) > 1 else ""))

    return EdgeCost(seconds=t0 * cong_mult + best_penalty, blocked=False, reasons=reasons,
                    penalty_seconds=best_penalty, report_ids=tuple(ids))


def _edge_cost_from_model(seg, ctx: RoutingContext) -> EdgeCost:
    t0 = seg.length_m / (seg.free_flow_kmph / 3.6) if seg.free_flow_kmph > 0 else float("inf")
    return EdgeCost(seconds=t0, blocked=False, reasons=["free flow"])
