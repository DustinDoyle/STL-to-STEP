"""Probe: grid plate with holes removed -> does decimate retessellate multi-hole?"""
import sys
sys.path.insert(0, '/home/dustin/cadrev-planar-decimation')
import numpy as np
import decimate as D


def grid_plate(n):
    """(n+1)x(n+1) grid of verts in z=0, each cell split into 2 tris. Open mesh."""
    verts = []
    idx = {}
    for i in range(n + 1):
        for j in range(n + 1):
            idx[(i, j)] = len(verts)
            verts.append((float(i), float(j), 0.0))
    tris = []
    for i in range(n):
        for j in range(n):
            a, b = idx[(i, j)], idx[(i + 1, j)]
            c, d = idx[(i + 1, j + 1)], idx[(i, j + 1)]
            tris.append((a, b, c))
            tris.append((a, c, d))
    return np.array(verts), np.array(tris, dtype=np.int64)


def remove_cells(verts, tris, cells):
    """Remove triangles whose cell-centroid falls in any removed cell rect."""
    keep = []
    for t in tris:
        cx = (verts[t[0], 0] + verts[t[1], 0] + verts[t[2], 0]) / 3
        cy = (verts[t[0], 1] + verts[t[1], 1] + verts[t[2], 1]) / 3
        drop = False
        for (x0, x1, y0, y1) in cells:
            if x0 <= cx <= x1 and y0 <= cy <= y1:
                drop = True
                break
        if not drop:
            keep.append(t)
    return np.array(keep, dtype=np.int64)


def area3(V, T):
    return float(sum(np.linalg.norm(np.cross(V[b]-V[a], V[c]-V[a]))/2 for a, b, c in T))


# dense grid, remove 6 small square holes (each ~1x1 cell block)
n = 8
V, T = grid_plate(n)
holes = [(1.5, 2.5, 1.5, 2.5), (5.5, 6.5, 1.5, 2.5),
         (1.5, 2.5, 5.5, 6.5), (5.5, 6.5, 5.5, 6.5),
         (3.5, 4.5, 3.5, 4.5), (3.5, 4.5, 6.0, 7.0)]
T2 = remove_cells(V, T, holes)
print(f'grid {n}x{n}: {len(T)} tris -> {len(T2)} tris after removing {len(holes)} holes')

# how many boundary loops does the single patch have?
patches = D.group_planar_patches(V, T2)
print('patches:', len(patches), ' sizes:', [len(p) for p in patches][:5], '...')
big = max(patches, key=len)
nrm, d, loops = D.patch_boundary_loops(V, T2[big])
print('big patch tris:', len(big), ' boundary loops:', len(loops),
      ' sizes:', sorted(len(lp) for lp in loops))

a0 = area3(V, T2)
res = D.decimate_mesh(V, T2)
a1 = area3(res.verts, res.tris)
print(f'decimated: {len(T2)} -> {len(res.tris)} tris   area {a0:.9f} -> {a1:.9f}')
print(f'  merged {res.stats["n_merged"]} failed {res.stats["n_merge_failed"]}  wt {res.stats["watertight_out"]}')