#!/usr/bin/env python3
import os, sys, argparse
from collections import Counter

def report_step(path):
    if not os.path.exists(path):
        raise FileNotFoundError(path)
    if os.path.getsize(path) == 0:
        raise ValueError(f"{path} is empty")
    import cadquery as cq
    from OCP.BRepAdaptor import BRepAdaptor_Surface

    print(f"reading {os.path.getsize(path)/1e6:.1f} MB ...")
    s = cq.importers.importStep(path)
    faces = s.faces().vals()
    edges = s.edges().vals()
    bb = s.val().BoundingBox()

    print(f"faces: {len(faces)}  edges: {len(edges)}")
    print(f"bbox: x[{bb.xmin:.3f},{bb.xmax:.3f}] "
          f"y[{bb.ymin:.3f},{bb.ymax:.3f}] z[{bb.zmin:.3f},{bb.zmax:.3f}]")

    print("\nface types:")
    for t, n in Counter(f.geomType() for f in faces).most_common():
        print(f"  {t:12s} {n}")

    print("\nedge types:")
    for t, n in Counter(e.geomType() for e in edges).most_common():
        print(f"  {t:12s} {n}")

    radii = Counter()
    for f in faces:
        try:
            ad = BRepAdaptor_Surface(f.wrapped)
            if int(ad.GetType()) == 1:
                radii[round(ad.Cylinder().Radius(), 4)] += 1
        except Exception:
            pass
    if radii:
        print(f"\ncylindrical radii ({len(radii)} distinct):")
        for r, n in sorted(radii.items()):
            print(f"  {r:10.4f}  x{n}")
    else:
        print("\nno analytic cylinders found")

if __name__ == '__main__':
    p = argparse.ArgumentParser()
    p.add_argument('file')
    a = p.parse_args()
    report_step(a.file)
