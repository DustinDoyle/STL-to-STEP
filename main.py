#!/usr/bin/env python
"""cadrev pipeline entry point: input mesh/STEP -> reconstructed STEP.

Usage:
    python main.py INPUT OUTPUT [reserved flags]

  INPUT   .stl | .step | .stp | .3mf
  OUTPUT  .step path; written on success, removed up front so a declined
          run cannot leave a stale previous output behind

Pipeline:
  .stl/.3mf -> triangle soup -> hinge cylinder segmentation + planes.py
               plane segmentation -> reconstruct.route_main (choose_route:
               additive reconstruct vs subtractive assemble) -> STEP export.
  .step     -> the same segmentation pipeline directly on the B-Rep faces
               (stl_io.load_faces dispatches on extension); analytic STEP
               parts may yield 0 patches -> DECLINED (STATE.md 7 #8).
  .3mf      -> io3mf reads the zip+XML (units scaled to mm, item
               transforms applied, winding kept outward), written as a
               temp binary STL so the whole mesh pipeline runs unchanged.

Exit codes -- one place to change (STATE.md 7):
  0  OK        output STEP written, >= 1 solid
  1  ERROR     crash / unreadable input / pipeline exception
  2  DECLINED  pipeline ran but produced no reconstructable solids
  3  USAGE     bad arguments or unsupported input extension

Reserved flags (accepted, ignored for now -- GUI design-brief
placeholders; real knobs land later):
  --units U   --tolerance T   --schema S

Run from the repo root (or point the GUI's Working dir at it); main.py
puts its own directory on sys.path so imports work from anywhere.
"""

import json
import os
import sys
import tempfile
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_DECLINED = 2
EXIT_USAGE = 3

SUPPORTED_EXT = {".stl", ".step", ".stp", ".3mf"}
RESERVED_FLAGS = ("--units", "--tolerance", "--schema")


def _usage(msg):
    print(f"usage error: {msg}", file=sys.stderr)
    print(__doc__, file=sys.stderr)
    sys.exit(EXIT_USAGE)


def parse_args(argv):
    positional = []
    for i, a in enumerate(argv):
        if a in ("-h", "--help"):
            print(__doc__)
            sys.exit(EXIT_OK)
        if a in RESERVED_FLAGS:
            if i + 1 >= len(argv):
                _usage(f"{a} needs a value")
            continue  # reserved: value accepted, ignored for now
        if a.startswith("-") and a != "-":
            _usage(f"unknown flag {a!r}")
        positional.append(a)
    if len(positional) != 2:
        _usage(f"expected INPUT OUTPUT, got {len(positional)} argument(s)")
    return positional[0], positional[1]


def _count_patches(json_path):
    try:
        with open(json_path) as fh:
            return len(json.load(fh).get("patches", []))
    except (OSError, ValueError):
        return 0


def run(in_path, out_path):
    import hinge
    import planes
    import reconstruct
    import stl_io

    in_path = os.path.abspath(in_path)
    out_path = os.path.abspath(out_path)
    if not os.path.isfile(in_path):
        _usage(f"input not found: {in_path}")
    ext = os.path.splitext(in_path)[1].lower()
    if ext not in SUPPORTED_EXT:
        _usage(f"unsupported input extension {ext!r} "
               f"(supported: {sorted(SUPPORTED_EXT)})")
    # stale-output guard: a declined run must not leave yesterday's STEP
    if os.path.exists(out_path):
        os.remove(out_path)

    with tempfile.TemporaryDirectory(prefix="cadrev_main_") as td:
        work = in_path
        if ext == ".3mf":
            import io3mf
            verts, faces = io3mf.load(in_path)
            if len(faces) == 0:
                print(f"DECLINED: {in_path}: 3MF carries no triangles")
                return EXIT_DECLINED
            work = os.path.join(td, "input.stl")
            stl_io.write_binary_stl(work, verts, faces)
        hinge_json = os.path.join(td, "hinge_patches.json")
        planes_json = os.path.join(td, "plane_patches.json")
        hinge.main(work, json_out=hinge_json)
        planes.main(work, json_out=planes_json)
        n_cyl = _count_patches(hinge_json)
        n_pln = _count_patches(planes_json)
        if n_cyl == 0 and n_pln == 0:
            print(f"DECLINED: {in_path}: no cylindrical or plane patches "
                  "-> nothing to reconstruct")
            return EXIT_DECLINED
        print(f"main: patches cylinders={n_cyl} planes={n_pln} -> route")
        reconstruct.route_main([hinge_json, planes_json], out_path=out_path)

    # verify what landed: >= 1 solid, reportable volume
    import cadquery as cq
    if not os.path.isfile(out_path) or os.path.getsize(out_path) == 0:
        print(f"DECLINED: pipeline wrote no {out_path}")
        return EXIT_DECLINED
    solids = cq.importers.importStep(out_path).solids().vals()
    if not solids:
        os.remove(out_path)
        print(f"DECLINED: {out_path} contains no solids")
        return EXIT_DECLINED
    vol = sum(s.Volume() for s in solids)
    print(f"RESULT: OK exit={EXIT_OK} in={in_path} out={out_path} "
          f"solids={len(solids)} volume={vol:.4f}")
    return EXIT_OK


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    in_path, out_path = parse_args(argv)
    try:
        return run(in_path, out_path)
    except SystemExit:
        raise
    except Exception:
        traceback.print_exc()
        print("ERROR: pipeline failed (see traceback above)", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
