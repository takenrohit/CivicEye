"""Which road segments a fixed camera viewpoint represents.

A camera sees one point on a road, but OpenStreetMap splits a road into short
segments at every junction (often 30-100 m). Applying a congestion reading to
just one short segment would barely change any route. The project assumption
(configurable, not validated) is that a reading represents every segment of the
same named road that comes within TRAFFIC_COVERAGE_M of the camera, in both
directions. Unnamed roads: only the camera's own segment and its reverse.
"""
from __future__ import annotations

import json
import math

from ..models import RoadSegment


def _distance_to_segment_m(lat: float, lon: float, seg: RoadSegment):
    """Shortest distance (m) from a point to the segment's polyline, using a local flat projection."""
    try:
        coords = [(float(c[1]), float(c[0])) for c in json.loads(seg.geometry_geojson)["coordinates"]]
    except (TypeError, ValueError, KeyError, IndexError):
        return None
    if not coords:
        return None
    ky = math.pi / 180 * 6_371_008.8
    kx = ky * math.cos(math.radians(lat))
    pts = [((c_lon - lon) * kx, (c_lat - lat) * ky) for c_lat, c_lon in coords]
    if len(pts) == 1:
        return math.hypot(*pts[0])
    best = math.inf
    for (ax, ay), (bx, by) in zip(pts, pts[1:]):
        dx, dy = bx - ax, by - ay
        l2 = dx * dx + dy * dy
        t = 0.0 if l2 == 0 else max(0.0, min(1.0, -(ax * dx + ay * dy) / l2))
        best = min(best, math.hypot(ax + t * dx, ay + t * dy))
    return best


def covered_segments(lat: float, lon: float, primary_id: int, radius_m: float) -> list[int]:
    """Segment ids represented by a camera at (lat, lon) whose nearest segment is primary_id."""
    from ..extensions import db
    primary = db.session.get(RoadSegment, primary_id)
    if primary is None:
        return []
    ids = {primary.id}
    # The opposite direction of the same edge.
    ids.update(s.id for s in RoadSegment.query.filter_by(u_node=primary.v_node, v_node=primary.u_node))
    if primary.name:
        for s in RoadSegment.query.filter(RoadSegment.name == primary.name):
            d = _distance_to_segment_m(lat, lon, s)
            if d is not None and d <= radius_m:
                ids.add(s.id)
    return sorted(ids)
