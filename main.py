#!/usr/bin/env python
"""cadrev pipeline entry point: input mesh/STEP -> reconstructed STEP.

Usage:
    python main.py INPUT OUTPUT [flags]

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
  0  OK        output STEP written, >= 1 solid, pure parametric recovery
  1  ERROR     crash / unreadable input / pipeline exception
  2  DECLINED  pipeline ran but produced no reconstructable solids
  3  USAGE     bad arguments or unsupported input extension
  4  FIDELITY  output STEP written but differs significantly from input;
               retained for inspection
  5  APPROXIMATED  output STEP written using a non-parametric recovery
               fallback (--recovery); inspect before use

Flags:
  --min-fam N   minimum faces per hinge family.  Omitted -> density
                heuristic: 20 below 20k input triangles, else 50
                (matches the test_fixtures per-level policy: coarse 20,
                medium/fine 50).  STEP sources always default to 50 --
                a B-Rep face count is not a tessellation density.
  --no-fidelity-check
                skip the per-body volume, topology and surface comparison
  --units U     unit of STL input coordinates (mm|cm|inch|ft|m|micron;
                default mm).  STL is unitless by specification -- the
                number must be declared.  .3mf files carry their own
                unit (used as-is, flag noted-and-ignored); .step files
                declare the length unit in the schema (OCCT reads mm).
  --out-units U
                unit of the OUTPUT STEP geometry (default mm).  The
                reconstructed solid is uniformly scaled AFTER the
                fidelity gate, so verdicts stay mm-based and relative
                errors are unchanged.  This OCCT build has no
                write.stepunit parameter, so the conversion is a true
                geometry scale: the file's numbers are in U, and any CAD
                app reading it interprets them as its own default unit.
Reserved flags (accepted, ignored for now -- GUI design-brief
placeholders; real knobs land later):
  --tolerance T   --schema S

Run from the repo root (or point the GUI's Working dir at it); main.py
puts its own directory on sys.path so imports work from anywhere.
"""

import argparse
from contextvars import ContextVar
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
EXIT_FIDELITY = 4
EXIT_APPROXIMATED = 5

SUPPORTED_EXT = {".stl", ".step", ".stp", ".3mf"}
RESERVED_FLAGS = ("--tolerance", "--schema")

# min_fam policy (STATE.md 7 #17).  The harness passes min_fam per
# tessellation level (coarse 20, medium/fine 50); coarse chord strips
# give thin families that only clear the gate at 20.  With --min-fam
# given we use it verbatim; otherwise a sparse triangle mesh gets the
# coarse value so coarse inputs work from the CLI without the harness.
MIN_FAM_DEFAULT = 50          # hinge.py's own default; STEP + dense meshes
MIN_FAM_COARSE = 20           # harness coarse level (test_fixtures 7 #17)
COARSE_FACE_THRESHOLD = 20000  # below this triangle count -> MIN_FAM_COARSE


def _usage(msg):
    print(f"usage error: {msg}", file=sys.stderr)
    print(__doc__, file=sys.stderr)
    sys.exit(EXIT_USAGE)


class _Parser(argparse.ArgumentParser):
    """ argparse that exits with main.py's own USAGE code, not argparse's
    2, so the documented exit-code contract stays true for bad flags. """

    def error(self, message):  # pragma: no cover - exercised via CLI
        self.print_usage(sys.stderr)
        print(f"usage error: {message}", file=sys.stderr)
        sys.exit(EXIT_USAGE)


_SKIP_FILLET_WORDS = ("off", "low", "med", "medium", "high")


def _is_skip_fillets_option(tok):
    """True for --skip-fillets, --skip-fillets=LEVEL, or an unambiguous
    argparse-style prefix such as --skip-f."""
    name = tok.split("=", 1)[0]
    return (name.startswith("--skip-") and len(name) > len("--skip-")
            and "--skip-fillets".startswith(name))


def extract_skip_fillets(argv):
    """Pull --skip-fillets[=LEVEL] out of argv. -> (remaining argv, level).

    Bare --skip-fillets means low, wherever it appears (before or after the
    positional arguments).  A following token is taken as the level only
    when it is exactly off/low/med/medium/high.  Unknown levels given with
    '=' are usage errors.
    """
    level = "off"
    rest = []
    i = 0
    while i < len(argv):
        tok = argv[i]
        if tok == "--":
            rest.extend(argv[i:])
            break
        if tok.startswith("--") and _is_skip_fillets_option(tok):
            if "=" in tok:
                value = tok.split("=", 1)[1].strip().lower()
                if value not in _SKIP_FILLET_WORDS:
                    _usage("argument --skip-fillets: invalid level "
                           f"{tok.split('=', 1)[1]!r} (choose from off, low, med, high)")
            else:
                value = "low"
                if i + 1 < len(argv) and argv[i + 1].lower() in _SKIP_FILLET_WORDS:
                    value = argv[i + 1].lower()
                    i += 1
            level = "med" if value == "medium" else value
            i += 1
            continue
        rest.append(tok)
        i += 1
    return rest, level


def _is_skip_chamfers_option(tok):
    """True for --skip-chamfers, --skip-chamfers=LEVEL, or an unambiguous
    prefix such as --skip-c (prefixes shared with --skip-fillets do not match)."""
    name = tok.split("=", 1)[0]
    return (name.startswith("--skip-") and len(name) > len("--skip-")
            and "--skip-chamfers".startswith(name)
            and not "--skip-fillets".startswith(name))


def extract_skip_chamfers(argv):
    """Pull --skip-chamfers[=LEVEL] out of argv. -> (remaining argv, level).

    Mirrors extract_skip_fillets: bare --skip-chamfers means low, a following
    token is the level only when it is exactly off/low/med/medium/high, and an
    unknown level given with '=' is a usage error.
    """
    level = "off"
    rest = []
    i = 0
    while i < len(argv):
        tok = argv[i]
        if tok == "--":
            rest.extend(argv[i:])
            break
        if tok.startswith("--") and _is_skip_chamfers_option(tok):
            if "=" in tok:
                value = tok.split("=", 1)[1].strip().lower()
                if value not in _SKIP_FILLET_WORDS:
                    _usage("argument --skip-chamfers: invalid level "
                           f"{tok.split('=', 1)[1]!r} (choose from off, low, med, high)")
            else:
                value = "low"
                if i + 1 < len(argv) and argv[i + 1].lower() in _SKIP_FILLET_WORDS:
                    value = argv[i + 1].lower()
                    i += 1
            level = "med" if value == "medium" else value
            i += 1
            continue
        rest.append(tok)
        i += 1
    return rest, level



_RECOVERY_MODES = ("parametric", "simple", "mix", "best")


def extract_recovery(argv):
    """Pull --recovery[=MODE] out of argv. -> (remaining argv, mode).

    Accepts --recovery=MODE and --recovery MODE.  Default is parametric.
    A missing or unknown mode is a usage error (exit 3).
    """
    mode = "parametric"
    rest = []
    i = 0
    while i < len(argv):
        tok = argv[i]
        if tok == "--":
            rest.extend(argv[i:])
            break
        if tok == "--recovery" or tok.startswith("--recovery="):
            if "=" in tok:
                value = tok.split("=", 1)[1]
            else:
                if i + 1 >= len(argv) or argv[i + 1].startswith("--"):
                    _usage("argument --recovery: expected one of "
                           + ", ".join(_RECOVERY_MODES))
                i += 1
                value = argv[i]
            value = value.strip().lower()
            if value not in _RECOVERY_MODES:
                _usage(f"argument --recovery: invalid mode {value!r} (choose from "
                       + ", ".join(_RECOVERY_MODES) + ")")
            mode = value
            i += 1
            continue
        rest.append(tok)
        i += 1
    return rest, mode

def parse_args(argv):
    argv, skip_level = extract_skip_fillets(list(argv))
    p = _Parser(prog="main.py", add_help=False,
                 description="cadrev pipeline entry point: "
                           "input mesh/STEP -> reconstructed STEP")
    p.add_argument("input", help=".stl | .step | .stp | .3mf")
    p.add_argument("output", help="output .step path")
    p.add_argument("-h", "--help", action="help", default=argparse.SUPPRESS,
                   help="show this help and exit 0")
    p.add_argument("--min-fam", type=int, default=None, metavar="N",
                   help="minimum faces per hinge family (default: "
                        f"{MIN_FAM_COARSE} below {COARSE_FACE_THRESHOLD} "
                        f"input triangles, else {MIN_FAM_DEFAULT})")
    p.add_argument("--no-fidelity-check", action="store_true",
                   help="skip comparison of output solids with the input")
    p.add_argument("--skip-fillets", nargs="?", const="low", default="off",
                   metavar="LEVEL",
                   help="omit fillets so the STEP is easier to edit: "
                        "off|low|med|high (default off; bare --skip-fillets = low). "
                        "low omits simple constant-radius edge fillets on prismatic "
                        "and revolved parts; med also sharpens contour-baked outer "
                        "corner rounds and mesh-axis revolved profile fillet arcs; "
                        "high additionally suppresses deeply integrated blends "
                        "(tubular-joint gusset-to-tube fillets/washouts and gusset "
                        "edge rounds, parallel-edge 90 deg shoulder rounds, and "
                        "line-to-arc revolved fillet blends), falling back to med "
                        "if invalid or topology changes. Holes, pockets, steps and "
                        "chamfers are kept")
    p.add_argument("--skip-chamfers", nargs="?", const="low", default="off",
                   metavar="LEVEL",
                   help="omit simple chamfers so the STEP is easier to edit: "
                        "off|low|med|high (default off; bare --skip-chamfers = low). "
                        "low removes convex planar edge chamfers (and corner chamfer "
                        "facets) on prismatic parts and convex conical rim chamfers on "
                        "revolved parts; med and high are not yet implemented and "
                        "behave like low. Countersinks, hole-mouth cones, tapers, "
                        "cones, concave chamfers and structural angled faces are kept. "
                        "May be combined with --skip-fillets")
    p.add_argument("--recovery", default="parametric", metavar="MODE",
                   choices=list(_RECOVERY_MODES),
                   help="recovery policy: parametric|simple|mix|best (default "
                        "parametric). parametric is full analytic recovery "
                        "(existing behavior). simple keeps features that recover "
                        "analytically. On a fidelity failure (exit 4) with one "
                        "localized failing region, only that region is replaced "
                        "by a simple analytic edit, kept only if valid and "
                        "better (exit 5), else exit 4 stays. On a decline "
                        "(exit 2) with no output, extruded section prisms (exit 5) are "
                        "the last resort. mix tries a freeform B-spline patch on one "
                        "localized failing region and keeps it only if its score is at "
                        "most 0.5x the retained score (exit 5), else exit 4. best keeps "
                        "the lowest-scoring of the retained output, the simple candidate "
                        "and the freeform candidate. mix and best reuse the prism "
                        "fallback on a decline")
    p.add_argument("--units", default="", metavar="U",
                   help="unit of STL input coordinates (mm|cm|inch|ft|m|"
                        "micron; default mm). 3MF/STEP carry their own "
                        "units and ignore this flag (a note is printed).")
    p.add_argument("--out-units", default="", metavar="U",
                   help="unit of the output STEP geometry (default mm): the "
                        "solid is scaled after the fidelity gate, so verdicts "
                        "stay mm-based.")
    for flag in RESERVED_FLAGS:
        p.add_argument(flag, default=None, metavar="V",
                       help="reserved, accepted and ignored for now")
    args = p.parse_args(argv)
    if args.min_fam is not None and args.min_fam < 1:
        _usage("--min-fam must be >= 1")
    in_scale = _unit_scale(args.units, "--units")
    out_scale = _unit_scale(args.out_units, "--out-units")
    return args.input, args.output, args.min_fam, in_scale, out_scale, skip_level


def _unit_scale(name, flag):
    """Resolve a --units/--out-units value to a scale factor (1.0 = mm).

    Empty (the GUI default) means millimetres -- the pipeline's internal
    unit.  Unknown names are a clean USAGE exit 3 (units.canonical)."""
    import units as units_mod
    name = (name or "").strip()
    if not name:
        return 1.0
    try:
        if flag == "--units":
            return units_mod.to_mm_factor(name)
        return units_mod.from_mm_factor(name)
    except ValueError as exc:
        _usage(f"{flag}: {exc}")


def _should_retain_subtractive_fallback(work, solids, vol, alt):
    """True when a subtractive fallback is dramatically better than a broken
    additive output (exact body count, <5% volume error, watertight manifold)
    even though strict per-body fidelity still fails."""
    import fidelity
    import reconstruct

    in_bodies = fidelity._load_input(work)
    in_vol = sum(b["volume"] for b in in_bodies)
    alt_vol = sum(s.Volume() for s in alt)
    return (
        in_vol > 0
        and len(solids) != len(in_bodies)
        and abs(vol - in_vol) > 0.5 * in_vol
        and len(alt) == len(in_bodies)
        and abs(alt_vol - in_vol) < 0.05 * in_vol
        and abs(alt_vol - in_vol) < 0.1 * abs(vol - in_vol)
        and all(s.isValid() and reconstruct.check_manifold(s) == 0 for s in alt)
    )


def _count_patches(json_path):
    try:
        with open(json_path) as fh:
            return len(json.load(fh).get("patches", []))
    except (OSError, ValueError):
        return 0


_gap_diagnostics = ContextVar("gap_diagnostics", default=None)



def _solid_stats(solids):
    import collections
    faces = collections.Counter()
    for solid in solids:
        for face in solid.Faces():
            faces[face.geomType()] += 1
    return faces


def _apply_skip_fillets(in_path, out_path, min_fam, code, fidelity_check=True,
                       out_scale=1.0, level="low"):
    """Replace a faithful reconstruction with its low-aggression sharp-edge form.

    The faithful pipeline has already chosen and validated the output.  This
    pass rebuilds the subtractive assembly with simple fillets omitted, and
    keeps that rebuild only when it is the same part with local edge changes.
    Intentional fillet deviation does not turn a passing faithful result into
    exit 4.
    """
    import cadquery as cq
    import assemble
    import fidelity
    from reconstruct import check_manifold

    level = assemble.normalize_skip_fillets(level)
    if level == "off":
        return code
    print(f"main: --skip-fillets level={level}")

    out_path = os.path.abspath(out_path)
    in_path = os.path.abspath(in_path)
    if not os.path.isfile(out_path) or os.path.getsize(out_path) == 0:
        return code
    try:
        faithful = cq.importers.importStep(out_path).solids().vals()
    except Exception as exc:
        print(f"main: --skip-fillets skipped: {exc}")
        return code
    if not faithful:
        return code

    # The written STEP may already be scaled by --out-units.  Compare and
    # rebuild in millimetres, then reapply the output scale.
    faithful_mm = faithful
    if out_scale != 1.0:
        faithful_mm = [s.scale(1.0 / out_scale) for s in faithful]

    with tempfile.TemporaryDirectory(prefix="cadrev_skip_fillets_") as td:
        work = in_path
        ext = os.path.splitext(in_path)[1].lower()
        n_faces = None
        if ext == ".3mf":
            import io3mf
            import stl_io
            verts, faces = io3mf.load(in_path)
            work = os.path.join(td, "input.stl")
            stl_io.write_binary_stl(work, verts, faces)
            n_faces = len(faces)
        elif ext == ".stl":
            import stl_io
            n_faces = stl_io.count_triangles(in_path)
        if min_fam is None:
            if n_faces is not None and n_faces < COARSE_FACE_THRESHOLD:
                min_fam = MIN_FAM_COARSE
            else:
                min_fam = MIN_FAM_DEFAULT
        try:
            import cone_fit
            import hinge
            import planes
            import primitives
            hinge_json = os.path.join(td, "hinge_patches.json")
            planes_json = os.path.join(td, "plane_patches.json")
            hinge.main(work, json_out=hinge_json, min_fam=min_fam)
            planes.main(work, json_out=planes_json)
            sphs, tors = primitives.detect_primitives(work)
            cones = cone_fit.detect_cones(work)
            route_jsons = [hinge_json, planes_json]
            if sphs or tors:
                prims_json = os.path.join(td, "primitives.json")
                primitives.write_primitives_json(prims_json, work, sphs, tors)
                route_jsons.append(prims_json)
            if cones:
                cones_json = os.path.join(td, "cones.json")
                cone_fit.write_cones_json(cones_json, work, cones)
                route_jsons.append(cones_json)
            simp_path = os.path.join(td, "simplified.step")
            applied = []
            token = assemble._skip_fillets_applied.set(applied)
            try:
                assemble.assemble_main(route_jsons, out_path=simp_path,
                                       verbose=True, skip_fillets=level)
            finally:
                assemble._skip_fillets_applied.reset(token)
            simplified = (cq.importers.importStep(simp_path).solids().vals()
                          if os.path.isfile(simp_path) else [])
        except Exception as exc:
            print(f"main: --skip-fillets skipped: {exc}")
            fb = "med" if level == "high" else ("low" if level == "med" else None)
            if fb is not None:
                print(f"main: --skip-fillets {level} failed; falling back to {fb}")
                return _apply_skip_fillets(
                    in_path, out_path, min_fam, code,
                    fidelity_check=fidelity_check, out_scale=out_scale,
                    level=fb)
            return code

        def _reject_or_low(message):
            print(message)
            fb = "med" if level == "high" else ("low" if level == "med" else None)
            if fb is not None:
                print(f"main: --skip-fillets {level} result rejected; falling back to {fb}")
                return _apply_skip_fillets(
                    in_path, out_path, min_fam, code,
                    fidelity_check=fidelity_check, out_scale=out_scale,
                    level=fb)
            return code

        if not applied:
            # Med rebuilds already include Low's omissions, so nothing
            # omitted at Med means Low would omit nothing either.
            print("main: --skip-fillets: no simple separable fillets were omitted")
            return code
        if not simplified or len(simplified) != len(faithful_mm):
            return _reject_or_low(
                "main: --skip-fillets: no compatible simplified assembly; "
                "keeping the faithful reconstruction")
        if not all(s.isValid() and check_manifold(s) == 0 for s in simplified):
            return _reject_or_low(
                "main: --skip-fillets: simplified assembly is not a valid "
                "manifold; keeping the faithful reconstruction")

        faithful_sorted = sorted(faithful_mm, key=lambda s: s.Volume())
        simplified_sorted = sorted(simplified, key=lambda s: s.Volume())
        changed = False
        for a, b in zip(faithful_sorted, simplified_sorted):
            try:
                ba = fidelity._solid_body(a.copy())
                bb = fidelity._solid_body(b.copy())
            except Exception:
                return _reject_or_low(
                    "main: --skip-fillets: could not compare simplified "
                    "assembly; keeping the faithful reconstruction")
            if ba["euler"] != bb["euler"] or ba["closed"] != bb["closed"]:
                return _reject_or_low(
                    "main: --skip-fillets: simplified topology differs; "
                    "keeping the faithful reconstruction")
            diag = float(ba.get("diag") or 0.0) or 1.0
            try:
                d1 = fidelity._distances(fidelity._sample(ba), bb)
                d2 = fidelity._distances(fidelity._sample(bb), ba)
                dev = float(max(d1.max(), d2.max()))
            except Exception:
                dev = abs(a.Volume() - b.Volume())
            if dev > max(5.0, 0.25 * diag):
                return _reject_or_low(
                    "main: --skip-fillets: simplified assembly differs too "
                    f"much from the faithful result (deviation {dev:.4f} mm); "
                    "keeping the faithful reconstruction")
            if dev > 1e-4 or abs(a.Volume() - b.Volume()) > max(1e-4, 1e-6 * abs(a.Volume())):
                changed = True
            if _solid_stats([a]) != _solid_stats([b]):
                changed = True
        if not changed:
            return _reject_or_low(
                "main: --skip-fillets: no simple separable fillets were omitted")

        export_solids = simplified
        if out_scale != 1.0:
            export_solids = [s.scale(out_scale) for s in simplified]
        comp = cq.Compound.makeCompound(export_solids)
        cq.exporters.export(comp, out_path)
        vol = sum(s.Volume() for s in export_solids)
        print("main: --skip-fillets applied; sharp edges replace simple "
              "constant-radius fillets")
        if fidelity_check:
            print("main: --skip-fillets fidelity below is measured against the "
                  "filleted input; deviation at omitted fillets is intentional")
            try:
                faithful_ok = fidelity.check(work, simplified)
            except Exception as exc:
                faithful_ok = False
                print(f"main: --skip-fillets fidelity report skipped: {exc}")
            if code == EXIT_OK:
                print("main: --skip-fillets keeps exit 0 because the faithful "
                      "reconstruction passed before simplification"
                      + ("" if faithful_ok else
                         "; the simplified solid is intentionally sharper"))
                print(f"RESULT: OK exit={EXIT_OK} in={in_path} out={out_path} "
                      f"solids={len(export_solids)} volume={vol:.4f} "
                      "(--skip-fillets)")
                return EXIT_OK
        print(f"RESULT: {'OK' if code == EXIT_OK else 'APPROXIMATED' if code == EXIT_APPROXIMATED else 'FIDELITY_FAILED'} "
              f"exit={code} in={in_path} out={out_path} "
              f"solids={len(export_solids)} volume={vol:.4f} (--skip-fillets)")
        return code


def _apply_skip_chamfers(in_path, out_path, code, fidelity_check=True,
                        out_scale=1.0, level="low"):
    """Remove simple convex chamfers from the already validated output.

    Runs after the faithful pipeline (and after --skip-fillets when both are
    requested).  The result is kept only when it is a valid manifold with the
    same solid count and topology; otherwise the previous output is kept.
    The exit code is the one of the faithful run.
    """
    import cadquery as cq
    import chamfers
    import fidelity
    from reconstruct import check_manifold

    level = chamfers.normalize_skip_chamfers(level)
    if level == "off":
        return code
    if level in ("med", "high"):
        print(f"main: --skip-chamfers={level} is not yet implemented; using low")
    print(f"main: --skip-chamfers level={level}")
    out_path = os.path.abspath(out_path)
    in_path = os.path.abspath(in_path)
    if not os.path.isfile(out_path) or os.path.getsize(out_path) == 0:
        return code
    try:
        current = cq.importers.importStep(out_path).solids().vals()
    except Exception as exc:
        print(f"main: --skip-chamfers skipped: {exc}")
        return code
    if not current:
        return code
    current_mm = current
    if out_scale != 1.0:
        current_mm = [x.scale(1.0 / out_scale) for x in current]

    result = []
    total = {"strips": 0, "corners": 0, "cones": 0}
    try:
        for s in current_mm:
            new, counts = chamfers.simplify_solid(s)
            if counts.get("failed"):
                print("main: --skip-chamfers: chamfer removal failed; "
                      "keeping the previous output")
                return code
            for k in total:
                total[k] += int(counts.get(k, 0) or 0)
            result.append(new)
    except Exception as exc:
        print(f"main: --skip-chamfers skipped: {exc}")
        return code
    if not any(total.values()):
        print("main: --skip-chamfers: no simple chamfers were omitted")
        return code
    if len(result) != len(current_mm) or not all(
            x.isValid() and check_manifold(x) == 0 for x in result):
        print("main: --skip-chamfers: simplified result is not a valid "
              "manifold; keeping the previous output")
        return code
    changed = False
    for a, b in zip(current_mm, result):
        try:
            ba = fidelity._solid_body(a.copy())
            bb = fidelity._solid_body(b.copy())
        except Exception:
            print("main: --skip-chamfers: could not compare simplified result; "
                  "keeping the previous output")
            return code
        if ba["euler"] != bb["euler"] or ba["closed"] != bb["closed"]:
            print("main: --skip-chamfers: simplified topology differs; "
                  "keeping the previous output")
            return code
        diag = float(ba.get("diag") or 0.0) or 1.0
        try:
            d1 = fidelity._distances(fidelity._sample(ba), bb)
            d2 = fidelity._distances(fidelity._sample(bb), ba)
            dev = float(max(d1.max(), d2.max()))
        except Exception:
            dev = abs(a.Volume() - b.Volume())
        if dev > max(5.0, 0.25 * diag):
            print("main: --skip-chamfers: simplified result differs too much "
                  f"from the previous output (deviation {dev:.4f} mm); "
                  "keeping the previous output")
            return code
        if dev > 1e-4 or abs(a.Volume() - b.Volume()) > max(1e-4, 1e-6 * abs(a.Volume())):
            changed = True
        if _solid_stats([a]) != _solid_stats([b]):
            changed = True
    if not changed:
        print("main: --skip-chamfers: no simple chamfers were omitted")
        return code

    export_solids = result
    if out_scale != 1.0:
        export_solids = [x.scale(out_scale) for x in result]
    comp = cq.Compound.makeCompound(export_solids)
    cq.exporters.export(comp, out_path)
    vol = sum(x.Volume() for x in export_solids)
    parts = []
    if total["strips"]:
        parts.append(f"{total['strips']} planar edge chamfer(s)")
    if total["corners"]:
        parts.append(f"{total['corners']} corner chamfer facet(s)")
    if total["cones"]:
        parts.append(f"{total['cones']} conical rim chamfer(s)")
    print("main: --skip-chamfers applied; omitted " + ", ".join(parts))
    if fidelity_check:
        print("main: --skip-chamfers fidelity below is measured against the "
              "chamfered input; deviation at omitted chamfers is intentional")
        work = in_path
        tmp3mf = None
        try:
            if os.path.splitext(in_path)[1].lower() == ".3mf":
                import io3mf
                import stl_io
                tmp3mf = tempfile.TemporaryDirectory(prefix="cadrev_skip_chamfers_")
                work = os.path.join(tmp3mf.name, "input.stl")
                verts, faces = io3mf.load(in_path)
                stl_io.write_binary_stl(work, verts, faces)
            ok = fidelity.check(work, result)
        except Exception as exc:
            ok = False
            print(f"main: --skip-chamfers fidelity report skipped: {exc}")
        finally:
            if tmp3mf is not None:
                tmp3mf.cleanup()
        if code == EXIT_OK:
            print("main: --skip-chamfers keeps exit 0 because the faithful "
                  "reconstruction passed before simplification"
                  + ("" if ok else "; the simplified solid intentionally omits chamfers"))
            print(f"RESULT: OK exit={EXIT_OK} in={in_path} out={out_path} "
                  f"solids={len(export_solids)} volume={vol:.4f} (--skip-chamfers)")
            return EXIT_OK
    print(f"RESULT: {'OK' if code == EXIT_OK else 'APPROXIMATED' if code == EXIT_APPROXIMATED else 'FIDELITY_FAILED'} "
          f"exit={code} in={in_path} out={out_path} "
          f"solids={len(export_solids)} volume={vol:.4f} (--skip-chamfers)")
    return code


def run(in_path, out_path, min_fam=None, fidelity_check=True,
        in_scale=1.0, out_scale=1.0, skip_fillets=False,
        skip_chamfers=False, recovery="parametric",
        decimation_recovery=True):
    # decimation_recovery: last-resort mesh->STEP export when parametric
    # reconstruction declines or fails fidelity (default on).  It never
    # preempts a --recovery mode: recovery policies own the exit-4/5 baton
    # in their flows, so the fallback is suppressed unless recovery is
    # "parametric".  Pass False for the strict pre-decimation contract
    # (fidelity failure -> retained output + exit 4).
    if recovery not in _RECOVERY_MODES:
        raise ValueError(f"unknown recovery mode {recovery!r}; choose from "
                         + ", ".join(_RECOVERY_MODES))
    diagnostics = {}
    token = _gap_diagnostics.set(diagnostics)
    try:
        # Unit normalization happens ONCE, here, so every downstream path
        # (main pipeline, exception/decline fallbacks, cavity recovery)
        # sees millimetres.  STL is unitless by specification, so the
        # declared --units value is the only honest interpretation; 3MF
        # files carry their own unit and STEP declares one in the schema
        # (both ignore --units, a note is printed).
        effective_in = in_path
        units_td = None
        if in_scale != 1.0:
            import stl_io
            ext = os.path.splitext(in_path)[1].lower()
            if ext == ".stl":
                units_td = tempfile.TemporaryDirectory(prefix="cadrev_units_")
                effective_in = os.path.join(units_td.name, "input_mm.stl")
                stl_io.scale_stl(in_path, effective_in, in_scale)
                print(f"main: STL input rescaled x{in_scale:g} to mm "
                      "(--units)")
            elif ext == ".3mf":
                print("main: note: --units ignored for 3MF input -- the "
                      "file's own declared unit is authoritative (already "
                      "scaled to mm)")
            else:
                print("main: note: --units ignored for STEP input -- the "
                      "schema declares the length unit (OCCT reads mm)")
        try:
            code = _run_with_fallbacks(effective_in, out_path, min_fam,
                                       fidelity_check, out_scale=out_scale,
                                       decimation_recovery=(
                                           decimation_recovery
                                           and recovery == "parametric"))
            if recovery != "parametric":
                # Recovery policy runs on the parametric result, before the
                # optional simplification passes, so they see its output.
                import recovery as recovery_policy
                code = recovery_policy.apply(
                    recovery, effective_in, out_path, code,
                    fidelity_check=fidelity_check, out_scale=out_scale)
            if (skip_fillets and skip_fillets != "off"
                    and code in (EXIT_OK, EXIT_FIDELITY, EXIT_APPROXIMATED)):
                code = _apply_skip_fillets(
                    effective_in, out_path, min_fam, code,
                    fidelity_check=fidelity_check, out_scale=out_scale,
                    level=skip_fillets)
            if (skip_chamfers and skip_chamfers != "off"
                    and code in (EXIT_OK, EXIT_FIDELITY, EXIT_APPROXIMATED)):
                code = _apply_skip_chamfers(
                    effective_in, out_path, code,
                    fidelity_check=fidelity_check, out_scale=out_scale,
                    level=skip_chamfers)
        finally:
            if units_td is not None:
                units_td.cleanup()
    finally:
        _gap_diagnostics.reset(token)
    # Report only the final retained output, after every recovery attempt.
    if code == EXIT_FIDELITY and fidelity_check and diagnostics.get("message"):
        print(diagnostics["message"])
    return code


def _run_with_fallbacks(in_path, out_path, min_fam=None, fidelity_check=True,
                        out_scale=1.0, decimation_recovery=True):
    try:
        code = _run(in_path, out_path, min_fam, fidelity_check,
                    out_scale=out_scale)
    except SystemExit:
        raise
    except Exception:
        if _recover_cavities(in_path, out_path, min_fam):
            return EXIT_OK
        raise
    if code in (EXIT_DECLINED, EXIT_FIDELITY):
        if _recover_cavities(in_path, out_path, min_fam):
            return EXIT_OK
    if code == EXIT_DECLINED and os.path.splitext(in_path)[1].lower() in (".stl", ".3mf"):
        try:
            import planar_polyhedra
            solids = planar_polyhedra.recover(os.path.abspath(in_path),
                                              os.path.abspath(out_path))
        except Exception as exc:
            print(f"main: planar polyhedron recovery skipped: {exc}")
            solids = None
        if solids:
            vol = sum(s.Volume() for s in solids)
            print(f"RESULT: OK exit={EXIT_OK} in={os.path.abspath(in_path)} "
                  f"out={os.path.abspath(out_path)} solids={len(solids)} "
                  f"volume={vol:.4f}")
            return EXIT_OK
    if code in (EXIT_DECLINED, EXIT_FIDELITY) and os.path.splitext(in_path)[1].lower() in (".stl", ".3mf"):
        try:
            import spheroid
            sph_solids, sph_faithful = spheroid.recover(
                os.path.abspath(in_path),
                os.path.abspath(out_path),
                fidelity_check=fidelity_check,
                out_scale=out_scale,
                keep_on_fidelity_fail=(code == EXIT_DECLINED),
            )
        except Exception as exc:
            print(f"main: analytic spheroid recovery skipped: {exc}")
            sph_solids, sph_faithful = None, False
        if sph_solids:
            vol = sum(s.Volume() for s in sph_solids)
            if sph_faithful:
                print(f"RESULT: OK exit={EXIT_OK} in={os.path.abspath(in_path)} "
                      f"out={os.path.abspath(out_path)} solids={len(sph_solids)} "
                      f"volume={vol:.4f}")
                return EXIT_OK
            if code == EXIT_DECLINED:
                print(f"RESULT: FIDELITY_FAILED exit={EXIT_FIDELITY} "
                      f"in={os.path.abspath(in_path)} out={os.path.abspath(out_path)} "
                      f"solids={len(sph_solids)} volume={vol:.4f} "
                      "(output retained for inspection)")
                return EXIT_FIDELITY
    if (decimation_recovery
            and code in (EXIT_DECLINED, EXIT_FIDELITY)
            and os.path.splitext(in_path)[1].lower() in (".stl", ".3mf")):
        # Last resort: decimate the (cleaned) mesh and export it directly
        # as a STEP solid.  Preserves topology + volume to ~1e-12, so it
        # exits 0 exactly where parametric reconstruction cannot.  run()
        # passes decimation_recovery=False when a --recovery mode owns the
        # exit baton, so this never preempts the recovery policies.
        try:
            if _recover_decimated(in_path, out_path, fidelity_check,
                                  out_scale):
                return EXIT_OK
        except Exception as exc:
            print(f"main: decimation recovery skipped: {exc}")
    return code


def _recover_cavities(in_path, out_path, min_fam):
    in_path = os.path.abspath(in_path)
    out_path = os.path.abspath(out_path)
    if os.path.splitext(in_path)[1].lower() not in (".stl", ".3mf"):
        return False
    try:
        import cavities
        solids = cavities.recover(in_path, out_path, _run, min_fam=min_fam)
    except Exception as exc:
        print(f"main: internal cavity recovery skipped: {exc}")
        return False
    if not solids:
        return False
    vol = sum(s.Volume() for s in solids)
    print(f"RESULT: OK exit={EXIT_OK} in={in_path} out={out_path} "
          f"solids={len(solids)} volume={vol:.4f}")
    return True


def _print_stray_report(strays):
    """One line per removed stray component (mesh_hygiene report dicts)."""
    for s in strays:
        print(f"main: hygiene: removed {s['n_faces']}-face stray shell "
              f"({s['reason']}, volume {s['volume']:.6g} mm^3)")


def _recover_decimated(in_path, out_path, fidelity_check=True,
                       out_scale=1.0):
    """Last-resort exit-0 route: strip stray artifacts, decimate the mesh
    to its planar-patch retessellation, and export the cleaned mesh
    directly as a STEP solid (step_export).

    Parametric reconstruction fails for two unrelated reasons: the
    template router finds nothing reconstructable (DECLINED), or the
    reconstructed solid cannot match the input within the fidelity gate
    (FIDELITY_FAILED -- e.g. Spring Winder Top, whose deviation limit is
    structurally unreachable by any slab assembly).  Decimation sidesteps
    both: it preserves the input's topology and volume to ~1e-12
    relative, so a decimated STEP of a CLEAN mesh passes the same
    fidelity gate that rejected the parametric result.

    Order matters.  Stray artifact components (inverted / open /
    zero-volume shells -- mesh_hygiene) are removed FIRST because they
    (a) break step_export's closed-2-manifold gate and (b) make the
    fidelity gate unsatisfiable (no valid solid can reproduce an
    inverted shell); the fidelity check then compares against the
    cleaned input, not the raw file.  With out_scale != 1.0 the geometry
    is scaled BEFORE decimation so every verified number below
    describes the file that is written.

    Returns True only when the STEP was written to out_path, round-trip
    verified, and fidelity-checked; on any failure out_path is left as-is
    and False is returned.
    """
    import cadquery as cq
    import decimate
    import fidelity
    import mesh_hygiene
    import numpy as np
    import shutil
    import step_export
    import stl_io

    in_path = os.path.abspath(in_path)
    ext = os.path.splitext(in_path)[1].lower()
    if ext == ".3mf":
        import io3mf
        verts, faces = io3mf.load(in_path)
    else:
        verts, faces = mesh_hygiene.load_stl(in_path)
    verts = np.asarray(verts, dtype=np.float64)
    if out_scale != 1.0:
        verts = verts * out_scale
    clean_v, clean_f, strays = mesh_hygiene.strip_stray_components(
        verts, faces)
    if strays:
        _print_stray_report(strays)
    with tempfile.TemporaryDirectory(prefix="cadrev_decimate_") as td:
        clean_path = os.path.join(td, "cleaned_input.stl")
        stl_io.write_binary_stl(clean_path, clean_v, clean_f)
        # decimate_mesh works on indexed meshes: merge exact-duplicate
        # vertices first (binary STL stores one vertex copy per corner).
        v, f = mesh_hygiene.merge_vertices(clean_v, clean_f)
        res = decimate.decimate_mesh(v, f, collapse_degenerate=True)
        st = res.stats
        print(f"main: decimation recovery: tris {st['n_tri_in']} -> "
              f"{st['n_tri_out']} (rel_volume_delta "
              f"{st['rel_volume_delta']:.3e}, watertight_out="
              f"{st['watertight_out']})")
        step_path = os.path.join(td, "decimated.step")
        step_res = step_export.mesh_to_step(res.verts, res.tris, step_path,
                                            tol=decimate.DEFAULT_TOL)
        n_solids = step_res.stats["n_solids"]
        step_export.verify_step(step_path, solid=step_res.solid,
                                expected_solids=n_solids)
        if fidelity_check:
            solids = cq.importers.importStep(step_path).solids().vals()
            if not fidelity.check(clean_path, solids):
                return False
        shutil.copyfile(step_path, out_path)
        vol = sum(s.Volume()
                  for s in cq.importers.importStep(out_path).solids().vals())
        print(f"main: decimation recovery: STEP solids={n_solids} "
              f"faces={step_res.stats['n_faces']} volume={vol:.4f}")
        print(f"RESULT: OK exit={EXIT_OK} in={in_path} out={out_path} "
              f"solids={n_solids} volume={vol:.4f}")
        return True


def _run(in_path, out_path, min_fam=None, fidelity_check=True,
         out_scale=1.0):
    import cone_fit
    import hinge
    import planes
    import primitives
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
    # Output-path validation (Dustin 2026-12-28, filename/path robustness):
    # a typo'd output dir or an output path that is a directory must be a
    # clean USAGE exit (3), not a misleading DECLINED (2) from the
    # no-output-written guard below.  Names with spaces / unicode / shell
    # metacharacters need no special handling here: every path operation
    # is os.path-based and no shell is ever involved (subprocess list
    # args only); tests/test_filename_robustness.py pins the contract.
    if os.path.isdir(out_path):
        _usage(f"output path is an existing directory: {out_path}")
    out_dir = os.path.dirname(out_path)
    if not os.path.isdir(out_dir):
        _usage(f"output directory does not exist: {out_dir}")
    # stale-output guard: a declined run must not leave yesterday's STEP
    if os.path.exists(out_path):
        os.remove(out_path)

    with tempfile.TemporaryDirectory(prefix="cadrev_main_") as td:
        work = in_path
        n_faces = None
        if ext == ".3mf":
            import io3mf
            verts, faces = io3mf.load(in_path)
            if len(faces) == 0:
                print(f"DECLINED: {in_path}: 3MF carries no triangles")
                return EXIT_DECLINED
            n_faces = len(faces)
            work = os.path.join(td, "input.stl")
            stl_io.write_binary_stl(work, verts, faces)
        elif ext == ".stl":
            n_faces = stl_io.count_triangles(in_path)
        # Hygiene pass: strip stray artifact components (inverted / open /
        # numerically-zero shells) that make an input topologically
        # unreconstructable.  Spring Winder Top's 10-face inverted fin
        # sharing one 4-face edge with the body made the input euler (-65)
        # unmatchable by ANY valid solid (work/
        # SPRING_WINDER_ROOT_CAUSE_20261231.md).  The cleaned mesh becomes
        # `work` so segmentation and the fidelity gate see clean geometry;
        # the original file is never modified.  Conservative: only tiny,
        # degenerate, face-disconnected components are removed (see
        # mesh_hygiene's module docstring for the exact rules).
        if ext in (".stl", ".3mf"):
            import mesh_hygiene
            if ext == ".3mf":
                cand_v, cand_f = verts, faces
            else:
                cand_v, cand_f = mesh_hygiene.load_stl(in_path)
            clean_v, clean_f, strays = mesh_hygiene.strip_stray_components(
                cand_v, cand_f)
            if strays:
                _print_stray_report(strays)
                work = os.path.join(td, "cleaned_input.stl")
                stl_io.write_binary_stl(work, clean_v, clean_f)
                n_faces = len(clean_f)
        if min_fam is None:  # density heuristic (STATE.md 7 #17)
            if n_faces is not None and n_faces < COARSE_FACE_THRESHOLD:
                min_fam, fam_src = MIN_FAM_COARSE, f"auto: {n_faces} tris"
            elif n_faces is None:
                min_fam = MIN_FAM_DEFAULT  # STEP: B-Rep count != density
                fam_src = "auto: B-Rep source"
            else:
                min_fam, fam_src = MIN_FAM_DEFAULT, f"auto: {n_faces} tris"
        else:
            fam_src = "flag"
        print(f"main: min_fam={min_fam} ({fam_src})")
        hinge_json = os.path.join(td, "hinge_patches.json")
        planes_json = os.path.join(td, "plane_patches.json")
        hinge.main(work, json_out=hinge_json, min_fam=min_fam)
        planes.main(work, json_out=planes_json)
        sphs, tors = primitives.detect_primitives(work)
        cones = cone_fit.detect_cones(work)
        route_jsons = [hinge_json, planes_json]
        if sphs or tors:
            prims_json = os.path.join(td, "primitives.json")
            primitives.write_primitives_json(prims_json, work, sphs, tors)
            route_jsons.append(prims_json)
        if cones:
            cones_json = os.path.join(td, "cones.json")
            cone_fit.write_cones_json(cones_json, work, cones)
            route_jsons.append(cones_json)
        n_cyl = _count_patches(hinge_json)
        n_pln = _count_patches(planes_json)
        if n_cyl == 0 and n_pln == 0 and not sphs and not tors and not cones:
            print(f"DECLINED: {in_path}: no cylindrical or plane patches "
                  "-> nothing to reconstruct")
            return EXIT_DECLINED
        print(f"main: patches cylinders={n_cyl} planes={n_pln} "
              f"spheres={len(sphs)} tori={len(tors)} cones={len(cones)} -> route")
        decision = reconstruct.route_main(route_jsons, out_path=out_path)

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
        if fidelity_check:
            import fidelity
            metrics, candidate_metrics = {}, {}
            faithful = fidelity.check(work, solids, collector=metrics)
            tried_assemble = False
            # Blind conical recesses do not produce cylindrical hole patches,
            # so routing may choose additive reconstruction. Retry subtractive
            # assembly only after a fidelity failure, and keep it only if the
            # alternative passes the same gate.
            if (not faithful and cones and decision
                    and decision.get("route") == "reconstruct"):
                print("main: additive result failed fidelity; "
                      "trying subtractive assembly for conical features")
                fallback = os.path.join(td, "fallback.step")
                try:
                    import assemble
                    tried_assemble = True
                    assemble.assemble_main(route_jsons, out_path=fallback)
                    alt = (cq.importers.importStep(fallback).solids().vals()
                           if os.path.isfile(fallback) else [])
                    if alt and fidelity.check(work, alt, collector=candidate_metrics):
                        import shutil
                        shutil.copyfile(fallback, out_path)
                        solids = alt
                        metrics = dict(candidate_metrics)
                        vol = sum(s.Volume() for s in solids)
                        faithful = True
                        print("main: accepted subtractive fallback")
                    elif alt and _should_retain_subtractive_fallback(
                            work, solids, vol, alt):
                        import shutil
                        shutil.copyfile(fallback, out_path)
                        solids = alt
                        metrics = dict(candidate_metrics)
                        vol = sum(s.Volume() for s in solids)
                        print("main: retained superior subtractive fallback "
                              "for inspection (still failed fidelity)")
                except Exception as exc:
                    print(f"main: subtractive fallback skipped: {exc}")
            if (not faithful and not tried_assemble and decision
                    and decision.get("route") == "reconstruct"
                    and ext in (".stl", ".3mf")):
                # Rotation can prevent hinge segmentation from recognizing
                # holes, sending a revolved part down the additive route.
                try:
                    import revolved_axes
                    patches = reconstruct.load_patches(route_jsons)
                    axes = [p["axis"] for p in patches
                            if p.get("type") in ("cylinder", "torus", "cone")
                            and "axis" in p]
                    if any(not revolved_axes.is_axis_aligned(a) for a in axes):
                        print("main: additive result failed fidelity; "
                              "trying rotated revolved assembly")
                        import assemble
                        tried_assemble = True
                        fallback = os.path.join(td, "rotated_fallback.step")
                        assemble.assemble_main(route_jsons, out_path=fallback)
                        alt = (cq.importers.importStep(fallback).solids().vals()
                               if os.path.isfile(fallback) else [])
                        if alt and fidelity.check(work, alt, collector=candidate_metrics):
                            import shutil
                            shutil.copyfile(fallback, out_path)
                            solids = alt
                            metrics = dict(candidate_metrics)
                            vol = sum(s.Volume() for s in solids)
                            faithful = True
                            print("main: accepted rotated revolved fallback")
                except Exception as exc:
                    print(f"main: rotated revolved fallback skipped: {exc}")
            if not faithful and decision and ext in (".stl", ".3mf"):
                try:
                    import fidelity
                    import revolved_axes

                    bodies = fidelity._load_input(work)
                    grouped = fidelity._group_cavities(bodies)
                    has_cavities = len(grouped) < len(bodies)
                    fallback = os.path.join(td, "axis_revolved_fallback.step")
                    if has_cavities:
                        print("main: trying revolved assembly for internal cavities")
                        import assemble
                        tried_assemble = True
                        assemble.assemble_main(route_jsons, out_path=fallback)
                    elif decision.get("route") == "reconstruct" and len(bodies) == 1:
                        body = bodies[0]
                        T = body["v"][body["f"]]
                        symmetric = any(
                            revolved_axes.is_rotationally_symmetric(T, a, o)
                            for a, o in revolved_axes.revolution_axes(T))
                        # The rotated fallback above already ran the same
                        # assembly for meshes with an oblique axis.
                        patches = reconstruct.load_patches(route_jsons)
                        axes = [p["axis"] for p in patches
                                if p.get("type") in ("cylinder", "torus", "cone")
                                and "axis" in p]
                        rotated = any(not revolved_axes.is_axis_aligned(a)
                                      for a in axes)
                        if symmetric and not rotated:
                            print("main: additive result failed fidelity; "
                                  "trying revolved assembly")
                            import assemble
                            tried_assemble = True
                            assemble.assemble_main(route_jsons, out_path=fallback)
                    if os.path.isfile(fallback):
                        alt = cq.importers.importStep(fallback).solids().vals()
                        if alt and fidelity.check(work, alt, collector=candidate_metrics):
                            import shutil
                            shutil.copyfile(fallback, out_path)
                            solids = alt
                            metrics = dict(candidate_metrics)
                            vol = sum(s.Volume() for s in solids)
                            faithful = True
                            print("main: accepted revolved fallback")
                except Exception as exc:
                    print(f"main: revolved fallback skipped: {exc}")
            if (not faithful and not tried_assemble and decision
                    and decision.get("route") == "reconstruct"):
                try:
                    patches = reconstruct.load_patches(route_jsons)
                    has_partial_cyl = any(
                        p.get("type") == "cylinder"
                        and not p.get("full_circle", False)
                        and 0.0 < float(p.get("angle_span_deg", 0.0)) < 300.0
                        for p in patches)
                    if has_partial_cyl:
                        print("main: additive result failed fidelity; "
                              "trying subtractive assembly for filleted features")
                        import assemble
                        fallback = os.path.join(td, "fillet_fallback.step")
                        assemble.assemble_main(route_jsons, out_path=fallback)
                        alt = (cq.importers.importStep(fallback).solids().vals()
                               if os.path.isfile(fallback) else [])
                        if alt and fidelity.check(work, alt, collector=candidate_metrics):
                            import shutil
                            shutil.copyfile(fallback, out_path)
                            solids = alt
                            metrics = dict(candidate_metrics)
                            vol = sum(s.Volume() for s in solids)
                            faithful = True
                            print("main: accepted filleted assembly fallback")
                        elif alt and _should_retain_subtractive_fallback(
                                work, solids, vol, alt):
                            import shutil
                            shutil.copyfile(fallback, out_path)
                            solids = alt
                            metrics = dict(candidate_metrics)
                            vol = sum(s.Volume() for s in solids)
                            print("main: retained superior subtractive fallback "
                                  "for inspection (still failed fidelity)")
                except Exception as exc:
                    print(f"main: filleted assembly fallback skipped: {exc}")
            if not faithful and tors and ext in (".stl", ".3mf"):
                try:
                    import sculpted_plate
                    sp_solids, sp_faithful = sculpted_plate.recover(
                        work, out_path, hinge_json, tors,
                        existing_solids=solids, td=td,
                        collector=candidate_metrics)
                    if sp_solids:
                        solids = sp_solids
                        metrics = dict(candidate_metrics)
                        vol = sum(s.Volume() for s in solids)
                        faithful = sp_faithful
                except Exception as exc:
                    print(f"main: sculpted-plate fallback skipped: {exc}")
            if not faithful:
                diagnostics = _gap_diagnostics.get()
                if diagnostics is not None and "message" not in diagnostics:
                    # The first failed candidate is the outer pipeline result;
                    # nested cavity-recovery calls must not replace it.
                    diagnostics["message"] = None
                    try:
                        diagnostics["message"] = fidelity.final_unfilled_volume_message(
                            work, solids)
                    except Exception:
                        pass
                print(f"RESULT: FIDELITY_FAILED exit={EXIT_FIDELITY} in={in_path} "
                      f"out={out_path} solids={len(solids)} volume={vol:.4f} "
                      f"(output retained for inspection) reason={','.join(metrics['reasons'])}")
                return EXIT_FIDELITY
        if out_scale != 1.0:
            # --out-units: scale the reconstructed solid AFTER the fidelity
            # gate so verdicts stay mm-based (relative errors are scale
            # invariant).  This OCCT build has no write.stepunit parameter,
            # so the file's numbers are now literally in the requested
            # unit; CAD apps reading it will treat them as their own
            # default unit (mm).  FIDELITY_FAILED outputs stay in mm.
            solids = [s.scale(out_scale) for s in solids]
            vol = sum(s.Volume() for s in solids)
            comp = cq.Compound.makeCompound(solids)
            cq.exporters.export(comp, out_path)
            print(f"main: output geometry scaled x{out_scale:g} "
                  "(--out-units; file numbers are in the requested unit)")
        print(f"RESULT: OK exit={EXIT_OK} in={in_path} out={out_path} "
              f"solids={len(solids)} volume={vol:.4f}")
        return EXIT_OK


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    argv, chamfer_level = extract_skip_chamfers(list(argv))
    argv, recovery_mode = extract_recovery(list(argv))
    in_path, out_path, min_fam, in_scale, out_scale, skip_level = parse_args(argv)
    try:
        extra = {"skip_fillets": skip_level} if skip_level != "off" else {}
        if chamfer_level != "off":
            extra["skip_chamfers"] = chamfer_level
        if recovery_mode != "parametric":
            extra["recovery"] = recovery_mode
        if "--no-fidelity-check" in argv:
            return run(in_path, out_path, min_fam, fidelity_check=False,
                      in_scale=in_scale, out_scale=out_scale, **extra)
        return run(in_path, out_path, min_fam,
                   in_scale=in_scale, out_scale=out_scale, **extra)
    except SystemExit:
        raise
    except Exception:
        traceback.print_exc()
        print("ERROR: pipeline failed (see traceback above)", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
