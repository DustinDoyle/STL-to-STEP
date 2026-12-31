"""fidelity._tessellate skips mesher-refused faces that are physically
zero-area (exit-0 work, 2026-12-31).

Spring Winder Top's decimated STEP carried two zero-width "needle" faces
(areas 8.8e-9 and 5.9e-12 mm^2) that no OCCT deflection can triangulate;
before the fix that raised ValueError and failed the fidelity gate even
though the B-Rep solid was valid.  The fix skips a refused face whose area
is <= fidelity.ZERO_AREA_FACE_EPS -- volume, Euler number and closedness
are B-Rep-derived and the deviation sampling is unaffected by a
zero-area hole.  A refused face above the threshold must still raise:
real geometry errors are never masked.

The mesher refusal itself is wire/pcurve-configuration dependent and hard
to reproduce synthetically, so _retessellate_face is patched to refuse
(the observed real behaviour for needles); the area gate, the skip and
the raise all run on real OCP faces.
"""
import os
import sys

import cadquery as cq
import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import fidelity
from OCP.BRepMesh import BRepMesh_IncrementalMesh


def _tiny_face(points):
    """A real planar B-Rep face from a (possibly microscopic) wire."""
    wire = cq.Wire.makePolygon([cq.Vector(*p) for p in points])
    return cq.Face.makeFromWires(wire)


def _meshed_box_face():
    """One face of a real, meshed 20 mm box -- it carries a triangulation,
    so _face_triangulation succeeds for it without any patching."""
    box = cq.Solid.makeBox(20, 20, 20)
    BRepMesh_IncrementalMesh(box.wrapped, 0.1, False, 0.2, False)
    return box.Faces()[0]


class _FakeSolid:
    """Duck-typed stand-in for a cadquery solid: _tessellate only needs
    BoundingBox(), .wrapped and Faces()."""

    def __init__(self, faces):
        self._faces = faces
        self.wrapped = None

    def BoundingBox(self):
        bb = type("BB", (), {})()
        bb.xlen = bb.ylen = bb.zlen = 20.0
        return bb

    def Faces(self):
        return self._faces


class _FakeFace:
    def __init__(self, face):
        self.wrapped = face.wrapped


NEEDLE_A = [(0.0, 0.0, 0.0), (1e-4, 0.0, 0.0), (5e-5, 1.7e-4, 0.0)]
NEEDLE_B = [(0.0, 0.0, 0.0), (1e-5, 0.0, 0.0), (0.0, 2.4e-7, 0.0)]


def test_tessellate_skips_zero_area_faces(monkeypatch, capsys):
    faces = [_FakeFace(_tiny_face(NEEDLE_A)),
             _FakeFace(_tiny_face(NEEDLE_B)),
             _FakeFace(_meshed_box_face())]
    monkeypatch.setattr(fidelity, "_retessellate_face",
                        lambda face, linear: (None, None, None))
    monkeypatch.setattr("OCP.BRepMesh.BRepMesh_IncrementalMesh",
                        lambda *a, **k: None)

    tris = fidelity._tessellate(_FakeSolid(faces))

    out = capsys.readouterr().out
    assert out.count("skipped unmeshable zero-area face") == 2
    # The box face still contributed its triangulation.
    assert tris.shape[0] > 0


def test_tessellate_raises_for_refused_real_face(monkeypatch):
    # A face two orders of magnitude above ZERO_AREA_FACE_EPS: a refusal is
    # a real geometry error and must still raise.
    real = [(0.0, 0.0, 0.0), (2e-3, 0.0, 0.0), (0.0, 2e-3, 0.0)]
    assert fidelity._face_area(_tiny_face(real)) > fidelity.ZERO_AREA_FACE_EPS
    monkeypatch.setattr(fidelity, "_retessellate_face",
                        lambda face, linear: (None, None, None))
    monkeypatch.setattr("OCP.BRepMesh.BRepMesh_IncrementalMesh",
                        lambda *a, **k: None)

    with pytest.raises(ValueError, match="could not tessellate"):
        fidelity._tessellate(_FakeSolid([_FakeFace(_tiny_face(real))]))


def test_needle_areas_below_threshold():
    # The two Spring Winder needle areas (measured 2026-12-31) and the
    # synthetic stand-ins are all below the skip threshold.
    for pts in (NEEDLE_A, NEEDLE_B):
        assert fidelity._face_area(_tiny_face(pts)) <= fidelity.ZERO_AREA_FACE_EPS