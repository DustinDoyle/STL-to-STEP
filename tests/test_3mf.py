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
