"""Probe: decimate Spring Winder Top/Bottom, measure shape preservation."""
import sys, time
import numpy as np
import trimesh

sys.path.insert(0, "/home/dustin/cadrev-planar-decimation")
import decimate as D

FIX = "/home/dustin/cadrev-planar-decimation/fixtures/stl"

def sliver_count(verts, tris):
    n = 0
    for t in tris:
        if D._sliver_geometry(verts, t) is not None:
            n += 1
    return n

def mesh_stats(verts, tris, label):
    m = trimesh.Trimesh(vertices=verts, faces=tris, process=False)
    print(f"  [{label}] V={len(verts)} F={len(tris)} "
          f"watertight={m.is_watertight} vol={m.volume:.4f}")
    print(f"  [{label}] bbox extents={np.round(m.extents, 4).tolist()}")
    print(f"  [{label}] COM={np.round(m.center_mass, 4).tolist()}")
    return m

for name in ["Spring Winder Top.stl", "Spring Winder Bottom.stl"]:
    print(f"===== {name} =====")
    t0 = time.time()
    m = trimesh.load(f"{FIX}/{name}", force="mesh")
    verts = np.asarray(m.vertices, dtype=np.float64)
    tris = np.asarray(m.faces, dtype=np.int64)
    print(f"loaded: V={len(verts)} F={len(tris)} watertight={m.is_watertight}")
    print(f"slivers before: {sliver_count(verts, tris)}")
    t_load = time.time() - t0

    t0 = time.time()
    try:
        res = D.decimate_mesh(verts, tris, collapse_degenerate=True)
    except D.DecimateInvariantError as exc:
        print(f"DECIMATE INVARIANT ERROR: {exc}")
        continue
    st = res.stats
    t_dec = time.time() - t0
    print(f"decimated in {t_dec:.1f}s (load {t_load:.1f}s):")
    for k in sorted(st):
        print(f"  {k} = {st[k]}")
    mesh_stats(res.verts, res.tris, "decimated")
    print(f"slivers after: {sliver_count(res.verts, res.tris)}")

    # STEP export attempt (Bottom should succeed; Top expected DECLINE)
    out = f"/tmp/opencode/{name.replace(' ', '_').replace('.stl', '.step')}"
    t0 = time.time()
    try:
        import step_export as SE
        step_res = SE.mesh_to_step(res.verts, res.tris, out, tol=D.DEFAULT_TOL)
        report = SE.verify_step(out, solid=step_res.solid)
        print(f"STEP OK in {time.time()-t0:.1f}s: faces={step_res.stats['n_faces']} "
              f"vol={step_res.stats['volume']:.6g} verified="
              f"valid={report['valid']} relvol={report['rel_volume_delta']:.3e}")
    except Exception as exc:
        print(f"STEP EXPORT FAILED ({type(exc).__name__}) in {time.time()-t0:.1f}s: {exc}")
    print()
