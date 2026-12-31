"""mesh_hygiene: conservative stray-component removal rules.

Synthetic cases mirroring the Spring Winder Top artifact (work/
SPRING_WINDER_ROOT_CAUSE_20261231.md): an inverted 10-face shell touching
the body along one 4-face edge must be stripped; real separate bodies,
oversized components, and clean single-component meshes must not be.
"""
import os
import sys

import numpy as np
import pytest
import trimesh

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

import mesh_hygiene


def _sphere(radius=10.0, subdiv=4):
    """Big-ish clean body (~5k faces) so small strays stay < 1% of it."""
    return trimesh.creation.icosphere(subdivisions=subdiv, radius=radius)


def _box_at(origin, size=(4.0, 4.0, 4.0)):
    return trimesh.creation.box(extents=size).apply_translation(
        np.asarray(origin, dtype=float) + np.asarray(size) / 2.0)


def _tetra(center, r=1.0):
    """Closed 4-face tetrahedron shell around `center` (outward winding)."""
    v = np.array([[1, 1, 1], [1, -1, -1], [-1, 1, -1], [-1, -1, 1]],
                 dtype=float) * (r / np.sqrt(3.0)) + np.asarray(center, float)
    f = np.array([[0, 1, 2], [0, 3, 1], [0, 2, 3], [1, 3, 2]])
    tm = trimesh.Trimesh(vertices=v, faces=f, process=False)
    if tm.volume < 0:
        f = f[:, ::-1].copy()
    return v, f


def _invert(verts, faces):
    return verts, faces[:, ::-1].copy()


def _combine(parts):
    """Merge (verts, faces) pairs into one (verts, faces) array set."""
    vs, fs, off = [], [], 0
    for v, f in parts:
        vs.append(np.asarray(v, dtype=float))
        fs.append(np.asarray(f, dtype=np.int64) + off)
        off += len(v)
    return np.vstack(vs), np.vstack(fs)


def _tm(verts, faces):
    return trimesh.Trimesh(vertices=verts, faces=faces, process=False)


class TestNoop:
    def test_single_component_untouched(self):
        m = _sphere()
        v, f, report = mesh_hygiene.strip_stray_components(
            np.asarray(m.vertices), np.asarray(m.faces))
        assert report == []
        assert len(f) == len(m.faces)

    def test_two_real_bodies_kept(self):
        body = _sphere()
        small = _box_at((30.0, 0.0, 0.0), (2.0, 2.0, 2.0))
        v, f, report = mesh_hygiene.strip_stray_components(*_combine(
            [(np.asarray(body.vertices), np.asarray(body.faces)),
             (np.asarray(small.vertices), np.asarray(small.faces))]))
        assert report == []
        # watertight positive-volume separate body = real geometry

    def test_empty_mesh(self):
        v, f, report = mesh_hygiene.strip_stray_components(
            np.zeros((0, 3)), np.zeros((0, 3), dtype=np.int64))
        assert report == []
        assert len(f) == 0


class TestStrayRemoval:
    def test_inverted_fin_removed(self):
        body = _sphere()
        fin_v, fin_f = _invert(*_tetra((30.0, 0.0, 0.0), r=1.0))
        verts, faces, report = mesh_hygiene.strip_stray_components(
            *_combine([(np.asarray(body.vertices), np.asarray(body.faces)),
                       (fin_v, fin_f)]))
        assert len(report) == 1
        assert "inverted" in report[0]["reason"]
        assert report[0]["n_faces"] == 4
        kept = _tm(verts, faces)
        assert kept.is_watertight
        assert len(faces) == len(body.faces)  # only the body survives

    def test_open_shell_removed(self):
        body = _sphere()
        v, f = _tetra((30.0, 0.0, 0.0), r=1.0)
        open_v, open_f = v, f[:3]  # drop one face -> non-watertight
        verts, faces, report = mesh_hygiene.strip_stray_components(
            *_combine([(np.asarray(body.vertices), np.asarray(body.faces)),
                       (open_v, open_f)]))
        assert len(report) == 1
        assert "open" in report[0]["reason"]

    def test_zero_volume_sliver_removed(self):
        # A closed combinatorial shell whose 4 vertices are collinear:
        # watertight edge census, but numerically zero volume (a collapsed
        # zero-thickness sliver).
        v = np.array([[30.0, 0.0, 0.0], [31.0, 0.0, 0.0],
                      [32.0, 0.0, 0.0], [33.0, 0.0, 0.0]])
        f = np.array([[0, 1, 2], [0, 3, 1], [0, 2, 3], [1, 3, 2]])
        body = _sphere()
        verts, faces, report = mesh_hygiene.strip_stray_components(
            *_combine([(np.asarray(body.vertices), np.asarray(body.faces)),
                       (v, f)]))
        assert len(report) == 1
        assert "zero" in report[0]["reason"]

    def test_touching_fin_separated_and_removed(self):
        # The Spring Winder Top topology: a stray shell sharing exactly one
        # edge (a 4-face edge) with the body must still split off and be
        # removed, leaving the body watertight.
        body = _sphere(subdiv=4)
        bv = np.asarray(body.vertices, dtype=float)
        bf = np.asarray(body.faces, dtype=np.int64)
        # Take one body edge and build an inverted tetra fin on it.
        i0, i1 = bf[0][0], bf[0][1]
        p0, p1 = bv[i0], bv[i1]
        d = np.array([3.0, 0.0, -3.0])
        fv = np.array([p0, p1, p0 + d, p1 + d])
        ff = np.array([[0, 1, 2], [0, 3, 1], [0, 2, 3], [1, 3, 2]])
        tm = trimesh.Trimesh(vertices=fv, faces=ff, process=False)
        if tm.volume > 0:  # force inverted winding (artifact case)
            ff = ff[:, ::-1].copy()
        verts, faces, report = mesh_hygiene.strip_stray_components(
            *_combine([(bv, bf), (fv, ff)]))
        assert len(report) == 1
        assert "inverted" in report[0]["reason"]
        kept = _tm(verts, faces)
        assert kept.is_watertight
        assert len(faces) == len(bf)


class TestConservatism:
    def test_oversized_component_kept(self):
        # A degenerate (inverted) component that is NOT tiny may be real
        # geometry with a winding problem -- keep it (conservative).
        big_v, big_f = _invert(*_tetra((0.0, 0.0, 0.0), r=10.0))
        # 10-face "body" so the 4-face fin is >= 1% of the mesh
        filler = trimesh.creation.icosphere(subdivisions=0, radius=50.0)
        verts, faces, report = mesh_hygiene.strip_stray_components(
            *_combine([(np.asarray(filler.vertices), np.asarray(filler.faces)),
                       (big_v, big_f)]))
        assert report == []  # 4/24 faces >= 1% -> too big to be a stray

    def test_returned_faces_index_original_verts(self):
        body = _sphere()
        bv = np.asarray(body.vertices, dtype=float)
        bf = np.asarray(body.faces, dtype=np.int64)
        fin_v, fin_f = _invert(*_tetra((30.0, 0.0, 0.0), r=1.0))
        verts, faces, report = mesh_hygiene.strip_stray_components(
            *_combine([(bv, bf), (fin_v, fin_f)]))
        assert len(report) == 1
        assert verts is not None and len(verts) == len(bv) + len(fin_v)
        assert faces.max() < len(bv)  # only body faces survive
        assert len(faces) == len(bf)


class TestLoadStl:
    def test_roundtrip(self, tmp_path):
        import stl_io
        m = _sphere(radius=5.0, subdiv=2)
        path = str(tmp_path / "m.stl")
        stl_io.write_binary_stl(path, np.asarray(m.vertices),
                                np.asarray(m.faces))
        v, f = mesh_hygiene.load_stl(path)
        assert f.shape == (len(m.faces), 3)
        assert len(v) == 3 * len(m.faces)  # unmerged, as stored
        # topology survives: merging reproduces the source mesh
        vm, fm = mesh_hygiene.merge_vertices(v, f)
        tm = trimesh.Trimesh(vertices=vm, faces=fm, process=False)
        assert tm.is_watertight
        assert abs(tm.volume - m.volume) < 1e-6 * abs(m.volume)
