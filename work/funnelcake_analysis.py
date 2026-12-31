#!/usr/bin/env python3
"""Deep-dive: are Funnel_Cake flat faces over-tessellated, or already minimal?
For each file: list the largest planar patches with tri-count, boundary-vertex
count, hole count, and the minimum triangulation those boundaries allow."""
import glob
import os
from collections import defaultdict

import numpy as np
import trimesh

TOL = 1e-6
ANGLE = np.sin(np.radians(1.0))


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
        if (np.abs(va @ normals[j] - offs[j]).max() <= TOL
                and np.abs(vb @ normals[i] - offs[i]).max() <= TOL):
            union(i, j)

    groups = defaultdict(list)
    for i in range(nt):
        if not deg[i]:
            groups[find(i)].append(i)

    patches = []
    planar_tris = 0
    for tris in groups.values():
        tris = np.array(tris)
        f0 = F[tris[0]]
        n0, d0 = plane_of(V[f0[0]], V[f0[1]], V[f0[2]])
        if n0 is None:
            continue
        verts = np.unique(F[tris])
        if np.abs(V[verts] @ n0 - d0).max() > 2 * TOL:
            continue
        planar_tris += len(tris)
        cnt = defaultdict(int)
        for fi in tris:
            f = F[fi]
            for a, b in ((f[0], f[1]), (f[1], f[2]), (f[2], f[0])):
                cnt[(a, b) if a < b else (b, a)] += 1
        boundary = [e for e, c in cnt.items() if c == 1]
        nb = len({x for e in boundary for x in e}) if boundary else 0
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
        t_min = max(nb + 2 * (loops - 1) - 2, 1) if boundary else len(tris)
        patches.append((len(tris), nb, loops, t_min, len(tris) - t_min))

    patches.sort(reverse=True)
    return nt, planar_tris, patches


root = "/home/dustin/cadrev-planar-decimation/fixtures/stl"
for name in sorted(glob.glob(os.path.join(root, "Funnel_Cake_*.stl"))):
    base = os.path.basename(name)
    nt, planar_tris, patches = analyze(name)
    total_pot = sum(p[4] for p in patches)
    print(f"\n=== {base}: {nt} tris total, {planar_tris} on planar patches "
          f"({100*planar_tris/nt:.1f}%), reducible {total_pot} ===")
    print(f"  {'tris':>6s} {'bndV':>6s} {'loops':>5s} {'minTri':>7s} {'save':>6s}")
    for tris, nb, loops, tmin, save in patches[:8]:
        print(f"  {tris:6d} {nb:6d} {loops:5d} {tmin:7d} {save:6d}")
    if len(patches) > 8:
        print(f"  ... {len(patches)-8} more patches (all smaller)")