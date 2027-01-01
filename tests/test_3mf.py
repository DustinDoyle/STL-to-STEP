#!/usr/bin/env python3
"""
Pytest verification suite for convert_3mf.py.

Covers:
1. Unit normalization (inch, micron, meter -> millimeter)
2. Negative-determinant (mirrored) build/component transform winding repair
3. Nested component transform composition
4. Bambu/OrcaSlicer metadata filtering (normal_part vs modifier_part vs negative_part)
5. PrusaSlicer metadata filtering (ModelPart vs Modifier vs NegativeVolume)
6. 3MF Production Extension (p:path external sub-models)
7. Build-plate filtering (--plate N) and CLI export + manifest generation
8. CLI error contract: expected open failures -> clean [ERROR] lines, rc=1
9. Output naming: no double ".stl.stl" extension for STL-named objects
10. Orca/Bambu painted supports (support enforcer/blocker) in grouped assemblies
"""

from __future__ import annotations

import json
import sys
import zipfile
from pathlib import Path

import numpy as np
import pytest
import trimesh

# Ensure repo root is importable when running pytest from any working directory
REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import convert_3mf


def _mesh_to_3mf_xml(
    unit: str,
    objects_xml: str,
    build_xml: str,
    *,
    production_ns: bool = False,
) -> str:
    ns_extra = (
        ' xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06"'
        if production_ns
        else ""
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<model unit="{unit}" xml:lang="en-US" '
        f'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02"{ns_extra}>\n'
        f"  <resources>\n{objects_xml}\n  </resources>\n"
        f"  <build>\n{build_xml}\n  </build>\n"
        "</model>\n"
    )


def _trimesh_to_object_xml(mesh: trimesh.Trimesh, obj_id: int, name: str = "", obj_type: str = "model") -> str:
    verts_lines = [
        f'          <vertex x="{v[0]:.10f}" y="{v[1]:.10f}" z="{v[2]:.10f}" />'
        for v in mesh.vertices
    ]
    tris_lines = [
        f'          <triangle v1="{int(f[0])}" v2="{int(f[1])}" v3="{int(f[2])}" />'
        for f in mesh.faces
    ]
    name_attr = f' name="{name}"' if name else ""
    return (
        f'    <object id="{obj_id}" type="{obj_type}"{name_attr}>\n'
        "      <mesh>\n"
        "        <vertices>\n" + "\n".join(verts_lines) + "\n        </vertices>\n"
        "        <triangles>\n" + "\n".join(tris_lines) + "\n        </triangles>\n"
        "      </mesh>\n"
        "    </object>"
    )


def _write_3mf_archive(
    dest: Path,
    model_xml: str,
    extra_files: dict[str, str] | None = None,
) -> Path:
    rels_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
        '  <Relationship Target="/3D/3dmodel.model" Id="rel0" '
        'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel" />\n'
        "</Relationships>\n"
    )
    content_types_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">\n'
        '  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml" />\n'
        '  <Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml" />\n'
        "</Types>\n"
    )
    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("_rels/.rels", rels_xml)
        zf.writestr("[Content_Types].xml", content_types_xml)
        zf.writestr("3D/3dmodel.model", model_xml)
        if extra_files:
            for k, v in extra_files.items():
                zf.writestr(k, v)
    return dest


@pytest.mark.parametrize(
    ("unit", "box_size", "expected_mm"),
    [
        ("millimeter", 20.0, 20.0),
        ("inch", 1.0, 25.4),
        ("centimeter", 2.5, 25.0),
        ("micron", 15000.0, 15.0),
        ("meter", 0.03, 30.0),
    ],
)
def test_unit_normalization(tmp_path: Path, unit: str, box_size: float, expected_mm: float) -> None:
    box = trimesh.creation.box(extents=[box_size, box_size, box_size])
    obj_xml = _trimesh_to_object_xml(box, obj_id=1, name="unit_cube")
    build_xml = '    <item objectid="1" />'
    xml_str = _mesh_to_3mf_xml(unit, obj_xml, build_xml)

    archive = _write_3mf_archive(tmp_path / f"cube_{unit}.3mf", xml_str)
    parts = convert_3mf.load_3mf_meshes(archive)

    assert len(parts) == 1
    p = parts[0]
    assert p["source_unit"] == unit
    assert p["is_watertight"] is True
    assert np.allclose(p["mesh"].extents, [expected_mm, expected_mm, expected_mm], atol=1e-5)
    assert np.isclose(p["volume_mm3"], expected_mm**3, rtol=1e-5)


def test_mirrored_transform_fixes_winding(tmp_path: Path) -> None:
    box = trimesh.creation.box(extents=[10.0, 20.0, 30.0])
    obj_xml = _trimesh_to_object_xml(box, obj_id=1, name="mirrored_box")
    # Mirror along X axis (det = -1) and translate X by +50 mm
    build_xml = '    <item objectid="1" transform="-1 0 0 0 1 0 0 0 1 50 0 0" />'
    xml_str = _mesh_to_3mf_xml("millimeter", obj_xml, build_xml)

    archive = _write_3mf_archive(tmp_path / "mirrored.3mf", xml_str)
    parts = convert_3mf.load_3mf_meshes(archive)

    assert len(parts) == 1
    m = parts[0]["mesh"]
    assert m.is_watertight is True
    assert m.is_volume is True
    assert m.volume > 0.0
    assert np.isclose(m.volume, 6000.0, rtol=1e-5)
    assert any("Mirrored transform" in w for w in parts[0]["warnings"])


def test_nested_component_transforms_and_local_coords(tmp_path: Path) -> None:
    cyl = trimesh.creation.cylinder(radius=5.0, height=10.0, sections=32)
    leaf_xml = _trimesh_to_object_xml(cyl, obj_id=1, name="pin")
    assembly_xml = (
        '    <object id="2" type="model" name="pin_assembly">\n'
        "      <components>\n"
        '        <component objectid="1" transform="1 0 0 0 1 0 0 0 1 0 0 5" />\n'
        '        <component objectid="1" transform="1 0 0 0 1 0 0 0 1 20 0 5" />\n'
        "      </components>\n"
        "    </object>"
    )
    # Place assembly at plate offset (100, 200, 0)
    build_xml = '    <item objectid="2" transform="1 0 0 0 1 0 0 0 1 100 200 0" />'
    xml_str = _mesh_to_3mf_xml("millimeter", f"{leaf_xml}\n{assembly_xml}", build_xml)

    archive = _write_3mf_archive(tmp_path / "assembly.3mf", xml_str)

    world_parts = convert_3mf.load_3mf_meshes(archive, split_bodies=True, local_coords=False)
    assert len(world_parts) == 2
    assert np.isclose(world_parts[0]["mesh"].bounds[0][0], 95.0, atol=1e-4)

    local_parts = convert_3mf.load_3mf_meshes(archive, split_bodies=True, local_coords=True)
    assert len(local_parts) == 2
    assert np.isclose(local_parts[0]["mesh"].bounds[0][0], -5.0, atol=1e-4)
    assert np.isclose(local_parts[1]["mesh"].bounds[0][0], 15.0, atol=1e-4)


def test_bambu_slicer_metadata_filtering_and_plates(tmp_path: Path) -> None:
    main_box = trimesh.creation.box(extents=[20.0, 20.0, 10.0])
    mod_box = trimesh.creation.box(extents=[5.0, 5.0, 5.0])
    neg_cyl = trimesh.creation.cylinder(radius=3.0, height=12.0, sections=24)
    plate2_box = trimesh.creation.box(extents=[12.0, 12.0, 12.0])

    objects_xml = "\n".join([
        _trimesh_to_object_xml(main_box, obj_id=1, name="mesh_1"),
        _trimesh_to_object_xml(mod_box, obj_id=2, name="mesh_2"),
        _trimesh_to_object_xml(neg_cyl, obj_id=3, name="mesh_3"),
        _trimesh_to_object_xml(plate2_box, obj_id=4, name="mesh_4"),
        (
            '    <object id="10" type="model">\n'
            "      <components>\n"
            '        <component objectid="1" />\n'
            '        <component objectid="2" />\n'
            '        <component objectid="3" />\n'
            "      </components>\n"
            "    </object>"
        ),
    ])
    build_xml = '    <item objectid="10" />\n    <item objectid="4" />'
    model_xml = _mesh_to_3mf_xml("millimeter", objects_xml, build_xml)

    model_settings = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<config>\n"
        '  <object id="10">\n'
        '    <metadata key="name" value="Bracket_Base" />\n'
        '    <part id="1" subtype="normal_part"><metadata key="name" value="Bracket_Body" /></part>\n'
        '    <part id="2" subtype="modifier_part"><metadata key="name" value="Infill_Block" /></part>\n'
        '    <part id="3" subtype="negative_part"><metadata key="name" value="Center_Hole" /></part>\n'
        "  </object>\n"
        '  <object id="4">\n'
        '    <metadata key="name" value="Spare_Cap" />\n'
        '    <part id="4" subtype="normal_part" />\n'
        "  </object>\n"
        "  <plate>\n"
        '    <metadata key="plater_id" value="1" />\n'
        '    <model_instance><metadata key="object_id" value="10" /></model_instance>\n'
        "  </plate>\n"
        "  <plate>\n"
        '    <metadata key="plater_id" value="2" />\n'
        '    <model_instance><metadata key="object_id" value="4" /></model_instance>\n'
        "  </plate>\n"
        "</config>\n"
    )

    archive = _write_3mf_archive(
        tmp_path / "bambu_project.3mf",
        model_xml,
        extra_files={"Metadata/model_settings.config": model_settings},
    )

    # Default load: modifier_part and negative_part excluded, both plates returned
    parts = convert_3mf.load_3mf_meshes(archive)
    names = [p["name"] for p in parts]
    assert names == ["Bracket_Body", "Spare_Cap"]

    # Plate 1 filter only
    plate1_parts = convert_3mf.load_3mf_meshes(archive, plate=1)
    assert [p["name"] for p in plate1_parts] == ["Bracket_Body"]
    assert plate1_parts[0]["plate_id"] == 1


def test_painted_supports_grouped_assembly_excluded(tmp_path: Path) -> None:
    """Orca/Bambu support painting: a group root whose parts mix a normal
    body with a painted support (support_enforcer) part.  The body must be
    exported and the painted support excluded -- the group root must not
    inherit a "last part wins" object-level role that discards the subtree.
    """
    body = trimesh.creation.box(extents=[20.0, 20.0, 10.0])
    support = trimesh.creation.box(extents=[5.0, 5.0, 5.0])

    objects_xml = "\n".join([
        _trimesh_to_object_xml(body, obj_id=1, name="mesh_1"),
        _trimesh_to_object_xml(support, obj_id=2, name="mesh_2"),
        (
            '    <object id="10" type="model">\n'
            "      <components>\n"
            '        <component objectid="1" />\n'
            '        <component objectid="2" />\n'
            "      </components>\n"
            "    </object>"
        ),
    ])
    build_xml = '    <item objectid="10" />'
    model_xml = _mesh_to_3mf_xml("millimeter", objects_xml, build_xml)

    model_settings = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<config>\n"
        '  <object id="10">\n'
        '    <metadata key="name" value="Painted_Project" />\n'
        '    <part id="1" subtype="normal_part"><metadata key="name" value="Body" /></part>\n'
        '    <part id="2" subtype="support_enforcer"><metadata key="name" value="Painted_Support" /></part>\n'
        "  </object>\n"
        "  <plate>\n"
        '    <metadata key="plater_id" value="1" />\n'
        '    <model_instance><metadata key="object_id" value="10" /></model_instance>\n'
        "  </plate>\n"
        "</config>\n"
    )

    archive = _write_3mf_archive(
        tmp_path / "painted_supports.3mf",
        model_xml,
        extra_files={"Metadata/model_settings.config": model_settings},
    )

    parts = convert_3mf.load_3mf_meshes(archive)
    assert [p["name"] for p in parts] == ["Body"]
    assert np.isclose(parts[0]["volume_mm3"], 20.0 * 20.0 * 10.0, rtol=1e-6)
    assert any("painted support region(s)" in w for w in parts[0]["warnings"])

    # Explicit opt-in re-includes the painted support volume
    all_parts = convert_3mf.load_3mf_meshes(archive, include_modifiers=True)
    assert sorted(p["name"] for p in all_parts) == ["Body", "Painted_Support"]


def test_painted_supports_group_mesh_not_mislabelled(tmp_path: Path) -> None:
    """A group root carrying its own mesh plus mixed-subtype child parts
    (and no self part entry) must keep exporting its mesh: the object-level
    role is ambiguous and must not default to the last part's subtype.
    """
    base_plate = trimesh.creation.box(extents=[30.0, 30.0, 5.0])
    turret = trimesh.creation.box(extents=[10.0, 10.0, 15.0])
    support = trimesh.creation.box(extents=[5.0, 5.0, 5.0])

    objects_xml = "\n".join([
        _trimesh_to_object_xml(turret, obj_id=1, name="mesh_1"),
        _trimesh_to_object_xml(support, obj_id=2, name="mesh_2"),
        (
            '    <object id="10" type="model" name="Base_Plate">\n'
            "      <mesh>\n"
            "        <vertices>\n"
            + "\n".join(
                f'          <vertex x="{v[0]:.10f}" y="{v[1]:.10f}" z="{v[2]:.10f}" />'
                for v in base_plate.vertices
            )
            + "\n        </vertices>\n"
            "        <triangles>\n"
            + "\n".join(
                f'          <triangle v1="{int(f[0])}" v2="{int(f[1])}" v3="{int(f[2])}" />'
                for f in base_plate.faces
            )
            + "\n        </triangles>\n"
            "      </mesh>\n"
            "      <components>\n"
            '        <component objectid="1" />\n'
            '        <component objectid="2" />\n'
            "      </components>\n"
            "    </object>"
        ),
    ])
    build_xml = '    <item objectid="10" />'
    model_xml = _mesh_to_3mf_xml("millimeter", objects_xml, build_xml)

    model_settings = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<config>\n"
        '  <object id="10">\n'
        '    <part id="1" subtype="normal_part"><metadata key="name" value="Turret" /></part>\n'
        '    <part id="2" subtype="support_enforcer"><metadata key="name" value="Painted_Support" /></part>\n'
        "  </object>\n"
        "</config>\n"
    )

    archive = _write_3mf_archive(
        tmp_path / "painted_supports_meshed_group.3mf",
        model_xml,
        extra_files={"Metadata/model_settings.config": model_settings},
    )

    parts = convert_3mf.load_3mf_meshes(archive)
    assert [p["name"] for p in parts] == ["Base_Plate", "Turret"]
    volumes = {p["name"]: p["volume_mm3"] for p in parts}
    assert np.isclose(volumes["Base_Plate"], 30.0 * 30.0 * 5.0, rtol=1e-6)
    assert np.isclose(volumes["Turret"], 10.0 * 10.0 * 15.0, rtol=1e-6)


def test_prusaslicer_metadata_filtering(tmp_path: Path) -> None:
    part_box = trimesh.creation.box(extents=[15.0, 15.0, 15.0])
    blocker_box = trimesh.creation.box(extents=[8.0, 8.0, 8.0])

    objects_xml = "\n".join([
        _trimesh_to_object_xml(part_box, obj_id=1),
        _trimesh_to_object_xml(blocker_box, obj_id=2),
    ])
    build_xml = '    <item objectid="1" />\n    <item objectid="2" />'
    model_xml = _mesh_to_3mf_xml("millimeter", objects_xml, build_xml)

    slic3r_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<config>\n"
        '  <object id="1">\n'
        '    <metadata type="object" key="name" value="MP5_Adapter" />\n'
        '    <volume firstid="0" lastid="11">\n'
        '      <metadata type="volume" key="type" value="ModelPart" />\n'
        "    </volume>\n"
        "  </object>\n"
        '  <object id="2">\n'
        '    <metadata type="object" key="name" value="Support_Blocker" />\n'
        '    <volume firstid="0" lastid="11">\n'
        '      <metadata type="volume" key="type" value="SupportBlocker" />\n'
        "    </volume>\n"
        "  </object>\n"
        "</config>\n"
    )

    archive = _write_3mf_archive(
        tmp_path / "prusa_project.3mf",
        model_xml,
        extra_files={"Metadata/Slic3r_PE_model.config": slic3r_xml},
    )

    parts = convert_3mf.load_3mf_meshes(archive)
    assert len(parts) == 1
    assert parts[0]["name"] == "MP5_Adapter"


def test_production_extension_external_submodel(tmp_path: Path) -> None:
    sub_box = trimesh.creation.box(extents=[10.0, 10.0, 10.0])
    sub_obj_xml = _trimesh_to_object_xml(sub_box, obj_id=5, name="external_cube")
    sub_model_xml = _mesh_to_3mf_xml("millimeter", sub_obj_xml, "")

    root_obj_xml = (
        '    <object id="1" type="model" name="root_wrapper">\n'
        "      <components>\n"
        '        <component p:path="/3D/Objects/subpart.model" objectid="5" />\n'
        "      </components>\n"
        "    </object>"
    )
    root_build_xml = '    <item objectid="1" />'
    root_xml = _mesh_to_3mf_xml("millimeter", root_obj_xml, root_build_xml, production_ns=True)

    archive = _write_3mf_archive(
        tmp_path / "production.3mf",
        root_xml,
        extra_files={"3D/Objects/subpart.model": sub_model_xml},
    )

    parts = convert_3mf.load_3mf_meshes(archive)
    assert len(parts) == 1
    assert parts[0]["is_watertight"] is True
    assert np.isclose(parts[0]["volume_mm3"], 1000.0, rtol=1e-5)


def test_cli_export_and_manifest(tmp_path: Path) -> None:
    box = trimesh.creation.box(extents=[25.0, 25.0, 25.0])
    model_xml = _mesh_to_3mf_xml(
        "millimeter",
        _trimesh_to_object_xml(box, obj_id=1, name="test_block"),
        '    <item objectid="1" />',
    )
    archive = _write_3mf_archive(tmp_path / "test_block.3mf", model_xml)
    out_dir = tmp_path / "out"

    rc = convert_3mf.main([
        str(archive),
        "-o",
        str(out_dir),
        "--emit-manifest",
        "--strict-watertight",
    ])
    assert rc == 0

    stl_path = out_dir / "test_block.stl"
    manifest_path = out_dir / "test_block.3mf.json"
    assert stl_path.exists()
    assert manifest_path.exists()

    reloaded = trimesh.load(stl_path, force="mesh")
    assert reloaded.is_watertight
    assert np.isclose(reloaded.volume, 25.0**3, rtol=1e-5)

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["source_3mf"] == "test_block.3mf"
    assert len(manifest["parts"]) == 1
    assert manifest["parts"][0]["is_watertight"] is True


# ==========================================================================
# stl_io .3mf routing integration (overnight 2026-12-27)
#
# Contract under test: stl_io accepts .3mf through the same entry points as
# .stl -- is_3mf()/is_mesh() predicates, try_load_binary_stl_arrays/
# try_load_binary_mesh fast path, load_faces/read path, mesh_stats(str).
# The .3mf triangle soup is conditioned by convert_3mf.load_3mf_meshes and
# rounded to the float32 grid inside stl_io._tris_from_3mf so the noise
# floor matches binary STL exactly (hinge.py:124-129 calibrates its circle
# gates for that floor; exact-float64 CAD coords measure machine-eps
# residuals and are rejected as "algebraically degenerate" -- probed
# 2026-12-27: 0 circles accepted for exact-f64 rim points, 1 for f32).
# ==========================================================================

import stl_io  # noqa: E402  (integration section, appended 2026-12-27)

_FIXTURES_3MF = Path(__file__).resolve().parents[1] / "fixtures" / "3mf"
SQUARES_3MF = _FIXTURES_3MF / "4_Squares_Medium_Difficulty.3mf"
FUNNEL_3MF = _FIXTURES_3MF / "Funnel_Cake_Medium_Difficulty.3mf"

# Frozen topology of the tracked fixtures, probed read-only 2026-12-27
# (Funnel row re-probed 2026-12-28 after Dustin's rename: the old
# "Funnel Cake Test.3mf" carried EASY geometry -- 4730 tris, V=363902.6857
# -- and was deleted; the new file is MEDIUM geometry, a 4-body archive the
# loader merges into one watertight mesh):
#   4_Squares:    4 watertight bodies, 27376 tris, V=708317.6127 mm^3, chi=2
#   Funnel Cake:  4 archive bodies -> merged watertight, 9702 tris,
#                 V=364656.4332 mm^3, chi=-10
_FIXTURE_TOPOLOGY = [
    pytest.param(SQUARES_3MF, 27376, 708317.6127, 2, id="4_Squares"),
    pytest.param(FUNNEL_3MF, 9702, 364656.4332, -10, id="FunnelCake"),
]


def test_stl_io_predicates():
    assert stl_io.is_3mf("part.3mf")
    assert stl_io.is_3mf("part.3MF")
    assert not stl_io.is_3mf("part.stl")
    assert not stl_io.is_stl("part.3mf")
    assert stl_io.is_mesh("part.3mf")
    assert stl_io.is_mesh("part.stl")
    assert not stl_io.is_mesh("part.step")


@pytest.mark.parametrize(("path", "n_tri", "raw_volume", "euler"), _FIXTURE_TOPOLOGY)
def test_stl_io_reads_3mf_fixtures(path, n_tri, raw_volume, euler):
    # numpy fast path
    bm = stl_io.try_load_binary_mesh(str(path), 6)
    assert bm is not None and bm.stats is not None
    st = bm.stats
    assert st["triangles"] == n_tri
    assert st["watertight"] is True
    assert st["euler"] == euler
    assert st["volume"] == pytest.approx(raw_volume, rel=1e-6)

    # OCCT path (load_faces -> read_3mf_faces -> temp STL -> StlAPI_Reader)
    # agrees with the fast path to float64 accumulation noise.
    st2 = stl_io.mesh_stats(stl_io.load_faces(str(path)), 6)
    assert st2["triangles"] == n_tri
    assert st2["watertight"] is True
    assert st2["volume"] == pytest.approx(st["volume"], rel=1e-9)

    # mesh_stats(str) routes through the fast path.
    st3 = stl_io.mesh_stats(str(path), 6)
    assert st3["triangles"] == n_tri
    assert st3["watertight"] is True


@pytest.mark.parametrize(("path", "n_tri", "raw_volume", "euler"), _FIXTURE_TOPOLOGY)
def test_tris_from_3mf_rounds_to_float32_grid(path, n_tri, raw_volume, euler):
    tris = stl_io._tris_from_3mf(str(path))
    assert tris is not None
    assert tris.shape[0] == n_tri
    assert tris.dtype == np.float64
    # Every coordinate sits exactly on the float32 grid: the noise floor
    # hinge.py's circle gates expect from real (STL-class) circle data.
    assert np.all(tris == tris.astype(np.float32).astype(np.float64))


def test_hinge_circle_gate_sees_float32_noise_floor(tmp_path):
    import hinge

    cyl = trimesh.creation.cylinder(radius=10.0, height=20.0, sections=64)
    model_xml = _mesh_to_3mf_xml(
        "millimeter",
        _trimesh_to_object_xml(cyl, 1, "cyl_probe"),
        '    <item objectid="1" />',
    )
    archive = _write_3mf_archive(tmp_path / "cyl.3mf", model_xml)

    fast = stl_io.try_load_binary_stl_arrays(str(archive), 6)
    assert fast is not None
    vxyz = np.asarray(fast[3])
    assert np.all(vxyz == vxyz.astype(np.float32).astype(np.float64))

    # The rim of the cylinder is one real circle: hinge must accept it.
    rim = vxyz[np.isclose(np.abs(vxyz[:, 2]), 10.0)]
    circles = hinge.split_circle_clusters(rim[:, :2])
    assert len(circles) == 1
    assert circles[0][2] == pytest.approx(10.0, abs=1e-3)


@pytest.mark.parametrize(("path", "n_bodies", "raw_volume"), [
    pytest.param(SQUARES_3MF, 4, 708317.6127, id="4_Squares"),
    # Funnel tiers touch at coincident rings -> connectivity split keeps
    # them as ONE component (4 archive objects, 1 exported STL).
    pytest.param(FUNNEL_3MF, 1, 364656.4332, id="FunnelCake"),
])
def test_convert_3mf_export_roundtrip(path, n_bodies, raw_volume, tmp_path):
    # .3mf fixture -> converter CLI -> per-body binary STL -> trimesh:
    # every exported body watertight, total volume matches the raw soup.
    out_dir = tmp_path / "out"
    rc = convert_3mf.main([str(path), "-o", str(out_dir)])
    assert rc == 0
    stls = sorted(out_dir.glob("*.stl"))
    assert len(stls) == n_bodies
    total = 0.0
    for s in stls:
        m = trimesh.load(s, force="mesh")
        assert m.is_watertight
        total += m.volume
    assert total == pytest.approx(raw_volume, rel=1e-6)


def test_empty_archive_error_contract(tmp_path):
    # An archive with no printable geometry: the fast path declines (None)
    # so hinge.load_faces would fall back; the OCCT path raises a clear
    # RuntimeError instead of silently returning zero faces.
    model_xml = _mesh_to_3mf_xml("millimeter", "", "    <!-- no build items -->")
    archive = _write_3mf_archive(tmp_path / "empty.3mf", model_xml)
    assert stl_io.try_load_binary_stl_arrays(str(archive), 6) is None
    with pytest.raises(RuntimeError, match="No printable mesh geometry"):
        stl_io.load_faces(str(archive))


# --- CLI error contract: expected open failures are clean [ERROR] lines ---


def _assert_clean_error(capsys, rc, path_hint):
    assert rc == 1
    err = capsys.readouterr().err
    assert "[ERROR]" in err
    assert path_hint in err
    assert "Traceback" not in err


def test_cli_missing_file_clean_error(tmp_path, capsys):
    _assert_clean_error(capsys, convert_3mf.main([str(tmp_path / "nope.3mf")]), "nope.3mf")


def test_cli_non_zip_clean_error(tmp_path, capsys):
    bad = tmp_path / "fake.3mf"
    bad.write_bytes(b"this is not a zip archive")
    _assert_clean_error(capsys, convert_3mf.main([str(bad)]), "fake.3mf")


def test_cli_corrupt_model_xml_clean_error(tmp_path, capsys):
    archive = _write_3mf_archive(tmp_path / "corrupt.3mf", "<model><resources>")
    _assert_clean_error(capsys, convert_3mf.main([str(archive)]), "corrupt.3mf")


def test_cli_batch_continues_past_bad_file(tmp_path, capsys):
    # One bad archive must not abort the batch: the good file still exports,
    # the bad one logs a clean [ERROR], and rc reflects the failure.
    batch_dir = tmp_path / "in"
    batch_dir.mkdir()
    cube = trimesh.creation.box(extents=(10.0, 10.0, 10.0))
    model_xml = _mesh_to_3mf_xml(
        "millimeter",
        _trimesh_to_object_xml(cube, 1, name="cube"),
        '    <item objectid="1" />',
    )
    _write_3mf_archive(batch_dir / "good.3mf", model_xml)
    (batch_dir / "bad.3mf").write_bytes(b"not a zip")
    out_dir = tmp_path / "out"
    rc = convert_3mf.main([str(batch_dir), "--batch", "-o", str(out_dir)])
    assert rc == 1
    err = capsys.readouterr().err
    assert "[ERROR]" in err and "Traceback" not in err
    stls = list(out_dir.glob("*.stl"))
    assert len(stls) == 1
    m = trimesh.load(stls[0], force="mesh")
    assert m.is_watertight
    assert m.volume == pytest.approx(1000.0, rel=1e-9)


# --- output naming: no double extensions when part names carry ".stl" ---


@pytest.mark.parametrize("obj_name", ["cube.stl", "CUBE.STL"])
def test_output_name_no_double_extension(tmp_path, obj_name):
    # STL-derived .3mf archives name objects "*.stl"; the exported file must
    # carry exactly one .stl extension, not ".stl.stl".
    cube = trimesh.creation.box(extents=(10.0, 10.0, 10.0))
    model_xml = _mesh_to_3mf_xml(
        "millimeter",
        _trimesh_to_object_xml(cube, 1, name=obj_name),
        '    <item objectid="1" />',
    )
    archive = _write_3mf_archive(tmp_path / "src.3mf", model_xml)
    out_dir = tmp_path / "out"
    assert convert_3mf.main([str(archive), "-o", str(out_dir)]) == 0
    stls = list(out_dir.glob("*.stl"))
    assert len(stls) == 1
    assert not stls[0].name.endswith(".stl.stl")
    assert stls[0].name.count(".stl") == 1
    m = trimesh.load(stls[0], force="mesh")
    assert m.is_watertight
    assert m.volume == pytest.approx(1000.0, rel=1e-9)


def test_single_part_name_matching_stem_collapses(tmp_path):
    # Single-part export whose (de-extended) name equals the archive stem
    # collapses to "{stem}.stl" instead of "{stem}__{name}.stl".
    cube = trimesh.creation.box(extents=(10.0, 10.0, 10.0))
    model_xml = _mesh_to_3mf_xml(
        "millimeter",
        _trimesh_to_object_xml(cube, 1, name="widget.stl"),
        '    <item objectid="1" />',
    )
    archive = _write_3mf_archive(tmp_path / "widget.3mf", model_xml)
    out_dir = tmp_path / "out"
    assert convert_3mf.main([str(archive), "-o", str(out_dir)]) == 0
    stls = list(out_dir.glob("*.stl"))
    assert [p.name for p in stls] == ["widget.stl"]
