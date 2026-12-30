"""J.A.R.V.I.S. 2.3 — Modular 3D Holographic Armor Assembly Engine.

Provides:
- Complete 46-component modular humanoid armor registry across HEAD, TORSO, ARMS, HANDS, and LOWER BODY
- Real 3D mesh representation (`Mesh3D`) with binary GLB (glTF 2.0) & JSON GLTF loader
- Clearly labeled procedural 3D placeholder geometry when `.glb` model assets are not supplied
- Smart Snap-to-Assembly validation (parent prerequisite, 3D Euclidean position tolerance, 3D angular tolerance)
- All 6 assembly workflow modes:
  - MODE A: HOLOGRAM_WORKSHOP
  - MODE B: MANUAL_ASSEMBLY
  - MODE C: EXPLODED_VIEW
  - MODE D: AUTOMATIC_ASSEMBLY
  - MODE E: INSPECTION
  - MODE F: COMPLETED_ARMOR
"""

from __future__ import annotations

import json
import logging
import math
import struct
import threading
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Optional

import numpy as np

logger = logging.getLogger("jarvis.armor")

DEFAULT_MODELS_DIR = Path(__file__).resolve().parent.parent / "assets" / "armor_models"


class ArmorSection(str, Enum):
    HEAD = "HEAD"
    TORSO = "TORSO"
    ARMS = "ARMS"
    HANDS = "HANDS"
    LOWER_BODY = "LOWER_BODY"


class AssemblyState(str, Enum):
    FLOATING = "FLOATING"
    SELECTED = "SELECTED"
    ALIGNING = "ALIGNING"
    ATTACHED = "ATTACHED"


class WorkshopMode(str, Enum):
    HOLOGRAM_WORKSHOP = "HOLOGRAM_WORKSHOP"
    MANUAL_ASSEMBLY = "MANUAL_ASSEMBLY"
    EXPLODED_VIEW = "EXPLODED_VIEW"
    AUTOMATIC_ASSEMBLY = "AUTOMATIC_ASSEMBLY"
    INSPECTION = "INSPECTION"
    COMPLETED_ARMOR = "COMPLETED_ARMOR"


@dataclass
class PbrMaterialData:
    """glTF 2.0 Metallic-Roughness PBR material parameters and decoded RGBA textures."""

    name: str = "default_pbr"
    base_color_factor: tuple[float, float, float, float] = (0.72, 0.14, 0.16, 1.0)
    metallic_factor: float = 0.88
    roughness_factor: float = 0.24
    emissive_factor: tuple[float, float, float] = (0.0, 0.0, 0.0)
    base_color_texture_rgba: Optional[np.ndarray] = None        # HxWx4 uint8
    metallic_roughness_texture_rgba: Optional[np.ndarray] = None  # HxWx4 uint8 (G=roughness, B=metallic)
    normal_texture_rgba: Optional[np.ndarray] = None            # HxWx4 uint8


@dataclass
class Mesh3D:
    """True 3D mesh containing vertices (Nx3 float32), normals, UVs, PBR material, faces, and edges."""

    vertices: np.ndarray  # shape (N, 3)
    faces: list[tuple[int, ...]]
    edges: list[tuple[int, int]]
    source: str = "PLACEHOLDER_GEOMETRY"
    model_path: str = ""
    normals: Optional[np.ndarray] = None  # shape (N, 3) float32
    uvs: Optional[np.ndarray] = None      # shape (N, 2) float32
    material: Optional[PbrMaterialData] = None


@dataclass
class ArmorComponent:
    component_id: str
    display_name: str
    section: ArmorSection
    model_ref: str
    target_position: tuple[float, float, float]
    target_rotation: tuple[float, float, float] = (0.0, 0.0, 0.0)
    scale: tuple[float, float, float] = (1.0, 1.0, 1.0)
    exploded_offset: tuple[float, float, float] = (0.0, 0.0, 0.0)
    floating_position: tuple[float, float, float] = (0.0, 0.0, 0.0)
    position: tuple[float, float, float] = (0.0, 0.0, 0.0)
    rotation: tuple[float, float, float] = (0.0, 0.0, 0.0)
    position_tolerance: float = 0.24
    rotation_tolerance: float = 28.0  # degrees
    parent_id: Optional[str] = None
    state: AssemblyState = AssemblyState.FLOATING
    mesh_shape: str = "box"
    dimensions: tuple[float, float, float] = (0.2, 0.2, 0.2)
    accent_color: str = "#38BDF8"
    asset_status: str = "PLACEHOLDER_GEOMETRY"
    mesh: Optional[Mesh3D] = None
    snap_progress: float = 0.0  # 0..1 smooth animation lerp

    def reset_to_floating(self) -> None:
        self.position = self.floating_position
        self.rotation = (0.0, 0.0, 0.0)
        self.state = AssemblyState.FLOATING
        self.snap_progress = 0.0

    def set_to_exploded(self) -> None:
        tx, ty, tz = self.target_position
        ox, oy, oz = self.exploded_offset
        self.position = (tx + ox, ty + oy, tz + oz)
        self.rotation = self.target_rotation
        self.state = AssemblyState.FLOATING
        self.snap_progress = 0.0

    def set_to_attached(self) -> None:
        self.position = self.target_position
        self.rotation = self.target_rotation
        self.state = AssemblyState.ATTACHED
        self.snap_progress = 1.0


@dataclass(frozen=True)
class AttachmentValidation:
    valid: bool
    aligned: bool
    position_error: float
    rotation_error: float
    alignment_ratio: float  # 0.0 (far) -> 1.0 (exact match)
    reason: str
    parent_missing: Optional[str] = None


# ── Procedural 3D Placeholder Geometry Builders ──────────────────────────────


def _make_box_mesh(w: float, h: float, d: float) -> Mesh3D:
    hx, hy, hz = w / 2.0, h / 2.0, d / 2.0
    verts = np.array(
        [
            [-hx, -hy, -hz],
            [hx, -hy, -hz],
            [hx, hy, -hz],
            [-hx, hy, -hz],
            [-hx, -hy, hz],
            [hx, -hy, hz],
            [hx, hy, hz],
            [-hx, hy, hz],
        ],
        dtype=np.float32,
    )
    faces = [
        (0, 1, 2, 3),
        (4, 5, 6, 7),
        (0, 1, 5, 4),
        (2, 3, 7, 6),
        (0, 3, 7, 4),
        (1, 2, 6, 5),
    ]
    edges = [
        (0, 1), (1, 2), (2, 3), (3, 0),
        (4, 5), (5, 6), (6, 7), (7, 4),
        (0, 4), (1, 5), (2, 6), (3, 7),
    ]
    return Mesh3D(vertices=verts, faces=faces, edges=edges, source="PLACEHOLDER_GEOMETRY")


def _make_cylinder_mesh(rx: float, h: float, rz: float, segments: int = 10) -> Mesh3D:
    hy = h / 2.0
    verts_list: list[list[float]] = []
    for y in (-hy, hy):
        for i in range(segments):
            ang = 2.0 * math.pi * i / segments
            verts_list.append([math.cos(ang) * rx, y, math.sin(ang) * rz])
    verts = np.array(verts_list, dtype=np.float32)
    faces: list[tuple[int, ...]] = []
    edges: list[tuple[int, int]] = []
    for i in range(segments):
        nxt = (i + 1) % segments
        faces.append((i, nxt, segments + nxt, segments + i))
        edges.append((i, nxt))
        edges.append((segments + i, segments + nxt))
        edges.append((i, segments + i))
    faces.append(tuple(range(segments)))
    faces.append(tuple(range(segments, 2 * segments)))
    return Mesh3D(vertices=verts, faces=faces, edges=edges, source="PLACEHOLDER_GEOMETRY")


def _make_sphere_mesh(rx: float, ry: float, rz: float, rings: int = 5, segs: int = 10) -> Mesh3D:
    verts_list: list[list[float]] = [[0.0, ry, 0.0]]
    for r in range(1, rings):
        phi = math.pi * r / rings
        y = math.cos(phi) * ry
        rad = math.sin(phi)
        for s in range(segs):
            theta = 2.0 * math.pi * s / segs
            verts_list.append([math.cos(theta) * rad * rx, y, math.sin(theta) * rad * rz])
    verts_list.append([0.0, -ry, 0.0])
    verts = np.array(verts_list, dtype=np.float32)

    faces: list[tuple[int, ...]] = []
    edges_set: set[tuple[int, int]] = set()

    def _add_edge(a: int, b: int) -> None:
        edges_set.add((min(a, b), max(a, b)))

    # Top cap
    for s in range(segs):
        nxt = (s + 1) % segs
        a, b, c = 0, 1 + s, 1 + nxt
        faces.append((a, b, c))
        _add_edge(a, b)
        _add_edge(b, c)
    # Middle quads
    for r in range(rings - 2):
        row1 = 1 + r * segs
        row2 = 1 + (r + 1) * segs
        for s in range(segs):
            nxt = (s + 1) % segs
            p1, p2, p3, p4 = row1 + s, row1 + nxt, row2 + nxt, row2 + s
            faces.append((p1, p2, p3, p4))
            _add_edge(p1, p2)
            _add_edge(p1, p4)
            _add_edge(p4, p3)
    # Bottom cap
    bottom = len(verts_list) - 1
    last_row = 1 + (rings - 2) * segs
    for s in range(segs):
        nxt = (s + 1) % segs
        a, b, c = bottom, last_row + nxt, last_row + s
        faces.append((a, b, c))
        _add_edge(a, b)
        _add_edge(b, c)

    return Mesh3D(vertices=verts, faces=faces, edges=sorted(edges_set), source="PLACEHOLDER_GEOMETRY")


def _make_ring_mesh(radius: float, thickness: float, depth: float, segments: int = 14) -> Mesh3D:
    inner = max(0.01, radius - thickness)
    hz = depth / 2.0
    verts_list: list[list[float]] = []
    for z in (-hz, hz):
        for r in (radius, inner):
            for i in range(segments):
                ang = 2.0 * math.pi * i / segments
                verts_list.append([math.cos(ang) * r, math.sin(ang) * r, z])
    verts = np.array(verts_list, dtype=np.float32)
    faces: list[tuple[int, ...]] = []
    edges: list[tuple[int, int]] = []
    for i in range(segments):
        nxt = (i + 1) % segments
        # Front ring face
        o1, o2 = 2 * segments + i, 2 * segments + nxt
        i1, i2 = 3 * segments + i, 3 * segments + nxt
        faces.append((o1, o2, i2, i1))
        edges.extend([(o1, o2), (i1, i2), (o1, i1)])
        # Outer rim
        bo1, bo2 = i, nxt
        faces.append((bo1, bo2, o2, o1))
        edges.extend([(bo1, bo2), (bo1, o1)])
    return Mesh3D(vertices=verts, faces=faces, edges=edges, source="PLACEHOLDER_GEOMETRY")


def build_procedural_3d_mesh(shape: str, dims: tuple[float, float, float]) -> Mesh3D:
    w, h, d = dims
    s = shape.lower()
    if s == "sphere":
        return _make_sphere_mesh(w / 2.0, h / 2.0, d / 2.0)
    if s == "cylinder":
        return _make_cylinder_mesh(w / 2.0, h, d / 2.0)
    if s == "ring":
        return _make_ring_mesh(radius=w / 2.0, thickness=w * 0.22, depth=d)
    return _make_box_mesh(w, h, d)


# ── Real Binary GLB / JSON GLTF 2.0 Mesh Loader ────────────────────────────



def validate_glb_asset(path: Path, expected_sha256: Optional[str] = None) -> tuple[bool, str]:
    """Validate a binary glTF 2.0 (.glb) or .gltf 3D model before loading (size, header, checksum, finite geometry)."""
    import hashlib
    if not path.exists() or not path.is_file():
        return False, f"Asset not found: {path.name}"
    size = path.stat().st_size
    if size < 20 or size > 25 * 1024 * 1024:
        return False, f"Invalid asset size ({size} bytes) for {path.name}"
    raw = path.read_bytes()
    if expected_sha256:
        actual_sha = hashlib.sha256(raw).hexdigest()
        if actual_sha != expected_sha256:
            return False, f"SHA-256 checksum mismatch for {path.name}"
    if path.suffix.lower() == ".glb":
        if raw[:4] != b"glTF":
            return False, f"Invalid GLB magic header in {path.name}"
        version, total_len = struct.unpack_from("<II", raw, 4)
        if version != 2 or total_len > len(raw):
            return False, f"Corrupted GLB version/length in {path.name}"
    return True, "OK"

def load_glb_or_gltf_mesh(path: Path) -> Mesh3D:
    """Load real 3D vertices and triangle indices from a glTF 2.0 `.glb` or `.gltf` file."""
    if not path.exists() or not path.is_file():
        raise FileNotFoundError(f"3D model asset not found: {path}")

    suffix = path.suffix.lower()
    bin_blob = b""
    if suffix == ".glb":
        raw = path.read_bytes()
        if len(raw) < 20 or raw[:4] != b"glTF":
            raise ValueError(f"Invalid GLB header in {path.name}")
        _version, _total_len = struct.unpack_from("<II", raw, 4)
        offset = 12
        gltf_json: Optional[dict[str, Any]] = None
        while offset + 8 <= len(raw):
            chunk_len, chunk_type = struct.unpack_from("<II", raw, offset)
            offset += 8
            chunk_data = raw[offset : offset + chunk_len]
            offset += chunk_len
            if chunk_type == 0x4E4F534A:  # JSON
                gltf_json = json.loads(chunk_data.decode("utf-8"))
            elif chunk_type == 0x004E4942:  # BIN
                bin_blob = chunk_data
        if gltf_json is None:
            raise ValueError(f"GLB file {path.name} missing JSON chunk")
    elif suffix == ".gltf":
        gltf_json = json.loads(path.read_text(encoding="utf-8"))
        buffers = gltf_json.get("buffers") or []
        if buffers and "uri" in buffers[0]:
            uri = str(buffers[0]["uri"])
            if uri.startswith("data:"):
                import base64
                bin_blob = base64.b64decode(uri.split(",", 1)[1])
            else:
                bin_path = (path.parent / uri).resolve()
                if bin_path.exists():
                    bin_blob = bin_path.read_bytes()
    else:
        raise ValueError(f"Unsupported 3D model format '{suffix}' (expected .glb or .gltf)")

    meshes = gltf_json.get("meshes") or []
    accessors = gltf_json.get("accessors") or []
    buffer_views = gltf_json.get("bufferViews") or []
    if not meshes or not accessors or not buffer_views:
        raise ValueError(f"glTF asset {path.name} contains no mesh geometry")

    prim = (meshes[0].get("primitives") or [{}])[0]
    pos_idx = (prim.get("attributes") or {}).get("POSITION")
    if pos_idx is None:
        raise ValueError(f"glTF asset {path.name} missing POSITION attribute")

    pos_acc = accessors[int(pos_idx)]
    pos_bv = buffer_views[int(pos_acc["bufferView"])]
    pos_off = int(pos_bv.get("byteOffset", 0)) + int(pos_acc.get("byteOffset", 0))
    pos_count = int(pos_acc["count"])
    verts = np.frombuffer(bin_blob, dtype="<f4", count=pos_count * 3, offset=pos_off).reshape((pos_count, 3)).copy()

    faces: list[tuple[int, ...]] = []
    edges_set: set[tuple[int, int]] = set()
    idx_acc_id = prim.get("indices")
    if idx_acc_id is not None:
        idx_acc = accessors[int(idx_acc_id)]
        idx_bv = buffer_views[int(idx_acc["bufferView"])]
        idx_off = int(idx_bv.get("byteOffset", 0)) + int(idx_acc.get("byteOffset", 0))
        ctype = int(idx_acc.get("componentType", 5123))
        dtype = {5121: "<u1", 5123: "<u2", 5125: "<u4"}.get(ctype, "<u2")
        indices = np.frombuffer(bin_blob, dtype=dtype, count=int(idx_acc["count"]), offset=idx_off)
        for i in range(0, len(indices) - 2, 3):
            a, b, c = int(indices[i]), int(indices[i + 1]), int(indices[i + 2])
            faces.append((a, b, c))
            edges_set.add((min(a, b), max(a, b)))
            edges_set.add((min(b, c), max(b, c)))
            edges_set.add((min(c, a), max(c, a)))
    else:
        for i in range(0, pos_count - 2, 3):
            faces.append((i, i + 1, i + 2))
            edges_set.add((i, i + 1))
            edges_set.add((i + 1, i + 2))
            edges_set.add((i, i + 2))

    # Parse per-vertex NORMAL (or compute smooth normals)
    attrs = prim.get("attributes") or {}
    normals: Optional[np.ndarray] = None
    norm_idx = attrs.get("NORMAL")
    if norm_idx is not None:
        norm_acc = accessors[int(norm_idx)]
        norm_bv = buffer_views[int(norm_acc["bufferView"])]
        norm_off = int(norm_bv.get("byteOffset", 0)) + int(norm_acc.get("byteOffset", 0))
        norm_count = int(norm_acc["count"])
        if norm_count == pos_count:
            normals = np.frombuffer(bin_blob, dtype="<f4", count=norm_count * 3, offset=norm_off).reshape((norm_count, 3)).copy()

    if normals is None:
        normals = np.zeros_like(verts, dtype=np.float32)
        for f in faces:
            if len(f) < 3:
                continue
            i0, i1, i2 = f[0], f[1], f[2]
            if i0 < pos_count and i1 < pos_count and i2 < pos_count:
                fn = np.cross(verts[i1] - verts[i0], verts[i2] - verts[i0])
                normals[i0] += fn
                normals[i1] += fn
                normals[i2] += fn
        lens = np.linalg.norm(normals, axis=1, keepdims=True)
        lens[lens < 1e-6] = 1.0
        normals = (normals / lens).astype(np.float32)

    # Parse TEXCOORD_0 (or synthesize cylindrical UVs)
    uvs: Optional[np.ndarray] = None
    uv_idx = attrs.get("TEXCOORD_0")
    if uv_idx is not None:
        uv_acc = accessors[int(uv_idx)]
        uv_bv = buffer_views[int(uv_acc["bufferView"])]
        uv_off = int(uv_bv.get("byteOffset", 0)) + int(uv_acc.get("byteOffset", 0))
        uv_count = int(uv_acc["count"])
        if uv_count == pos_count:
            uvs = np.frombuffer(bin_blob, dtype="<f4", count=uv_count * 2, offset=uv_off).reshape((uv_count, 2)).copy()
    if uvs is None:
        vmin = verts.min(axis=0)
        vspan = np.maximum(verts.max(axis=0) - vmin, 1e-5)
        u = np.arctan2(verts[:, 0], verts[:, 2] + 1e-5) / (2.0 * math.pi) + 0.5
        v = (verts[:, 1] - vmin[1]) / vspan[1]
        uvs = np.stack([u, v], axis=1).astype(np.float32)

    # Parse actual glTF 2.0 PBR Metallic-Roughness material & embedded PNG/JPEG textures
    material_data: Optional[PbrMaterialData] = None
    materials = gltf_json.get("materials") or []
    textures = gltf_json.get("textures") or []
    images = gltf_json.get("images") or []
    mat_idx = prim.get("material")
    if mat_idx is not None and 0 <= int(mat_idx) < len(materials):
        mat_raw = materials[int(mat_idx)]
        pbr = mat_raw.get("pbrMetallicRoughness") or {}
        bcf = pbr.get("baseColorFactor") or [0.72, 0.14, 0.16, 1.0]
        ef = mat_raw.get("emissiveFactor") or [0.0, 0.0, 0.0]

        def _decode_texture(tex_info: Optional[dict[str, Any]]) -> Optional[np.ndarray]:
            if not isinstance(tex_info, dict) or "index" not in tex_info:
                return None
            t_idx = int(tex_info["index"])
            if not (0 <= t_idx < len(textures)):
                return None
            img_idx = textures[t_idx].get("source")
            if img_idx is None or not (0 <= int(img_idx) < len(images)):
                return None
            img_desc = images[int(img_idx)]
            img_bytes: Optional[bytes] = None
            if "bufferView" in img_desc:
                bv = buffer_views[int(img_desc["bufferView"])]
                b_off = int(bv.get("byteOffset", 0))
                b_len = int(bv.get("byteLength", 0))
                img_bytes = bin_blob[b_off : b_off + b_len]
            elif "uri" in img_desc:
                uri_s = str(img_desc["uri"])
                if uri_s.startswith("data:"):
                    import base64
                    img_bytes = base64.b64decode(uri_s.split(",", 1)[1])
                else:
                    ip = (path.parent / uri_s).resolve()
                    if ip.exists():
                        img_bytes = ip.read_bytes()
            if not img_bytes:
                return None
            try:
                import io
                from PIL import Image
                with Image.open(io.BytesIO(img_bytes)) as im:
                    return np.asarray(im.convert("RGBA"), dtype=np.uint8)
            except Exception:
                return None

        material_data = PbrMaterialData(
            name=str(mat_raw.get("name") or f"mat_{path.stem}"),
            base_color_factor=(float(bcf[0]), float(bcf[1]), float(bcf[2]), float(bcf[3]) if len(bcf) > 3 else 1.0),
            metallic_factor=float(pbr.get("metallicFactor", 0.86)),
            roughness_factor=float(pbr.get("roughnessFactor", 0.25)),
            emissive_factor=(float(ef[0]), float(ef[1]), float(ef[2])),
            base_color_texture_rgba=_decode_texture(pbr.get("baseColorTexture")),
            metallic_roughness_texture_rgba=_decode_texture(pbr.get("metallicRoughnessTexture")),
            normal_texture_rgba=_decode_texture(mat_raw.get("normalTexture")),
        )

    return Mesh3D(
        vertices=verts,
        faces=faces,
        edges=sorted(edges_set),
        source="GLTF_ASSET",
        model_path=str(path),
        normals=normals,
        uvs=uvs,
        material=material_data,
    )




@dataclass(frozen=True)
class ArmorSuitProfile:
    suit_id: str
    designation: str
    codename: str
    material: str
    power_core: str
    key_systems: tuple[str, ...]
    primary_color: str = "#38BDF8"
    secondary_color: str = "#22D3EE"
    scale_multiplier: float = 1.0
    glow_color: str = "#22D3EE"
    hologram_style: str = "CLASSIC_CALIBRATION_RINGS"
    proportion_xyz: tuple[float, float, float] = (1.0, 1.0, 1.0)
    reactor_output_mw: float = 3.0
    armor_integrity_pct: float = 100.0
    particle_style: str = "TECH_DUST"
    power_distribution: tuple[tuple[str, int], ...] = (
        ("Repulsors", 82),
        ("Flight Thrusters", 76),
        ("Life Support", 95),
        ("Targeting HUD", 88),
        ("Core Reserve", 90),
    )
    blueprint_notes: str = "Standard Stark Industries modular titanium-alloy chassis."
    real_primary_color: str = "#B91C1C"
    real_secondary_color: str = "#D97706"
    real_joint_color: str = "#334155"
    real_emissive_color: str = "#38BDF8"


SUIT_CATALOG: tuple[ArmorSuitProfile, ...] = (
    ArmorSuitProfile(
        suit_id="mark_1",
        designation="MARK I",
        codename="Prototype Cave-Forge Armor",
        material="Hammered Iron-Steel Alloy Plates",
        power_core="Miniaturized Palladium Arc Reactor Mk I",
        key_systems=("Twin Flamethrowers", "Single-Shot Forearm Rocket", "Pneumatic Exoskeleton", "Emergency Jet Boots"),
        primary_color="#F97316",
        secondary_color="#FDBA74",
        scale_multiplier=1.10,
        glow_color="#FB923C",
        hologram_style="INDUSTRIAL_BLUEPRINT_FORGE",
        proportion_xyz=(1.12, 1.04, 1.12),
        reactor_output_mw=1.2,
        armor_integrity_pct=78.0,
        particle_style="FORGE_SPARKS",
        power_distribution=(
            ("Flamethrowers", 74),
            ("Jet Boosters", 58),
            ("Pneumatic Drive", 82),
            ("Manual Optics", 45),
            ("Core Reserve", 62),
        ),
        blueprint_notes="Hand-forged mechanical prototype: exposed hydraulic linkages, riveted iron plates, industrial schematic grid.",
        real_primary_color="#6B7280",
        real_secondary_color="#4B5563",
        real_joint_color="#1F2937",
        real_emissive_color="#FB923C",
    ),
    ArmorSuitProfile(
        suit_id="mark_3",
        designation="MARK III",
        codename="Classic Gold-Titanium Alloy",
        material="Gold-Titanium Alloy (Icing-Resistant)",
        power_core="Palladium Arc Reactor Mk II",
        key_systems=("Palm Repulsors", "Shoulder Micro-Missiles", "Forearm Anti-Tank Missile", "Flight Stabilizers"),
        primary_color="#EF4444",
        secondary_color="#F59E0B",
        scale_multiplier=1.0,
        glow_color="#38BDF8",
        hologram_style="CLASSIC_CALIBRATION_RINGS",
        proportion_xyz=(1.00, 1.00, 1.00),
        reactor_output_mw=3.0,
        armor_integrity_pct=96.0,
        particle_style="CALIBRATION_MOTES",
        power_distribution=(
            ("Repulsors", 86),
            ("Flight Stabilizers", 90),
            ("Life Support", 95),
            ("Targeting HUD", 88),
            ("Core Reserve", 84),
        ),
        blueprint_notes="Classic red-and-gold aviation chassis with circular Mk II Arc Reactor and anti-icing gold-titanium shell.",
        real_primary_color="#B91C1C",
        real_secondary_color="#D97706",
        real_joint_color="#334155",
        real_emissive_color="#38BDF8",
    ),
    ArmorSuitProfile(
        suit_id="mark_7",
        designation="MARK VII",
        codename="Rapid-Deploy Combat Armor",
        material="Reinforced Gold-Titanium Composite",
        power_core="Vibranium-Synthesized New Element Core",
        key_systems=("High-Output Chest Unibeam", "Wrist Laser Cutters", "Shoulder Pod Missiles", "Heavy Thruster Pack"),
        primary_color="#38BDF8",
        secondary_color="#EF4444",
        scale_multiplier=1.02,
        glow_color="#22D3EE",
        hologram_style="COMBAT_THRUSTER_PODS",
        proportion_xyz=(1.06, 1.02, 1.05),
        reactor_output_mw=5.4,
        armor_integrity_pct=98.0,
        particle_style="COMBAT_PLASMA",
        power_distribution=(
            ("Chest Unibeam", 94),
            ("Heavy Thrusters", 92),
            ("Laser Cutters", 85),
            ("Pod Missiles", 89),
            ("Core Reserve", 91),
        ),
        blueprint_notes="Autonomous pod-deployed combat frame with reinforced dorsal boosters and multi-target shoulder launchers.",
        real_primary_color="#DC2626",
        real_secondary_color="#F59E0B",
        real_joint_color="#475569",
        real_emissive_color="#22D3EE",
    ),
    ArmorSuitProfile(
        suit_id="mark_42",
        designation="MARK XLII (42)",
        codename="Autonomous Prehensile Propulsion Suit",
        material="Modular Lightweight Titanium Matrix",
        power_core="Distributed Micro-Repulsor Core",
        key_systems=("Autonomous Flying Armor Modules", "Gesture-Guided Assembly", "Modular Limb Lock", "Pulse Bolts"),
        primary_color="#F59E0B",
        secondary_color="#EF4444",
        scale_multiplier=1.0,
        glow_color="#38BDF8",
        hologram_style="PREHENSILE_FLIGHT_LINKS",
        proportion_xyz=(0.99, 1.00, 0.98),
        reactor_output_mw=6.2,
        armor_integrity_pct=92.0,
        particle_style="PREHENSILE_VECTORS",
        power_distribution=(
            ("Modular Flight", 96),
            ("Prehensile Sync", 94),
            ("Pulse Bolts", 82),
            ("Remote Telemetry", 95),
            ("Core Reserve", 86),
        ),
        blueprint_notes="Independent self-propelled armor segments synchronized via subcutaneous neural/gesture homing transmitters.",
        real_primary_color="#D97706",
        real_secondary_color="#B91C1C",
        real_joint_color="#334155",
        real_emissive_color="#38BDF8",
    ),
    ArmorSuitProfile(
        suit_id="mark_44",
        designation="MARK XLIV (HULKBUSTER)",
        codename="Heavy Modular Exo-Frame",
        material="Ultra-Dense Layered Titanium-Carbide",
        power_core="Multi-Node High-Output Arc Array",
        key_systems=("Jackhammer Gauntlet", "Reinforced Hydraulic Limbs", "Orbital Spare-Part Pod", "Heavy Repulsor Cannon"),
        primary_color="#F97316",
        secondary_color="#EF4444",
        scale_multiplier=1.18,
        glow_color="#FDE047",
        hologram_style="HULKBUSTER_EXO_ARRAY",
        proportion_xyz=(1.24, 1.12, 1.22),
        reactor_output_mw=11.8,
        armor_integrity_pct=100.0,
        particle_style="HEAVY_SEISMIC",
        power_distribution=(
            ("Hydraulic Force", 99),
            ("Multi-Arc Array", 98),
            ("Repulsor Cannon", 93),
            ("Veronica Pod Link", 91),
            ("Core Reserve", 95),
        ),
        blueprint_notes="Heavy containment exo-chassis powered by 11 distributed Arc Reactor nodes with orbital Veronica replacement feed.",
        real_primary_color="#991B1B",
        real_secondary_color="#CA8A04",
        real_joint_color="#27272A",
        real_emissive_color="#FEF08A",
    ),
    ArmorSuitProfile(
        suit_id="mark_50",
        designation="MARK L (50)",
        codename="Bleeding Edge Nanotech",
        material="Programmable Nanoparticle Housing",
        power_core="Chest-Mounted Nanotech Housing Core",
        key_systems=("Nano-Repulsor Wings", "Form-Shifting Energy Blades", "Hard-Light Shield", "Micro-Thruster Array"),
        primary_color="#F59E0B",
        secondary_color="#22D3EE",
        scale_multiplier=0.98,
        glow_color="#67E8F9",
        hologram_style="NANOTECH_REPULSOR_WINGS",
        proportion_xyz=(0.95, 1.02, 0.94),
        reactor_output_mw=14.5,
        armor_integrity_pct=99.0,
        particle_style="NANOTECH_SWARM",
        power_distribution=(
            ("Nano Morphing", 98),
            ("Repulsor Wings", 95),
            ("Energy Blades", 92),
            ("Hard-Light Shield", 94),
            ("Core Reserve", 96),
        ),
        blueprint_notes="Bleeding Edge programmable nanoparticle matrix capable of instantaneous weapon, wing, and shield reformation.",
        real_primary_color="#DC2626",
        real_secondary_color="#F59E0B",
        real_joint_color="#1E293B",
        real_emissive_color="#67E8F9",
    ),
    ArmorSuitProfile(
        suit_id="mark_85",
        designation="MARK LXXXV (85)",
        codename="Ultimate Endgame Nano-Armor",
        material="Enhanced Gold-Titanium Nanostructure",
        power_core="High-Capacity Endgame Arc Core",
        key_systems=("Back Lightning Refocuser", "Holo-Energy Shield", "Heavy Repulsor Array", "Nano-Gauntlet Matrix"),
        primary_color="#EF4444",
        secondary_color="#FACC15",
        scale_multiplier=1.0,
        glow_color="#38BDF8",
        hologram_style="ENDGAME_LIGHTNING_REFOCUSER",
        proportion_xyz=(1.02, 1.03, 1.01),
        reactor_output_mw=18.2,
        armor_integrity_pct=100.0,
        particle_style="ENDGAME_ARC_FIELD",
        power_distribution=(
            ("Lightning Refocuser", 99),
            ("Holo-Energy Shield", 98),
            ("Heavy Repulsors", 97),
            ("Nano-Gauntlet", 96),
            ("Core Reserve", 99),
        ),
        blueprint_notes="Apex Stark Industries gold-titanium nanostructure featuring dorsal 6-node Lightning Refocuser & energy shielding.",
        real_primary_color="#B91C1C",
        real_secondary_color="#EAB308",
        real_joint_color="#1F2937",
        real_emissive_color="#38BDF8",
    ),
)

# ── Complete 46-Component Humanoid Armor Blueprint ─────────────────────────


def build_default_armor_components() -> list[ArmorComponent]:
    """Build the complete 46-component modular humanoid armor covering HEAD, TORSO, ARMS, HANDS, and LOWER BODY."""
    specs: list[dict[str, Any]] = [
        # ── TORSO (Root Core) ──────────────────────────────────────────────
        {"id": "torso_chest_front", "name": "Front Chest Armor", "sec": ArmorSection.TORSO, "pos": (0.0, 0.72, 0.08), "exp": (0.0, 0.15, 0.55), "flt": (-1.35, 0.95, 0.2), "parent": None, "shape": "box", "dims": (0.58, 0.44, 0.20), "color": "#38BDF8"},
        {"id": "torso_arc_reactor", "name": "Arc Reactor Housing", "sec": ArmorSection.TORSO, "pos": (0.0, 0.75, 0.21), "exp": (0.0, 0.18, 0.95), "flt": (1.35, 1.05, 0.35), "parent": "torso_chest_front", "shape": "ring", "dims": (0.18, 0.18, 0.07), "color": "#22D3EE"},
        {"id": "torso_back_armor", "name": "Back Armor", "sec": ArmorSection.TORSO, "pos": (0.0, 0.72, -0.14), "exp": (0.0, 0.12, -0.65), "flt": (-1.45, 0.55, -0.25), "parent": "torso_chest_front", "shape": "box", "dims": (0.54, 0.48, 0.16), "color": "#38BDF8"},
        {"id": "torso_shoulder_conn_left", "name": "Left Shoulder Connector", "sec": ArmorSection.TORSO, "pos": (-0.36, 0.90, 0.0), "exp": (-0.45, 0.25, 0.0), "flt": (-1.55, 1.25, 0.1), "parent": "torso_chest_front", "shape": "cylinder", "dims": (0.14, 0.16, 0.14), "color": "#22D3EE"},
        {"id": "torso_shoulder_conn_right", "name": "Right Shoulder Connector", "sec": ArmorSection.TORSO, "pos": (0.36, 0.90, 0.0), "exp": (0.45, 0.25, 0.0), "flt": (1.55, 1.25, 0.1), "parent": "torso_chest_front", "shape": "cylinder", "dims": (0.14, 0.16, 0.14), "color": "#22D3EE"},
        {"id": "torso_abdomen", "name": "Abdomen Armor", "sec": ArmorSection.TORSO, "pos": (0.0, 0.34, 0.02), "exp": (0.0, -0.05, 0.40), "flt": (1.40, 0.45, 0.15), "parent": "torso_chest_front", "shape": "box", "dims": (0.44, 0.30, 0.24), "color": "#38BDF8"},

        # ── HEAD (6 Components) ────────────────────────────────────────────
        {"id": "head_helmet", "name": "Helmet Crown", "sec": ArmorSection.HEAD, "pos": (0.0, 1.24, 0.0), "exp": (0.0, 0.65, 0.0), "flt": (-1.10, 1.55, 0.20), "parent": "torso_chest_front", "shape": "sphere", "dims": (0.32, 0.34, 0.34), "color": "#38BDF8"},
        {"id": "head_faceplate", "name": "Faceplate", "sec": ArmorSection.HEAD, "pos": (0.0, 1.24, 0.17), "exp": (0.0, 0.70, 0.55), "flt": (1.15, 1.60, 0.30), "parent": "head_helmet", "shape": "box", "dims": (0.24, 0.24, 0.06), "color": "#22D3EE"},
        {"id": "head_jaw", "name": "Jaw Section", "sec": ArmorSection.HEAD, "pos": (0.0, 1.09, 0.11), "exp": (0.0, 0.48, 0.45), "flt": (-0.95, 1.35, 0.40), "parent": "head_helmet", "shape": "box", "dims": (0.22, 0.10, 0.16), "color": "#38BDF8"},
        {"id": "head_neck", "name": "Neck Collar Assembly", "sec": ArmorSection.HEAD, "pos": (0.0, 1.01, 0.0), "exp": (0.0, 0.36, 0.0), "flt": (0.95, 1.25, 0.15), "parent": "torso_chest_front", "shape": "cylinder", "dims": (0.17, 0.14, 0.17), "color": "#22D3EE"},
        {"id": "head_eye_left", "name": "Left Eye Optic", "sec": ArmorSection.HEAD, "pos": (-0.065, 1.27, 0.20), "exp": (-0.22, 0.74, 0.72), "flt": (-1.30, 1.68, 0.35), "parent": "head_faceplate", "shape": "box", "dims": (0.065, 0.025, 0.02), "color": "#22D3EE"},
        {"id": "head_eye_right", "name": "Right Eye Optic", "sec": ArmorSection.HEAD, "pos": (0.065, 1.27, 0.20), "exp": (0.22, 0.74, 0.72), "flt": (1.30, 1.68, 0.35), "parent": "head_faceplate", "shape": "box", "dims": (0.065, 0.025, 0.02), "color": "#22D3EE"},
        {"id": "head_rear_shell", "name": "Rear Helmet Shell", "sec": ArmorSection.HEAD, "pos": (0.0, 1.24, -0.15), "exp": (0.0, 0.65, -0.55), "flt": (0.95, 1.45, -0.35), "parent": "head_helmet", "shape": "sphere", "dims": (0.28, 0.28, 0.14), "color": "#38BDF8"},

        # ── ARMS (10 Components: Left & Right) ─────────────────────────────
        {"id": "arm_shoulder_left", "name": "Left Shoulder Armor", "sec": ArmorSection.ARMS, "pos": (-0.48, 0.88, 0.0), "exp": (-0.82, 0.26, 0.0), "flt": (-1.70, 0.95, 0.10), "parent": "torso_shoulder_conn_left", "shape": "sphere", "dims": (0.24, 0.22, 0.24), "color": "#38BDF8"},
        {"id": "arm_shoulder_right", "name": "Right Shoulder Armor", "sec": ArmorSection.ARMS, "pos": (0.48, 0.88, 0.0), "exp": (0.82, 0.26, 0.0), "flt": (1.70, 0.95, 0.10), "parent": "torso_shoulder_conn_right", "shape": "sphere", "dims": (0.24, 0.22, 0.24), "color": "#38BDF8"},
        {"id": "arm_upper_left", "name": "Left Upper Arm Armor", "sec": ArmorSection.ARMS, "pos": (-0.54, 0.60, 0.0), "exp": (-0.95, 0.12, 0.0), "flt": (-1.75, 0.60, 0.15), "parent": "arm_shoulder_left", "shape": "cylinder", "dims": (0.16, 0.34, 0.16), "color": "#38BDF8"},
        {"id": "arm_upper_right", "name": "Right Upper Arm Armor", "sec": ArmorSection.ARMS, "pos": (0.54, 0.60, 0.0), "exp": (0.95, 0.12, 0.0), "flt": (1.75, 0.60, 0.15), "parent": "arm_shoulder_right", "shape": "cylinder", "dims": (0.16, 0.34, 0.16), "color": "#38BDF8"},
        {"id": "arm_elbow_left", "name": "Left Elbow Component", "sec": ArmorSection.ARMS, "pos": (-0.56, 0.38, 0.0), "exp": (-1.02, 0.04, 0.0), "flt": (-1.80, 0.30, 0.20), "parent": "arm_upper_left", "shape": "sphere", "dims": (0.15, 0.14, 0.15), "color": "#22D3EE"},
        {"id": "arm_elbow_right", "name": "Right Elbow Component", "sec": ArmorSection.ARMS, "pos": (0.56, 0.38, 0.0), "exp": (1.02, 0.04, 0.0), "flt": (1.80, 0.30, 0.20), "parent": "arm_upper_right", "shape": "sphere", "dims": (0.15, 0.14, 0.15), "color": "#22D3EE"},
        {"id": "arm_forearm_left", "name": "Left Forearm Armor", "sec": ArmorSection.ARMS, "pos": (-0.58, 0.14, 0.02), "exp": (-1.10, -0.05, 0.10), "flt": (-1.85, 0.0, 0.25), "parent": "arm_elbow_left", "shape": "cylinder", "dims": (0.14, 0.32, 0.14), "color": "#38BDF8"},
        {"id": "arm_forearm_right", "name": "Right Forearm Armor", "sec": ArmorSection.ARMS, "pos": (0.58, 0.14, 0.02), "exp": (1.10, -0.05, 0.10), "flt": (1.85, 0.0, 0.25), "parent": "arm_elbow_right", "shape": "cylinder", "dims": (0.14, 0.32, 0.14), "color": "#38BDF8"},
        {"id": "arm_wrist_left", "name": "Left Wrist Component", "sec": ArmorSection.ARMS, "pos": (-0.60, -0.06, 0.03), "exp": (-1.18, -0.12, 0.12), "flt": (-1.90, -0.25, 0.25), "parent": "arm_forearm_left", "shape": "ring", "dims": (0.13, 0.13, 0.06), "color": "#22D3EE"},
        {"id": "arm_wrist_right", "name": "Right Wrist Component", "sec": ArmorSection.ARMS, "pos": (0.60, -0.06, 0.03), "exp": (1.18, -0.12, 0.12), "flt": (1.90, -0.25, 0.25), "parent": "arm_forearm_right", "shape": "ring", "dims": (0.13, 0.13, 0.06), "color": "#22D3EE"},

        # ── HANDS (14 Components: Left & Right Palms, 5 Fingers each, Repulsors) ─
        {"id": "hand_palm_left", "name": "Left Palm Gauntlet", "sec": ArmorSection.HANDS, "pos": (-0.62, -0.17, 0.04), "exp": (-1.28, -0.18, 0.18), "flt": (-1.70, -0.50, 0.30), "parent": "arm_wrist_left", "shape": "box", "dims": (0.13, 0.14, 0.07), "color": "#38BDF8"},
        {"id": "hand_palm_right", "name": "Right Palm Gauntlet", "sec": ArmorSection.HANDS, "pos": (0.62, -0.17, 0.04), "exp": (1.28, -0.18, 0.18), "flt": (1.70, -0.50, 0.30), "parent": "arm_wrist_right", "shape": "box", "dims": (0.13, 0.14, 0.07), "color": "#38BDF8"},
        {"id": "hand_repulsor_left", "name": "Left Palm Repulsor", "sec": ArmorSection.HANDS, "pos": (-0.62, -0.17, 0.09), "exp": (-1.35, -0.18, 0.42), "flt": (-1.50, -0.45, 0.45), "parent": "hand_palm_left", "shape": "ring", "dims": (0.08, 0.08, 0.03), "color": "#22D3EE"},
        {"id": "hand_repulsor_right", "name": "Right Palm Repulsor", "sec": ArmorSection.HANDS, "pos": (0.62, -0.17, 0.09), "exp": (1.35, -0.18, 0.42), "flt": (1.50, -0.45, 0.45), "parent": "hand_palm_right", "shape": "ring", "dims": (0.08, 0.08, 0.03), "color": "#22D3EE"},
    ]

    # Add all 5 articulated finger armor pieces for both left and right hands
    finger_defs = [
        ("thumb", "Thumb Armor", 0.055, -0.02, 0.025),
        ("index", "Index Finger Armor", 0.035, -0.095, 0.015),
        ("middle", "Middle Finger Armor", 0.010, -0.105, 0.010),
        ("ring", "Ring Finger Armor", -0.015, -0.100, 0.005),
        ("little", "Little Finger Armor", -0.040, -0.090, 0.000),
    ]
    for side, sign, label in (("left", -1.0, "Left"), ("right", 1.0, "Right")):
        palm_id = f"hand_palm_{side}"
        for fkey, flabel, dx, dy, dz in finger_defs:
            px = sign * (0.62 - dx)
            py = -0.17 + dy
            pz = 0.04 + dz
            specs.append(
                {
                    "id": f"hand_{fkey}_{side}",
                    "name": f"{label} {flabel}",
                    "sec": ArmorSection.HANDS,
                    "pos": (round(px, 3), round(py, 3), round(pz, 3)),
                    "exp": (sign * 1.42, -0.28 + dy * 0.8, 0.22 + dz),
                    "flt": (sign * 1.95, -0.65 + dy, 0.35),
                    "parent": palm_id,
                    "shape": "box",
                    "dims": (0.025, 0.075, 0.025),
                    "color": "#38BDF8",
                }
            )

    # ── LOWER BODY (14 Components) ─────────────────────────────────────────
    specs.extend(
        [
            {"id": "lower_waist", "name": "Waist Armor", "sec": ArmorSection.LOWER_BODY, "pos": (0.0, 0.12, 0.0), "exp": (0.0, -0.22, 0.30), "flt": (-1.20, 0.05, 0.25), "parent": "torso_abdomen", "shape": "box", "dims": (0.46, 0.16, 0.26), "color": "#38BDF8"},
            {"id": "lower_hip", "name": "Hip Armor", "sec": ArmorSection.LOWER_BODY, "pos": (0.0, -0.04, 0.0), "exp": (0.0, -0.35, 0.20), "flt": (1.20, -0.10, 0.20), "parent": "lower_waist", "shape": "box", "dims": (0.48, 0.18, 0.28), "color": "#38BDF8"},
            {"id": "lower_thigh_left", "name": "Left Thigh Armor", "sec": ArmorSection.LOWER_BODY, "pos": (-0.18, -0.36, 0.0), "exp": (-0.36, -0.52, 0.10), "flt": (-1.30, -0.55, 0.15), "parent": "lower_hip", "shape": "cylinder", "dims": (0.20, 0.44, 0.22), "color": "#38BDF8"},
            {"id": "lower_thigh_right", "name": "Right Thigh Armor", "sec": ArmorSection.LOWER_BODY, "pos": (0.18, -0.36, 0.0), "exp": (0.36, -0.52, 0.10), "flt": (1.30, -0.55, 0.15), "parent": "lower_hip", "shape": "cylinder", "dims": (0.20, 0.44, 0.22), "color": "#38BDF8"},
            {"id": "lower_knee_left", "name": "Left Knee Plate", "sec": ArmorSection.LOWER_BODY, "pos": (-0.18, -0.64, 0.08), "exp": (-0.38, -0.68, 0.36), "flt": (-1.25, -0.88, 0.35), "parent": "lower_thigh_left", "shape": "sphere", "dims": (0.16, 0.15, 0.14), "color": "#22D3EE"},
            {"id": "lower_knee_right", "name": "Right Knee Plate", "sec": ArmorSection.LOWER_BODY, "pos": (0.18, -0.64, 0.08), "exp": (0.38, -0.68, 0.36), "flt": (1.25, -0.88, 0.35), "parent": "lower_thigh_right", "shape": "sphere", "dims": (0.16, 0.15, 0.14), "color": "#22D3EE"},
            {"id": "lower_shin_left", "name": "Left Shin Armor", "sec": ArmorSection.LOWER_BODY, "pos": (-0.18, -0.94, 0.05), "exp": (-0.40, -0.82, 0.26), "flt": (-1.35, -1.15, 0.20), "parent": "lower_knee_left", "shape": "cylinder", "dims": (0.17, 0.42, 0.16), "color": "#38BDF8"},
            {"id": "lower_shin_right", "name": "Right Shin Armor", "sec": ArmorSection.LOWER_BODY, "pos": (0.18, -0.94, 0.05), "exp": (0.40, -0.82, 0.26), "flt": (1.35, -1.15, 0.20), "parent": "lower_knee_right", "shape": "cylinder", "dims": (0.17, 0.42, 0.16), "color": "#38BDF8"},
            {"id": "lower_calf_left", "name": "Left Calf Armor", "sec": ArmorSection.LOWER_BODY, "pos": (-0.18, -0.94, -0.08), "exp": (-0.42, -0.82, -0.32), "flt": (-1.45, -1.15, -0.25), "parent": "lower_shin_left", "shape": "cylinder", "dims": (0.16, 0.38, 0.12), "color": "#38BDF8"},
            {"id": "lower_calf_right", "name": "Right Calf Armor", "sec": ArmorSection.LOWER_BODY, "pos": (0.18, -0.94, -0.08), "exp": (0.42, -0.82, -0.32), "flt": (1.45, -1.15, -0.25), "parent": "lower_shin_right", "shape": "cylinder", "dims": (0.16, 0.38, 0.12), "color": "#38BDF8"},
            {"id": "lower_ankle_left", "name": "Left Ankle Component", "sec": ArmorSection.LOWER_BODY, "pos": (-0.18, -1.18, 0.0), "exp": (-0.42, -0.96, 0.0), "flt": (-1.30, -1.42, 0.10), "parent": "lower_shin_left", "shape": "ring", "dims": (0.15, 0.15, 0.08), "color": "#22D3EE"},
            {"id": "lower_ankle_right", "name": "Right Ankle Component", "sec": ArmorSection.LOWER_BODY, "pos": (0.18, -1.18, 0.0), "exp": (0.42, -0.96, 0.0), "flt": (1.30, -1.42, 0.10), "parent": "lower_shin_right", "shape": "ring", "dims": (0.15, 0.15, 0.08), "color": "#22D3EE"},
            {"id": "lower_boot_left", "name": "Left Armored Boot", "sec": ArmorSection.LOWER_BODY, "pos": (-0.18, -1.32, 0.07), "exp": (-0.44, -1.12, 0.22), "flt": (-1.15, -1.60, 0.25), "parent": "lower_ankle_left", "shape": "box", "dims": (0.18, 0.14, 0.34), "color": "#38BDF8"},
            {"id": "lower_boot_right", "name": "Right Armored Boot", "sec": ArmorSection.LOWER_BODY, "pos": (0.18, -1.32, 0.07), "exp": (0.44, -1.12, 0.22), "flt": (1.15, -1.60, 0.25), "parent": "lower_ankle_right", "shape": "box", "dims": (0.18, 0.14, 0.34), "color": "#38BDF8"},
        ]
    )

    components: list[ArmorComponent] = []
    for sp in specs:
        cid = sp["id"]
        comp = ArmorComponent(
            component_id=cid,
            display_name=sp["name"],
            section=sp["sec"],
            model_ref=f"{cid}.glb",
            target_position=sp["pos"],
            exploded_offset=sp["exp"],
            floating_position=sp["flt"],
            position=sp["flt"],
            parent_id=sp["parent"],
            mesh_shape=sp["shape"],
            dimensions=sp["dims"],
            accent_color=sp["color"],
        )
        components.append(comp)
    return components


class ArmorAssemblyEngine:
    """Thread-safe controller for the 3D modular holographic armor assembly system."""

    def __init__(
        self,
        models_dir: Optional[Path] = None,
        on_attach_sound: Optional[Callable[[str], None]] = None,
    ) -> None:
        self._lock = threading.RLock()
        self.models_dir = Path(models_dir) if models_dir else DEFAULT_MODELS_DIR
        self._on_attach_sound = on_attach_sound
        self.mode: WorkshopMode = WorkshopMode.HOLOGRAM_WORKSHOP
        self.selected_id: Optional[str] = None
        self.camera_yaw: float = 0.0
        self.camera_pitch: float = 8.0
        self.camera_zoom: float = 1.0
        self.auto_rotate: bool = False
        self._suit_index: int = 2  # Default to Mark XLII (42) modular suit
        self._custom_suits: list[ArmorSuitProfile] = []
        self.event_log: list[str] = []
        self._components: dict[str, ArmorComponent] = {}
        self._order: list[str] = []
        self._load_warnings: list[str] = []

        self._manifest_checksums: dict[str, str] = {}
        manifest_file = self.models_dir / "manifest.json"
        if manifest_file.exists():
            try:
                mdata = json.loads(manifest_file.read_text(encoding="utf-8"))
                for entry in mdata.get("components", []):
                    if entry.get("expected_file") and entry.get("sha256"):
                        self._manifest_checksums[str(entry["expected_file"])] = str(entry["sha256"])
            except Exception as exc:
                self._load_warnings.append(f"Could not read armor manifest checksums: {exc}")

        for comp in build_default_armor_components():
            self.register_component(comp)

    def register_component(self, comp: ArmorComponent) -> None:
        with self._lock:
            self._load_component_mesh(comp)
            self._components[comp.component_id] = comp
            if comp.component_id not in self._order:
                self._order.append(comp.component_id)

    def _load_component_mesh(self, comp: ArmorComponent) -> None:
        """Attempt to load real `.glb`/`.gltf` model asset; fall back cleanly to labeled procedural 3D geometry."""
        model_path = self.models_dir / comp.model_ref
        if model_path.exists():
            try:
                expected_sha = self._manifest_checksums.get(comp.model_ref)
                ok_val, val_msg = validate_glb_asset(model_path, expected_sha256=expected_sha)
                if not ok_val:
                    raise ValueError(val_msg)
                mesh = load_glb_or_gltf_mesh(model_path)
                if not np.all(np.isfinite(mesh.vertices)):
                    raise ValueError(f"Non-finite vertex coordinates in {comp.model_ref}")
                comp.mesh = mesh
                comp.asset_status = "GLTF_ASSET"
                return
            except Exception as exc:
                warn = f"Failed to load 3D asset '{comp.model_ref}' ({exc}); using procedural 3D placeholder."
                self._load_warnings.append(warn)
                logger.warning(warn)
        comp.mesh = build_procedural_3d_mesh(comp.mesh_shape, comp.dimensions)
        comp.asset_status = "PLACEHOLDER_GEOMETRY"

    @property
    def load_warnings(self) -> list[str]:
        with self._lock:
            return list(self._load_warnings)

    def list_components(self, section: Optional[ArmorSection] = None) -> list[ArmorComponent]:
        with self._lock:
            comps = [self._components[cid] for cid in self._order]
            if section is not None:
                return [c for c in comps if c.section == section]
            return comps

    def get_component(self, component_id: str) -> Optional[ArmorComponent]:
        with self._lock:
            return self._components.get(component_id)

    def find_component_by_query(self, query: str) -> Optional[ArmorComponent]:
        q = query.strip().lower()
        if not q:
            return None
        with self._lock:
            if q in self._components:
                return self._components[q]
            for cid in self._order:
                c = self._components[cid]
                if q in c.display_name.lower() or q in cid.replace("_", " "):
                    return c
            # Friendly aliases
            aliases = {
                "helmet": "head_helmet",
                "faceplate": "head_faceplate",
                "jaw": "head_jaw",
                "arc reactor": "torso_arc_reactor",
                "reactor": "torso_arc_reactor",
                "chest": "torso_chest_front",
                "repulsor": "hand_repulsor_right",
                "left boot": "lower_boot_left",
                "right boot": "lower_boot_right",
            }
            for k, target_id in aliases.items():
                if k in q and target_id in self._components:
                    return self._components[target_id]
        return None

    def _log(self, msg: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        self.event_log.append(f"[{stamp}] {msg}")
        if len(self.event_log) > 200:
            self.event_log = self.event_log[-200:]

    # ── Selection, Movement & Smart Snap-to-Assembly ──────────────────────

    def select_component(self, component_id: str, allow_attached_detach: bool = False) -> bool:
        with self._lock:
            comp = self._components.get(component_id)
            if comp is None:
                return False
            if comp.state == AssemblyState.ATTACHED and not allow_attached_detach:
                # Prevent accidental detachment of assembled armor unless explicitly requested
                self._log(f"Protected: {comp.display_name} is locked in place (explicit detach required).")
                return False
            if self.selected_id and self.selected_id in self._components:
                prev = self._components[self.selected_id]
                if prev.state in (AssemblyState.SELECTED, AssemblyState.ALIGNING):
                    prev.state = AssemblyState.FLOATING
            self.selected_id = component_id
            comp.state = AssemblyState.SELECTED
            self._log(f"Selected {comp.display_name} ({comp.component_id}).")
            return True

    def cancel_selection(self) -> Optional[str]:
        with self._lock:
            if not self.selected_id:
                return None
            prev_id = self.selected_id
            comp = self._components.get(prev_id)
            if comp is not None and comp.state != AssemblyState.ATTACHED:
                comp.state = AssemblyState.FLOATING
            self.selected_id = None
            self._log(f"Selection cancelled ({prev_id}).")
            return prev_id

    def pick_nearest_floating(self, world_pos: tuple[float, float, float], max_distance: float = 0.75) -> Optional[ArmorComponent]:
        """Find and select the closest unattached component to a 3D hand/cursor point."""
        wx, wy, wz = world_pos
        best: Optional[ArmorComponent] = None
        best_dist = max_distance
        with self._lock:
            for cid in self._order:
                c = self._components[cid]
                if c.state == AssemblyState.ATTACHED:
                    continue
                px, py, pz = c.position
                dist = math.sqrt((wx - px) ** 2 + (wy - py) ** 2 + (wz - pz) ** 2)
                if dist <= best_dist:
                    best_dist = dist
                    best = c
            if best is not None:
                self.select_component(best.component_id)
            return best

    def move_selected(
        self,
        new_position: tuple[float, float, float],
        new_rotation: Optional[tuple[float, float, float]] = None,
    ) -> Optional[AttachmentValidation]:
        with self._lock:
            if not self.selected_id:
                return None
            comp = self._components.get(self.selected_id)
            if comp is None or comp.state == AssemblyState.ATTACHED:
                return None
            comp.position = (float(new_position[0]), float(new_position[1]), float(new_position[2]))
            if new_rotation is not None:
                comp.rotation = (float(new_rotation[0]), float(new_rotation[1]), float(new_rotation[2]))
            val = self.validate_attachment(comp.component_id)
            comp.state = AssemblyState.ALIGNING if val.valid else AssemblyState.SELECTED
            return val

    def validate_attachment(self, component_id: str) -> AttachmentValidation:
        """Independently validate parent prerequisite, 3D position tolerance, and 3D rotation tolerance."""
        with self._lock:
            comp = self._components.get(component_id)
            if comp is None:
                return AttachmentValidation(False, False, 999.0, 360.0, 0.0, f"Unknown component '{component_id}'.")

            if comp.parent_id:
                parent = self._components.get(comp.parent_id)
                if parent is not None and parent.state != AssemblyState.ATTACHED:
                    return AttachmentValidation(
                        valid=False,
                        aligned=False,
                        position_error=self._pos_dist(comp.position, comp.target_position),
                        rotation_error=self._rot_diff(comp.rotation, comp.target_rotation),
                        alignment_ratio=0.0,
                        reason=f"Attach parent '{parent.display_name}' before '{comp.display_name}'.",
                        parent_missing=parent.component_id,
                    )

            pos_err = self._pos_dist(comp.position, comp.target_position)
            rot_err = self._rot_diff(comp.rotation, comp.target_rotation)
            pos_ok = pos_err <= comp.position_tolerance
            rot_ok = rot_err <= comp.rotation_tolerance
            ratio = max(0.0, min(1.0, 1.0 - (pos_err / max(comp.position_tolerance * 3.0, 1e-4))))

            if pos_ok and rot_ok:
                return AttachmentValidation(True, True, pos_err, rot_err, ratio, "Aligned within tolerance — ready to snap.")
            if not pos_ok:
                return AttachmentValidation(
                    False,
                    False,
                    pos_err,
                    rot_err,
                    ratio,
                    f"Position off by {pos_err:.3f} (tolerance {comp.position_tolerance:.3f}).",
                )
            return AttachmentValidation(
                False,
                False,
                pos_err,
                rot_err,
                ratio,
                f"Rotation off by {rot_err:.1f} deg (tolerance {comp.rotation_tolerance:.1f} deg).",
            )

    def attempt_snap(self, component_id: Optional[str] = None) -> tuple[bool, AttachmentValidation]:
        """Validate placement and snap into place if valid. Incorrect placement never counts as assembled."""
        with self._lock:
            cid = component_id or self.selected_id
            if not cid or cid not in self._components:
                v = AttachmentValidation(False, False, 999.0, 360.0, 0.0, "No component selected.")
                return False, v

            comp = self._components[cid]
            val = self.validate_attachment(cid)
            if not val.valid:
                if comp.state != AssemblyState.ATTACHED:
                    comp.state = AssemblyState.FLOATING
                if self.selected_id == cid:
                    self.selected_id = None
                self._log(f"Attachment rejected for {comp.display_name}: {val.reason}")
                return False, val

            comp.set_to_attached()
            if self.selected_id == cid:
                self.selected_id = None
            self._log(f"LOCKED IN: {comp.display_name} attached ({self.progress_percent():.1f}% complete).")
            if self._on_attach_sound is not None:
                try:
                    self._on_attach_sound(cid)
                except Exception:
                    pass
            if self.attached_count() == self.total_count():
                self.mode = WorkshopMode.COMPLETED_ARMOR
                self.auto_rotate = True
                self._log("MARK ARMOR ASSEMBLY 100% COMPLETE — Presentation Mode engaged.")
            return True, val

    # ── Assembly Progress & Modes ─────────────────────────────────────────

    def total_count(self) -> int:
        with self._lock:
            return len(self._components)

    def attached_count(self) -> int:
        with self._lock:
            return sum(1 for c in self._components.values() if c.state == AssemblyState.ATTACHED)

    def progress_percent(self) -> float:
        total = self.total_count()
        return round((self.attached_count() / total) * 100.0, 1) if total else 0.0

    def set_mode(self, mode: WorkshopMode) -> None:
        with self._lock:
            self.mode = mode
            self.selected_id = None
            if mode == WorkshopMode.EXPLODED_VIEW:
                self.auto_rotate = False
                for c in self._components.values():
                    c.set_to_exploded()
                self._log("Activated Mode C: Exploded View.")
            elif mode == WorkshopMode.COMPLETED_ARMOR:
                for c in self._components.values():
                    c.set_to_attached()
                self.auto_rotate = True
                self._log("Activated Mode F: Completed Armor Presentation.")
            elif mode == WorkshopMode.HOLOGRAM_WORKSHOP:
                self.auto_rotate = False
                self._log("Activated Mode A: Hologram Workshop.")
            elif mode == WorkshopMode.MANUAL_ASSEMBLY:
                self.auto_rotate = False
                self._log("Activated Mode B: Manual Gesture Assembly.")
            elif mode == WorkshopMode.AUTOMATIC_ASSEMBLY:
                self.auto_rotate = False
                self._log("Activated Mode D: Automatic Cinematic Assembly.")
            elif mode == WorkshopMode.INSPECTION:
                self.auto_rotate = False
                self._log("Activated Mode E: Component Inspection.")

    def reset_assembly(self) -> None:
        with self._lock:
            self.selected_id = None
            self.auto_rotate = False
            self.mode = WorkshopMode.HOLOGRAM_WORKSHOP
            for c in self._components.values():
                c.reset_to_floating()
            self._log("Assembly reset — all 46 armor modules returned to floating bay.")

    def step_smooth_assembly(self, dt: float = 1.0 / 30.0) -> int:
        """Advance smooth ease-out-back kinematic armor assembly for any aligning/floating components.

        Returns the number of components still actively animating toward their magnetic lock point.
        """
        with self._lock:
            if self.mode != WorkshopMode.AUTOMATIC_ASSEMBLY:
                return 0
            section_priority = {
                ArmorSection.TORSO: 0,
                ArmorSection.HEAD: 1,
                ArmorSection.ARMS: 2,
                ArmorSection.HANDS: 3,
                ArmorSection.LOWER_BODY: 4,
            }
            ordered = sorted(
                self._components.values(),
                key=lambda c: (section_priority.get(c.section, 9), 0 if c.parent_id is None else 1, c.component_id),
            )
            active = 0
            for comp in ordered:
                if comp.state == AssemblyState.ATTACHED:
                    continue
                if comp.parent_id and self._components[comp.parent_id].state != AssemblyState.ATTACHED:
                    continue
                comp.state = AssemblyState.ALIGNING
                comp.snap_progress = min(1.0, comp.snap_progress + max(0.02, float(dt) * 2.4))
                t = comp.snap_progress
                # Cubic ease-out-back for magnetic Stark armor lock-in feel
                c1 = 1.35
                c3 = c1 + 1.0
                eased = 1.0 + c3 * ((t - 1.0) ** 3) + c1 * ((t - 1.0) ** 2)
                eased = max(0.0, min(1.04, eased))
                sx, sy, sz = comp.floating_position
                tx, ty, tz = comp.target_position
                comp.position = (
                    sx + (tx - sx) * eased,
                    sy + (ty - sy) * eased,
                    sz + (tz - sz) * eased,
                )
                srx, sry, srz = comp.rotation
                trx, try_, trz = comp.target_rotation
                comp.rotation = (
                    srx + (trx - srx) * min(1.0, t * 1.25),
                    sry + (try_ - sry) * min(1.0, t * 1.25),
                    srz + (trz - srz) * min(1.0, t * 1.25),
                )
                if comp.snap_progress >= 1.0:
                    comp.set_to_attached()
                else:
                    active += 1
                if active >= 4:
                    # Stagger up to 4 concurrent flying armor plates at once
                    break
            if all(c.state == AssemblyState.ATTACHED for c in self._components.values()):
                self.mode = WorkshopMode.COMPLETED_ARMOR
            return active

    def assemble_next_step(self) -> Optional[ArmorComponent]:
        """Attach the next unattached component in valid parent-first topological order (for Mode D animation)."""
        with self._lock:
            for cid in self._order:
                c = self._components[cid]
                if c.state == AssemblyState.ATTACHED:
                    continue
                if c.parent_id:
                    parent = self._components.get(c.parent_id)
                    if parent is not None and parent.state != AssemblyState.ATTACHED:
                        continue
                c.set_to_attached()
                self._log(f"Auto-assembled: {c.display_name} ({self.progress_percent():.1f}%).")
                if self.attached_count() == self.total_count():
                    self.mode = WorkshopMode.COMPLETED_ARMOR
                    self.auto_rotate = True
                return c
            return None

    def assemble_section(self, section_query: str) -> int:
        """Assemble all components in a requested section (e.g. 'left arm', 'head', 'torso', 'legs')."""
        q = section_query.strip().lower()
        attached_now = 0
        with self._lock:
            # Ensure torso core is attached first if assembling dependent limbs/head
            core = self._components.get("torso_chest_front")
            if core is not None and core.state != AssemblyState.ATTACHED:
                core.set_to_attached()
                attached_now += 1

            for cid in self._order:
                c = self._components[cid]
                match = False
                if "left arm" in q and (cid.startswith("arm_") or cid.startswith("hand_")) and cid.endswith("_left"):
                    match = True
                elif "right arm" in q and (cid.startswith("arm_") or cid.startswith("hand_")) and cid.endswith("_right"):
                    match = True
                elif "head" in q or "helmet" in q:
                    match = c.section == ArmorSection.HEAD
                elif "torso" in q or "chest" in q:
                    match = c.section == ArmorSection.TORSO
                elif "arm" in q:
                    match = c.section == ArmorSection.ARMS
                elif "hand" in q or "gauntlet" in q:
                    match = c.section == ArmorSection.HANDS
                elif "leg" in q or "lower" in q or "boot" in q:
                    match = c.section == ArmorSection.LOWER_BODY

                if match:
                    # Attach ancestor chain first
                    chain: list[ArmorComponent] = []
                    cur: Optional[ArmorComponent] = c
                    while cur is not None and cur.state != AssemblyState.ATTACHED:
                        chain.append(cur)
                        cur = self._components.get(cur.parent_id) if cur.parent_id else None
                    for node in reversed(chain):
                        if node.state != AssemblyState.ATTACHED:
                            node.set_to_attached()
                            attached_now += 1
            if attached_now:
                self._log(f"Assembled '{section_query}' ({attached_now} component(s) locked, {self.progress_percent():.1f}% total).")
            return attached_now

    def set_view_preset(self, view: str) -> None:
        v = view.strip().lower()
        with self._lock:
            if v == "front":
                self.camera_yaw, self.camera_pitch = 0.0, 8.0
            elif v == "side":
                self.camera_yaw, self.camera_pitch = 90.0, 8.0
            elif v == "rear" or v == "back":
                self.camera_yaw, self.camera_pitch = 180.0, 8.0

    def rotate_camera(self, dyaw: float, dpitch: float = 0.0) -> None:
        with self._lock:
            self.camera_yaw = (self.camera_yaw + float(dyaw)) % 360.0
            self.camera_pitch = max(-65.0, min(65.0, self.camera_pitch + float(dpitch)))

    def zoom_camera(self, factor: float) -> None:
        with self._lock:
            self.camera_zoom = max(0.45, min(2.6, self.camera_zoom * float(factor)))

    @staticmethod
    def _pos_dist(a: tuple[float, float, float], b: tuple[float, float, float]) -> float:
        return math.sqrt((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2)

    @staticmethod
    def _rot_diff(a: tuple[float, float, float], b: tuple[float, float, float]) -> float:
        diffs = []
        for x, y in zip(a, b):
            d = abs((x - y + 180.0) % 360.0 - 180.0)
            diffs.append(d)
        return max(diffs) if diffs else 0.0

    # ── Hall of Armor Suit Scrolling & Part Exploration ───────────────────

    @property
    def suits(self) -> tuple[ArmorSuitProfile, ...]:
        with self._lock:
            return SUIT_CATALOG + tuple(self._custom_suits)

    @property
    def current_suit(self) -> ArmorSuitProfile:
        with self._lock:
            all_suits = SUIT_CATALOG + tuple(self._custom_suits)
            idx = max(0, min(self._suit_index, len(all_suits) - 1))
            return all_suits[idx]

    def register_custom_suit(self, suit: ArmorSuitProfile, select: bool = False) -> ArmorSuitProfile:
        with self._lock:
            replaced = False
            for i, existing in enumerate(self._custom_suits):
                if existing.suit_id == suit.suit_id:
                    self._custom_suits[i] = suit
                    replaced = True
                    break
            if not replaced:
                self._custom_suits.append(suit)
            if select:
                all_suits = SUIT_CATALOG + tuple(self._custom_suits)
                for idx, s in enumerate(all_suits):
                    if s.suit_id == suit.suit_id:
                        self._suit_index = idx
                        self._apply_suit_profile_locked(suit)
                        break
            return suit

    def sync_custom_suits(self, custom_suits: list[ArmorSuitProfile]) -> None:
        with self._lock:
            cur_id = self.current_suit.suit_id
            self._custom_suits = list(custom_suits)
            all_suits = SUIT_CATALOG + tuple(self._custom_suits)
            for idx, s in enumerate(all_suits):
                if s.suit_id == cur_id:
                    self._suit_index = idx
                    return
            self._suit_index = min(self._suit_index, len(all_suits) - 1)

    def select_suit(self, query_or_id: str) -> Optional[ArmorSuitProfile]:
        q = query_or_id.strip().lower().replace("-", " ").replace("_", " ")
        with self._lock:
            all_suits = SUIT_CATALOG + tuple(self._custom_suits)
            for idx, suit in enumerate(all_suits):
                hay = f"{suit.suit_id} {suit.designation} {suit.codename}".lower().replace("_", " ")
                if q == suit.suit_id.replace("_", " ") or q in hay:
                    self._suit_index = idx
                    self._apply_suit_profile_locked(suit)
                    return suit
            # Numeric shorthand: "85" -> mark_85, "50" -> mark_50, "42" -> mark_42, "3" -> mark_3
            for idx, suit in enumerate(all_suits):
                num = suit.suit_id.split("_")[-1]
                if f"mark {num}" in q or q == num:
                    self._suit_index = idx
                    self._apply_suit_profile_locked(suit)
                    return suit
        return None

    def next_suit(self) -> ArmorSuitProfile:
        with self._lock:
            all_suits = SUIT_CATALOG + tuple(self._custom_suits)
            self._suit_index = (self._suit_index + 1) % len(all_suits)
            suit = all_suits[self._suit_index]
            self._apply_suit_profile_locked(suit)
            return suit

    def prev_suit(self) -> ArmorSuitProfile:
        with self._lock:
            all_suits = SUIT_CATALOG + tuple(self._custom_suits)
            self._suit_index = (self._suit_index - 1) % len(all_suits)
            suit = all_suits[self._suit_index]
            self._apply_suit_profile_locked(suit)
            return suit

    def _apply_suit_profile_locked(self, suit: ArmorSuitProfile) -> None:
        s = suit.scale_multiplier
        for c in self._components.values():
            c.scale = (s, s, s)
            c.accent_color = suit.secondary_color if ("reactor" in c.component_id or "repulsor" in c.component_id or "eye" in c.component_id) else suit.primary_color
        self._log(f"Loaded Hall of Armor Suit: {suit.designation} — {suit.codename}.")

    def inspect_component(self, component_id: str) -> Optional[dict[str, Any]]:
        """Select a component for non-destructive inspection (works on both assembled and floating pieces)."""
        with self._lock:
            comp = self._components.get(component_id)
            if comp is None:
                return None
            self.selected_id = component_id
            return self.get_part_specs(component_id)

    def get_part_specs(self, component_id: str) -> Optional[dict[str, Any]]:
        """Return detailed telemetry & subsystem specifications for any armor component."""
        with self._lock:
            comp = self._components.get(component_id)
            if comp is None:
                return None
            suit = self.current_suit
            role_map = {
                ArmorSection.HEAD: "HUD Optics, Voice Interface & Cranial Ballistic Protection",
                ArmorSection.TORSO: "Primary Structural Chassis & Arc Reactor Power Distribution",
                ArmorSection.ARMS: "Servo-Actuated Strength Amplification & Stabilizer Conduits",
                ArmorSection.HANDS: "Precision Finger Articulation & Palm Repulsor Flight/Weapon Emitter",
                ArmorSection.LOWER_BODY: "Load-Bearing Exo-Suspension & Boot Flight Thruster Stabilization",
            }
            return {
                "component_id": comp.component_id,
                "display_name": comp.display_name,
                "suit": suit.designation,
                "section": comp.section.value,
                "material": suit.material,
                "subsystem_role": role_map.get(comp.section, "Modular Armor Plate"),
                "parent_id": comp.parent_id or "ROOT_CHASSIS",
                "state": comp.state.value,
                "target_position": comp.target_position,
                "position_tolerance": comp.position_tolerance,
                "rotation_tolerance": comp.rotation_tolerance,
                "asset_status": comp.asset_status,
                "model_ref": comp.model_ref,
            }
