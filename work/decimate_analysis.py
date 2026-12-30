#!/usr/bin/env python3
"""Estimate decimation potential of existing fixture STLs (planar patches within tol)."""
import glob
import os
from collections import defaultdict

import numpy as np
import trimesh

TOL = 1e-6                          # planarity distance tolerance (mm)
ANGLE = np.sin(np.radians(1.0))     # max normal-cross for "same plane"


def plane_of(v0, v1, v2):
    n = np.cross(v1 - v0, v2 - v0)
    ln = np.linalg.norm(n)
    if ln < 1e-12:
        return None, None
    n = n / ln
    return n, float(np.dot(n, v0))


def analyze(path):
    m = trimesh.load(path)
    if isinstance(m, trimesh.Scene):
        m = m.dump(concatenate=True)
    V = np.asarray(m.vertices, dtype=np.float64)
    F = np.asarray(m.faces, dtype=np.int64)
    nt = len(F)
    v0, v1, v2 = V[F[:, 0]], V[F[:, 1]], V[F[:, 2]]
    normals = np.cross(v1 - v0, v2 - v0)
    ln = np.linalg.norm(normals, axis=1, keepdims=True)
    deg = ln[:, 0] <= 1e-12
    normals = np.where(ln > 0, normals / np.where(ln > 0, ln, 1.0), 0.0)
    offs = np.einsum("ij,ij->i", normals, v0)

    ef = defaultdict(list)
    for fi in range(nt):
        f = F[fi]
        for a, b in ((f[0], f[1]), (f[1], f[2]), (f[2], f[0])):
            ef[(a, b) if a < b else (b, a)].append(fi)

    parent = list(range(nt))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb

    for (a, b), fl in ef.items():
        if len(fl) != 2:
            continue
        i, j = fl
        if deg[i] or deg[j]:
            continue
        if float(np.linalg.norm(np.cross(normals[i], normals[j]))) > ANGLE:
            continue
        va, vb = V[F[i]], V[F[j]]
        da = np.abs(va @ normals[j] - offs[j]).max()
        db = np.abs(vb @ normals[i] - offs[i]).max()
        if da <= TOL and db <= TOL:
            union(i, j)

    groups = defaultdict(list)
    for i in range(nt):
        if not deg[i]:
            groups[find(i)].append(i)

    n_patches = 0
    potential = 0
    patch_sizes = []
    for tris in groups.values():
        tris = np.array(tris)
        f0 = F[tris[0]]
        n0, d0 = plane_of(V[f0[0]], V[f0[1]], V[f0[2]])
        if n0 is None:
            continue
        verts = np.unique(F[tris])
        if np.abs(V[verts] @ n0 - d0).max() > 2 * TOL:
            continue
        n_patches += 1
        patch_sizes.append(len(tris))
        cnt = defaultdict(int)
        for fi in tris:
            f = F[fi]
            for a, b in ((f[0], f[1]), (f[1], f[2]), (f[2], f[0])):
                cnt[(a, b) if a < b else (b, a)] += 1
        boundary = [e for e, c in cnt.items() if c == 1]
        if not boundary:
            continue
        nb = len({x for e in boundary for x in e})
        badj = defaultdict(set)
        for a, b in boundary:
            badj[a].add(b)
            badj[b].add(a)
        seen = set()
        loops = 0
        for v in badj:
            if v in seen:
                continue
            loops += 1
            stack = [v]
            seen.add(v)
            while stack:
                u = stack.pop()
                for w in badj[u]:
                    if w not in seen:
                        seen.add(w)
                        stack.append(w)
        t_min = nb + 2 * (loops - 1) - 2
        t_min = max(t_min, 1)
        pot = len(tris) - t_min
        if pot > 0:
            potential += pot
    return {
        "tris": nt,
        "patches": n_patches,
        "potential": potential,
        "max_patch": max(patch_sizes) if patch_sizes else 0,
        "watertight": bool(m.is_watertight),
        "euler": int(m.euler_number),
    }


root = "/home/dustin/cadrev-planar-decimation/fixtures/stl"
rows = []
for p in sorted(glob.glob(os.path.join(root, "*.stl"))):
    try:
        rows.append((os.path.basename(p), analyze(p)))
    except Exception as e:  # noqa: BLE001
        rows.append((os.path.basename(p), {"error": repr(e)}))

print(f"{'file':46s} {'tris':>7s} {'patches':>7s} {'maxpatch':>8s} {'potential':>9s}  wt  euler")
tot = 0
n_with_pot = 0
for name, r in rows:
    if "error" in r:
        print(f"{name:46s} ERROR {r['error'][:60]}")
        continue
    tot += r["potential"]
    if r["potential"] > 0:
        n_with_pot += 1
    print(f"{name:46s} {r['tris']:7d} {r['patches']:7d} {r['max_patch']:8d} "
          f"{r['potential']:9d}  {int(r['watertight'])}  {r['euler']}")
print(f"\nfixtures with >0 potential: {n_with_pot}/{len(rows)}   "
      f"total potential triangle savings: {tot}")
