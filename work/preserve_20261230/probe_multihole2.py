"""Probe v2: remove FULL grid cells by index -> clean rectangular holes."""
import sys
sys.path.insert(0, '/home/dustin/cadrev-planar-decimation')
import numpy as np
import decimate as D


def grid_plate(n):
    verts, idx = [], {}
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


def cell_tri_indices(n):
    """Map (i,j) cell -> its two triangle indices."""
    m = {}
    k = 0
    for i in range(n):
        for j in range(n):
            m[(i, j)] = (k, k + 1)
            k += 2
    return m


def area3(V, T):
    return float(sum(np.linalg.norm(np.cross(V[b]-V[a], V[c]-V[a]))/2 for a, b, c in T))


n = 8
V, T = grid_plate(n)
cmap = cell_tri_indices(n)
# remove 6 clean 1x1 cell blocks (rectangular holes, grid-aligned boundary)
remove_cells = [(1, 1), (5, 1), (1, 5), (5, 5), (3, 3), (6, 3)]
drop = set()
for (ci, cj) in remove_cells:
    drop.update(cmap[(ci, cj)])
T2 = np.array([t for k, t in enumerate(T) if k not in drop], dtype=np.int64)
print(f'grid {n}x{n}: {len(T)} -> {len(T2)} tris (removed {len(drop)})')

patches = D.group_planar_patches(V, T2)
big = max(patches, key=len)
nrm, d, loops = D.patch_boundary_loops(V, T2[big])
print('boundary loops:', len(loops), ' sizes:', sorted(len(lp) for lp in loops))

a0 = area3(V, T2)
res = D.decimate_mesh(V, T2)
a1 = area3(res.verts, res.tris)
print(f'decimated: {len(T2)} -> {len(res.tris)} tris   area {a0:.9f} -> {a1:.9f}')
print(f'  merged {res.stats["n_merged"]} failed {res.stats["n_merge_failed"]}')