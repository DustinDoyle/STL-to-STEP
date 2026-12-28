"""Recover closed internal cavities by reconstructing each shell separately."""
import os
import shutil
import tempfile

import numpy as np


def _write(path, T):
    import stl_io

    T = np.asarray(T, float).reshape(-1, 3, 3)
    stl_io.write_binary_stl(path, T.reshape(-1, 3),
                           np.arange(3 * len(T)).reshape(-1, 3))


def _valid(shape):
    from reconstruct import check_manifold

    return bool(shape is not None and len(shape.Solids()) == 1
                and shape.isValid() and shape.Volume() > 0
                and check_manifold(shape) == 0)


def recover(in_path, out_path, reconstruct_shell, min_fam=None):
    """Return verified solids, or None when no cavity reconstruction succeeds.

    The caller invokes this only after the normal pipeline fails. Existing
    successful reconstructions, including revolved bodies with cavities,
    therefore remain unchanged.
    """
    import cadquery as cq
    import fidelity
    import revolved_loops

    ext = os.path.splitext(in_path)[1].lower()
    if ext not in (".stl", ".3mf"):
        return None

    with tempfile.TemporaryDirectory(prefix="cadrev_cavities_") as td:
        try:
            work = in_path
            if ext == ".3mf":
                import io3mf
                import stl_io

                verts, faces = io3mf.load(in_path)
                if not len(faces):
                    return None
                work = os.path.join(td, "input.stl")
                stl_io.write_binary_stl(work, verts, faces)

            bodies = fidelity._load_input(work)
            if len(bodies) < 2:
                return None
            shells = [b["v"][b["f"]] for b in bodies]
            volumes = [revolved_loops.signed_volume(T) for T in shells]
            if not (any(v < 0 for v in volumes) and any(v > 0 for v in volumes)):
                return None
            groups = revolved_loops.cavity_groups(shells)
            if len(groups) == len(shells):
                return None
        except Exception:
            # Preserve the original failure for unrelated or unreadable inputs.
            return None

        print("main: reconstructing outer shells and internal cavities separately")

        def build(i, cavity=False):
            T = shells[i]
            if cavity:
                T = T[:, ::-1, :].copy()
            elif volumes[i] <= 0:
                raise ValueError("unattached inward-oriented shell")
            mesh = os.path.join(td, f"shell_{i}.stl")
            step = os.path.join(td, f"shell_{i}.step")
            _write(mesh, T)
            code = 1
            try:
                code = reconstruct_shell(mesh, step, min_fam=min_fam,
                                         fidelity_check=True)
            except Exception as exc:
                print(f"main: shell {i} reconstruction failed: {exc}")

            def load():
                if not os.path.isfile(step):
                    return None
                solids = cq.importers.importStep(step).solids().vals()
                if len(solids) == 1 and _valid(solids[0]):
                    return solids[0]
                return None

            solid = load() if code == 0 else None
            if solid is None:
                # The normal route can fail on rotated or prismatic shells
                # that the subtractive assembler can still recover.
                solid = _assemble_shell(mesh, os.path.join(td, f"alt_{i}.step"),
                                        td, i, min_fam)
            if solid is None or not _valid(solid):
                raise ValueError(f"could not reconstruct shell {i}")
            if len(solid.Shells()) != 1:
                raise ValueError(f"shell {i} did not produce a single boundary")
            return solid

        recovered = []
        for g in groups:
            result = build(g[0])
            for i in g[1:]:
                inner = build(i, cavity=True)
                tolerance = max(1e-5, abs(inner.Volume()) * 1e-6)
                common = result.intersect(inner)
                if abs(common.Volume() - inner.Volume()) > tolerance:
                    raise ValueError(f"cavity {i} is not inside its outer body")
                # Check all boundaries, including previously cut cavities.
                boundaries = cq.Compound.makeCompound(result.Faces())
                if boundaries.distance(inner) <= 1e-6:
                    raise ValueError(f"cavity {i} touches another boundary")
                cut = result.cut(inner).Solids()
                if len(cut) != 1 or not _valid(cut[0]):
                    raise ValueError(f"subtracting cavity {i} produced an invalid solid")
                cut = cut[0]
                if (len(cut.Shells()) != len(result.Shells()) + 1
                        or abs(result.Volume() - cut.Volume() - inner.Volume())
                        > tolerance):
                    raise ValueError(f"subtracting cavity {i} changed unexpected topology")
                result = cut
            recovered.append(result)

        candidate = os.path.join(td, "combined.step")
        cq.exporters.export(cq.Compound.makeCompound(recovered), candidate)
        solids = cq.importers.importStep(candidate).solids().vals()
        if (len(solids) != len(groups) or not all(_valid(s) for s in solids)
                or not fidelity.check(work, solids)):
            return None
        shutil.copyfile(candidate, out_path)
        return solids


def _assemble_shell(mesh, step, td, index, min_fam):
    """Try subtractive assembly for an individual shell and verify the result."""
    import assemble
    import cadquery as cq
    import cone_fit
    import fidelity
    import hinge
    import planes
    import primitives
    import stl_io

    try:
        if min_fam is None:
            min_fam = 20 if stl_io.count_triangles(mesh) < 20000 else 50
        directory = os.path.join(td, f"alternate_{index}")
        os.makedirs(directory, exist_ok=True)
        hj = os.path.join(directory, "hinge.json")
        pj = os.path.join(directory, "planes.json")
        hinge.main(mesh, json_out=hj, min_fam=min_fam)
        planes.main(mesh, json_out=pj)
        paths = [hj, pj]
        spheres, tori = primitives.detect_primitives(mesh)
        if spheres or tori:
            p = os.path.join(directory, "primitives.json")
            primitives.write_primitives_json(p, mesh, spheres, tori)
            paths.append(p)
        cones = cone_fit.detect_cones(mesh)
        if cones:
            p = os.path.join(directory, "cones.json")
            cone_fit.write_cones_json(p, mesh, cones)
            paths.append(p)
        assemble.assemble_main(paths, out_path=step)
        if os.path.isfile(step):
            solids = cq.importers.importStep(step).solids().vals()
            if (len(solids) == 1 and _valid(solids[0])
                    and fidelity.check(mesh, solids)):
                return solids[0]
    except Exception as exc:
        print(f"main: alternate shell assembly skipped: {exc}")
    return None
