"""Build the road network graph from OpenStreetMap via OSMnx.

Downloads the drivable road network around DSCE (Kumaraswamy Layout, Bengaluru),
simplifies it, saves a GraphML file for the routing engine, and populates the
`road_segments` table so reports can be snapped to segments and routing can use
segment-level congestion penalties.

Usage:
    python scripts/build_graph.py [--lat 12.9081 --lon 77.5665 --dist 1500] [--demo]
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone

import networkx as nx
import osmnx as ox
from shapely.geometry import LineString, mapping

# Ensure the package is importable when run as a script
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dotenv import load_dotenv

load_dotenv()

from civiceye import create_app  # noqa: E402
from civiceye.extensions import db  # noqa: E402
from civiceye.models import RoadSegment, utcnow  # noqa: E402
from civiceye.services.segments import refresh_segment_index  # noqa: E402

# Defaults from config (DSCE, Kumaraswamy Layout, Bengaluru)
DEFAULT_LAT = 12.9081
DEFAULT_LON = 77.5665
DEFAULT_DIST = 1500  # meters (~1.5 km radius covers the pilot area)

# Free-flow speed defaults by OSM highway class (km/h)
DEFAULT_SPEEDS = {
    "motorway": 60,
    "trunk": 50,
    "primary": 40,
    "secondary": 35,
    "tertiary": 30,
    "residential": 20,
    "service": 15,
    "unclassified": 20,
    "road": 20,
    "living_street": 10,
}

GRAPHML_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    "..", "instance", "graph", "study_area.graphml",
)


def _free_flow_kmph(highway) -> float:
    if isinstance(highway, list):
        highway = highway[0]
    return float(DEFAULT_SPEEDS.get(str(highway), 20))


def _edge_geometry_geojson(edge_data, graph=None, u=None, v=None) -> str | None:
    """Extract LineString geometry from OSMnx edge data (object or WKT string) as GeoJSON."""
    geom = edge_data.get("geometry")
    if isinstance(geom, str):
        try:
            from shapely import wkt
            geom = wkt.loads(geom)
        except Exception:
            geom = None
    if geom is None and graph is not None and u is not None and v is not None:
        un = graph.nodes.get(u, {})
        vn = graph.nodes.get(v, {})
        if ("x" in un or "lon" in un) and ("y" in un or "lat" in un) and ("x" in vn or "lon" in vn) and ("y" in vn or "lat" in vn):
            geom = LineString([
                (float(un.get("x", un.get("lon"))), float(un.get("y", un.get("lat")))),
                (float(vn.get("x", vn.get("lon"))), float(vn.get("y", vn.get("lat")))),
            ])
    if geom is None:
        return None
    if hasattr(geom, "__geo_interface__"):
        return json.dumps(mapping(geom))
    if isinstance(geom, LineString):
        return json.dumps(mapping(geom))
    return None


def _clean_graph_for_graphml(graph) -> nx.MultiDiGraph:
    """Remove non-serializable attributes (e.g. pyproj CRS) before GraphML export."""
    import networkx as nx

    # Clean graph-level attributes
    clean_attrs = {}
    for k, v in graph.graph.items():
        try:
            # Test if it's a basic type GraphML can handle
            if isinstance(v, (str, int, float, bool)) or v is None:
                clean_attrs[k] = v
            elif isinstance(v, (list, tuple, dict)):
                clean_attrs[k] = str(v)
            else:
                clean_attrs[k] = str(v)
        except Exception:
            clean_attrs[k] = str(v)
    graph.graph.clear()
    graph.graph.update(clean_attrs)

    # Clean node attributes
    for n in graph.nodes:
        clean = {}
        for k, v in graph.nodes[n].items():
            if isinstance(v, (str, int, float, bool)) or v is None:
                clean[k] = v
            else:
                clean[k] = str(v)
        graph.nodes[n].clear()
        graph.nodes[n].update(clean)

    # Clean edge attributes
    for u, v, k, data in graph.edges(keys=True, data=True):
        clean = {}
        for ak, av in data.items():
            if isinstance(av, (str, int, float, bool)) or av is None:
                clean[ak] = av
            else:
                clean[ak] = str(av)
        graph.edges[u, v, k].clear()
        graph.edges[u, v, k].update(clean)

    return graph


def build_graph(lat: float, lon: float, dist: int, demo: bool = False,
                overpass_url: str | None = None, from_graphml: bool = False) -> None:
    """Download OSM graph (or read existing GraphML), save GraphML, and populate road_segments."""
    if from_graphml and os.path.exists(GRAPHML_PATH):
        print(f"Loading existing GraphML from {GRAPHML_PATH} ...")
        graph = nx.read_graphml(GRAPHML_PATH)
        print(f"  Graph: {len(graph.nodes)} nodes, {len(graph.edges)} edges")
    else:
        endpoints = [overpass_url] if overpass_url else [
            "https://maps.mail.ru/osm/tools/overpass/api",
            "https://overpass-api.de/api",
            "https://overpass.private.coffee/api",
        ]
        ox.settings.overpass_rate_limit = False
        ox.settings.requests_timeout = 45
        graph = None
        last_exc: Exception | None = None
        for ep in endpoints:
            print(f"Downloading OSM drivable network around ({lat}, {lon}) dist={dist}m via {ep} ...")
            ox.settings.overpass_url = ep
            try:
                graph = ox.graph_from_point((lat, lon), dist=dist, network_type="drive", simplify=True)
                break
            except Exception as exc:
                print(f"  Mirror {ep} failed: {exc}")
                last_exc = exc
        if graph is None:
            raise RuntimeError(f"All Overpass endpoints failed: {last_exc}")
        print(f"  Graph: {len(graph.nodes)} nodes, {len(graph.edges)} edges")

        # Project to UTM for accurate lengths, then back to lat/lon for storage
        graph = ox.project_graph(graph, to_crs="EPSG:32643")  # UTM zone 43N (Bengaluru)
        graph = ox.add_edge_speeds(graph)
        graph = ox.add_edge_travel_times(graph)
        graph = ox.project_graph(graph, to_crs="EPSG:4326")  # back to WGS84

        # Clean non-serializable attributes before GraphML export
        graph = _clean_graph_for_graphml(graph)

        # Save GraphML for the routing engine
        os.makedirs(os.path.dirname(GRAPHML_PATH), exist_ok=True)
        nx.write_graphml(graph, GRAPHML_PATH)
        print(f"  GraphML saved to {GRAPHML_PATH}")

    # Populate road_segments table
    app = create_app()
    with app.app_context():
        # Clear existing segments (idempotent rebuild)
        db.session.query(RoadSegment).delete()
        db.session.commit()

        count = 0
        for u, v, k, data in graph.edges(keys=True, data=True):
            length_m = float(data.get("length", 0.0))
            if length_m <= 0:
                continue
            speed = data.get("speed_kph", _free_flow_kmph(data.get("highway")))
            if isinstance(speed, list):
                speed = speed[0] if speed else _free_flow_kmph(data.get("highway"))
            speed_kph = float(speed)
            name = data.get("name")
            if isinstance(name, list):
                name = name[0] if name else None
            oneway = str(data.get("oneway", False)).lower() in ("true", "1", "yes")
            geom_json = _edge_geometry_geojson(data, graph=graph, u=u, v=v)

            osm_id = data.get("osmid")
            if isinstance(osm_id, str):
                # GraphML cleaning converted lists to strings like "[691997520, 173153088]"
                try:
                    parsed = json.loads(osm_id)
                    if isinstance(parsed, list) and parsed:
                        osm_id = parsed[0]
                    elif isinstance(parsed, int):
                        osm_id = parsed
                    else:
                        osm_id = None
                except (ValueError, TypeError):
                    osm_id = None
            elif isinstance(osm_id, list):
                osm_id = osm_id[0] if osm_id else None
            highway = data.get("highway", "")
            if isinstance(highway, list):
                highway = highway[0] if highway else ""
            seg = RoadSegment(
                osm_way_id=int(osm_id) if osm_id is not None else None,
                u_node=int(u),
                v_node=int(v),
                name=str(name) if name else None,
                highway=str(highway),
                length_m=round(length_m, 2),
                free_flow_kmph=round(speed_kph, 1),
                geometry_geojson=geom_json,
                oneway=oneway,
                is_demo=demo,
                created_at=utcnow(),
            )
            db.session.add(seg)
            count += 1

        db.session.commit()
        print(f"  Inserted {count} road segments (is_demo={demo})")

        # Rebuild the in-memory segment index
        refresh_segment_index()
        print("  Segment index rebuilt.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Build OSM road graph for CivicEye navigation")
    parser.add_argument("--lat", type=float, default=DEFAULT_LAT, help="Centre latitude")
    parser.add_argument("--lon", type=float, default=DEFAULT_LON, help="Centre longitude")
    parser.add_argument("--dist", type=int, default=DEFAULT_DIST, help="Radius in metres")
    parser.add_argument("--demo", action="store_true", help="Flag segments as demo data")
    parser.add_argument("--from-graphml", action="store_true", help="Populate DB from existing GraphML without downloading")
    args = parser.parse_args()

    try:
        build_graph(args.lat, args.lon, args.dist, demo=args.demo, from_graphml=args.from_graphml)
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
