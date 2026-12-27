#!/usr/bin/env python3
"""Optional cone detection on the hinge path, plus sweep / B-spline stubs.

Default hinge.py output is unchanged: this module is not imported by
hinge.py or reconstruct.py.  Run it explicitly:

  python cone_fit.py source.stl|source.step [out.json]

Cone side normals are tilted by the semi-angle, so the cylinder band test
|n.axis| < band_tol does not see them.  Cone hinges follow generators
(straight lines through the apex), not the axis, so the hinge-direction
histogram does not list the cone axis either.  Candidate axes therefore
come from vertex PCA, the scatter of hinge directions, the scatter of face
normals, repeated face normals (caps), and the hinge directions themselves.

For a candidate axis, faces nearly perpendicular to it (|n.axis| ~ 1) are
treated as caps and dropped.  Remaining faces are split into connected
components.  Each component is accepted as a cone when:
  * it has enough faces and vertices,
  * axial rings fit circles (circular cross-section),
  * radius is linear in axial coordinate, r(t) = r0 + k*t, with a small
    relative residual,
  * the slope is clearly nonzero, so a cylinder (k = 0) is not a cone.

Analytic STEP cones are not tessellated (cone_R10_H25.step has one conical
face and one planar face).  Those faces are read from the B-rep surface
type instead of from mesh rings.

detect_prismatic_sweeps is a stub for constant cross-section sweeps.
fit_bspline_residual marks where optional residual B-spline fitting could
plug in later.  Neither builds geometry, and NURBS is not implemented.
"""
import json
import os
import sys
import time

import numpy as np

import hinge


def _canon_axis(a):
    a = np.asarray(a, float)
    n = np.linalg.norm(a)
    if not np.isfinite(n) or n < 1e-12:
        return None
    a = a / n
    i = int(np.argmax(np.abs(a) > 1e-9))
    if a[i] < 0:
        a = -a
    return a


def _add_axis(axes, a, source, ang_tol_deg=2.0):
    a = _canon_axis(a)
    if a is None:
        return
    lim = np.cos(np.radians(ang_tol_deg))
    for b, _src in axes:
        if abs(float(np.dot(a, b))) >= lim:
            return
    axes.append((a, source))


def candidate_axes(N, vxyz, UH, dirs, counts, max_hinge_dirs=40):
    """Axes that may be cone axes.  Generator hinges are included only as
    extra candidates; the cone axis itself is recovered from symmetry."""
    axes = []
    if len(vxyz) >= 3:
        X = vxyz - vxyz.mean(axis=0)
        _w, V = np.linalg.eigh(X.T @ X)
        for j in range(3):
            _add_axis(axes, V[:, j], "pca")
    if len(UH):
        _w, V = np.linalg.eigh(UH.T @ UH)
        for j in range(3):
            _add_axis(axes, V[:, j], "hinge_scatter")
    if len(N):
        _w, V = np.linalg.eigh(N.T @ N)
        for j in range(3):
            _add_axis(axes, V[:, j], "normal_scatter")
        keys = np.round(N, 3)
        uniq, cnt = np.unique(keys, axis=0, return_counts=True)
        for j in np.argsort(-cnt)[:12]:
            if cnt[j] >= 3:
                _add_axis(axes, uniq[j], "face_normal")
    if len(dirs):
        order = np.argsort(-counts)
        for j in order[:max_hinge_dirs]:
            _add_axis(axes, dirs[j], "hinge_dir")
    # Always include exact principal axes so multi-body / slightly tilted
    # PCA/normal scatter never masks an axis-aligned cone.
    for ax in ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)):
        _add_axis(axes, ax, "principal", ang_tol_deg=0.1)
    return axes


def _cluster_rings(t, span):
    order = np.argsort(t)
    ts = t[order]
    tol = max(1e-4, 1e-4 * max(float(span), 1.0))
    groups = []
    start = 0
    for i in range(1, len(ts) + 1):
        if i == len(ts) or ts[i] - ts[i - 1] > tol:
            groups.append(order[start:i])
            start = i
    return groups


def _fit_linear_radius(P, a, point):
    tt = (P - point) @ a
    radial = (P - point) - np.outer(tt, a)
    rr = np.linalg.norm(radial, axis=1)
    A = np.column_stack([np.ones(len(tt)), tt])
    sol, *_ = np.linalg.lstsq(A, rr, rcond=None)
    pred = A @ sol
    rms = float(np.sqrt(np.mean((rr - pred) ** 2)))
    return tt, rr, float(sol[0]), float(sol[1]), rms


def fit_cone_component(P, Nf, a, max_rel_resid=1e-4, min_slope=0.02,
                       min_rings=2, min_ring_verts=6):
    """Fit r(t) = r0 + k*t on one connected face component.

    Returns a cone dict, or None if a gate rejects the component.
    """
    if len(P) < 8:
        return None
    e1, e2 = hinge.perp_basis(a)
    mu = P.mean(axis=0)
    t0 = (P - mu) @ a
    span = float(t0.max() - t0.min())
    if span <= 1e-9:
        return None
    groups = _cluster_rings(t0, span)
    centers = []
    ring_rels = []
    for g in groups:
        if len(g) < min_ring_verts:
            continue
        uv = np.column_stack([(P[g] - mu) @ e1, (P[g] - mu) @ e2])
        cu, cv, R, res = hinge.circle_fit(uv)
        if not np.isfinite(R) or R <= 1e-8:
            continue
        rel = res / R
        # Ring circle gate, looser than the cone residual gate: a circular
        # ring of a tessellated cone is still a circle, but the apex ring
        # is a single point and is skipped by min_ring_verts.
        if rel < max(1e-3, 10.0 * max_rel_resid):
            centers.append((cu, cv, len(g), R))
            ring_rels.append(rel)
    if len(centers) < min_rings:
        return None
    w = np.array([c[2] for c in centers], float)
    cu = float(np.average([c[0] for c in centers], weights=w))
    cv = float(np.average([c[1] for c in centers], weights=w))
    cdev = max(float(np.hypot(c[0] - cu, c[1] - cv)) for c in centers)
    rscale = max(float(c[3]) for c in centers)
    if cdev > max(1e-3, 1e-3 * rscale):
        return None
    point = mu + cu * e1 + cv * e2
    tt, rr, r0, k, rms = _fit_linear_radius(P, a, point)
    scale = max(float(rr.max()), 1e-12)
    rel = rms / scale
    if rel > max_rel_resid:
        return None
    if abs(k) < min_slope:
        return None
    dr = abs(k) * float(tt.max() - tt.min())
    if dr < max(1e-3, 0.05 * scale):
        return None
    semi = float(np.arctan(abs(k)))
    if len(Nf):
        ndot = np.abs(Nf @ a)
        expect = abs(np.sin(semi))
        if abs(float(np.median(ndot)) - expect) > 0.15:
            return None
    tmin = float(tt.min())
    tmax = float(tt.max())
    return {
        "type": "cone",
        "axis": [float(x) for x in a],
        "point": [float(x) for x in point],
        "radius_start": float(r0 + k * tmin),
        "radius_end": float(r0 + k * tmax),
        "slope": float(k),
        "semi_angle_deg": float(np.degrees(semi)),
        "resid": float(rms),
        "rel_resid": float(rel),
        "axial_span": [tmin, tmax],
        "n_rings": len(centers),
        "ring_rel_resid_max": float(max(ring_rels)) if ring_rels else None,
        "source": "mesh",
    }


def _components_for_axis(N, E, a, cap_dot=0.995):
    side = np.abs(N @ a) < cap_dot
    if side.sum() == 0 or len(E) == 0:
        return side, np.zeros(len(N), dtype=np.int64)
    both = side[E[:, 0]] & side[E[:, 1]]
    lab = hinge.components(len(N), E[both])
    return side, lab


def _detect_mesh_cones_one(N, vids, vxyz, E, global_fids=None,
                           max_rel_resid=1e-4, min_faces=12, min_slope=0.02):
    UH, _ang, _g1, _g2 = hinge.hinge_dirs(N, E)
    U, cnt, _inv = hinge.dir_hist(UH)
    U, cnt, _invm = hinge.merge_by_angle(U, cnt, 0.5)
    if global_fids is None:
        v_used = vxyz
    else:
        v_idx = np.unique(np.concatenate([vids[i] for i in range(len(vids))]))
        v_used = vxyz[v_idx]
    found = []
    for a, src in candidate_axes(N, v_used, UH, U, cnt):
        side, lab = _components_for_axis(N, E, a)
        if not np.any(side):
            continue
        for cid in np.unique(lab[side]):
            fids = np.flatnonzero(side & (lab == cid))
            if len(fids) < min_faces:
                continue
            vun = np.unique(np.concatenate([vids[i] for i in fids]))
            fit = fit_cone_component(
                vxyz[vun], N[fids], a,
                max_rel_resid=max_rel_resid, min_slope=min_slope)
            if fit is None:
                continue
            fit["n_faces"] = int(len(fids))
            fit["n_verts"] = int(len(vun))
            if global_fids is None:
                fit["face_ids"] = [int(i) for i in fids]
            else:
                fit["face_ids"] = [int(global_fids[i]) for i in fids]
            fit["axis_source"] = src
            found.append(fit)
    return found


def detect_mesh_cones(N, vids, vxyz, max_rel_resid=1e-4, min_faces=12,
                      min_slope=0.02):
    E = hinge.adjacency(vids)
    comp_lab = hinge.components(len(N), E)
    uniq_comps = np.unique(comp_lab)
    if len(uniq_comps) <= 1:
        found = _detect_mesh_cones_one(
            N, vids, vxyz, E, global_fids=None,
            max_rel_resid=max_rel_resid, min_faces=min_faces,
            min_slope=min_slope)
        return _dedup_cones(found)
    found = []
    for comp_id in uniq_comps:
        gfids = np.flatnonzero(comp_lab == comp_id)
        if len(gfids) < min_faces:
            continue
        sub_N = N[gfids]
        sub_vids = [vids[int(i)] for i in gfids]
        sub_E = hinge.adjacency(sub_vids)
        found.extend(_detect_mesh_cones_one(
            sub_N, sub_vids, vxyz, sub_E, global_fids=gfids,
            max_rel_resid=max_rel_resid, min_faces=min_faces,
            min_slope=min_slope))
    return _dedup_cones(found)


def _dedup_cones(found):
    found = sorted(found, key=lambda c: (c["rel_resid"], -c["n_faces"]))
    kept = []
    for c in found:
        a = np.asarray(c["axis"], float)
        p = np.asarray(c["point"], float)
        dup = False
        for k in kept:
            b = np.asarray(k["axis"], float)
            if abs(float(np.dot(a, b))) < np.cos(np.radians(3.0)):
                continue
            d = p - np.asarray(k["point"], float)
            d = d - np.dot(d, b) * b
            scale = max(abs(c["radius_start"]), abs(c["radius_end"]), 1.0)
            if np.linalg.norm(d) <= 1e-2 * scale:
                dup = True
                break
        if not dup:
            kept.append(c)
    kept.sort(key=lambda c: -max(abs(c["radius_start"]), abs(c["radius_end"])))
    return kept


def detect_analytic_cones(path, min_slope=0.02):
    """Read conical faces from an analytic STEP B-rep.

    Mesh ring fitting cannot run here: the cone fixture STEP stores one
    conical face, not a tessellation.  Returns [] for STL and for STEP
    files with no conical surface.
    """
    if os.path.splitext(str(path))[1].lower() == ".stl":
        return []
    import cadquery as cq
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_SurfaceType

    shape = cq.importers.importStep(path)
    out = []
    for i, face in enumerate(shape.faces().vals()):
        ad = BRepAdaptor_Surface(face.wrapped)
        if ad.GetType() != GeomAbs_SurfaceType.GeomAbs_Cone:
            continue
        cone = ad.Cone()
        semi = float(cone.SemiAngle())
        if abs(np.tan(semi)) < min_slope:
            continue
        axis = _canon_axis(cone.Axis().Direction().Coord())
        loc = np.asarray(cone.Axis().Location().Coord(), float)
        apex = np.asarray(cone.Apex().Coord(), float)
        ref_r = float(cone.RefRadius())
        v0 = float(ad.FirstVParameter())
        v1 = float(ad.LastVParameter())

        def radius_at(v):
            # OCCT cone: radius(v) = RefRadius + v * sin(semi-angle).
            return float(ref_r + v * np.sin(semi))

        direction = np.asarray(cone.Axis().Direction().Coord(), float)
        direction = direction / np.linalg.norm(direction)
        point = apex if np.all(np.isfinite(apex)) else loc

        def axial_of_v(v):
            on_axis = loc + (v * np.cos(semi)) * direction
            return float(np.dot(on_axis - point, axis))

        samples = [(axial_of_v(v0), radius_at(v0)),
                   (axial_of_v(v1), radius_at(v1))]
        samples.sort(key=lambda s: s[0])
        (tmin, r_start), (tmax, r_end) = samples
        dt = tmax - tmin
        slope = ((r_end - r_start) / dt if abs(dt) > 1e-12
                 else float(np.tan(semi)))
        out.append({
            "type": "cone",
            "axis": [float(x) for x in axis],
            "point": [float(x) for x in point],
            "radius_start": float(r_start),
            "radius_end": float(r_end),
            "slope": float(slope),
            "semi_angle_deg": float(abs(np.degrees(semi))),
            "resid": 0.0,
            "rel_resid": 0.0,
            "axial_span": [float(tmin), float(tmax)],
            "n_faces": 1,
            "n_verts": int(len(face.Vertices())),
            "face_ids": [int(i)],
            "n_rings": None,
            "ring_rel_resid_max": None,
            "source": "analytic_step",
            "axis_source": "brep_cone",
        })
    return out


def detect_cones(path, dec=6, max_rel_resid=1e-4, min_faces=12,
                 min_slope=0.02):
    """Optional cone detection.  Does not write or alter hinge JSON."""
    analytic = detect_analytic_cones(path, min_slope=min_slope)
    if analytic:
        return analytic
    N, _C, vids, vxyz = hinge.load_faces(path, dec)
    tri = sum(1 for ids in vids if len(ids) == 3)
    if len(vids) == 0 or tri < max(1, int(0.8 * len(vids))):
        return []
    return detect_mesh_cones(N, vids, vxyz, max_rel_resid=max_rel_resid,
                             min_faces=min_faces, min_slope=min_slope)


def detect_prismatic_sweeps(path=None, axis=None):
    """Stub for prismatic sweep detection.

    A prismatic sweep keeps a constant cross-section while that section is
    moved along a path.  A straight extrusion (cylinder, prism, box along
    one axis) is the constant-direction case; a bent path is the general
    case.

    TODO: estimate the sweep path, cut cross-sections along it, and accept
    the feature only when those sections match after alignment.  This stub
    does not search for paths and does not build a sweep solid.  It is not
    called by hinge.py or reconstruct.py.

    Returns an empty list so callers can treat "no sweeps" as the current
    result until a real detector is added.
    """
    return []


def fit_bspline_residual(points=None, faces=None):
    """Plug-in point for optional residual freeform fitting.

    After planes, cylinders, cones, and sweeps have claimed the faces they
    explain, the leftover residual patches could be approximated by
    B-spline / NURBS surfaces.  Full NURBS fitting is intentionally not
    implemented here.
    """
    return None


def write_cones_json(path_out, source, cones):
    doc = {
        "schema": 1,
        "source": os.path.abspath(source),
        "generator": "cone_fit.py",
        "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "optional": True,
        "cones": cones,
        "sweeps": detect_prismatic_sweeps(source),
        "bspline_residual": fit_bspline_residual(),
    }
    with open(path_out, "w") as fh:
        json.dump(doc, fh, indent=1)
    print(f"wrote {len(cones)} cones -> {path_out}")


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help"):
        print("usage: python cone_fit.py source.stl|source.step [out.json]")
        return 0
    path = argv[0]
    out = argv[1] if len(argv) > 1 else None
    cones = detect_cones(path)
    print(f"cones: {len(cones)}")
    for c in cones:
        ax = c["axis"]
        print(
            f"  axis=({ax[0]:+.4f},{ax[1]:+.4f},{ax[2]:+.4f})"
            f"  faces={c['n_faces']} verts={c['n_verts']}"
            f"  r=[{c['radius_start']:.4f},{c['radius_end']:.4f}]"
            f"  slope={c['slope']:.5f}"
            f"  semi={c['semi_angle_deg']:.3f}deg"
            f"  resid={c['resid']:.3e}"
            f"  rel={c['rel_resid']:.3e}"
            f"  src={c['source']}"
        )
    if out:
        write_cones_json(out, path, cones)
    return 0


if __name__ == "__main__":
    sys.exit(main())
