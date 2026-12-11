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

        # Build lookups: (u_node, v_node) -> segment_id (exact), fallback osm_way_id -> segment_id
        rows = db.session.execute(select(RoadSegment)).scalars().all()
        uv_to_seg = {(int(r.u_node), int(r.v_node)): r.id for r in rows}
        way_to_seg = {r.osm_way_id: r.id for r in rows if r.osm_way_id is not None}

        for u, v, k, data in self._graph.edges(keys=True, data=True):
            osm_id = data.get("osmid")
            if isinstance(osm_id, str):
                # GraphML round-trip converts lists to strings like "[691997520, 173153088]"
                try:
                    parsed = json.loads(osm_id)
                    if isinstance(parsed, list) and parsed:
                        osm_id = parsed[0]
                    else:
                        osm_id = int(parsed) if str(parsed).isdigit() else None
                except (ValueError, TypeError):
                    osm_id = None
            elif isinstance(osm_id, list):
                osm_id = osm_id[0] if osm_id else None
            seg_id = uv_to_seg.get((int(u), int(v)))
            if seg_id is None and osm_id is not None:
                seg_id = way_to_seg.get(int(osm_id))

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
                    shp_geom = wkt.loads(geom) if isinstance(geom, str) else geom
                    geom_json = json.dumps(shp_mapping(shp_geom))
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
