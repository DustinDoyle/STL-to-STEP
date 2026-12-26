#!/usr/bin/env python3
"""feature_tree.py -- optional FeatureTree and straight-edge fillet tools.

Not called by reconstruct.main or the reconstruct CLI.  The default
reconstruction path stays additive: cylinder patches become their own
solids and plane patches become boxes.

Fillet tool
-----------
A straight-edge fillet replaces a sharp corner with a circular arc.
The tool is the prism of material between that virtual sharp corner and
the fillet arc, extruded along the fillet axis.  It is not the pie
sector from the cylinder axis to the arc (that pie is the additive
sector reconstruct.build_cylinder already emits).

Cross-section, in the plane perpendicular to the fillet axis:
  * T0, T1 -- arc endpoints (tangency points), separated at the axis by
    the opening angle
  * S -- virtual sharp corner, intersection of the tangent lines at T0
    and T1
  * boundary -- segment S-T0, the circular arc T0-T1, segment T1-S

The opening angle is the measured dihedral from step 2 (angle between
the outward normals of the two supporting planes).  For a circular
fillet tangent to both planes that angle equals the arc span.  The arc
is centred on the cylinder patch's angular midpoint so the tool stays
on the detected fillet.

For opening angle alpha (radians) the removed area is
    r^2 * (tan(alpha/2) - alpha/2)
and the prism volume is that area times the axial length.
At alpha = 90 deg this is (r^2 - pi*r^2/4) * length.

Convex fillets remove material (cut).  Concave fillets add the same
corner prism (fuse).
"""
from dataclasses import dataclass

import numpy as np

from hinge import perp_basis


@dataclass
class FeatureOp:
    """One boolean operation: op is 'cut' or 'fuse'."""
    op: str
    tool: object
    name: str = ""


class FeatureTree:
    """Base solid plus an ordered list of cut/fuse operations."""

    def __init__(self, base):
        self.base = base
        self.operations = []

    def cut(self, tool, name=""):
        self.operations.append(FeatureOp("cut", tool, name))
        return self

    def fuse(self, tool, name=""):
        self.operations.append(FeatureOp("fuse", tool, name))
        return self

    def apply(self):
        """Apply operations in order and return the resulting solid."""
        result = self.base
        for item in self.operations:
            if item.op == "cut":
                result = result.cut(item.tool)
            elif item.op == "fuse":
                result = result.fuse(item.tool)
            else:
                raise ValueError(f"unknown feature operation: {item.op}")
        if hasattr(result, "Solids"):
            solids = result.Solids()
            if len(solids) == 1:
                return solids[0]
        return result


def _unit(v):
    v = np.asarray(v, float)
    n = np.linalg.norm(v)
    if n == 0:
        raise ValueError("zero-length axis")
    return v / n


def fillet_tool_volume(radius, opening_deg, length):
    """Closed-form volume of the corner prism (not the pie sector)."""
    alpha = np.radians(float(opening_deg))
    area = float(radius) ** 2 * (np.tan(alpha / 2.0) - alpha / 2.0)
    return float(area * abs(float(length)))


def build_fillet_tool(radius, axis, point, angle_start_deg, angle_span_deg,
                      axial_span, opening_deg=None):
    """Circular-arc corner prism for one straight-edge fillet.

    opening_deg is the arc opening at the fillet axis.  Pass the measured
    dihedral.  When omitted, the cylinder patch span is used.

    Returns a CadQuery solid.
    """
    import cadquery as cq

    r = float(radius)
    if r <= 0:
        raise ValueError(f"fillet radius must be positive, got {r}")
    a = _unit(axis)
    span = float(angle_span_deg)
    opening = float(span if opening_deg is None else opening_deg)
    if not (0.0 < opening < 180.0):
        raise ValueError(
            f"fillet opening angle must be between 0 and 180 deg, got {opening}")

    t0s, t1s = (float(x) for x in axial_span)
    h = abs(t1s - t0s)
    if h <= 0:
        raise ValueError("fillet axial span is empty")
    base = np.asarray(point, float) + a * min(t0s, t1s)

    # Centre the dihedral opening on the detected arc.
    mid = np.radians(float(angle_start_deg) + 0.5 * span)
    half = 0.5 * np.radians(opening)
    t_start = mid - half
    t_end = mid + half

    # Sharp corner lies on the arc bisector, outside the arc.
    corner_dist = r / np.cos(half)
    s = (corner_dist * np.cos(mid), corner_dist * np.sin(mid))
    p0 = (r * np.cos(t_start), r * np.sin(t_start))
    pm = (r * np.cos(mid), r * np.sin(mid))
    p1 = (r * np.cos(t_end), r * np.sin(t_end))

    e1, _ = perp_basis(a)
    pl = cq.Plane(cq.Vector(*base), cq.Vector(*e1), cq.Vector(*a))
    wp = (cq.Workplane(pl)
          .moveTo(*s)
          .lineTo(*p0)
          .threePointArc(pm, p1)
          .close()
          .extrude(h))
    solid = wp.val()
    if isinstance(solid, cq.Compound):
        solid = solid.Solids()[0]
    return solid


def _same_axis_line(feat, patch, tol=1e-4):
    fa = _unit(feat.axis)
    pa = _unit(patch["axis"])
    if float(np.dot(fa, pa)) < 1.0 - 1e-6:
        return False
    d = np.asarray(patch["point"], float) - np.asarray(feat.point, float)
    d = d - fa * float(np.dot(d, fa))
    return float(np.linalg.norm(d)) <= tol


def match_fillet_patch(feature, cylinder_patches):
    """Cylinder patch that produced this FilletFeature, or None."""
    for p in cylinder_patches:
        if p.get("type", "cylinder") != "cylinder":
            continue
        if abs(float(p["radius"]) - float(feature.radius)) > 1e-6:
            continue
        if abs(float(p["angle_span_deg"]) - float(feature.angle_span_deg)) > 1e-4:
            continue
        if _same_axis_line(feature, p):
            return p
    return None


def build_fillet_tool_for_feature(feature, patch):
    """Build the corner-prism tool for a classified FilletFeature.

    angle_start_deg and axial_span come from the source cylinder patch.
    The opening angle is feature.dihedral_deg when that was measured.
    """
    opening = feature.dihedral_deg
    if opening is None:
        opening = feature.angle_span_deg
    return build_fillet_tool(
        radius=feature.radius,
        axis=feature.axis,
        point=patch["point"],
        angle_start_deg=patch.get("angle_start_deg", 0.0),
        angle_span_deg=patch.get("angle_span_deg", feature.angle_span_deg),
        axial_span=patch["axial_span"],
        opening_deg=opening,
    )


def add_fillet_tools(tree, features, cylinder_patches):
    """Turn classified FilletFeatures into tools and record them on tree.

    Convex fillets are recorded as cuts.  Concave fillets are recorded as
    fuses, because the same corner prism is added material there.
    Features that cannot be matched to a cylinder patch are skipped and
    returned.

    Does not apply the operations; call tree.apply().
    """
    skipped = []
    for i, feat in enumerate(features):
        patch = match_fillet_patch(feat, cylinder_patches)
        if patch is None:
            skipped.append(feat)
            continue
        tool = build_fillet_tool_for_feature(feat, patch)
        name = f"fillet_{i}"
        if feat.convex:
            tree.cut(tool, name=name)
        else:
            tree.fuse(tool, name=name)
    return skipped
