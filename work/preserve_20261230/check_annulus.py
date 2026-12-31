"""Synthetic flat annulus (one hole) retessellation test.
Outer square [0,4]^2, inner square hole [1,3]^2, in z=0 plane, tiled by
4 trapezoids (8 tris, 8 boundary verts, 0 interior verts).
Expected: retessellate to 8 triangles using only the 8 boundary verts,
area preserved (16 - 4 = 12), t_min = nb + 2*(loops-1) - 2 = 8.
"""
import sys
sys.path.insert(0, '/home/dustin/cadrev-planar-decimation')
import numpy as np
import decimate as D

V = np.array([
    (0, 0, 0), (4, 0, 0), (4, 4, 0), (0, 4, 0),   # 0-3 outer CCW
    (1, 1, 0), (3, 1, 0), (3, 3, 0), (1, 3, 0),   # 4-7 inner hole
], dtype=float)
T = np.array([
    [0, 1, 5], [0, 5, 4],   # bottom
    [1, 2, 6], [1, 6, 5],   # right
    [2, 3, 7], [2, 7, 6],   # top
    [3, 0, 4], [3, 4, 7],   # left
], dtype=np.int64)


def area(tris):
    return sum(float(np.linalg.norm(np.cross(V[b] - V[a], V[c] - V[a]))) / 2
               for a, b, c in tris)


print('annulus input: verts', len(V), 'tris', len(T), 'area', area(T))
res = D.retessellate_patch(V, T, tol=1e-6)
if res is None:
    print('FAIL: retessellate returned None')
else:
    used = np.unique(res)
    print('retessellated: tris', len(res), 'used verts', len(used),
          sorted(used.tolist()))
    print('area in :', round(area(T), 6))
    print('area out:', round(area(res), 6), '(expect 12.0)')
    print('t_min expected = 8 + 2*(1) - 2 = 8')
    # orientation check: all normals should be +z (match patch normal)
    normals = np.cross(V[res[:, 1]] - V[res[:, 0]], V[res[:, 2]] - V[res[:, 0]])
    print('all normals +z:', bool(np.all(normals[:, 2] > 0)))