#!/usr/bin/env python3
import sys
from collections import Counter

SURF = {0:'PLANE',1:'CYLINDER',2:'CONE',3:'SPHERE',4:'TORUS',5:'BEZIER',
        6:'BSPLINE',7:'REVOLUTION',8:'EXTRUSION',9:'OFFSET',100:'OTHER'}

def static(obj, name, *args):
    for sfx in ("_s", ""):
        fn = getattr(obj, name + sfx, None)
        if fn is not None:
            return fn(*args)
    raise AttributeError(f"no static {name} on {obj}")

def get_bbox(shape):
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib
    b = Bnd_Box()
    static(BRepBndLib, "Add", shape, b)
    return b.Get()

def collect(shape, enum):
    from OCP.TopExp import TopExp_Explorer
    out = []
    exp = TopExp_Explorer(shape, enum)
    while exp.More():
        out.append(exp.Current())
        exp.Next()
    return out

def face_hist(shape):
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopoDS import TopoDS
    c = Counter()
    exp = TopExp_Explorer(shape, TopAbs_FACE)
    while exp.More():
        face = TopoDS.Face_s(exp.Current())
        c[SURF.get(int(BRepAdaptor_Surface(face).GetType()), '?')] += 1
        exp.Next()
    return c

def main(path):
    from OCP.STEPControl import STEPControl_Reader
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.TopAbs import TopAbs_SOLID, TopAbs_SHELL
    from OCP.GProp import GProp_GProps
    from OCP.BRepGProp import BRepGProp

    r = STEPControl_Reader()
    st = r.ReadFile(path)
    print(f"read status: {int(st)} (want {int(IFSelect_RetDone)})")
    print(f"roots for transfer: {r.NbRootsForTransfer()}")
    r.TransferRoots()
    shape = r.OneShape()

    solids = collect(shape, TopAbs_SOLID)
    shells = collect(shape, TopAbs_SHELL)
    print(f"\nsolids: {len(solids)}   shells: {len(shells)}")

    for i, s in enumerate(solids):
        try:
            g = GProp_GProps(); static(BRepGProp, "VolumeProperties", s, g)
            vol = g.Mass()
        except Exception:
            vol = float('nan')
        bb = get_bbox(s)
        ext = (bb[3]-bb[0], bb[4]-bb[1], bb[5]-bb[2])
        print(f"\n--- solid {i} ---")
        print(f"  faces: {sum(face_hist(s).values())}  volume: {vol:.2f}")
        print(f"  extents: {ext[0]:.2f} x {ext[1]:.2f} x {ext[2]:.2f}")
        print(f"  types: {dict(face_hist(s).most_common())}")

if __name__ == '__main__':
    main(sys.argv[1])
