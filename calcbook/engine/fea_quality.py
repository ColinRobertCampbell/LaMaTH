"""Mesh quality metrics for FEA triangulations.

An equilateral triangle has min angle 60 deg and aspect ratio 1.0; sliver
triangles push both toward the failure thresholds. Used as a gate before
solving. All results are finite and JSON-safe.
"""
from __future__ import annotations

import math

import numpy as np

# Default gate thresholds. 15 deg / 10 are conventional "poor but usable"
# limits for P1 triangles; tighten for stress-concentration work.
MIN_ANGLE_THRESHOLD_DEG = 15.0
MAX_ASPECT_THRESHOLD = 10.0
# Aspect ratio reported for a degenerate triangle (a side shorter than
# DEGENERATE_SIDE). Finite so the value survives json.dumps (inf/NaN do not).
ASPECT_RATIO_CAP = 1.0e12
# Sides below this length (model units) count as zero length.
DEGENERATE_SIDE = 1.0e-30


def _corners(nodes, tris):
    p = np.asarray(nodes, dtype=float).reshape(-1, 2)
    t = np.asarray(tris, dtype=np.int64).reshape(-1, 3)
    return p[t[:, 0]], p[t[:, 1]], p[t[:, 2]]


def min_angle_deg(nodes, tris) -> float:
    """Smallest interior angle over all triangles, in degrees (180.0 if empty).

    Uses atan2(|cross|, dot), accurate for slivers; a zero-length side gives 0 deg.
    """
    if len(tris) == 0:
        return 180.0
    a, b, c = _corners(nodes, tris)
    smallest = 180.0
    for p, q, r in ((a, b, c), (b, c, a), (c, a, b)):
        u, v = q - p, r - p
        cross = np.abs(u[:, 0] * v[:, 1] - u[:, 1] * v[:, 0])
        dot = u[:, 0] * v[:, 0] + u[:, 1] * v[:, 1]
        smallest = min(smallest, float(np.degrees(np.arctan2(cross, dot)).min()))
    return smallest


def max_aspect_ratio(nodes, tris) -> float:
    """Largest (longest side / shortest side) over all triangles (0.0 if empty).

    Capped at ASPECT_RATIO_CAP so a degenerate triangle never yields inf.
    """
    if len(tris) == 0:
        return 0.0
    a, b, c = _corners(nodes, tris)
    sides = np.stack([np.hypot(*(b - a).T), np.hypot(*(c - b).T), np.hypot(*(a - c).T)])
    longest, shortest = sides.max(axis=0), sides.min(axis=0)
    if bool((shortest < DEGENERATE_SIDE).any()):
        return ASPECT_RATIO_CAP
    return min(float((longest / shortest).max()), ASPECT_RATIO_CAP)


def check_quality(nodes, tris,
                  min_angle_threshold: float = MIN_ANGLE_THRESHOLD_DEG,
                  max_aspect_threshold: float = MAX_ASPECT_THRESHOLD) -> dict:
    """Run both checks. Returns {ok, min_angle_deg, max_aspect_ratio, failures}."""
    ma = min_angle_deg(nodes, tris)
    ar = max_aspect_ratio(nodes, tris)
    failures: list[str] = []
    if not ma >= min_angle_threshold:
        failures.append(f"min angle {ma:.1f}° is below the {min_angle_threshold:g}° threshold")
    if not ar <= max_aspect_threshold:
        failures.append(f"max aspect ratio {ar:.3g} exceeds the {max_aspect_threshold:g} threshold")
    return {"ok": not failures, "min_angle_deg": ma, "max_aspect_ratio": ar, "failures": failures}
