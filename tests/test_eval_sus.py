"""Tests for System Usability Scale (SUS) scoring helper (Objective O5)."""
from __future__ import annotations

import pytest

from scripts.eval_sus import evaluate_sus, score_row


def test_sus_scoring_perfect_and_worst():
    perfect = {f"q{i}": (5 if i % 2 == 1 else 1) for i in range(1, 11)}
    worst = {f"q{i}": (1 if i % 2 == 1 else 5) for i in range(1, 11)}
    assert score_row(perfect) == 100.0
    assert score_row(worst) == 0.0
    res = evaluate_sus([
        {"participant_id": "P1", **perfect},
        {"participant_id": "P2", **worst},
    ])
    assert res["count"] == 2
    assert res["mean"] == 50.0


def test_sus_scoring_rejects_out_of_range():
    bad = {f"q{i}": 3 for i in range(1, 11)}
    bad["q1"] = 6
    with pytest.raises(ValueError):
        score_row(bad)
