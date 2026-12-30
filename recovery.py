"""--recovery policy: parametric | simple | mix | best.

parametric (default) leaves the pipeline untouched.

simple runs only after the parametric pipeline (including its existing
fallbacks) has declined (exit 2) or failed the fidelity gate (exit 4):

* exit 4 with a retained analytic STEP: the disagreeing samples (fidelity's
  surface samples farther than the deviation limit, input->output and
  output->input) are clustered.  If they form one localized region, simple
  edits only that region of the retained solid with simple analytic shapes:
  fill it with its bounding box, cut it with its bounding box, or fill the
  region's column and cut a rectangular pocket from the side it opens on.
  The other recovered features are untouched.  The best valid manifold
  candidate is kept only if it scores better than the retained output
  (volume error, deviation, topology); the result exits 5 and is logged as
  an approximation.  Otherwise the retained output and exit 4 are kept.
* exit 2 with no output (STL/3MF): last resort when nothing analytic was
  produced.  Each closed input body is replaced by a coarse extruded prism
  -- a planar section of the mesh (outer loop plus holes) extruded through
  the body's extent along one coordinate axis.  The candidate with the
  fewest faces among those within 15% volume error is used, otherwise the
  one with the smallest volume error.  An axis-aligned bounding box is the
  last resort.

mix runs only after exit 4 or exit 2.  On exit 4 with one localized
failing region (same detection as simple) it tries only the freeform fit
(fit_freeform_region) and keeps it only if it is substantially better:
score <= MIX_MAX_SCORE_RATIO (0.5) x the retained score, valid, manifold,
same solid count, topology no worse.  Then exit 5, kind=freeform.
Otherwise the retained output and exit 4 stay.  mix never uses the simple
analytic region edit.

best, on exit 4 with one localized region, scores the retained output,
the simple analytic candidate and the freeform candidate with the same
score and keeps the lowest.  A fallback must score strictly better than
the retained output; ties keep the retained output, then simple.  Exit 5
(kind=localized or freeform) if a fallback wins, else exit 4.

mix and best on a decline (exit 2, STL/3MF) reuse simple's whole-body
prism fallback and exit 5 with kind=prism.

Score = volume_error / 0.02 + deviation / limit + 3 if topology mismatches
+ 3 if not manifold.
"""
import os
import tempfile
from collections import defaultdict

import numpy as np

MODES = ("parametric", "simple", "mix", "best")
EXIT_OK = 0
EXIT_DECLINED = 2
EXIT_FIDELITY = 4
EXIT_APPROXIMATED = 5

VOLUME_WINDOW = 0.15
SECTION_FRACTIONS = (0.5, 0.35, 0.65, 0.2, 0.8)
SIMPLIFY_LEVELS = (0.0, 0.01, 0.02, 0.04)
MAX_TRIANGLES = 200000


def _section_loops(v, f, ax, t, tol):
    T = v[f]
    d = T[:, :, ax] - t
    segs = []
    for tri, dd in zip(T, d):
        pts = []
        for k in range(3):
            a, b = k, (k + 1) % 3
            da, db = dd[a], dd[b]
            if da == 0.0 and db == 0.0:
                continue  # coplanar triangle: its edges show up via neighbours
            if da == 0.0:
                pts.append(tri[a])
            elif db == 0.0:
                pts.append(tri[b])
            elif (da < 0) != (db < 0):
                pts.append(tri[a] + (tri[b] - tri[a]) * (da / (da - db)))
        if len(pts) == 2 and np.linalg.norm(pts[0] - pts[1]) > tol:
            segs.append((pts[0], pts[1]))
        elif len(pts) == 3:
            # one vertex on the plane: take the two farthest points
            best = max(((pts[i], pts[j]) for i in range(3) for j in range(i + 1, 3)),
                       key=lambda pq: np.linalg.norm(pq[0] - pq[1]))
            if np.linalg.norm(best[0] - best[1]) > tol:
                segs.append(best)
    key = lambda p: tuple(np.round(np.asarray(p) / tol).astype(np.int64))
    adj = defaultdict(list)
    for i, (p, q) in enumerate(segs):
        adj[key(p)].append(i)
        adj[key(q)].append(i)
    used = [False] * len(segs)
    loops = []
    for i in range(len(segs)):
        if used[i]:
            continue
        used[i] = True
        loop = [segs[i][0], segs[i][1]]
        start = key(segs[i][0])
        while key(loop[-1]) != start:
            cur = key(loop[-1])
            nxt = [j for j in adj[cur] if not used[j]]
            if len(nxt) != 1 and not nxt:
                break
            if not nxt:
                break
            j = nxt[0]
            used[j] = True
            p, q = segs[j]
            loop.append(q if key(p) == cur else p)
        if len(loop) >= 4 and key(loop[-1]) == start:
            loops.append(np.array(loop[:-1]))
    return loops


def _drop_collinear(loop, axes):
    pts = loop[:, axes]
    n = len(pts)
    keep = []
    for i in range(n):
        a, b, c = pts[i - 1], pts[i], pts[(i + 1) % n]
        u, w = b - a, c - b
        nu, nw = np.linalg.norm(u), np.linalg.norm(w)
        if nu <= 0 or nw <= 0:
            continue
        cross = u[0] * w[1] - u[1] * w[0]
        if abs(cross) > 1e-6 * nu * nw or np.dot(u, w) < 0:
            keep.append(i)
    return loop[keep] if len(keep) >= 3 else loop


def _area(loop, axes):
    p = loop[:, axes]
    return 0.5 * float(np.sum(p[:, 0] * np.roll(p[:, 1], -1)
                              - np.roll(p[:, 0], -1) * p[:, 1]))


def _inside(pt, poly):
    x, y = pt
    inside = False
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        if (y1 > y) != (y2 > y):
            xi = x1 + (y - y1) * (x2 - x1) / (y2 - y1)
            if x < xi:
                inside = not inside
    return inside


def _extrude(loops, axes, ax, t, lo, hi):
    import cadquery as cq
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakePrism
    from OCP.gp import gp_Vec

    loops = [_drop_collinear(l, axes) for l in loops]
    areas = [abs(_area(l, axes)) for l in loops]
    if not loops or max(areas) <= 0:
        return None
    direction = [0.0, 0.0, 0.0]
    direction[ax] = hi - lo
    shift = [0.0, 0.0, 0.0]
    shift[ax] = lo - t

    def prism(loop):
        wire = cq.Wire.makePolygon([cq.Vector(*map(float, p)) for p in loop],
                                   close=True)
        face = cq.Face.makeFromWires(wire, [])
        face = face.translate(tuple(shift))
        return cq.Solid(BRepPrimAPI_MakePrism(face.wrapped,
                                             gp_Vec(*direction)).Shape())

    # Nesting depth decides outer loops (even) and holes (odd).
    depth = []
    for i, l in enumerate(loops):
        p = l[0, axes]
        depth.append(sum(1 for j, m in enumerate(loops)
                         if j != i and areas[j] > areas[i]
                         and _inside(p, m[:, axes])))
    outers = [i for i in range(len(loops)) if depth[i] % 2 == 0]
    pieces = []
    for o in outers:
        solid = prism(loops[o])
        for h in range(len(loops)):
            if depth[h] == depth[o] + 1 and _inside(loops[h][0, axes], loops[o][:, axes]):
                solid = cq.Solid(BRepAlgoAPI_Cut(solid.wrapped,
                                                 prism(loops[h]).wrapped).Shape())
        pieces.append(solid)
    if not pieces:
        return None
    solid = pieces[0] if len(pieces) == 1 else cq.Compound.makeCompound(pieces)
    return solid


def _solids_of(shape):
    return [s for s in shape.Solids()]



def _simplify_closed(pts, eps):
    """Douglas-Peucker on a closed 2D polygon. -> simplified points."""
    pts = np.asarray(pts, float)
    if len(pts) < 4 or eps <= 0:
        return pts
    i0 = 0
    i1 = int(np.argmax(np.linalg.norm(pts - pts[0], axis=1)))
    if i1 == i0:
        return pts

    def rec(a):
        if len(a) <= 2:
            return a[:1]
        s, e = a[0], a[-1]
        d = e - s
        L = np.linalg.norm(d)
        if L == 0:
            dist = np.linalg.norm(a - s, axis=1)
        else:
            dist = np.abs(d[0] * (s[1] - a[:, 1]) - (s[0] - a[:, 0]) * d[1]) / L
        k = int(np.argmax(dist))
        if dist[k] <= eps:
            return a[:1]
        return np.vstack([rec(a[:k + 1]), rec(a[k:])])

    return np.vstack([rec(pts[i0:i1 + 1]),
                      rec(np.vstack([pts[i1:], pts[i0:i0 + 1]]))])


def prism_candidates(body):
    """Yield (label, shape) coarse approximations for one closed mesh body."""
    import cadquery as cq
    v = np.asarray(body["v"], float)
    f = np.asarray(body["f"], np.int64)
    diag = float(np.linalg.norm(v.max(0) - v.min(0)))
    tol = max(1e-7, diag * 1e-7)
    for ax in range(3):
        lo, hi = float(v[:, ax].min()), float(v[:, ax].max())
        if hi - lo <= tol:
            continue
        axes = [k for k in range(3) if k != ax]
        eps = (hi - lo) * 1e-4
        for frac in SECTION_FRACTIONS:
            t = min(max(lo + frac * (hi - lo), lo + eps), hi - eps)
            try:
                loops = _section_loops(v, f, ax, t, tol)
            except Exception:
                continue
            if not loops:
                continue
            for rel in SIMPLIFY_LEVELS:
                try:
                    use = loops
                    if rel > 0:
                        use = []
                        for l in loops:
                            p = _simplify_closed(l[:, axes], rel * diag)
                            if len(p) < 3:
                                raise ValueError("degenerate")
                            full = np.zeros((len(p), 3))
                            full[:, axes] = p
                            full[:, ax] = t
                            use.append(full)
                    shape = _extrude(use, axes, ax, t, lo, hi)
                except Exception:
                    continue
                if shape is None:
                    continue
                simp = "" if rel == 0 else f", profile simplified to {rel:.0%} of diagonal"
                yield (f"extruded section prism along {'XYZ'[ax]} "
                       f"at {frac:.2f} of extent ({len(loops)} section loop(s){simp})",
                       shape)
    lo, hi = v.min(0), v.max(0)
    ext = hi - lo
    if np.all(ext > tol):
        yield ("axis-aligned bounding box",
               cq.Solid.makeBox(*map(float, ext), pnt=cq.Vector(*map(float, lo))))


def _valid(shape):
    try:
        solids = _solids_of(shape)
        return bool(solids) and all(s.isValid() and s.Volume() > 0 for s in solids)
    except Exception:
        return False


def approximate_mesh(in_path):
    """Build coarse prisms for every input body. -> (solids, notes) or (None, reason)."""
    import fidelity
    work = in_path
    td = None
    if os.path.splitext(in_path)[1].lower() == ".3mf":
        import io3mf
        import stl_io
        verts, faces = io3mf.load(in_path)
        if not len(faces):
            return None, "empty 3MF"
        td = tempfile.TemporaryDirectory(prefix="cadrev_recovery_")
        work = os.path.join(td.name, "input.stl")
        stl_io.write_binary_stl(work, verts, faces)
    try:
        bodies = fidelity._load_input(work)
        if os.path.splitext(work)[1].lower() not in (".step", ".stp"):
            bodies = fidelity._group_cavities(bodies)
    finally:
        if td is not None:
            td.cleanup()
    if not bodies:
        return None, "no input bodies"
    if any(not b["closed"] for b in bodies):
        return None, "input has an open body"
    if sum(len(b["f"]) for b in bodies) > MAX_TRIANGLES:
        return None, "input too large for the coarse approximation"
    solids, notes = [], []
    for bi, body in enumerate(bodies):
        cands = []
        for label, shape in prism_candidates(body):
            if not _valid(shape) or len(_solids_of(shape)) != 1:
                continue  # one input body must give one solid
            vol = sum(s.Volume() for s in _solids_of(shape))
            err = abs(vol - body["volume"]) / max(body["volume"], 1e-12)
            faces = sum(len(s.Faces()) for s in _solids_of(shape))
            cands.append((err, faces, label, shape, vol))
        if not cands:
            return None, f"body {bi}: no valid coarse approximation"
        within = [c for c in cands if c[0] <= VOLUME_WINDOW]
        if within:
            best = min(within, key=lambda c: (c[1], c[0]))
        else:
            best = min(cands, key=lambda c: (c[0], c[1]))
        err, faces, label, shape, vol = best
        solids.extend(_solids_of(shape))
        notes.append(f"recovery: simple approximated body {bi} (could not be "
                     f"recovered parametrically) as {label}: faces={faces} "
                     f"volume={vol:.4f} vs input {body['volume']:.4f} "
                     f"(error {100 * err:.3f}%)")
    return solids, notes


def _export(solids, out_path, out_scale):
    import cadquery as cq
    export = solids if out_scale == 1.0 else [s.scale(out_scale) for s in solids]
    shape = export[0] if len(export) == 1 else cq.Compound.makeCompound(export)
    out_dir = os.path.dirname(os.path.abspath(out_path))
    os.makedirs(out_dir, exist_ok=True)
    cq.exporters.export(shape, out_path)
    return sum(s.Volume() for s in export)



# --- simple: localized per-region fallback on a fidelity failure -----------

LOCAL_CLUSTER_REL = 0.08     # cluster link radius, fraction of body diagonal
LOCAL_DOMINANT = 0.70        # largest cluster must hold this share of failing samples
LOCAL_MAX_EXTENT = 0.60      # region bbox diagonal, fraction of body diagonal
POCKET_DEPTH_FRACTIONS = (0.25, 0.4, 0.5, 0.65, 0.8)


def _box(lo, hi):
    import cadquery as cq
    d = np.maximum(np.asarray(hi, float) - np.asarray(lo, float), 1e-6)
    return cq.Solid.makeBox(*map(float, d), cq.Vector(*map(float, lo)))


def _metrics(inputs, solids):
    """Fidelity metrics of solids against loaded input bodies (no printing)."""
    out_bodies = [fidelity_mod()._solid_body(s) for s in solids]
    a_vol = sum(b["volume"] for b in inputs)
    b_vol = sum(s.Volume() for s in solids)
    verr = abs(b_vol - a_vol) / a_vol if a_vol > 0 else float("inf")
    dev, limit = 0.0, fidelity_mod().MIN_DEVIATION_ABS
    topo = len(inputs) == len(solids)
    for a, b in zip(inputs, out_bodies):
        f = fidelity_mod()
        d_in = f._distances(f._sample(a), b)
        d_out = f._distances(f._sample(b), a)
        dev = max(dev, float(max(d_in.max(), d_out.max())))
        limit = max(limit, max(f.MIN_DEVIATION_ABS, f.MAX_DEVIATION_REL * a["diag"]))
        topo = topo and a["euler"] == b["euler"] and a["closed"] == b["closed"]
    manifold = all(b["closed"] for b in out_bodies)
    f = fidelity_mod()
    score = (verr / f.MAX_VOLUME_ERROR + dev / limit + (0.0 if topo else 3.0)
             + (0.0 if manifold else 3.0))
    passed = (verr <= f.MAX_VOLUME_ERROR and dev <= limit and topo and manifold)
    return dict(volume_error=verr, deviation=dev, limit=limit, topology=topo,
                manifold=manifold, score=score, passed=passed, volume=b_vol)


def fidelity_mod():
    import fidelity
    return fidelity


def _fmt(m):
    return (f"volume error {100 * m['volume_error']:.3f}%, deviation "
            f"{m['deviation']:.4f} mm (limit {m['limit']:.4f}), topology "
            f"{'match' if m['topology'] else 'MISMATCH'}, "
            f"{'PASS' if m['passed'] else 'FAIL'}")


def _failing_region(inputs, solids):
    """Locate one localized disagreement region. -> (lo, hi) or (None, reason)."""
    f = fidelity_mod()
    if len(inputs) != 1:
        return None, "multi-body input"
    a = inputs[0]
    obs = [f._solid_body(s) for s in solids]
    vs, fs, off = [], [], 0
    for o in obs:
        vs.append(o["v"])
        fs.append(o["f"] + off)
        off += len(o["v"])
    ob = dict(v=np.vstack(vs), f=np.vstack(fs))
    limit = max(f.MIN_DEVIATION_ABS, f.MAX_DEVIATION_REL * a["diag"])
    pin = np.vstack([a["v"], a["v"][a["f"]].mean(axis=1)])
    pout = np.vstack([ob["v"], ob["v"][ob["f"]].mean(axis=1)])
    fin = pin[f._distances(pin, ob) > limit]
    fout = pout[f._distances(pout, a) > limit]
    fail = np.vstack([fin, fout])
    if len(fail) < 4:
        return None, "too few disagreeing samples to locate a region"
    from scipy.spatial import cKDTree
    parent = list(range(len(fail)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, j in cKDTree(fail).query_pairs(LOCAL_CLUSTER_REL * a["diag"]):
        parent[find(i)] = find(j)
    labels = np.array([find(i) for i in range(len(fail))])
    groups = [fail[labels == l] for l in np.unique(labels)]
    groups.sort(key=len, reverse=True)
    region = groups[0]
    if len(region) < LOCAL_DOMINANT * len(fail):
        return None, (f"disagreement is spread over {len(groups)} regions, "
                      "not one localized feature")
    lo, hi = region.min(axis=0), region.max(axis=0)
    if np.linalg.norm(hi - lo) > LOCAL_MAX_EXTENT * a["diag"]:
        return None, "disagreeing region spans most of the body"
    return (lo, hi, len(region), len(fail)), None


def _region_candidates(base, body, lo, hi):
    """Simple analytic edits of one failing region. -> [(label, shape)]."""
    lo = np.asarray(lo, float).copy()
    hi = np.asarray(hi, float).copy()
    blo, bhi = np.asarray(body["lo"], float), np.asarray(body["hi"], float)
    # Clip the region box to the body on sides where the region is inside it;
    # a region sticking out of the body (a bump) keeps its own extent.
    out = []
    region = _box(lo, hi)
    try:
        out.append(("filled the region with its bounding box", base.fuse(region).clean()))
    except Exception:
        pass
    try:
        out.append(("cut the region with its bounding box", base.cut(region).clean()))
    except Exception:
        pass
    near = 0.05 * body["diag"]
    for ax in range(3):
        for side in ("lo", "hi"):
            gap = (lo[ax] - blo[ax]) if side == "lo" else (bhi[ax] - hi[ax])
            if gap > near:
                continue
            # Fill the whole column of the region along this axis, so a
            # wrongly recovered through hole under a pocket is filled too.
            flo, fhi = lo.copy(), hi.copy()
            flo[ax] = min(flo[ax], blo[ax])
            fhi[ax] = max(fhi[ax], bhi[ax])
            try:
                filled = base.fuse(_box(flo, fhi)).clean()
            except Exception:
                continue
            span = hi[ax] - lo[ax]
            if span <= 0:
                continue
            for frac in POCKET_DEPTH_FRACTIONS:
                l2, h2 = lo.copy(), hi.copy()
                if side == "hi":
                    h2[ax] = hi[ax] + 0.5 * span + 1e-3
                    l2[ax] = hi[ax] - frac * span
                else:
                    l2[ax] = lo[ax] - 0.5 * span - 1e-3
                    h2[ax] = lo[ax] + frac * span
                try:
                    shape = filled.cut(_box(l2, h2)).clean()
                except Exception:
                    continue
                out.append((f"filled the region and cut a rectangular pocket "
                            f"from the {'XYZ'[ax]}{'+' if side == 'hi' else '-'} "
                            f"side, depth {frac:.0%} of the region",
                            shape))
    return out


def _manifold_ok(solids):
    try:
        from reconstruct import check_manifold
        return bool(solids) and all(s.isValid() and s.Volume() > 0
                                    and check_manifold(s) == 0 for s in solids)
    except Exception:
        return False


def repair_local(in_path, out_path, out_scale=1.0):
    """Try a localized simple approximation of the failing region.

    -> (solids_mm, message) on success, (None, reason) otherwise.
    """
    import cadquery as cq
    f = fidelity_mod()
    inputs = f._load_input(in_path)
    if os.path.splitext(in_path)[1].lower() not in (".step", ".stp"):
        inputs = f._group_cavities(inputs)
    solids = cq.importers.importStep(out_path).solids().vals()
    # FIDELITY_FAILED outputs stay in mm; --out-units is applied on export.
    if not solids or not inputs:
        return None, "no retained analytic solid"
    found, why = _failing_region(inputs, solids)
    if found is None:
        return None, why
    lo, hi, n_region, n_fail = found
    print("recovery: simple localized the fidelity failure to one region: "
          f"bbox {[round(float(x), 3) for x in lo]} .. "
          f"{[round(float(x), 3) for x in hi]} "
          f"({n_region}/{n_fail} disagreeing samples)")
    base = solids[0] if len(solids) == 1 else cq.Compound.makeCompound(solids)
    before = _metrics(inputs, solids)
    best = None
    for label, shape in _region_candidates(base, inputs[0], lo, hi):
        try:
            cand = shape.Solids()
        except Exception:
            continue
        if len(cand) != len(solids) or not _manifold_ok(cand):
            continue
        m = _metrics(inputs, cand)
        if m["topology"] < before["topology"]:
            continue
        if best is None or m["score"] < best[0]["score"]:
            best = (m, label, cand)
    if best is None or best[0]["score"] >= before["score"] - 1e-6:
        return None, ("no simple analytic edit of that region improved the "
                      f"retained output ({_fmt(before)})")
    m, label, cand = best
    msg = (f"recovery: simple approximated the failing region: {label}; "
           f"before: {_fmt(before)}; after: {_fmt(m)}; "
           f"faces {sum(len(s.Faces()) for s in solids)} -> "
           f"{sum(len(s.Faces()) for s in cand)}")
    return cand, msg




# --- mix / best: freeform (B-spline) fit of one failing region -------------
#
# fit_freeform_region is the replaceable fitter.  Minimal version:
#   1. find the axis-aligned planar opening of the failing region among the
#      retained solid's planar faces (any of +/-X, +/-Y, +/-Z);
#   2. restore that opening plane: fill the region's column through the body
#      (pocket) or cut away the retained approximation outside the plane
#      (bump);
#   3. sample a 21x21 height grid over the region (expanded 15%) from the
#      input mesh, flat on the opening plane outside the feature;
#   4. interpolate a B-spline surface through the grid
#      (GeomAPI_PointsToBSplineSurface.Interpolate);
#   5. split the restored opening face along the patch boundary
#      (BRepFeat_SplitShape) and sew the B-spline face in place of the inner
#      piece.
# Any missing opening or failed OCC step yields no candidate.
FF_GRID = 21
FF_MARGIN = 0.15


def _ff_mesh_classifier(body):
    from OCP.BRepBuilderAPI import (BRepBuilderAPI_MakePolygon, BRepBuilderAPI_MakeFace,
                                    BRepBuilderAPI_Sewing, BRepBuilderAPI_MakeSolid)
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopAbs import TopAbs_SHELL, TopAbs_IN
    from OCP.TopoDS import TopoDS
    from OCP.ShapeFix import ShapeFix_Solid
    from OCP.BRepClass3d import BRepClass3d_SolidClassifier
    from OCP.gp import gp_Pnt
    sew = BRepBuilderAPI_Sewing(1e-6)
    v = body["v"]
    for tri in body["f"]:
        p = BRepBuilderAPI_MakePolygon()
        for k in tri:
            p.Add(gp_Pnt(*map(float, v[k])))
        p.Close()
        if p.IsDone():
            mf = BRepBuilderAPI_MakeFace(p.Wire(), True)
            if mf.IsDone():
                sew.Add(mf.Face())
    sew.Perform()
    ex = TopExp_Explorer(sew.SewedShape(), TopAbs_SHELL)
    ms = BRepBuilderAPI_MakeSolid()
    while ex.More():
        ms.Add(TopoDS.Shell_s(ex.Current()))
        ex.Next()
    fx = ShapeFix_Solid(ms.Solid())
    fx.Perform()
    cls = BRepClass3d_SolidClassifier(fx.Solid())

    def inside(pts):
        out = []
        for p in pts:
            cls.Perform(gp_Pnt(*map(float, p)), 1e-7)
            out.append(cls.State() == TopAbs_IN)
        return np.array(out, bool)
    return inside


def _ff_openings(solids, body, lo, hi):
    """Axis-aligned planar faces of the retained solid that could be the
    opening plane of the failing region, nearest first."""
    out = []
    lat_axes = lambda ax: [k for k in range(3) if k != ax]
    for s in solids:
        for f in s.Faces():
            if f.geomType() != "PLANE":
                continue
            n = np.array(f.normalAt().toTuple(), float)
            ax = int(np.argmax(np.abs(n)))
            if abs(n[ax]) < 0.999:
                continue
            sign = 1.0 if n[ax] > 0 else -1.0
            level = float(f.Center().toTuple()[ax])
            bb = f.BoundingBox()
            flo = [bb.xmin, bb.ymin, bb.zmin]
            fhi = [bb.xmax, bb.ymax, bb.zmax]
            la = lat_axes(ax)
            # lateral overlap with the region
            if any(fhi[k] < lo[k] or flo[k] > hi[k] for k in la):
                continue
            # the face must extend beyond the region laterally (surrounding support)
            extends = any(flo[k] < lo[k] - 1e-6 or fhi[k] > hi[k] + 1e-6 for k in la)
            if not extends:
                continue
            gap = 0.0
            if level < lo[ax]:
                gap = lo[ax] - level
            elif level > hi[ax]:
                gap = level - hi[ax]
            span = max(hi[ax] - lo[ax], 1e-9)
            if gap > span + 0.02 * body["diag"]:
                continue
            out.append(dict(ax=ax, sign=sign, level=level, gap=gap, area=f.Area(), face=f))
    out.sort(key=lambda d: (round(d["gap"], 6), -d["area"]))
    return out


def _ff_grid(body, inside, lo, hi, ax, sign, level, kind):
    from scipy.interpolate import LinearNDInterpolator, NearestNDInterpolator
    la = [k for k in range(3) if k != ax]
    span = [hi[k] - lo[k] for k in la]
    glo = [lo[la[i]] - FF_MARGIN * span[i] for i in range(2)]
    ghi = [hi[la[i]] + FF_MARGIN * span[i] for i in range(2)]
    n = FF_GRID
    us = np.linspace(glo[0], ghi[0], n)
    vs = np.linspace(glo[1], ghi[1], n)
    U, V = np.meshgrid(us, vs, indexing="ij")
    pts = np.zeros((n * n, 3))
    pts[:, la[0]] = U.ravel()
    pts[:, la[1]] = V.ravel()
    pts[:, ax] = level
    eps = max(0.02, 0.002 * body["diag"])
    probe = pts.copy()
    if kind == "bump":
        probe[:, ax] = level + sign * eps
        mask = inside(probe)
    else:
        probe[:, ax] = level - sign * eps
        mask = ~inside(probe)
    # the patch boundary must lie on the opening plane
    m2 = mask.reshape(n, n)
    if m2[0, :].any() or m2[-1, :].any() or m2[:, 0].any() or m2[:, -1].any():
        return None, (glo, ghi), "feature reaches the patch boundary"
    v = body["v"]
    lat = np.ones(len(v), bool)
    for i, k in enumerate(la):
        lat &= (v[:, k] >= glo[i] - 1) & (v[:, k] <= ghi[i] + 1)
    side = (v[:, ax] - level) * sign
    sel = lat & ((side > 1e-3) if kind == "bump" else (side < -1e-3))
    if sel.sum() < 4:
        return None, (glo, ghi), "too few input vertices on the feature"
    q = v[sel]
    lin = LinearNDInterpolator(q[:, la], q[:, ax])
    near = NearestNDInterpolator(q[:, la], q[:, ax])
    H = np.full(n * n, level)
    for idx in np.where(mask)[0]:
        h = lin(pts[idx, la[0]], pts[idx, la[1]])
        if np.isnan(h):
            h = near(pts[idx, la[0]], pts[idx, la[1]])
        h = float(h)
        # keep the height on the feature side
        if (h - level) * sign * (1 if kind == "bump" else -1) < 0:
            h = level
        H[idx] = h
    grid = pts.copy()
    grid[:, ax] = H
    return grid.reshape(n, n, 3), (glo, ghi), None


def _ff_fit_face(grid):
    import cadquery as cq
    from OCP.GeomAPI import GeomAPI_PointsToBSplineSurface
    from OCP.TColgp import TColgp_Array2OfPnt
    from OCP.gp import gp_Pnt
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
    nu, nv = grid.shape[:2]
    arr = TColgp_Array2OfPnt(1, nu, 1, nv)
    for i in range(nu):
        for j in range(nv):
            arr.SetValue(i + 1, j + 1, gp_Pnt(*map(float, grid[i, j])))
    g = GeomAPI_PointsToBSplineSurface()
    g.Interpolate(arr)
    if not g.IsDone():
        return None
    mf = BRepBuilderAPI_MakeFace(g.Surface(), 1e-6)
    if not mf.IsDone():
        return None
    return cq.Face(mf.Face())


def _ff_restore(base, body, ax, sign, level, glo, ghi, kind):
    blo, bhi = np.asarray(body["lo"], float), np.asarray(body["hi"], float)
    la = [k for k in range(3) if k != ax]
    blo_box, bhi_box = blo.copy(), bhi.copy()
    for i, k in enumerate(la):
        blo_box[k] = max(glo[i], blo[k])
        bhi_box[k] = min(ghi[i], bhi[k])
    if kind == "pocket":
        # fill the column from the opening plane through the body
        if sign > 0:
            blo_box[ax] = blo[ax]
            bhi_box[ax] = level
        else:
            blo_box[ax] = level
            bhi_box[ax] = bhi[ax]
        shape = base.fuse(_box(blo_box, bhi_box)).clean()
    else:
        # remove the retained approximation outside the opening plane
        if sign > 0:
            blo_box[ax] = level
            bhi_box[ax] = max(bhi[ax], level) + 1.0
        else:
            blo_box[ax] = min(blo[ax], level) - 1.0
            bhi_box[ax] = level
        shape = base.cut(_box(blo_box, bhi_box)).clean()
    sols = shape.Solids()
    if len(sols) != 1:
        return None
    return sols[0]


def _ff_replace_patch(prepared, face, ax, level, centre_lat):
    import cadquery as cq
    from OCP.BRepFeat import BRepFeat_SplitShape
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Sewing, BRepBuilderAPI_MakeSolid
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopAbs import TopAbs_SHELL
    from OCP.TopoDS import TopoDS
    from OCP.ShapeFix import ShapeFix_Solid
    tops = []
    for f in prepared.Faces():
        if f.geomType() != "PLANE":
            continue
        n = np.array(f.normalAt().toTuple(), float)
        if abs(n[ax]) < 0.999:
            continue
        if abs(f.Center().toTuple()[ax] - level) > 1e-4:
            continue
        tops.append(f)
    if not tops:
        return None, "no planar opening face after restoring it"
    top = max(tops, key=lambda f: f.Area())
    sp = BRepFeat_SplitShape(prepared.wrapped)
    for e in face.outerWire().Edges():
        sp.Add(e.wrapped, top.wrapped)
    sp.Build()
    if not sp.IsDone():
        return None, "split failed"
    sh = cq.Shape.cast(sp.Shape())
    la = [k for k in range(3) if k != ax]
    # inner piece: the coplanar face whose centre is nearest the region centre
    best = None
    for f in sh.Faces():
        if f.geomType() != "PLANE":
            continue
        n = np.array(f.normalAt().toTuple(), float)
        if abs(n[ax]) < 0.999 or abs(f.Center().toTuple()[ax] - level) > 1e-4:
            continue
        c = f.Center().toTuple()
        d = np.hypot(c[la[0]] - centre_lat[0], c[la[1]] - centre_lat[1])
        if best is None or d < best[0]:
            best = (d, f)
    best = None if best is None else best[1]
    if best is None:
        return None, "split did not isolate the patch"
    inner = best
    results = []
    for rev in (False, True):
        sew = BRepBuilderAPI_Sewing(1e-5)
        for f in sh.Faces():
            if f.wrapped.IsSame(inner.wrapped):
                continue
            sew.Add(f.wrapped)
        sew.Add(face.wrapped.Reversed() if rev else face.wrapped)
        sew.Perform()
        if sew.NbFreeEdges():
            continue
        ex = TopExp_Explorer(sew.SewedShape(), TopAbs_SHELL)
        ms = BRepBuilderAPI_MakeSolid()
        ns = 0
        while ex.More():
            ms.Add(TopoDS.Shell_s(ex.Current()))
            ex.Next()
            ns += 1
        if ns != 1:
            continue
        fx = ShapeFix_Solid(ms.Solid())
        fx.Perform()
        s = cq.Solid(fx.Solid())
        if s.Volume() < 0:
            s = cq.Solid(s.wrapped.Reversed())
        results.append(s)
    return results, "ok"


def fit_freeform_region(body, solids, lo, hi):
    """Fit one B-spline patch to the input mesh in the failing region.

    -> (candidates, notes) where candidates is [(label, solid)].
    """
    try:
        return _fit_freeform_region(body, solids, lo, hi)
    except Exception as exc:
        return [], [f"freeform fit failed: {exc}"]


def _fit_freeform_region(body, solids, lo, hi):
    notes = []
    if len(solids) != 1:
        return [], ["freeform fit needs one retained solid"]
    base = solids[0]
    openings = _ff_openings(solids, body, lo, hi)
    if not openings:
        return [], ["no axis-aligned planar opening near the failing region"]
    inside = None
    cands = []
    for op in openings[:2]:
        ax, sign, level = op["ax"], op["sign"], op["level"]
        centre = (np.asarray(lo, float) + np.asarray(hi, float)) / 2
        kind = "bump" if (centre[ax] - level) * sign > 0 else "pocket"
        if inside is None:
            inside = _ff_mesh_classifier(body)
        grid, (glo, ghi), why = _ff_grid(body, inside, lo, hi, ax, sign, level, kind)
        if grid is None:
            notes.append(f"{'XYZ'[ax]}{'+' if sign > 0 else '-'} {kind}: {why}")
            continue
        face = _ff_fit_face(grid)
        if face is None:
            notes.append("B-spline interpolation failed")
            continue
        prepared = _ff_restore(base, body, ax, sign, level, glo, ghi, kind)
        if prepared is None:
            notes.append("restoring the opening plane did not give one solid")
            continue
        la = [k for k in range(3) if k != ax]
        res, why = _ff_replace_patch(prepared, face, ax, level, (centre[la[0]], centre[la[1]]))
        if not res:
            notes.append(f"patch replacement failed: {why}")
            continue
        label = (f"B-spline patch on the {'XYZ'[ax]}{'+' if sign > 0 else '-'} "
                 f"opening ({kind})")
        for s in res:
            cands.append((label, s))
        break
    return cands, notes


def _report_approximation(in_path, out_path, solids, vol, kind, passed,
                          mode="simple"):
    """Report a written non-parametric approximation. -> exit 5."""
    if passed is None:
        gate = "the fidelity gate result is unavailable (check disabled or skipped)."
    elif passed:
        gate = "the fidelity check of the approximation passed."
    else:
        gate = "the fidelity gate was NOT passed."
    what = {"localized": "localized region edit",
            "freeform": "freeform B-spline patch"}.get(kind, "whole-body prisms")
    print(f"main: NOTE: exit 5 — an approximation was applied (--recovery={mode}, "
          f"{what}); {gate} The output may contain filled pockets"
          + (", freeform patches" if mode != "simple" else "")
          + " or prismatic stand-ins; compare the logged metrics and "
          "inspect the STEP before use.")
    print(f"RESULT: APPROXIMATED exit={EXIT_APPROXIMATED} in={os.path.abspath(in_path)} "
          f"out={os.path.abspath(out_path)} solids={len(solids)} "
          f"volume={vol:.4f} recovery={mode} kind={kind}")
    return EXIT_APPROXIMATED


def apply_simple(in_path, out_path, code, fidelity_check=True, out_scale=1.0):
    """simple policy after the parametric run. -> exit code."""
    ext = os.path.splitext(in_path)[1].lower()
    if code == EXIT_FIDELITY and os.path.isfile(out_path):
        # The retained output is analytic; approximate only the failing region.
        try:
            solids, msg = repair_local(os.path.abspath(in_path), out_path, out_scale)
        except Exception as exc:
            solids, msg = None, f"localized approximation failed: {exc}"
        if not solids:
            print(f"recovery: simple could not approximate the failing region "
                  f"({msg}); keeping the retained output and exit {code}")
            return code
        print(msg)
        passed = None
        if fidelity_check:
            try:
                print("recovery: simple fidelity of the localized approximation")
                passed = fidelity_mod().check(os.path.abspath(in_path), solids)
            except Exception as exc:
                print(f"recovery: simple fidelity check skipped: {exc}")
        vol = _export(solids, out_path, out_scale)
        if out_scale != 1.0:
            print(f"main: output geometry scaled x{out_scale:g} "
                  "(--out-units; file numbers are in the requested unit)")
        return _report_approximation(in_path, out_path, solids, vol,
                                     "localized", passed)
    if code not in (EXIT_DECLINED, EXIT_FIDELITY):
        return code
    if ext not in (".stl", ".3mf"):
        print("recovery: simple has no approximation for this declined "
              f"{ext or 'input'}; keeping exit {code}")
        return code
    try:
        solids, notes = approximate_mesh(os.path.abspath(in_path))
    except Exception as exc:
        solids, notes = None, f"approximation failed: {exc}"
    if not solids:
        print(f"recovery: simple could not approximate the input ({notes}); "
              f"keeping exit {code}")
        return code
    for n in notes:
        print(n)
    passed = None
    if fidelity_check:
        try:
            import fidelity
            print("recovery: simple fidelity of the approximation "
                  "(informational; an approximation is not expected to pass)")
            passed = fidelity.check(os.path.abspath(in_path), solids)
        except Exception as exc:
            print(f"recovery: simple fidelity check skipped: {exc}")
    vol = _export(solids, out_path, out_scale)
    if out_scale != 1.0:
        print(f"main: output geometry scaled x{out_scale:g} "
              "(--out-units; file numbers are in the requested unit)")
    return _report_approximation(in_path, out_path, solids, vol,
                                 "prism", passed)


# mix keeps a freeform candidate only if it is substantially better:
# its score is at most MIX_MAX_SCORE_RATIO times the retained score.
MIX_MAX_SCORE_RATIO = 0.5


def _load_retained(in_path, out_path):
    import cadquery as cq
    f = fidelity_mod()
    inputs = f._load_input(in_path)
    if os.path.splitext(in_path)[1].lower() not in (".step", ".stp"):
        inputs = f._group_cavities(inputs)
    solids = cq.importers.importStep(out_path).solids().vals()
    return inputs, solids


def _acceptable(inputs, cand, n_solids, before):
    """Valid manifold, same solid count, topology no worse. -> metrics or None."""
    if len(cand) != n_solids or not _manifold_ok(cand):
        return None
    try:
        m = _metrics(inputs, cand)
    except Exception:
        return None
    if m["topology"] < before["topology"]:
        return None
    return m


def _freeform_candidate(inputs, solids, lo, hi, mode):
    """Best acceptable freeform candidate. -> (metrics, label, solids) or None."""
    before = _metrics(inputs, solids)
    try:
        cands, notes = fit_freeform_region(inputs[0], solids, lo, hi)
    except Exception as exc:
        cands, notes = [], [f"freeform fit failed: {exc}"]
    best = None
    for label, shape in cands:
        try:
            cand = shape.Solids()
        except Exception:
            continue
        m = _acceptable(inputs, cand, len(solids), before)
        if m is None:
            continue
        if best is None or m["score"] < best[0]["score"]:
            best = (m, label, cand)
    if best is None:
        why = "; ".join(notes) if notes else "no valid freeform candidate"
        print(f"recovery: {mode} freeform fit produced no usable candidate ({why})")
    return best


def _simple_candidate(in_path, out_path, inputs, solids):
    """simple's localized analytic candidate, without writing it."""
    try:
        cand, msg = repair_local(os.path.abspath(in_path), out_path)
    except Exception as exc:
        return None, f"localized approximation failed: {exc}"
    if not cand:
        return None, msg
    before = _metrics(inputs, solids)
    m = _acceptable(inputs, cand, len(solids), before)
    if m is None:
        return None, "simple candidate is not valid"
    return (m, msg, cand), None


def _finish_approximation(in_path, out_path, solids, kind, mode,
                          fidelity_check, out_scale):
    passed = None
    if fidelity_check:
        try:
            print(f"recovery: {mode} fidelity of the {kind} approximation")
            passed = fidelity_mod().check(os.path.abspath(in_path), solids)
        except Exception as exc:
            print(f"recovery: {mode} fidelity check skipped: {exc}")
    vol = _export(solids, out_path, out_scale)
    if out_scale != 1.0:
        print(f"main: output geometry scaled x{out_scale:g} "
              "(--out-units; file numbers are in the requested unit)")
    return _report_approximation(in_path, out_path, solids, vol, kind, passed,
                                 mode=mode)


def _decline_prisms(mode, in_path, out_path, code, fidelity_check, out_scale):
    """mix/best on a decline: reuse simple's whole-body prism fallback."""
    ext = os.path.splitext(in_path)[1].lower()
    if ext not in (".stl", ".3mf"):
        print(f"recovery: {mode} has no approximation for this declined "
              f"{ext or 'input'}; keeping exit {code}")
        return code
    try:
        solids, notes = approximate_mesh(os.path.abspath(in_path))
    except Exception as exc:
        solids, notes = None, f"approximation failed: {exc}"
    if not solids:
        print(f"recovery: {mode} could not approximate the input ({notes}); "
              f"keeping exit {code}")
        return code
    for n in notes:
        print(n.replace("recovery: simple", f"recovery: {mode}", 1))
    return _finish_approximation(in_path, out_path, solids, "prism", mode,
                                 fidelity_check, out_scale)


def apply_mix_best(mode, in_path, out_path, code, fidelity_check=True,
                   out_scale=1.0):
    """mix / best policy after the parametric run. -> exit code."""
    if code == EXIT_DECLINED:
        return _decline_prisms(mode, in_path, out_path, code, fidelity_check,
                               out_scale)
    if code != EXIT_FIDELITY or not os.path.isfile(out_path):
        return code
    try:
        inputs, solids = _load_retained(os.path.abspath(in_path), out_path)
    except Exception as exc:
        print(f"recovery: {mode} could not read the retained output ({exc}); "
              f"keeping exit {code}")
        return code
    if not solids or not inputs:
        return code
    found, why = _failing_region(inputs, solids)
    if found is None:
        print(f"recovery: {mode} found no localized failing region ({why}); "
              f"keeping the retained output and exit {code}")
        return code
    lo, hi, n_region, n_fail = found
    print(f"recovery: {mode} localized the fidelity failure to one region: "
          f"bbox {[round(float(x), 3) for x in lo]} .. "
          f"{[round(float(x), 3) for x in hi]} "
          f"({n_region}/{n_fail} disagreeing samples)")
    before = _metrics(inputs, solids)
    ff = _freeform_candidate(inputs, solids, lo, hi, mode)
    if ff is not None:
        print(f"recovery: {mode} freeform candidate: {ff[1]}; {_fmt(ff[0])}; "
              f"score {ff[0]['score']:.3f}; faces "
              f"{sum(len(s.Faces()) for s in ff[2])}")

    if mode == "mix":
        limit = MIX_MAX_SCORE_RATIO * before["score"]
        if ff is None or ff[0]["score"] > limit:
            got = "none" if ff is None else f"{ff[0]['score']:.3f}"
            print(f"recovery: mix freeform candidate is not substantially better "
                  f"(score {got}, needs <= {MIX_MAX_SCORE_RATIO:g} x retained "
                  f"score {before['score']:.3f} = {limit:.3f}); keeping the "
                  f"retained output and exit {code}")
            return code
        print(f"recovery: mix kept the freeform candidate: substantially better "
              f"(score {ff[0]['score']:.3f} <= {MIX_MAX_SCORE_RATIO:g} x "
              f"{before['score']:.3f}); before: {_fmt(before)}; "
              f"after: {_fmt(ff[0])}")
        return _finish_approximation(in_path, out_path, ff[2], "freeform", mode,
                                     fidelity_check, out_scale)

    # best: retained vs simple analytic candidate vs freeform candidate
    simple, why = _simple_candidate(in_path, out_path, inputs, solids)
    if simple is None:
        print(f"recovery: best simple candidate: none ({why})")
    else:
        print(f"recovery: best simple candidate: {_fmt(simple[0])}; "
              f"score {simple[0]['score']:.3f}")
    choices = [("retained", before, solids)]
    if simple is not None and simple[0]["score"] < before["score"] - 1e-6:
        choices.append(("localized", simple[0], simple[2]))
    if ff is not None and ff[0]["score"] < before["score"] - 1e-6:
        choices.append(("freeform", ff[0], ff[2]))
    # lowest score wins; ties keep the earlier entry (retained, then simple)
    pick = min(choices, key=lambda c: c[1]["score"])
    summary = ", ".join(f"{name} {m['score']:.3f}" for name, m, _ in
                        [("retained", before, None)]
                        + ([("simple", simple[0], None)] if simple else [])
                        + ([("freeform", ff[0], None)] if ff else []))
    print(f"recovery: best scores: {summary}; picked {pick[0]}")
    if pick[0] == "retained":
        print(f"recovery: best kept the retained parametric output and exit {code}")
        return code
    return _finish_approximation(in_path, out_path, pick[2], pick[0], mode,
                                 fidelity_check, out_scale)


def apply(mode, in_path, out_path, code, fidelity_check=True, out_scale=1.0):
    """Dispatch the recovery policy."""
    if mode == "simple":
        if code in (EXIT_DECLINED, EXIT_FIDELITY):
            return apply_simple(in_path, out_path, code, fidelity_check, out_scale)
        return code
    if mode in ("mix", "best"):
        if code in (EXIT_DECLINED, EXIT_FIDELITY):
            return apply_mix_best(mode, in_path, out_path, code, fidelity_check,
                                  out_scale)
        return code
    return code
