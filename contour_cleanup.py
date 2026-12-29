"""Conservative cleanup of closed 2D cutting contours from dirty meshes.

Clean contours are returned unchanged (the same object). The default needle
width is the maximum distance in mm between the two neighbours of a spike tip
and can be overridden with CADREV_CONTOUR_CLEANUP_TOL. Set it to 0 to disable
cleanup. Explicit function arguments override the environment.
"""
import functools
import math
import os
import sys
from contextvars import ContextVar

import numpy as np

CONTOUR_CLEANUP_TOL = 0.25
DEFAULT_MIN_TIP = 0.25
DEFAULT_MERGE_TOL = 1e-6
DEFAULT_COLLINEAR_TOL = 1e-7
MAX_AREA_CHANGE = 0.01


def contour_cleanup_tol():
    """Return the effective default needle width (mm)."""
    raw = os.environ.get("CADREV_CONTOUR_CLEANUP_TOL")
    if raw is None or not raw.strip():
        return float(CONTOUR_CLEANUP_TOL)
    try:
        value = float(raw)
    except ValueError:
        return float(CONTOUR_CLEANUP_TOL)
    if not math.isfinite(value) or value < 0:
        return float(CONTOUR_CLEANUP_TOL)
    return value


def strip_needles(poly, width=0.25, min_tip=0.25, iterative=False):
    """Drop thin spike vertices whose two neighbours nearly coincide.

    The default single pass preserves the original Part_Holder fallback.
    With iterative=True, repeat until no further spikes are found.
    """
    p = np.asarray(poly, float)
    if len(p) < 5:
        return p
    while True:
        keep = np.ones(len(p), dtype=bool)
        n = len(p)
        for i in range(n):
            a = p[(i - 1) % n]
            b = p[i]
            c = p[(i + 1) % n]
            if (float(np.linalg.norm(a - c)) <= width
                    and min(float(np.linalg.norm(b - a)), float(np.linalg.norm(b - c))) > min_tip):
                keep[i] = False
        if int(keep.sum()) < 3:
            return p
        if keep.all():
            return p
        p = p[keep]
        if not iterative or len(p) < 5:
            return p


def _signed_area(p):
    if len(p) < 3:
        return 0.0
    q = np.asarray(p, float) - np.asarray(p[0], float)
    r = np.roll(q, -1, axis=0)
    return float(0.5 * np.sum(q[:, 0] * r[:, 1] - q[:, 1] * r[:, 0]))


def _triangle_area(a, b, c):
    return 0.5 * abs((b[0] - a[0]) * (c[1] - a[1])
                     - (b[1] - a[1]) * (c[0] - a[0]))


def _dist(a, b):
    return math.hypot(a[0] - b[0], a[1] - b[1])


def clean_loop(poly, needle_width=None, min_tip=DEFAULT_MIN_TIP,
               merge_tol=None, collinear_tol=None,
               max_area_change=MAX_AREA_CHANGE):
    """Clean a closed 2D loop while preserving winding and vertex order.

    Merges near-duplicate consecutive vertices, iteratively removes needle
    spikes, and removes forward collinear vertices when repairing a dirty
    contour or when collinear_tol is explicitly given. Returns the original
    object whenever nothing changes or the proposed cleanup would collapse
    the loop, reverse it, or change its area by more than max_area_change.
    """
    width = contour_cleanup_tol() if needle_width is None else float(needle_width)
    if needle_width is None and width == 0:
        return poly
    try:
        p = np.asarray(poly, dtype=float)
    except (TypeError, ValueError):
        return poly
    if p.ndim != 2 or p.shape[1] != 2 or len(p) < 3 or not np.isfinite(p).all():
        return poly

    # Increasing the cleanup tolerance also scales the much tighter
    # duplicate/collinearity tolerances proportionally.
    scale = 1.0
    if needle_width is None and CONTOUR_CLEANUP_TOL > 0:
        scale = width / float(CONTOUR_CLEANUP_TOL)
    merge = DEFAULT_MERGE_TOL * scale if merge_tol is None else float(merge_tol)
    collinear = (DEFAULT_COLLINEAR_TOL * scale if collinear_tol is None
                 else float(collinear_tol))

    # Fast vectorised exit for clean contours.
    prev = np.roll(p, 1, axis=0)
    nxt = np.roll(p, -1, axis=0)
    d1 = p - prev
    d2 = nxt - p
    l1 = np.linalg.norm(d1, axis=1)
    l2 = np.linalg.norm(d2, axis=1)
    seg = nxt - prev
    sl = np.linalg.norm(seg, axis=1)
    cross = np.abs(seg[:, 0] * d1[:, 1] - seg[:, 1] * d1[:, 0])
    dots = np.sum(d1 * d2, axis=1)
    duplicate = bool(np.any(l1 <= merge))
    flat = (cross <= collinear * sl) & (dots > 0)
    reverse = (sl <= collinear) | (
        (cross <= collinear * sl) & (dots < 0))
    needle = (sl <= width) & (np.minimum(l1, l2) > min_tip) & (dots < 0)
    if not (duplicate or np.any(flat) or np.any(reverse) or np.any(needle)):
        return poly

    # Subdivided straight edges are normal on clean contours. Keep them
    # unless another defect needs repair or collinear cleanup was requested.
    if collinear_tol is None and not (
            duplicate or np.any(reverse) or np.any(needle)):
        return poly

    area0 = _signed_area(p)
    if abs(area0) <= 1e-12:
        return poly
    budget = float(max_area_change) * abs(area0)

    pts = [(float(x), float(y)) for x, y in p]
    changed_area = 0.0

    while len(pts) >= 3:
        n = len(pts)
        removed = False

        # 1. Merge near-duplicate consecutive vertices, retaining the first.
        for i in range(n):
            j = (i + 1) % n
            if _dist(pts[i], pts[j]) <= merge:
                # Keep the first vertex when the loop explicitly closes.
                idx = i if j == 0 else j
                removed = True
                break

        # 2. Drop needle spikes (the boundary doubles back on itself).
        if not removed and width > 0 and n >= 4:
            for i in range(n):
                a, b, c = pts[i - 1], pts[i], pts[(i + 1) % n]
                dot = (b[0] - a[0]) * (c[0] - b[0]) + (b[1] - a[1]) * (c[1] - b[1])
                if (dot < 0 and _dist(a, c) <= width
                        and min(_dist(a, b), _dist(b, c)) > min_tip):
                    idx = i
                    removed = True
                    break

        # 3. Remove redundant forward collinear vertices and zero-area
        #    backtracking degeneracies.
        if not removed:
            for i in range(n):
                a, b, c = pts[i - 1], pts[i], pts[(i + 1) % n]
                length = _dist(a, c)
                cr = abs((c[0] - a[0]) * (b[1] - a[1])
                         - (c[1] - a[1]) * (b[0] - a[0]))
                dot = (b[0] - a[0]) * (c[0] - b[0]) + (b[1] - a[1]) * (c[1] - b[1])
                if length <= collinear or (
                        cr <= collinear * length and dot != 0):
                    idx = i
                    removed = True
                    break

        if not removed:
            break
        a, b, c = pts[idx - 1], pts[idx], pts[(idx + 1) % n]
        changed_area += _triangle_area(a, b, c)
        pts.pop(idx)
        if len(pts) < 3 or changed_area > budget + 1e-12:
            return poly

    if len(pts) == len(p):
        return poly
    out = np.asarray(pts, dtype=float)
    area1 = _signed_area(out)
    if (len(out) < 3 or area1 * area0 <= 0
            or abs(area1 - area0) > budget + 1e-12):
        return poly
    return out


def _euler(shape):
    faces = shape.Faces()
    return int(len(shape.Vertices()) - len(shape.Edges()) + len(faces)
               - sum(max(0, len(f.Wires()) - 1) for f in faces))


_rejection_seen = ContextVar("contour_rejection_seen", default=None)


def dedupe_rejection_logs(fn):
    """Within one reconstruction call, log each distinct rejected cut once."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        if _rejection_seen.get() is not None:
            return fn(*args, **kwargs)
        token = _rejection_seen.set(set())
        try:
            return fn(*args, **kwargs)
        finally:
            _rejection_seen.reset(token)
    return wrapper


def log_rejected_cut(reason=None, *, axis=None, level=None, span=None,
                     poly=None, base=None, cand=None, euler_before=None,
                     euler_after=None, solids=None):
    """Emit one actionable line for a cut rejected due to changed topology.

    Diagnostics never raise, so they cannot alter acceptance/fallback logic.
    """
    try:
        if euler_before is None and base is not None:
            try:
                euler_before = _euler(base)
            except Exception:
                pass
        if euler_after is None and cand is not None:
            try:
                euler_after = _euler(cand)
            except Exception:
                pass
        if reason is None:
            parts = []
            if euler_before is not None and euler_after is not None:
                parts.append(f"Euler {euler_before} -> {euler_after}")
            if solids is not None and solids != 1:
                parts.append(f"solids -> {solids}")
            reason = ", ".join(parts) if parts else "unexpected topology"

        loc = []
        if axis is not None:
            name = "XYZ"[int(axis)] if int(axis) in (0, 1, 2) else str(axis)
            loc.append(f"axis {name}")
        if level is not None:
            loc.append(f"level {float(level):.3f}")
        if span is not None:
            loc.append(f"span [{float(span[0]):.3f}, {float(span[1]):.3f}]")
        if poly is not None:
            try:
                q = np.asarray(poly, dtype=float)
                lo, hi = q.min(axis=0), q.max(axis=0)
                loc.append(f"bbox {q.shape[1]}D [" + ", ".join(f"{v:.3f}" for v in lo)
                           + "]-[" + ", ".join(f"{v:.3f}" for v in hi) + "]")
            except Exception:
                pass
        where = ", ".join(loc) if loc else "unspecified location"
        msg = (f"  cut rejected: topology changed ({reason}) at {where}; "
               "contour may contain needle/self-intersecting segments — "
               "try increasing contour cleanup tolerance (CADREV_CONTOUR_CLEANUP_TOL, "
               f"current {contour_cleanup_tol():g} mm) or simplifying/repairing the source mesh")
        seen = _rejection_seen.get()
        if seen is not None:
            key = (where, contour_cleanup_tol())
            if key in seen:
                return None
            seen.add(key)
        print(msg, file=sys.stdout)
        return msg
    except Exception:
        return None
