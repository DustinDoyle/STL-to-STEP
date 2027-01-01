#!/usr/bin/env python3
"""
Robust .3mf to .stl converter for analytic B-Rep reverse-engineering pipelines.

Supports:
- Standard 3MF archives and 3MF Production Extension (p:path external sub-models)
- Recursive scene-graph traversal with 4x3 row-major affine transform composition
- Unit normalization to millimeters (micron, millimeter, centimeter, inch, foot, meter)
- Negative-determinant (mirrored) transform winding repair & outward normal conditioning
- PrusaSlicer (Slic3r_PE.config / Slic3r_PE_model.config) and Bambu/OrcaSlicer
  (model_settings.config) role filtering (excludes modifiers, support blockers/enforcers,
  wipe towers; optionally boolean-subtracts negative volumes)
- Bambu/Orca build-plate filtering (--plate N)
- Disconnected body splitting, local-coordinate stripping, origin centering, and JSON manifests
"""

from __future__ import annotations

import argparse
import configparser
import copy
import json
import re
import sys
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
import xml.etree.ElementTree as ET

import numpy as np
import trimesh


UNIT_TO_MM: dict[str, float] = {
    "micron": 0.001,
    "millimeter": 1.0,
    "centimeter": 10.0,
    "inch": 25.4,
    "foot": 304.8,
    "meter": 1000.0,
}

NON_MODEL_OBJECT_TYPES = {"support", "solidsupport", "surface", "other"}

EXCLUDED_SLICER_ROLES = {
    "modifier",
    "modifier_part",
    "supportblocker",
    "support_blocker",
    "supporter",
    "supportenforcer",
    "support_enforcer",
    "wipetower",
    "wipe_tower",
}

NEGATIVE_SLICER_ROLES = {
    "negativevolume",
    "negative_volume",
    "negative_part",
}

# OrcaSlicer / Bambu Studio support-painting part subtypes (painted support
# enforcers/blockers).  Excluded from printable output like other modifier
# roles, but counted separately so the exclusion warning can name them.
PAINTED_SUPPORT_ROLES = {
    "support_enforcer",
    "supportenforcer",
    "support_blocker",
    "supportblocker",
}


@dataclass
class ObjectDef:
    model_path: str
    obj_id: str
    name: str
    obj_type: str = "model"
    vertices: np.ndarray | None = None
    triangles: np.ndarray | None = None
    components: list[tuple[str, str, np.ndarray]] = field(default_factory=list)


@dataclass
class BuildItem:
    model_path: str
    obj_id: str
    transform: np.ndarray
    printable: bool = True
    part_number: str | None = None


@dataclass
class PartInstance:
    name: str
    root_obj_id: str
    leaf_obj_id: str
    role: str
    mesh: trimesh.Trimesh
    transform: np.ndarray
    source_unit: str
    plate_id: int | None = None
    warnings: list[str] = field(default_factory=list)


def _local_name(tag: str) -> str:
    if "}" in tag:
        return tag.split("}", 1)[1]
    return tag


def _norm_zip_path(path: str) -> str:
    return path.lstrip("/").replace("\\", "/")


def _parse_transform(transform_str: str | None) -> np.ndarray:
    """Parse 3MF 12-float row-major affine matrix into a 4x4 homogeneous matrix."""
    mat = np.eye(4, dtype=np.float64)
    if not transform_str or not transform_str.strip():
        return mat
    vals = [float(x) for x in transform_str.strip().split()]
    if len(vals) != 12:
        raise ValueError(f"Expected 12 floats in 3MF transform, got {len(vals)}: {transform_str!r}")
    # 3MF row-vector convention: [x y z 1] * [[m00 m01 m02 0], [m10 m11 m12 0], [m20 m21 m22 0], [m30 m31 m32 1]]
    # Equivalent column-vector 4x4 matrix transposes the 3x3 linear part and puts translation in col 3.
    mat[0, 0], mat[1, 0], mat[2, 0] = vals[0], vals[1], vals[2]
    mat[0, 1], mat[1, 1], mat[2, 1] = vals[3], vals[4], vals[5]
    mat[0, 2], mat[1, 2], mat[2, 2] = vals[6], vals[7], vals[8]
    mat[0, 3], mat[1, 3], mat[2, 3] = vals[9], vals[10], vals[11]
    return mat


def _find_root_model_path(zf: zipfile.ZipFile) -> str:
    names = set(zf.namelist())
    if "_rels/.rels" in names:
        try:
            root = ET.fromstring(zf.read("_rels/.rels"))
            for rel in root:
                if _local_name(rel.tag) == "Relationship":
                    rtype = rel.attrib.get("Type", "")
                    target = rel.attrib.get("Target", "")
                    if "3dmodel" in rtype.lower() and target:
                        norm = _norm_zip_path(target)
                        if norm in names:
                            return norm
        except ET.ParseError:
            pass

    if "[Content_Types].xml" in names:
        try:
            root = ET.fromstring(zf.read("[Content_Types].xml"))
            for elem in root:
                if _local_name(elem.tag) == "Override":
                    ctype = elem.attrib.get("ContentType", "")
                    part = elem.attrib.get("PartName", "")
                    if "3dmodel+xml" in ctype.lower() and part:
                        norm = _norm_zip_path(part)
                        if norm in names:
                            return norm
        except ET.ParseError:
            pass

    if "3D/3dmodel.model" in names:
        return "3D/3dmodel.model"

    for n in sorted(names):
        if n.lower().endswith(".model"):
            return n

    raise FileNotFoundError("No .model XML entry found inside .3mf archive.")


def _parse_model_xml(
    zf: zipfile.ZipFile,
    model_path: str,
    objects: dict[tuple[str, str], ObjectDef],
    parsed_files: set[str],
    warnings: list[str],
) -> tuple[str, list[BuildItem]]:
    norm_path = _norm_zip_path(model_path)
    if norm_path not in zf.namelist():
        raise FileNotFoundError(f"Referenced 3MF sub-model missing from archive: {norm_path}")

    parsed_files.add(norm_path)
    root = ET.fromstring(zf.read(norm_path))
    unit = root.attrib.get("unit", "millimeter").strip().lower()
    if unit not in UNIT_TO_MM:
        warnings.append(f"Unknown 3MF unit {unit!r} in {norm_path}; defaulting to millimeter.")
        unit = "millimeter"

    if "beamlattice" in ET.tostring(root, encoding="unicode").lower():
        warnings.append(f"3MF Beam Lattice elements detected in {norm_path}; lattice struts will be ignored.")

    sub_models_to_load: set[str] = set()
    build_items: list[BuildItem] = []

    for child in root:
        lname = _local_name(child.tag)
        if lname == "resources":
            for res_item in child:
                if _local_name(res_item.tag) != "object":
                    continue
                obj_id = res_item.attrib["id"]
                obj_name = res_item.attrib.get("name", f"object_{obj_id}")
                obj_type = res_item.attrib.get("type", "model").strip().lower()
                obj_def = ObjectDef(
                    model_path=norm_path,
                    obj_id=obj_id,
                    name=obj_name,
                    obj_type=obj_type,
                )

                for sub in res_item:
                    sub_name = _local_name(sub.tag)
                    if sub_name == "mesh":
                        verts: list[tuple[float, float, float]] = []
                        tris: list[tuple[int, int, int]] = []
                        for m_elem in sub:
                            m_tag = _local_name(m_elem.tag)
                            if m_tag == "vertices":
                                for v in m_elem:
                                    if _local_name(v.tag) == "vertex":
                                        verts.append((
                                            float(v.attrib["x"]),
                                            float(v.attrib["y"]),
                                            float(v.attrib["z"]),
                                        ))
                            elif m_tag == "triangles":
                                for t in m_elem:
                                    if _local_name(t.tag) == "triangle":
                                        tris.append((
                                            int(t.attrib["v1"]),
                                            int(t.attrib["v2"]),
                                            int(t.attrib["v3"]),
                                        ))
                        if verts and tris:
                            obj_def.vertices = np.asarray(verts, dtype=np.float64)
                            obj_def.triangles = np.asarray(tris, dtype=np.int64)

                    elif sub_name == "components":
                        for comp in sub:
                            if _local_name(comp.tag) != "component":
                                continue
                            c_id = comp.attrib["objectid"]
                            c_path = norm_path
                            for attr_k, attr_v in comp.attrib.items():
                                if attr_k == "path" or attr_k.endswith("}path"):
                                    c_path = _norm_zip_path(attr_v)
                                    if c_path not in parsed_files:
                                        sub_models_to_load.add(c_path)
                            c_tf = _parse_transform(comp.attrib.get("transform"))
                            obj_def.components.append((c_path, c_id, c_tf))

                objects[(norm_path, obj_id)] = obj_def

        elif lname == "build":
            for item in child:
                if _local_name(item.tag) != "item":
                    continue
                item_id = item.attrib["objectid"]
                item_path = norm_path
                for attr_k, attr_v in item.attrib.items():
                    if attr_k == "path" or attr_k.endswith("}path"):
                        item_path = _norm_zip_path(attr_v)
                        if item_path not in parsed_files:
                            sub_models_to_load.add(item_path)
                tf = _parse_transform(item.attrib.get("transform"))
                printable_attr = item.attrib.get("printable", "1").strip().lower()
                printable = printable_attr not in {"0", "false"}
                build_items.append(
                    BuildItem(
                        model_path=item_path,
                        obj_id=item_id,
                        transform=tf,
                        printable=printable,
                        part_number=item.attrib.get("partnumber"),
                    )
                )

    for sub_path in sorted(sub_models_to_load):
        if sub_path not in parsed_files:
            _parse_model_xml(zf, sub_path, objects, parsed_files, warnings)

    return unit, build_items


def _parse_slicer_metadata(zf: zipfile.ZipFile) -> tuple[dict[str, str], dict[str, str], dict[str, int]]:
    """
    Extract object/part roles, friendly names, and plate IDs from PrusaSlicer or Bambu/Orca metadata.
    Returns:
      roles_by_id: map of object_id (or "obj_id:part_id") -> normalized role string
      names_by_id: map of object_id -> friendly name
      plates_by_obj_id: map of object_id -> 1-indexed plate ID
    """
    names = set(zf.namelist())
    roles_by_id: dict[str, str] = {}
    names_by_id: dict[str, str] = {}
    plates_by_obj_id: dict[str, int] = {}

    # 1. Bambu Studio / OrcaSlicer: Metadata/model_settings.config
    if "Metadata/model_settings.config" in names:
        try:
            root = ET.fromstring(zf.read("Metadata/model_settings.config"))
            for obj_elem in root.findall(".//object"):
                oid = obj_elem.attrib.get("id")
                if not oid:
                    continue
                for meta in obj_elem.findall("metadata"):
                    k = meta.attrib.get("key", "")
                    v = meta.attrib.get("value", "")
                    if k == "name" and v:
                        names_by_id[oid] = v
                part_subtypes: set[str] = set()
                for part_elem in obj_elem.findall("part"):
                    pid = part_elem.attrib.get("id")
                    subtype = part_elem.attrib.get("subtype", "").strip().lower()
                    for meta in part_elem.findall("metadata"):
                        k = meta.attrib.get("key", "")
                        v = meta.attrib.get("value", "")
                        if k == "subtype" and v:
                            subtype = v.strip().lower()
                        elif k == "name" and v and pid:
                            names_by_id[f"{oid}:{pid}"] = v
                    if subtype:
                        part_subtypes.add(subtype)
                        if pid:
                            roles_by_id[f"{oid}:{pid}"] = subtype
                # Object-level role is only meaningful when every part of the
                # object shares it.  Mixed groups (e.g. a normal body plus a
                # painted support part) must not inherit a "last part wins"
                # role that would mislabel the group or its unlisted
                # components; part-level keys above still resolve each leaf.
                if len(part_subtypes) == 1:
                    roles_by_id[oid] = part_subtypes.pop()

            for plate_elem in root.findall(".//plate"):
                plate_idx: int | None = None
                for meta in plate_elem.findall("metadata"):
                    if meta.attrib.get("key") == "plater_id":
                        try:
                            plate_idx = int(meta.attrib.get("value", "0"))
                        except ValueError:
                            plate_idx = None
                if plate_idx is not None:
                    for inst in plate_elem.findall("model_instance"):
                        for meta in inst.findall("metadata"):
                            if meta.attrib.get("key") == "object_id":
                                oid = meta.attrib.get("value", "")
                                if oid:
                                    plates_by_obj_id[oid] = plate_idx
        except ET.ParseError:
            pass

    # 2. PrusaSlicer: Metadata/Slic3r_PE_model.config
    if "Metadata/Slic3r_PE_model.config" in names:
        try:
            root = ET.fromstring(zf.read("Metadata/Slic3r_PE_model.config"))
            for obj_elem in root.findall(".//object"):
                oid = obj_elem.attrib.get("id")
                if not oid:
                    continue
                for meta in obj_elem.findall("metadata"):
                    if meta.attrib.get("key") == "name" and meta.attrib.get("value"):
                        names_by_id[oid] = meta.attrib["value"]
                for vol_elem in obj_elem.findall("volume"):
                    firstid = vol_elem.attrib.get("firstid")
                    lastid = vol_elem.attrib.get("lastid")
                    vtype = ""
                    for meta in vol_elem.findall("metadata"):
                        k = meta.attrib.get("key", "")
                        v = meta.attrib.get("value", "")
                        if k == "type" and v:
                            vtype = v.strip().lower()
                        elif k == "name" and v and oid not in names_by_id:
                            names_by_id[oid] = v
                    if vtype:
                        roles_by_id.setdefault(oid, vtype)
                        if firstid is not None and lastid is not None:
                            try:
                                for tid in range(int(firstid), int(lastid) + 1):
                                    roles_by_id[f"{oid}:tri:{tid}"] = vtype
                            except ValueError:
                                pass
        except ET.ParseError:
            pass

    # 3. PrusaSlicer INI fallback: Metadata/Slic3r_PE.config
    if "Metadata/Slic3r_PE.config" in names:
        try:
            raw = zf.read("Metadata/Slic3r_PE.config").decode("utf-8", errors="ignore")
            cleaned_lines = [line.lstrip("; ").strip() for line in raw.splitlines()]
            parser = configparser.ConfigParser(strict=False)
            parser.read_string("\n".join(cleaned_lines))
            for section in parser.sections():
                m = re.match(r"object:(\d+)", section)
                if m:
                    oid = m.group(1)
                    if "name" in parser[section]:
                        names_by_id.setdefault(oid, parser[section]["name"].strip('"'))
                    if "type" in parser[section]:
                        roles_by_id.setdefault(oid, parser[section]["type"].strip('"').lower())
        except Exception:
            pass

    return roles_by_id, names_by_id, plates_by_obj_id


def _condition_mesh(
    vertices: np.ndarray,
    triangles: np.ndarray,
    transform: np.ndarray,
    unit_scale: float,
) -> tuple[trimesh.Trimesh, list[str]]:
    """Apply unit scale + affine transform, fix mirrored winding, deduplicate vertices, and clean faces."""
    warnings: list[str] = []

    verts_mm = vertices * unit_scale
    ones = np.ones((verts_mm.shape[0], 1), dtype=np.float64)
    hom = np.hstack([verts_mm, ones])
    transformed = (transform @ hom.T).T[:, :3]

    faces = triangles.copy()
    det = float(np.linalg.det(transform[:3, :3]))
    if det < 0.0:
        faces = faces[:, ::-1]
        warnings.append("Mirrored transform (det < 0) detected; inverted face winding.")

    mesh = trimesh.Trimesh(vertices=transformed, faces=faces, process=False)

    # Deduplicate vertices at tight tolerance without collapsing fine bevels/fillets
    mesh.merge_vertices(merge_tex=True, merge_norm=True, digits_vertex=8)

    # Strip degenerate and duplicate faces
    nondeg = mesh.nondegenerate_faces(height=1e-10)
    if not np.all(nondeg):
        removed = int(np.sum(~nondeg))
        mesh.update_faces(nondeg)
        warnings.append(f"Removed {removed} zero-area degenerate faces.")

    unique = mesh.unique_faces()
    if not np.all(unique):
        removed = int(np.sum(~unique))
        mesh.update_faces(unique)
        warnings.append(f"Removed {removed} duplicate faces.")

    mesh.remove_unreferenced_vertices()

    # Repair consistent winding & outward normals
    if len(mesh.faces) > 0:
        trimesh.repair.fix_winding(mesh)
        trimesh.repair.fix_normals(mesh)
        if mesh.is_watertight and mesh.volume < 0:
            mesh.invert()
            warnings.append("Inverted negative-volume watertight shell to outward normals.")

    return mesh, warnings


def _boolean_subtract(base_mesh: trimesh.Trimesh, cutters: list[trimesh.Trimesh]) -> tuple[trimesh.Trimesh, list[str]]:
    """Subtract negative-volume cutter meshes from base_mesh using available boolean backends."""
    warnings: list[str] = []
    if not cutters:
        return base_mesh, warnings

    current = base_mesh
    for idx, cutter in enumerate(cutters):
        if not cutter.is_watertight:
            warnings.append(f"Negative volume #{idx + 1} is not watertight; boolean subtraction may be imprecise.")
        try:
            res = trimesh.boolean.difference([current, cutter], engine="manifold")
            if isinstance(res, trimesh.Trimesh) and len(res.faces) > 0:
                current = res
                continue
        except Exception:
            pass

        try:
            res = trimesh.boolean.difference([current, cutter], engine="blender")
            if isinstance(res, trimesh.Trimesh) and len(res.faces) > 0:
                current = res
                continue
        except Exception as exc:
            warnings.append(
                f"Boolean subtraction failed for negative volume #{idx + 1} ({exc}); "
                "install 'manifold3d' in .venv for reliable negative-volume cutting."
            )

    return current, warnings


def _sanitize_filename(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", name.strip()).strip("._")
    return cleaned or "part"


def _strip_mesh_ext(name: str) -> str:
    """Part names may already carry a file extension (STL-derived .3mf archives
    name objects e.g. "foo.stl"); don't double it when composing output names."""
    if name.lower().endswith(".stl"):
        return name[: -len(".stl")]
    return name


def _estimate_min_fam_hint(mesh: trimesh.Trimesh) -> int:
    return 20 if len(mesh.faces) < 1500 else 50


def load_3mf_meshes(
    path: str | Path,
    *,
    split_bodies: bool = True,
    local_coords: bool = False,
    center: bool = False,
    apply_negatives: bool = False,
    include_modifiers: bool = False,
    include_non_model: bool = False,
    plate: int | None = None,
) -> list[dict[str, Any]]:
    """
    Load and condition printable solid meshes from a .3mf archive.

    Returns a list of dicts:
    {
        "name": str,
        "mesh": trimesh.Trimesh,
        "volume_mm3": float,
        "is_watertight": bool,
        "euler_number": int,
        "source_unit": str,
        "plate_id": int | None,
        "recommended_min_fam": int,
        "warnings": list[str],
    }
    """
    src_path = Path(path)
    if not src_path.exists():
        raise FileNotFoundError(f"3MF file not found: {src_path}")

    global_warnings: list[str] = []
    objects: dict[tuple[str, str], ObjectDef] = {}
    parsed_files: set[str] = set()

    with zipfile.ZipFile(src_path, "r") as zf:
        root_model = _find_root_model_path(zf)
        source_unit, build_items = _parse_model_xml(
            zf, root_model, objects, parsed_files, global_warnings
        )
        roles_by_id, names_by_id, plates_by_obj_id = _parse_slicer_metadata(zf)

    unit_scale = UNIT_TO_MM[source_unit]
    positive_instances: list[PartInstance] = []
    negative_instances_by_root: dict[str, list[PartInstance]] = {}
    skipped_modifiers = 0
    skipped_negatives = 0
    painted_supports = 0

    def _traverse(
        model_p: str,
        oid: str,
        acc_tf: np.ndarray,
        root_oid: str,
        root_name: str,
        plate_id: int | None,
    ) -> None:
        nonlocal skipped_modifiers, skipped_negatives, painted_supports
        key = (model_p, oid)
        if key not in objects:
            global_warnings.append(f"Missing object reference ({model_p}, id={oid}); skipping.")
            return

        obj = objects[key]
        if not include_non_model and obj.obj_type in NON_MODEL_OBJECT_TYPES:
            return

        role = (
            roles_by_id.get(f"{root_oid}:{oid}")
            or roles_by_id.get(oid)
            or roles_by_id.get(root_oid)
            or "normal_part"
        ).lower()

        friendly_name = (
            names_by_id.get(f"{root_oid}:{oid}")
            or names_by_id.get(oid)
            or (obj.name if obj.name != f"object_{oid}" else root_name)
        )

        # Check wipe tower heuristic by name
        if not include_modifiers and "wipe_tower" in friendly_name.lower().replace(" ", "_"):
            skipped_modifiers += 1
            return

        # Role-based exclusion applies to geometry-bearing objects only.
        # Meshless wrapper objects (group roots) are structural: their
        # object-level role may reflect just one of several grouped parts
        # (e.g. a painted support part), and excluding them would silently
        # discard sibling geometry that carries its own role.
        if (
            obj.vertices is not None
            and obj.triangles is not None
            and role in EXCLUDED_SLICER_ROLES
            and not include_modifiers
        ):
            skipped_modifiers += 1
            if role in PAINTED_SUPPORT_ROLES:
                painted_supports += 1
            return

        if obj.vertices is not None and obj.triangles is not None:
            # Check for PrusaSlicer per-triangle volume roles if present
            tri_roles = {
                tid: roles_by_id[f"{oid}:tri:{tid}"]
                for tid in range(len(obj.triangles))
                if f"{oid}:tri:{tid}" in roles_by_id
            }

            if tri_roles:
                grouped_tris: dict[str, list[int]] = {}
                for tid in range(len(obj.triangles)):
                    r = tri_roles.get(tid, role)
                    grouped_tris.setdefault(r, []).append(tid)

                for sub_role, tids in grouped_tris.items():
                    if sub_role in EXCLUDED_SLICER_ROLES and not include_modifiers:
                        skipped_modifiers += 1
                        if sub_role in PAINTED_SUPPORT_ROLES:
                            painted_supports += 1
                        continue
                    sub_mesh, m_warns = _condition_mesh(
                        obj.vertices, obj.triangles[tids], acc_tf, unit_scale
                    )
                    if len(sub_mesh.faces) == 0:
                        continue
                    inst = PartInstance(
                        name=friendly_name,
                        root_obj_id=root_oid,
                        leaf_obj_id=oid,
                        role=sub_role,
                        mesh=sub_mesh,
                        transform=acc_tf.copy(),
                        source_unit=source_unit,
                        plate_id=plate_id,
                        warnings=m_warns,
                    )
                    if sub_role in NEGATIVE_SLICER_ROLES:
                        skipped_negatives += 1
                        negative_instances_by_root.setdefault(root_oid, []).append(inst)
                    else:
                        positive_instances.append(inst)
            else:
                mesh, m_warns = _condition_mesh(obj.vertices, obj.triangles, acc_tf, unit_scale)
                if len(mesh.faces) > 0:
                    inst = PartInstance(
                        name=friendly_name,
                        root_obj_id=root_oid,
                        leaf_obj_id=oid,
                        role=role,
                        mesh=mesh,
                        transform=acc_tf.copy(),
                        source_unit=source_unit,
                        plate_id=plate_id,
                        warnings=m_warns,
                    )
                    if role in NEGATIVE_SLICER_ROLES:
                        skipped_negatives += 1
                        negative_instances_by_root.setdefault(root_oid, []).append(inst)
                    else:
                        positive_instances.append(inst)

        for comp_path, comp_id, comp_tf in obj.components:
            _traverse(comp_path, comp_id, acc_tf @ comp_tf, root_oid, root_name, plate_id)

    for b_idx, b_item in enumerate(build_items):
        if not b_item.printable and not include_modifiers:
            continue
        item_plate = plates_by_obj_id.get(b_item.obj_id)
        if plate is not None and item_plate is not None and item_plate != plate:
            continue

        root_key = (b_item.model_path, b_item.obj_id)
        root_obj = objects.get(root_key)
        root_name = names_by_id.get(b_item.obj_id) or (
            root_obj.name if root_obj else f"item_{b_idx + 1}"
        )
        start_tf = np.eye(4, dtype=np.float64) if local_coords else b_item.transform
        _traverse(b_item.model_path, b_item.obj_id, start_tf, b_item.obj_id, root_name, item_plate)

    if skipped_modifiers > 0:
        msg = f"Excluded {skipped_modifiers} slicer modifier/support/wipe volume(s)."
        if painted_supports:
            msg += f" {painted_supports} of them painted support region(s) (support enforcer/blocker)."
        global_warnings.append(msg)
    if skipped_negatives > 0 and not apply_negatives:
        global_warnings.append(
            f"Skipped {skipped_negatives} slicer negative volume(s) (pass --apply-negatives to subtract)."
        )

    results: list[dict[str, Any]] = []
    for inst in positive_instances:
        mesh = inst.mesh
        inst_warnings = list(global_warnings) + list(inst.warnings)

        if apply_negatives and inst.root_obj_id in negative_instances_by_root:
            cutters = [neg.mesh for neg in negative_instances_by_root[inst.root_obj_id]]
            mesh, bool_warns = _boolean_subtract(mesh, cutters)
            inst_warnings.extend(bool_warns)

        sub_meshes: list[trimesh.Trimesh]
        if split_bodies:
            split_list = mesh.split(only_watertight=False)
            sub_meshes = [m for m in split_list if len(m.faces) > 0] or [mesh]
        else:
            sub_meshes = [mesh]

        for s_idx, sub_m in enumerate(sub_meshes):
            part_name = inst.name if len(sub_meshes) == 1 else f"{inst.name}_body{s_idx + 1:02d}"
            bbox_center = sub_m.bounds.mean(axis=0)
            dist_from_origin = float(np.linalg.norm(bbox_center))

            if center:
                sub_m = sub_m.copy()
                sub_m.apply_translation(-bbox_center)
            elif dist_from_origin > 1000.0:
                inst_warnings.append(
                    f"Part center is {dist_from_origin:.1f} mm from origin; float32 STL export may lose "
                    "precision on curved surfaces (consider --center)."
                )

            vol = float(sub_m.volume) if sub_m.is_watertight else float(abs(sub_m.volume))
            results.append(
                {
                    "name": part_name,
                    "mesh": sub_m,
                    "volume_mm3": vol,
                    "is_watertight": bool(sub_m.is_watertight),
                    "euler_number": int(sub_m.euler_number),
                    "source_unit": inst.source_unit,
                    "plate_id": inst.plate_id,
                    "recommended_min_fam": _estimate_min_fam_hint(sub_m),
                    "warnings": inst_warnings,
                }
            )

    return results


def _build_cli() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Convert .3mf archives to conditioned binary .stl meshes for STL-to-STEP."
    )
    p.add_argument("input", type=Path, help="Input .3mf file (or directory when --batch is set)")
    p.add_argument("-o", "--out-dir", type=Path, default=None, help="Output directory")
    p.add_argument("--batch", action="store_true", help="Process all .3mf files in input directory")
    p.add_argument("--inspect", action="store_true", help="Inspect scene & part metadata without exporting")
    p.add_argument(
        "--no-split-bodies",
        action="store_true",
        help="Keep disconnected bodies inside each object together instead of splitting",
    )
    p.add_argument(
        "--merge-plate",
        action="store_true",
        help="Merge all valid printable parts into a single output .stl",
    )
    p.add_argument("--plate", type=int, default=None, help="Filter by Bambu/Orca build plate (1-indexed)")
    p.add_argument(
        "--local-coords",
        action="store_true",
        help="Strip top-level build-plate placement transforms",
    )
    p.add_argument(
        "--center",
        action="store_true",
        help="Center bounding box at origin before float32 binary STL serialization",
    )
    p.add_argument(
        "--apply-negatives",
        action="store_true",
        help="Boolean-subtract slicer negative volumes from parent parts",
    )
    p.add_argument(
        "--include-modifiers",
        action="store_true",
        help="Include slicer modifier/support/wipe volumes",
    )
    p.add_argument(
        "--include-non-model",
        action="store_true",
        help="Include non-model 3MF object types (support, surface, other)",
    )
    p.add_argument(
        "--emit-manifest",
        action="store_true",
        help="Write a JSON metadata manifest alongside exported STL(s)",
    )
    p.add_argument(
        "--strict-watertight",
        action="store_true",
        help="Exit with code 2 if any exported solid is not watertight",
    )
    return p


def _process_single_file(src: Path, args: argparse.Namespace) -> int:
    parts = load_3mf_meshes(
        src,
        split_bodies=not args.no_split_bodies and not args.merge_plate,
        local_coords=args.local_coords,
        center=args.center,
        apply_negatives=args.apply_negatives,
        include_modifiers=args.include_modifiers,
        include_non_model=args.include_non_model,
        plate=args.plate,
    )

    if not parts:
        print(f"[WARN] No printable solid parts found in {src}", file=sys.stderr)
        return 1

    if args.merge_plate and len(parts) > 1:
        merged = trimesh.util.concatenate([p["mesh"] for p in parts])
        merged_warnings = sorted({w for p in parts for w in p["warnings"]})
        parts = [
            {
                "name": src.stem,
                "mesh": merged,
                "volume_mm3": float(merged.volume) if merged.is_watertight else float(abs(merged.volume)),
                "is_watertight": bool(merged.is_watertight),
                "euler_number": int(merged.euler_number),
                "source_unit": parts[0]["source_unit"],
                "plate_id": args.plate,
                "recommended_min_fam": _estimate_min_fam_hint(merged),
                "warnings": merged_warnings,
            }
        ]

    printed_warnings: set[str] = set()
    for p in parts:
        for w in p["warnings"]:
            if w not in printed_warnings:
                print(f"[WARN] {w}", file=sys.stderr)
                printed_warnings.add(w)

    if args.inspect:
        print(f"File: {src} (unit={parts[0]['source_unit']}, parts={len(parts)})")
        for idx, p in enumerate(parts, start=1):
            m: trimesh.Trimesh = p["mesh"]
            ext = m.extents
            print(
                f"  [{idx:02d}] {p['name']}: tris={len(m.faces)}, "
                f"dims=({ext[0]:.3f} x {ext[1]:.3f} x {ext[2]:.3f}) mm, "
                f"vol={p['volume_mm3']:.3f} mm^3, watertight={p['is_watertight']}, "
                f"euler={p['euler_number']}, hinge_min_fam={p['recommended_min_fam']}"
            )
        if args.strict_watertight and any(not p["is_watertight"] for p in parts):
            return 2
        return 0

    out_dir = args.out_dir if args.out_dir is not None else src.parent
    out_dir.mkdir(parents=True, exist_ok=True)

    manifest_entries: list[dict[str, Any]] = []
    non_watertight_found = False

    for idx, p in enumerate(parts, start=1):
        m: trimesh.Trimesh = p["mesh"]
        if not p["is_watertight"]:
            non_watertight_found = True

        safe_name = _strip_mesh_ext(_sanitize_filename(p["name"]))
        if len(parts) == 1 and safe_name.lower() == src.stem.lower():
            out_name = f"{src.stem}.stl"
        elif len(parts) == 1:
            out_name = f"{src.stem}__{safe_name}.stl"
        else:
            out_name = f"{src.stem}__part{idx:02d}_{safe_name}.stl"

        out_path = out_dir / out_name
        m.export(out_path, file_type="stl")

        ext = m.extents
        print(
            f"[OK] {out_path} | tris={len(m.faces)} | "
            f"dims=({ext[0]:.3f}, {ext[1]:.3f}, {ext[2]:.3f}) mm | "
            f"watertight={p['is_watertight']} | min_fam={p['recommended_min_fam']}"
        )

        manifest_entries.append(
            {
                "output_stl": out_path.name,
                "part_name": p["name"],
                "source_unit": p["source_unit"],
                "plate_id": p["plate_id"],
                "triangles": int(len(m.faces)),
                "vertices": int(len(m.vertices)),
                "extents_mm": [round(float(x), 6) for x in ext],
                "volume_mm3": round(float(p["volume_mm3"]), 6),
                "is_watertight": p["is_watertight"],
                "euler_number": p["euler_number"],
                "recommended_min_fam": p["recommended_min_fam"],
                "warnings": p["warnings"],
            }
        )

    if args.emit_manifest:
        manifest_path = out_dir / f"{src.stem}.3mf.json"
        manifest_path.write_text(
            json.dumps(
                {
                    "source_3mf": src.name,
                    "parts": manifest_entries,
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        print(f"[OK] Manifest written: {manifest_path}")

    if args.strict_watertight and non_watertight_found:
        print("[ERROR] Strict watertight check failed on one or more parts.", file=sys.stderr)
        return 2

    return 0


# Expected failure modes when opening a .3mf: missing file, not-a-zip,
# corrupt/unexpected XML, malformed transform/attributes. The CLI reports
# these as clean [ERROR] lines (exit 1) instead of raw tracebacks; anything
# unexpected still propagates (fail loudly on genuine bugs).
_EXPECTED_OPEN_ERRORS = (
    FileNotFoundError,
    zipfile.BadZipFile,
    ET.ParseError,
    ValueError,
    KeyError,
)


def _process_guarded(src: Path, args: argparse.Namespace) -> int:
    try:
        return _process_single_file(src, args)
    except _EXPECTED_OPEN_ERRORS as exc:
        print(f"[ERROR] {src}: {exc}", file=sys.stderr)
        return 1


def main(argv: list[str] | None = None) -> int:
    parser = _build_cli()
    args = parser.parse_args(argv)

    if args.batch:
        if not args.input.is_dir():
            print(f"[ERROR] --batch requires a directory: {args.input}", file=sys.stderr)
            return 1
        files = sorted(args.input.glob("*.3mf"))
        if not files:
            print(f"[WARN] No .3mf files found in {args.input}", file=sys.stderr)
            return 1
        rc = 0
        for f in files:
            rc = max(rc, _process_guarded(f, args))
        return rc

    return _process_guarded(args.input, args)


if __name__ == "__main__":
    raise SystemExit(main())
