"""Congestion-aware route planning: Dijkstra + k alternatives (Phase 4)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

import itertools
import networkx as nx

from .cost import edge_cost, RoutingContext, _utcnow_naive, build_routing_context
from .graph import RoadGraph, EdgeInfo


@dataclass(frozen=True)
class Route:
    """A candidate route with cost breakdown."""
    edges: list[tuple[int, int, int]]  # (u, v, key)
    nodes: list[int]
    distance_m: float
    estimated_seconds: float
    free_flow_seconds: float
    penalty_seconds: float
    explanation: str
    baseline: bool = False
    recommended: bool = False


def _edge_length(graph, u: int, v: int, key: int) -> float:
    data = graph.get_edge_data(u, v, key)
    return float(data.get("length", 0.0)) if data else 0.0


def _edge_free_flow_seconds(graph, u: int, v: int, key: int) -> float:
    data = graph.get_edge_data(u, v, key)
    length = float(data.get("length", 0.0))
    speed = float(data.get("speed_kph", 20.0))
    if speed <= 0 or length <= 0:
        return float("inf")
    return length / (speed / 3.6)


def _nearest_node(graph, lat: float, lon: float) -> Optional[int]:
    """Find the graph node nearest to (lat, lon) using haversine."""
    import math

    def haversine(lat1, lon1, lat2, lon2):
        p1, p2 = math.radians(lat1), math.radians(lat2)
        dp = p2 - p1
        dl = math.radians(lon2 - lon1)
        h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
        return 2 * 6_371_008.8 * math.asin(math.sqrt(h))

    best_node = None
    best_dist = float("inf")
    for n, data in graph.nodes(data=True):
        try:
            nlat = float(data.get("y", data.get("lat", 0)))
            nlon = float(data.get("x", data.get("lon", 0)))
            d = haversine(lat, lon, nlat, nlon)
            if d < best_dist:
                best_dist = d
                best_node = int(n)
        except (TypeError, ValueError):
            continue
    return best_node


def plan(origin_lat: float, origin_lon: float,
         dest_lat: float, dest_lon: float,
         graph: RoadGraph, ctx: RoutingContext, k: int = 3) -> list[Route]:
    """Plan up to k routes from origin to destination.

    Returns routes sorted by estimated time (recommended first).
    Includes a distance-only baseline for comparison.
    """
    if not graph.loaded:
        return []

    g = graph.graph()
    if g is None:
        return []

    origin_node = _nearest_node(g, origin_lat, origin_lon)
    dest_node = _nearest_node(g, dest_lat, dest_lon)
    if origin_node is None or dest_node is None:
        return []

    routes: list[Route] = []

    # Build a cost-weighted copy of the graph for Dijkstra
    # GraphML node IDs are strings; convert to int for matching with origin/dest
    cost_graph = nx.MultiDiGraph()
    for n in g.nodes():
        cost_graph.add_node(int(n), **g.nodes[n])
    for u, v, key, data in g.edges(keys=True, data=True):
        seg = graph.edge(int(u), int(v), int(key))
        if seg is None:
            continue
        ec = edge_cost(seg, ctx)
        if ec is None or ec.blocked:
            continue  # skip fully blocked edges
        cost_graph.add_edge(int(u), int(v), key=int(key),
                            weight=ec.seconds,
                            length=_edge_length(g, u, v, key),
                            free_flow_sec=_edge_free_flow_seconds(g, u, v, key),
                            reasons=ec.reasons)

    # Route 1: Dijkstra on cost (recommended)
    try:
        path = nx.dijkstra_path(cost_graph, origin_node, dest_node, weight="weight")
        edges = _path_edges(cost_graph, list(zip(path[:-1], path[1:])))
        route = _build_route(cost_graph, graph, edges, ctx, recommended=True)
        if route is not None:
            routes.append(route)
    except (nx.NetworkXNoPath, nx.NodeNotFound):
        pass

    # Routes 2..k: k-shortest simple paths on a simple DiGraph (dedup by edge set)
    if len(routes) < k and routes:
        try:
            recommended_edge_set = frozenset(
                (min(u, v), max(u, v), key) for u, v, key in routes[0].edges
            )
            # Build a simple DiGraph for k-shortest paths (networkx doesn't support MultiDiGraph here)
            simple_g = nx.DiGraph()
            for n in cost_graph.nodes():
                simple_g.add_node(n, **cost_graph.nodes[n])
            for u, v, key, data in cost_graph.edges(keys=True, data=True):
                # Keep the minimum weight edge between any pair
                if simple_g.has_edge(u, v):
                    existing = simple_g[u][v]["weight"]
                    if data["weight"] < existing:
                        simple_g[u][v]["weight"] = data["weight"]
                else:
                    simple_g.add_edge(u, v, weight=data["weight"])

            # Limit path enumeration to avoid combinatorial explosion on large graphs
            max_paths_to_check = k * 10  # examine up to 10x the needed alternatives
            simple_paths = itertools.islice(
                nx.shortest_simple_paths(simple_g, origin_node, dest_node, weight="weight"),
                max_paths_to_check,
            )
            seen_edge_sets = {recommended_edge_set}
            for sp in simple_paths:
                if len(routes) >= k:
                    break
                sp_edges = list(zip(sp[:-1], sp[1:]))
                # Reconstruct edge keys from cost_graph
                edges = []
                for u, v in sp_edges:
                    data = cost_graph.get_edge_data(u, v)
                    if data:
                        best_key = min(data.keys(), key=lambda kk: data[kk].get("weight", float("inf")))
                        edges.append((int(u), int(v), int(best_key)))
                if not edges:
                    continue
                edge_set = frozenset((min(u, v), max(u, v), key) for u, v, key in edges)
                if edge_set in seen_edge_sets:
                    continue
                seen_edge_sets.add(edge_set)
                route = _build_route(cost_graph, graph, edges, ctx)
                if route is not None:
                    routes.append(route)
        except (nx.NetworkXNoPath, nx.NodeNotFound):
            pass

    # Baseline: distance-only (cost = length, no congestion/report penalties)
    baseline_graph = nx.MultiDiGraph()
    for n in g.nodes():
        baseline_graph.add_node(int(n), **g.nodes[n])
    for u, v, key, data in g.edges(keys=True, data=True):
        length = _edge_length(g, u, v, key)
        baseline_graph.add_edge(
            int(u), int(v), key=int(key), weight=length, length=length,
            free_flow_sec=_edge_free_flow_seconds(g, u, v, key),
        )
    try:
        bpath = nx.dijkstra_path(baseline_graph, origin_node, dest_node, weight="weight")
        bedges = _path_edges(baseline_graph, list(zip(bpath[:-1], bpath[1:])))
        baseline_route = _build_route(baseline_graph, graph, bedges, ctx, baseline=True)
        if baseline_route is not None:
            # Baseline uses free-flow seconds only
            baseline_route = Route(
                edges=baseline_route.edges,
                nodes=baseline_route.nodes,
                distance_m=baseline_route.distance_m,
                estimated_seconds=baseline_route.free_flow_seconds,
                free_flow_seconds=baseline_route.free_flow_seconds,
                penalty_seconds=0.0,
                explanation="Shortest distance route (no congestion or report penalties).",
                baseline=True,
            )
            routes.append(baseline_route)
    except (nx.NetworkXNoPath, nx.NodeNotFound):
        pass

    # Sort: recommended first, then by estimated time
    routes.sort(key=lambda r: (not r.recommended, r.estimated_seconds))
    if routes:
        routes[0] = Route(
            edges=routes[0].edges, nodes=routes[0].nodes,
            distance_m=routes[0].distance_m,
            estimated_seconds=routes[0].estimated_seconds,
            free_flow_seconds=routes[0].free_flow_seconds,
            penalty_seconds=routes[0].penalty_seconds,
            explanation=routes[0].explanation,
            baseline=routes[0].baseline,
            recommended=True,
        )
    return routes


def _path_edges(graph, node_pairs) -> list[tuple[int, int, int]]:
    """Convert node pairs to edge keys for a MultiDiGraph."""
    edges = []
    for u, v in node_pairs:
        data = graph.get_edge_data(u, v)
        if data:
            # Pick the first (lowest weight) key
            best_key = min(data.keys(), key=lambda kk: data[kk].get("weight", float("inf")))
            edges.append((int(u), int(v), int(best_key)))
    return edges


def _build_route(nx_graph, road_graph: RoadGraph, edges: list[tuple[int, int, int]],
                 ctx: RoutingContext, baseline: bool = False,
                 recommended: bool = False) -> Optional[Route]:
    """Build a Route from a list of edges."""
    if not edges:
        return None

    distance_m = 0.0
    estimated_seconds = 0.0
    free_flow_seconds = 0.0
    penalty_seconds = 0.0
    all_reasons: list[str] = []
    nodes = [edges[0][0]]

    for u, v, key in edges:
        seg = road_graph.edge(u, v, key) if road_graph is not None else None
        data = nx_graph.get_edge_data(u, v, key)
        if data is None:
            continue
        length = float(data.get("length", 0.0))
        distance_m += length
        free_flow_sec = float(data.get("free_flow_sec", length / 10.0))
        free_flow_seconds += free_flow_sec
        nodes.append(int(v))

        if baseline:
            estimated_seconds += free_flow_sec
        else:
            # Recompute cost for this edge
            if seg is not None:
                ec = edge_cost(seg, ctx)
                if ec is not None:
                    estimated_seconds += ec.seconds
                    penalty_seconds += max(0.0, ec.seconds - free_flow_sec)
                    all_reasons.extend(ec.reasons)
                else:
                    # Blocked edge shouldn't be in a valid route
                    estimated_seconds += float("inf")
            else:
                estimated_seconds += free_flow_sec

    explanation = _generate_explanation(all_reasons, distance_m, estimated_seconds, free_flow_seconds)

    return Route(
        edges=edges,
        nodes=nodes,
        distance_m=round(distance_m, 1),
        estimated_seconds=round(estimated_seconds, 1),
        free_flow_seconds=round(free_flow_seconds, 1),
        penalty_seconds=round(penalty_seconds, 1),
        explanation=explanation,
        baseline=baseline,
        recommended=recommended,
    )


def _generate_explanation(reasons: list[str], distance_m: float,
                          estimated_seconds: float, free_flow_seconds: float) -> str:
    """Generate a human-readable 'why this route' explanation."""
    if not reasons:
        extra = estimated_seconds - free_flow_seconds
        if extra > 30:
            return (f"Shortest route; adds ~{round(extra / 60)} min vs free flow due to distance.")
        return "Shortest route; no congestion or reports affect this area."

    parts = []
    seen = set()
    for r in reasons:
        if r not in seen:
            seen.add(r)
            parts.append(r)

    extra_min = round((estimated_seconds - free_flow_seconds) / 60)
    if extra_min > 0:
        suffix = f" Adds ~{extra_min} min vs free flow."
    else:
        suffix = ""

    return "; ".join(parts[:3]) + suffix
