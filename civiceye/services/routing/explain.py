"""Route explanation generator (Phase 4)."""
from __future__ import annotations

from .planner import Route


def explain_route(route: Route) -> str:
    """Return the human-readable explanation for a route."""
    return route.explanation
