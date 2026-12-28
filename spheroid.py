"""Fallback analytic recovery for pure solids of revolution (spheroids).

Handles closed, genus-0 prolate/oblate spheroids (and pure spheres) that have
no cylindrical, planar, conical, or toroidal patches and therefore decline at
the main segmentation gate.

Each recovered spheroid is built as a single exact analytic B-Rep face:
  * prolate / oblate (a != b): Geom_SurfaceOfRevolution of a Geom_Ellipse
    meridian from pole to pole (0 B-splines).
  * spherical (a == b): Geom_Sphere via BRepPrimAPI_MakeSphere.
"""
import math
import os
import shutil
import tempfile

import numpy as np

MIN_TRIANGLES = 32
MAX_ASPECT_RATIO = 100.0
FIT_SAMPLE_VERTS = 4000


def _unit(v):
    v = np.asarray(v, dtype=np.float64)
    n = float(np.linalg.norm(v))
    return v / n if n > 0.0 else v


def _sampson_dist(pts, center, axis, b, a):
    """Signed first-order geometric (Sampson) distance to spheroid (b, b, a)."""
    d = pts - center
    z = d @ axis
    r2 = np.maximum(np.einsum("ij,ij->i", d, d) - z * z, 0.0)
    b2 = b * b
    a2 = a * a
    F = r2 / b2 + (z * z) / a2 - 1.0
    grad = 2.0 * np.sqrt(r2 / (b2 * b2) + (z * z) / (a2 * a2) + 1e-30)
    return F / grad


def _volume_moments(v, f):
    """Exact signed volume, centroid, and second-moment covariance of a closed mesh."""
    T = v[f]
    ref = v.mean(axis=0)
    P = T - ref
    w = np.einsum("ij,ij->i", P[:, 0], np.cross(P[:, 1], P[:, 2])) / 6.0
    vol = float(w.sum())
    if not math.isfinite(vol) or abs(vol) <= 1e-12:
        return None
    if vol < 0.0:
        f = f[:, ::-1].copy()
        T = v[f]
        P = T - ref
        w = -w
        vol = -vol
    c0 = ref + (w[:, None] * P.sum(axis=1) / 4.0).sum(axis=0) / vol
    Q = T - c0
    S = Q.sum(axis=1)
    C = (
        np.einsum("i,ij,ik->jk", w, Q[:, 0], Q[:, 0])
        + np.einsum("i,ij,ik->jk", w, Q[:, 1], Q[:, 1])
        + np.einsum("i,ij,ik->jk", w, Q[:, 2], Q[:, 2])
        + np.einsum("i,ij,ik->jk", w, S, S)
    ) / (20.0 * vol)
    return vol, c0, C, T


def _lsq_fit(vs, c0, a0, b_init, a_init):
    from scipy.optimize import least_squares
    from hinge import perp_basis

    a0 = _unit(a0)
    e1, e2 = perp_basis(a0)

    def residual(x):
        c = c0 + x[:3]
        ax = _unit(a0 + x[3] * e1 + x[4] * e2)
        return _sampson_dist(vs, c, ax, float(x[5]), float(x[6]))

    try:
        res = least_squares(
            residual,
            [0.0, 0.0, 0.0, 0.0, 0.0, float(b_init), float(a_init)],
            bounds=([-np.inf] * 5 + [1e-6, 1e-6], [np.inf] * 7),
            xtol=1e-12,
            ftol=1e-12,
            gtol=1e-12,
            max_nfev=80,
        )
    except Exception:
        return None
    if not np.all(np.isfinite(res.x)):
        return None
    c = c0 + res.x[:3]
    ax = _unit(a0 + res.x[3] * e1 + res.x[4] * e2)
    b = float(res.x[5])
    a = float(res.x[6])
    if b <= 1e-6 or a <= 1e-6 or float(np.linalg.norm(ax)) < 0.5:
        return None
    rms = float(np.sqrt(np.mean(res.fun * res.fun)))
    return c, ax, b, a, rms


def fit_spheroid(body):
    """Fit and verify an axisymmetric spheroid on one closed genus-0 body.

    Returns dict(center, axis, b, a, rms_dist, max_dist, ...) or None if the
    mesh does not pass all geometric guardrails.
    """
    if not body.get("closed") or body.get("euler") != 2:
        return None
    v = np.asarray(body["v"], dtype=np.float64)
    f = np.asarray(body["f"], dtype=np.int64)
    if len(f) < MIN_TRIANGLES or len(v) < 12:
        return None

    moments = _volume_moments(v, f)
    if moments is None:
        return None
    vol, c0, C, T = moments

    evals, evecs = np.linalg.eigh(C)
    if np.any(evals <= 1e-12):
        return None
    r_est = np.sqrt(5.0 * evals)

    gap_pro = (evals[1] - evals[0]) / max(evals[1], 1e-12)
    gap_obl = (evals[2] - evals[1]) / max(evals[2], 1e-12)
    pro_cand = (evecs[:, 2], 0.5 * (r_est[0] + r_est[1]), r_est[2])
    obl_cand = (evecs[:, 0], 0.5 * (r_est[1] + r_est[2]), r_est[0])
    cands = [pro_cand, obl_cand] if gap_pro <= gap_obl else [obl_cand, pro_cand]

    if len(v) > FIT_SAMPLE_VERTS:
        idx = np.linspace(0, len(v) - 1, FIT_SAMPLE_VERTS, dtype=np.int64)
        vs = v[idx]
    else:
        vs = v

    best = None
    for a0, b_init, a_init in cands:
        cand = _lsq_fit(vs, c0, a0, b_init, a_init)
        if cand is None:
            continue
        if best is None or cand[4] < best[4]:
            best = cand
        # Skip the second orientation if the first already converged tightly.
        if best[4] <= 1e-4 * min(best[2], best[3]):
            break
    if best is None:
        return None

    center, axis, b, a, _ = best
    # Canonicalize axis sign for deterministic output.
    k = int(np.argmax(np.abs(axis) > 1e-9))
    if axis[k] < 0.0:
        axis = -axis

    r_min = min(a, b)
    r_max = max(a, b)
    if r_min <= 1e-3 or r_max / r_min > MAX_ASPECT_RATIO:
        return None

    # 1. Vertex distance gate (all vertices).
    v_dist = np.abs(_sampson_dist(v, center, axis, b, a))
    rms_dist = float(np.sqrt(np.mean(v_dist * v_dist)))
    max_dist = float(v_dist.max())
    if rms_dist > max(1e-3, 1e-3 * r_min) or max_dist > max(5e-3, 5e-3 * r_min):
        return None

    # 2. Volume consistency gate (rejects boxes/cylinders/prisms inscribed on a spheroid).
    vol_sph = (4.0 / 3.0) * math.pi * b * b * a
    if abs(vol - vol_sph) / vol_sph > 0.15:
        return None

    # 3. Triangle centroid distance, normal alignment, and meridional coplanarity.
    cross = np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0])
    areas = 0.5 * np.linalg.norm(cross, axis=1)
    good = areas > 1e-12
    if not np.any(good):
        return None
    centroids = T[good].mean(axis=1)
    c_dist = np.abs(_sampson_dist(centroids, center, axis, b, a))
    rms_c_dist = float(np.sqrt(np.mean(c_dist * c_dist)))
    max_c_dist = float(c_dist.max())
    if rms_c_dist > max(0.02, 0.05 * r_min) or max_c_dist > max(0.05, 0.12 * r_min):
        return None

    n_tri = cross[good] / (2.0 * areas[good, None])
    m = centroids - center
    zm = m @ axis
    rm = m - zm[:, None] * axis
    n_ana = rm / (b * b) + (zm / (a * a))[:, None] * axis
    n_ana_len = np.linalg.norm(n_ana, axis=1)
    valid_n = n_ana_len > 1e-12
    if not np.any(valid_n):
        return None
    n_ana = n_ana[valid_n] / n_ana_len[valid_n, None]
    w_area = areas[good][valid_n]
    dots = np.einsum("ij,ij->i", n_tri[valid_n], n_ana)
    mean_dot = float(np.sum(w_area * dots) / np.sum(w_area))
    if mean_dot < 0.96:
        return None

    r_len = np.linalg.norm(rm[valid_n], axis=1)
    copl = np.abs(np.einsum("ij,ij->i", np.cross(rm[valid_n], axis), n_tri[valid_n])) / np.maximum(r_len, 1e-9)
    copl_w = w_area * (r_len > 0.1 * b)
    if float(np.sum(copl_w)) <= 1e-12:
        return None
    mean_copl = float(np.sum(copl_w * copl) / np.sum(copl_w))
    if mean_copl > 0.12:
        return None

    # 4. Pole-to-pole axial coverage and 360-degree azimuthal coverage.
    from hinge import perp_basis

    d = v - center
    z = d @ axis
    if float(z.min()) > -0.98 * a or float(z.max()) < 0.98 * a:
        return None
    z_bins = np.floor((np.clip(z / (0.95 * a), -1.0, 0.999999) + 1.0) * 4.0).astype(np.int64)
    if len(np.unique(z_bins)) < 6:
        return None

    e1, e2 = perp_basis(axis)
    u = d @ e1
    w_coord = d @ e2
    r = np.hypot(u, w_coord)
    ring = r > 0.1 * b
    if int(np.count_nonzero(ring)) < 16:
        return None
    theta = np.mod(np.arctan2(w_coord[ring], u[ring]), 2.0 * math.pi)
    az_bins = np.floor(theta / (2.0 * math.pi / 16.0)).astype(np.int64) % 16
    if len(np.unique(az_bins)) < 16:
        return None

    return {
        "center": center,
        "axis": axis,
        "b": b,
        "a": a,
        "rms_dist": rms_dist,
        "max_dist": max_dist,
        "mean_dot": mean_dot,
        "mean_copl": mean_copl,
    }


def build_spheroid(center, axis, b, a):
    """Build a 1-face exact analytic spheroid (or sphere) CadQuery solid."""
    import cadquery as cq
    from OCP.BRep import BRep_Builder
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeSolid
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeRevol, BRepPrimAPI_MakeSphere
    from OCP.Geom import Geom_Ellipse
    from OCP.ShapeFix import ShapeFix_Solid
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS, TopoDS_Shell
    from OCP.gp import gp_Ax1, gp_Ax2, gp_Dir, gp_Pnt
    from hinge import perp_basis

    c = np.asarray(center, dtype=np.float64)
    ax = _unit(axis)
    b = float(b)
    a = float(a)

    if abs(a - b) <= 1e-6 * max(a, b):
        s = BRepPrimAPI_MakeSphere(gp_Pnt(*c), 0.5 * (a + b)).Solid()
        return cq.Shape.cast(s)

    e1, e2 = perp_basis(ax)
    if float(np.dot(np.cross(e1, e2), ax)) < 0.0:
        e2 = -e2

    if a > b:
        # Prolate: 1-face 360-deg revolution (major axis along ax, minor along e1).
        ax2 = gp_Ax2(gp_Pnt(*c), gp_Dir(*e2), gp_Dir(*ax))
        ell = Geom_Ellipse(ax2, a, b)
        edge = BRepBuilderAPI_MakeEdge(ell, 0.0, math.pi).Edge()
        rev = BRepPrimAPI_MakeRevol(edge, gp_Ax1(gp_Pnt(*c), gp_Dir(*ax)), 2.0 * math.pi)
        rev.Build()
        if not rev.IsDone():
            return None
        builder = BRep_Builder()
        shell = TopoDS_Shell()
        builder.MakeShell(shell)
        n_faces = 0
        exp = TopExp_Explorer(rev.Shape(), TopAbs_FACE)
        while exp.More():
            builder.Add(shell, TopoDS.Face_s(exp.Current()))
            n_faces += 1
            exp.Next()
        if n_faces != 1:
            return None
        shell.Closed(True)
    else:
        # Oblate: OCCT's STEP importer corrupts a single 360-deg periodic face
        # when the ellipse minor axis lies on the revolution axis (vol -> 0).
        # Sewing two 180-deg azimuthal halves preserves exact analytic
        # Geom_SurfaceOfRevolution(Geom_Ellipse) faces across STEP round-trip.
        from OCP.BRepBuilderAPI import BRepBuilderAPI_Sewing
        from OCP.TopAbs import TopAbs_SHELL

        ax2 = gp_Ax2(gp_Pnt(*c), gp_Dir(*e2), gp_Dir(*(-e1)))
        ell = Geom_Ellipse(ax2, b, a)
        edge = BRepBuilderAPI_MakeEdge(ell, 0.5 * math.pi, 1.5 * math.pi).Edge()
        r1 = BRepPrimAPI_MakeRevol(edge, gp_Ax1(gp_Pnt(*c), gp_Dir(*ax)), math.pi)
        r2 = BRepPrimAPI_MakeRevol(edge, gp_Ax1(gp_Pnt(*c), gp_Dir(*(-ax))), math.pi)
        r1.Build()
        r2.Build()
        if not r1.IsDone() or not r2.IsDone():
            return None
        sew = BRepBuilderAPI_Sewing(1e-6)
        sew.Add(r1.Shape())
        sew.Add(r2.Shape())
        sew.Perform()
        exp = TopExp_Explorer(sew.SewedShape(), TopAbs_SHELL)
        shells = []
        while exp.More():
            shells.append(TopoDS.Shell_s(exp.Current()))
            exp.Next()
        if len(shells) != 1:
            return None
        shell = shells[0]

    mk = BRepBuilderAPI_MakeSolid(shell)
    if not mk.IsDone():
        return None
    fixer = ShapeFix_Solid(mk.Solid())
    fixer.Perform()
    solid = cq.Shape.cast(fixer.Solid())
    if solid.Volume() < 0.0:
        solid = cq.Shape.cast(solid.wrapped.Reversed())
    return solid


def recover(in_path, out_path, fidelity_check=True, out_scale=1.0,
            keep_on_fidelity_fail=True):
    """Recover analytic spheroids from a declined mesh.

    Returns (solids, faithful) if every body is a verified spheroid and a valid
    analytic STEP was written to out_path; otherwise returns (None, False).
    """
    import cadquery as cq
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.GeomAbs import GeomAbs_Sphere, GeomAbs_SurfaceOfRevolution
    import fidelity
    from reconstruct import check_manifold
    import revolved_loops
    import stl_io

    ext = os.path.splitext(in_path)[1].lower()
    if ext not in (".stl", ".3mf"):
        return None, False

    with tempfile.TemporaryDirectory(prefix="cadrev_spheroid_") as td:
        work = in_path
        if ext == ".3mf":
            import io3mf
            verts, faces = io3mf.load(in_path)
            if not len(faces):
                return None, False
            work = os.path.join(td, "input.stl")
            stl_io.write_binary_stl(work, verts, faces)

        bodies = fidelity._load_input(work)
        if not bodies:
            return None, False
        if any((not b["closed"]) or b["euler"] != 2 for b in bodies):
            return None, False
        # Internal cavities are handled by cavities.py, not here.
        if len(bodies) > 1:
            shells = [b["v"][b["f"]] for b in bodies]
            if len(revolved_loops.cavity_groups(shells)) < len(bodies):
                return None, False

        built = []
        fits = []
        for body in bodies:
            fit = fit_spheroid(body)
            if fit is None:
                return None, False
            solid = build_spheroid(fit["center"], fit["axis"], fit["b"], fit["a"])
            if solid is None:
                return None, False
            built.append(solid)
            fits.append(fit)

        candidate = os.path.join(td, "spheroid.step")
        shape = built[0] if len(built) == 1 else cq.Compound.makeCompound(built)
        cq.exporters.export(shape, candidate)
        solids = cq.importers.importStep(candidate).solids().vals()
        if len(solids) != len(bodies):
            return None, False

        allowed_types = (GeomAbs_SurfaceOfRevolution, GeomAbs_Sphere)
        for s in solids:
            if (not s.isValid()
                    or not BRepCheck_Analyzer(s.wrapped).IsValid()
                    or s.Volume() <= 0.0
                    or check_manifold(s) != 0):
                return None, False
            faces = s.Faces()
            if not faces:
                return None, False
            if any(BRepAdaptor_Surface(fc.wrapped).GetType() not in allowed_types
                   for fc in faces):
                return None, False

        for i, fit in enumerate(fits):
            print(
                f"spheroid: body {i} b={fit['b']:.6f} a={fit['a']:.6f} "
                f"axis=({fit['axis'][0]:+.5f},{fit['axis'][1]:+.5f},{fit['axis'][2]:+.5f}) "
                f"rms={fit['rms_dist']:.2e} max={fit['max_dist']:.2e} mm"
            )

        faithful = True
        if fidelity_check:
            print("main: checking analytic spheroid fallback")
            faithful = fidelity.check(work, solids)
            if not faithful:
                if keep_on_fidelity_fail:
                    shutil.copyfile(candidate, out_path)
                    return solids, False
                return None, False
        shutil.copyfile(candidate, out_path)

        if out_scale != 1.0:
            solids = [s.scale(out_scale) for s in solids]
            comp = cq.Compound.makeCompound(solids)
            cq.exporters.export(comp, out_path)
            print(f"main: output geometry scaled x{out_scale:g} "
                  "(--out-units; file numbers are in the requested unit)")
        return solids, True
