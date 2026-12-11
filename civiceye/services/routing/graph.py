"""Road graph loading and segment attachment (Phase 4)."""
from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass
from typing import Optional

import networkx as nx

from ..segments import segment_index, refresh_segment_index
from ...models import RoadSegment


@dataclass(frozen=True)
class EdgeInfo:
    """Cost-relevant attributes of a graph edge."""
    u: int
    v: int
    key: int
    segment_id: Optional[int]
    length_m: float
    free_flow_kmph: float
    geometry_geojson: Optional[str]
    oneway: bool


class RoadGraph:
    """Loaded road graph with segment ids attached and cached in memory."""

    def __init__(self) -> None:
        self._graph: Optional[nx.MultiDiGraph] = None
        self._edges: dict[int, EdgeInfo] = {}  # edge id (u,v,key) -> EdgeInfo
        self._node_coords: dict[int, tuple[float, float]] = {}
        self._loaded = False

    def load(self, graphml_path: str) -> None:
        """Load GraphML and attach segment ids from the DB."""
        if not os.path.exists(graphml_path):
            raise FileNotFoundError(f"GraphML not found: {graphml_path}")
        self._graph = nx.read_graphml(graphml_path)
        self._attach_segments()
        self._loaded = True

    def _attach_segments(self) -> None:
        """Attach road_segment ids to graph edges by matching OSM way id."""
        if self._graph is None:
            return
        from ...extensions import db
        from sqlalchemy import select

        # Segments are created one per graph edge (build_graph), so match on the edge's
        # end nodes. Matching on OSM way id is wrong: one way has many edges.
        rows = db.session.execute(select(RoadSegment.id, RoadSegment.u_node, RoadSegment.v_node)).all()
        pair_to_seg: dict[tuple[int, int], int] = {}
        for r in rows:
            pair_to_seg.setdefault((int(r.u_node), int(r.v_node)), r.id)
        self._edges = {}
        self._node_coords = {}
        for n, nd in self._graph.nodes(data=True):
            try:
                self._node_coords[int(n)] = (float(nd.get("y", nd.get("lat"))), float(nd.get("x", nd.get("lon"))))
            except (TypeError, ValueError):
                continue

        for u, v, k, data in self._graph.edges(keys=True, data=True):
            seg_id = pair_to_seg.get((int(u), int(v)))

            length_m = float(data.get("length", 0.0))
            speed_kph = float(data.get("speed_kph", 20.0))
            name = data.get("name")
            if isinstance(name, list):
                name = name[0] if name else None
            highway = data.get("highway")
            if isinstance(highway, list):
                highway = highway[0] if highway else ""
            oneway = str(data.get("oneway", False)).lower() in ("true", "1", "yes")
            geom = data.get("geometry")
            geom_json = None
            if geom is not None:
                try:
                    from shapely import wkt
                    from shapely.geometry import mapping as shp_mapping
                    if isinstance(geom, str):
                        geom = wkt.loads(geom)  # GraphML stores geometry as WKT text
                    geom_json = json.dumps(shp_mapping(geom))
                except Exception:
                    geom_json = None

            edge_id = (int(u), int(v), int(k))
            self._edges[edge_id] = EdgeInfo(
                u=int(u), v=int(v), key=int(k),
                segment_id=seg_id,
                length_m=length_m,
                free_flow_kmph=speed_kph,
                geometry_geojson=geom_json,
                oneway=oneway,
            )

    def edge(self, u: int, v: int, key: int = 0) -> Optional[EdgeInfo]:
        return self._edges.get((int(u), int(v), int(key)))

    def node_latlon(self, n: int) -> Optional[tuple[float, float]]:
        return self._node_coords.get(int(n))

    def edge_latlons(self, u: int, v: int, key: int = 0) -> list[list[float]]:
        """[lat, lon] points along an edge, oriented from u to v (road curves included)."""
        a, b = self.node_latlon(u), self.node_latlon(v)
        e = self.edge(u, v, key)
        pts: list[list[float]] = []
        if e is not None and e.geometry_geojson:
            try:
                coords = json.loads(e.geometry_geojson).get("coordinates", [])
                pts = [[float(c[1]), float(c[0])] for c in coords]
            except (ValueError, TypeError, IndexError):
                pts = []
        if not pts:
            return [list(p) for p in (a, b) if p is not None]
        if a is not None:
            d0 = (pts[0][0] - a[0]) ** 2 + (pts[0][1] - a[1]) ** 2
            d1 = (pts[-1][0] - a[0]) ** 2 + (pts[-1][1] - a[1]) ** 2
            if d1 < d0:
                pts.reverse()
        return pts

    def path_latlons(self, edges) -> list[list[float]]:
        out: list[list[float]] = []
        for u, v, k in edges:
            pts = self.edge_latlons(u, v, k)
            out.extend(pts[1:] if out else pts)
        return [[round(p[0], 6), round(p[1], 6)] for p in out]

    def edges(self):
        return self._edges.values()

    def graph(self):
        return self._graph

    @property
    def loaded(self) -> bool:
        return self._loaded

    def node_count(self) -> int:
        return self._graph.number_of_nodes() if self._graph else 0

    def edge_count(self) -> int:
        return self._graph.number_of_edges() if self._graph else 0

    def segment_coverage(self) -> float:
        """Fraction of graph edges that have a segment id attached."""
        if not self._edges:
            return 0.0
        with_seg = sum(1 for e in self._edges.values() if e.segment_id is not None)
        return with_seg / len(self._edges)


# Module-level singleton
road_graph = RoadGraph()


def load_road_graph(graphml_path: str) -> RoadGraph:
    road_graph.load(graphml_path)
    return road_graph


def reload_segment_index() -> None:
    """Rebuild the in-memory segment spatial index."""
    refresh_segment_index()
