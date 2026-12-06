"""Edge cost model for congestion-aware routing (Phase 4)."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Optional

from ...extensions import db
from ...models import RoadReport, TrafficObservation, REPORT_PENALTY_SECONDS, FULL_BLOCK_CONFIRMATIONS
from ...services.report_lifecycle import apply_expiry_on_read


# Congestion multipliers per level (tunable; stored in config for tuning)
CONGESTION_MULTIPLIER = {
    "low": 1.0,
    "medium": 1.6,
    "high": 2.6,
}


@dataclass(frozen=True)
class RoutingContext:
    """Context for edge cost computation.

    Observations and reports are pre-loaded in bulk to avoid per-edge
    database queries during Dijkstra.
    """
    now: datetime
    time_of_day: str  # "peak" or "offpeak"
    freshness_horizon_min: int = 180   # observations fade to "no data" after 3h
    freshness_full_min: int = 60       # full weight within 1h
    # segment_id -> latest TrafficObservation
    observations: dict[int, TrafficObservation] = field(default_factory=dict)
    # segment_id -> list of active RoadReports
    reports: dict[int, list[RoadReport]] = field(default_factory=dict)


@dataclass(frozen=True)
class EdgeCost:
    seconds: float
    blocked: bool
    reasons: list[str]  # human-readable reasons for the cost


def _utcnow_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _freshness_weight(observed_at: datetime, ctx: RoutingContext) -> float:
    """Linear fade from 1.0 (fresh) to 0.0 (stale) over the horizon."""
    if observed_at is None:
        return 0.0
    age_min = (ctx.now - observed_at).total_seconds() / 60.0
    if age_min <= ctx.freshness_full_min:
        return 1.0
    if age_min >= ctx.freshness_horizon_min:
        return 0.0
    return 1.0 - (age_min - ctx.freshness_full_min) / (ctx.freshness_horizon_min - ctx.freshness_full_min)


def build_routing_context(now: datetime | None = None,
                          time_of_day: str = "peak") -> RoutingContext:
    """Bulk-load all observations and reports for efficient edge cost computation."""
    if now is None:
        now = _utcnow_naive()

    # Mark expired reports
    apply_expiry_on_read()

    # Latest observation per segment
    obs_rows = db.session.execute(
        db.select(TrafficObservation.segment_id, TrafficObservation)
        .group_by(TrafficObservation.segment_id)
        .having(TrafficObservation.observed_at == db.func.max(TrafficObservation.observed_at))
    ).all()
    observations = {row[0]: row[1] for row in obs_rows}

    # Active reports per segment
    report_rows = db.session.execute(
        db.select(RoadReport).where(
            RoadReport.status == "active",
            RoadReport.expires_at > now,
        )
    ).scalars().all()
    reports: dict[int, list[RoadReport]] = {}
    for r in report_rows:
        reports.setdefault(r.segment_id, []).append(r)

    return RoutingContext(
        now=now,
        time_of_day=time_of_day,
        observations=observations,
        reports=reports,
    )


def edge_cost(seg, ctx: RoutingContext) -> EdgeCost | None:
    """Compute the traversal cost (seconds) for a road segment.

    Returns None if the edge is fully blocked (infinite cost).
    Uses pre-loaded observations/reports from ctx (no per-edge DB queries).
    """
    from .graph import EdgeInfo
    if not isinstance(seg, EdgeInfo):
        # Allow passing a RoadSegment-like object too
        return _edge_cost_from_model(seg, ctx)

    reasons: list[str] = []
    now = ctx.now

    # Base free-flow time
    t0 = seg.length_m / (seg.free_flow_kmph / 3.6) if seg.free_flow_kmph > 0 else float("inf")

    # Congestion from latest traffic observation (pre-loaded)
    cong_mult = 1.0
    obs_reason = ""
    if seg.segment_id is not None:
        obs = ctx.observations.get(seg.segment_id)
        if obs is not None:
            w = _freshness_weight(obs.observed_at, ctx)
            base_mult = CONGESTION_MULTIPLIER.get(obs.level, 1.0)
            # Blend between free-flow and congested based on freshness
            cong_mult = 1.0 + (base_mult - 1.0) * w
            age_min = round((now - obs.observed_at).total_seconds() / 60)
            if w > 0:
                obs_reason = f"{obs.level} congestion observed {age_min} min ago"

    # Penalties from active road reports (pre-loaded)
    penalty_seconds = 0.0
    blocked = False
    report_reasons: list[str] = []
    if seg.segment_id is not None:
        for r in ctx.reports.get(seg.segment_id, []):
            penalty = REPORT_PENALTY_SECONDS.get(r.type)
            if penalty is None:
                # full_block -> remove edge if enough confirmations
                if r.confirm_count >= FULL_BLOCK_CONFIRMATIONS:
                    blocked = True
                    report_reasons.append(f"full block ({r.public_id})")
                continue
            # Age decay: older reports count less
            age_min = (now - r.created_at).total_seconds() / 60.0
            decay = max(0.0, 1.0 - age_min / 120.0)  # fade over 2h
            penalty_seconds += penalty * decay
            report_reasons.append(f"{r.type} (+{penalty}s, {round(age_min)} min old)")

    if blocked:
        return None

    total_seconds = t0 * cong_mult + penalty_seconds
    if obs_reason:
        reasons.append(obs_reason)
    reasons.extend(report_reasons)

    return EdgeCost(seconds=total_seconds, blocked=blocked, reasons=reasons)


def _edge_cost_from_model(seg, ctx: RoutingContext) -> EdgeCost:
    """Cost from a plain RoadSegment model (no graph edge info)."""
    t0 = seg.length_m / (seg.free_flow_kmph / 3.6) if seg.free_flow_kmph > 0 else float("inf")
    return EdgeCost(seconds=t0, blocked=False, reasons=["free flow"])
