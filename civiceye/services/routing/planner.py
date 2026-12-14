"""Report-aware route planning with Dijkstra.

Routes returned:
  recommended  Dijkstra on edge cost (free-flow time + congestion + report penalties)
  alternatives up to k-1 further routes, found by Dijkstra after making the
               edges of earlier routes 40% more expensive (fast "penalty method";
               alternatives are not guaranteed to be the k best)
  baseline     shortest distance, ignoring reports and congestion
Times are estimates from assumed free-flow speeds (OSMnx defaults) plus
penalties; they are not live traffic times.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Optional

import networkx as nx

from .cost import RoutingContext, edge_cost
from .graph import RoadGraph

MAX_ENDPOINT_SNAP_M = 300.0
ALT_PENALTY = 1.4


@dataclass(frozen=True)
class Route:
    edges: list[tuple[int, int, int]]
    nodes: list[int]
    distance_m: float
    estimated_seconds: float
    free_flow_seconds: float
    penalty_seconds: float
    explanation: str
    baseline: bool = False
    recommended: bool = False
    reasons: tuple = ()
    report_ids: tuple = ()


def _haversine(lat1, lon1, lat2, lon2) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    h = (math.sin((p2 - p1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2)
    return 2 * 6_371_008.8 * math.asin(math.sqrt(h))


def nearest_node(graph: RoadGraph, lat: float, lon: float) -> tuple[Optional[int], float]:
    best, best_d = None, float("inf")
    for n, data in graph.graph().nodes(data=True):
        try:
            d = _haversine(lat, lon, float(data.get("y", data.get("lat"))), float(data.get("x", data.get("lon"))))
        except (TypeError, ValueError):
            continue
        if d < best_d:
            best, best_d = int(n), d
    return best, best_d


def _nearest_node(g, lat, lon):  # backwards-compatible helper
    rg = RoadGraph()
    rg._graph = g
    return nearest_node(rg, lat, lon)[0]


def _cost_graph(graph: RoadGraph, ctx: RoutingContext):
    """Simple DiGraph with the cheapest parallel edge per (u, v), plus edge details."""
    g = nx.DiGraph()
    details = {}
    for e in graph.edges():
        ec = edge_cost(e, ctx)
        if ec is None:
            continue  # blocked
        free = e.length_m / (e.free_flow_kmph / 3.6) if e.free_flow_kmph > 0 else float("inf")
        if g.has_edge(e.u, e.v) and g[e.u][e.v]["weight"] <= ec.seconds:
            continue
        g.add_edge(e.u, e.v, weight=ec.seconds, length=e.length_m)
        details[(e.u, e.v)] = (e.key, e.length_m, free, ec)
    return g, details


def _route_from_path(path, details, *, baseline=False, recommended=False) -> Route:
    edges, dist, est, free, pen = [], 0.0, 0.0, 0.0, 0.0
    reasons, ids = [], []
    for u, v in zip(path, path[1:]):
        key, length, ff, ec = details[(u, v)]
        edges.append((u, v, key))
        dist += length
        free += ff
        if baseline:
            est += ff
            continue
        est += ec.seconds
        pen += ec.penalty_seconds
        for r in ec.reasons:
            if r not in reasons:
                reasons.append(r)
        ids.extend(i for i in ec.report_ids if i not in ids)
    if baseline:
        explanation = "Shortest distance, ignoring reports and traffic data. Shown for comparison."
    elif reasons:
        explanation = "Still passes: " + "; ".join(reasons[:3])
    else:
        explanation = "No active reports or traffic observations on this route."
    return Route(edges=edges, nodes=list(path), distance_m=round(dist, 1), estimated_seconds=round(est, 1),
                 free_flow_seconds=round(free, 1), penalty_seconds=round(pen, 1), explanation=explanation,
                 baseline=baseline, recommended=recommended, reasons=tuple(reasons), report_ids=tuple(ids))


def plan(origin_lat: float, origin_lon: float, dest_lat: float, dest_lon: float,
         graph: RoadGraph, ctx: RoutingContext, k: int = 3) -> list[Route]:
    """Recommended route first, then alternatives, then the distance-only baseline."""
    if not graph.loaded or graph.graph() is None:
        return []
    o, od = nearest_node(graph, origin_lat, origin_lon)
    d, dd = nearest_node(graph, dest_lat, dest_lon)
    if o is None or d is None or od > MAX_ENDPOINT_SNAP_M or dd > MAX_ENDPOINT_SNAP_M or o == d:
        return []

    g, details = _cost_graph(graph, ctx)
    routes: list[Route] = []
    try:
        path = nx.dijkstra_path(g, o, d, weight="weight")
    except (nx.NetworkXNoPath, nx.NodeNotFound):
        path = None
    if path:
        routes.append(_route_from_path(path, details, recommended=True))
        # Alternatives: penalise edges already used, re-run Dijkstra.
        used = set(zip(path, path[1:]))
        seen = {tuple(path)}
        for _ in range(max(0, k - 1)):
            def w(u, v, data, used=frozenset(used)):
                return data["weight"] * (ALT_PENALTY if (u, v) in used else 1.0)
            try:
                alt = nx.dijkstra_path(g, o, d, weight=w)
            except (nx.NetworkXNoPath, nx.NodeNotFound):
                break
            if tuple(alt) in seen:
                break
            seen.add(tuple(alt))
            used |= set(zip(alt, alt[1:]))
            routes.append(_route_from_path(alt, details))

    try:
        bpath = nx.dijkstra_path(g, o, d, weight="length")
        routes.append(_route_from_path(bpath, details, baseline=True))
    except (nx.NetworkXNoPath, nx.NodeNotFound):
        pass
    return routes


def avoided_reasons(baseline: Route, recommended: Route, details_ctx: RoutingContext, graph: RoadGraph) -> list[str]:
    """Reports and congestion on the shortest-distance route that the recommended route avoids."""
    rec_reasons = set(recommended.reasons)
    rec_ids = set(recommended.report_ids)
    out = []
    for u, v, key in baseline.edges:
        e = graph.edge(u, v, key)
        if e is None:
            continue
        ec = edge_cost(e, details_ctx)
        if ec is None:
            if "a road blocked by confirmed reports" not in out:
                out.append("a road blocked by confirmed reports")
            continue
        if set(ec.report_ids) & rec_ids:
            continue  # the recommended route still passes this report
        for r in ec.reasons:
            if r not in rec_reasons and r not in out:
                out.append(r)
    return out
