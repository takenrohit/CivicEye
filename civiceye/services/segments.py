"""Segment snapping: snap a lat/lon point to the nearest road segment."""
from __future__ import annotations

import json
import math
from dataclasses import dataclass

from shapely.geometry import LineString, Point
from shapely.strtree import STRtree

from ..extensions import db
from ..models import RoadSegment


@dataclass(frozen=True)
class SegmentRef:
    id: int
    osm_way_id: int | None
    name: str | None
    highway: str | None
    length_m: float
    free_flow_kmph: float
    distance_m: float


def _load_segments() -> list[dict]:
    """Load all road segments with parsed geometry."""
    rows = db.session.execute(
        db.select(RoadSegment.id, RoadSegment.osm_way_id, RoadSegment.name,
                  RoadSegment.highway, RoadSegment.length_m,
                  RoadSegment.free_flow_kmph, RoadSegment.geometry_geojson)
    ).all()
    out = []
    for r in rows:
        geom = None
        if r.geometry_geojson:
            try:
                gj = json.loads(r.geometry_geojson)
                if gj.get("type") == "LineString":
                    geom = LineString(gj["coordinates"])
            except (ValueError, KeyError, TypeError):
                geom = None
        out.append({
            "id": r.id,
            "osm_way_id": r.osm_way_id,
            "name": r.name,
            "highway": r.highway,
            "length_m": r.length_m,
            "free_flow_kmph": r.free_flow_kmph,
            "geom": geom,
        })
    return out


class SegmentIndex:
    """In-memory STRtree index over segment geometries for fast nearest-neighbour snap."""

    def __init__(self) -> None:
        self._segments: list[dict] = []
        self._geom_segments: list[dict] = []
        self._tree: STRtree | None = None
        self._built = False

    def rebuild(self) -> None:
        self._segments = _load_segments()
        self._geom_segments = [s for s in self._segments if s["geom"] is not None]
        geoms = [s["geom"] for s in self._geom_segments]
        if geoms:
            self._tree = STRtree(geoms)
        else:
            self._tree = None
        self._built = True

    def snap(self, lat: float, lon: float) -> SegmentRef | None:
        """Return the nearest segment to (lat, lon) using haversine distance."""
        if not self._built:
            self.rebuild()
        if not self._segments:
            return None

        point = Point(lon, lat)  # Shapely uses (x, y) = (lon, lat)

        candidates: list[dict] = []
        if self._tree is not None and self._geom_segments:
            nearest = self._tree.nearest(point)
            if nearest is not None:
                candidates.append(self._geom_segments[int(nearest)])
        else:
            candidates = self._segments

        # Fallback: scan all if tree returned nothing useful
        if not candidates:
            candidates = self._segments

        best: SegmentRef | None = None
        best_dist = math.inf
        for s in candidates:
            if s["geom"] is None:
                continue
            # Nearest point on the segment line to the query point (Shapely 2 compatible)
            nearest_pt = s["geom"].interpolate(s["geom"].project(point))
            # Haversine distance (lat, lon)
            dist = _haversine_m(lat, lon, nearest_pt.y, nearest_pt.x)
            if dist < best_dist:
                best_dist = dist
                best = SegmentRef(
                    id=s["id"],
                    osm_way_id=s["osm_way_id"],
                    name=s["name"],
                    highway=s["highway"],
                    length_m=s["length_m"],
                    free_flow_kmph=s["free_flow_kmph"],
                    distance_m=dist,
                )
        return best


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6_371_008.8 * math.asin(math.sqrt(h))


# Module-level singleton (rebuilt when segments change)
segment_index = SegmentIndex()


def snap_to_segment(lat: float, lon: float) -> SegmentRef | None:
    """Public helper: snap a coordinate to the nearest road segment."""
    return segment_index.snap(lat, lon)


def refresh_segment_index() -> None:
    """Call after segments are loaded/changed (e.g. after build_graph)."""
    segment_index.rebuild()