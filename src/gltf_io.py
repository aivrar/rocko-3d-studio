"""Strict glTF 2.0 / GLB, OBJ, and STL reader, writer, and deep binary validator.

Pure Python stdlib. Enforces resource caps, bufferView containment, glTF semantic
accessor types, normalized integer decoding, embedded texture/skin/animation/scene-graph
preservation, and centralized durable writes.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass, field
import json
import math
from pathlib import Path
import struct
from typing import Any

from rocko_core import durable_io, safe_fs

GLB_MAGIC = b"glTF"
GLB_VERSION = 2
CHUNK_JSON = 0x4E4F534A
CHUNK_BIN = 0x004E4942
PNG_SIG = b"\x89PNG\r\n\x1a\n"

MAX_MESH_FILE_BYTES = 64 * 1024 * 1024
MAX_BUFFER_BYTES = 64 * 1024 * 1024
MAX_VERTICES = 250_000
MAX_FACES = 500_000
MAX_KEYFRAMES = 10_000

_COMP_FMT: dict[int, tuple[str, int]] = {
    5120: ("b", 1),
    5121: ("B", 1),
    5122: ("h", 2),
    5123: ("H", 2),
    5125: ("I", 4),
    5126: ("f", 4),
}
_TYPE_COUNT: dict[str, int] = {
    "SCALAR": 1,
    "VEC2": 2,
    "VEC3": 3,
    "VEC4": 4,
    "MAT2": 4,
    "MAT3": 9,
    "MAT4": 16,
}


@dataclass
class TextureImage:
    name: str
    png_bytes: bytes
    mime_type: str = "image/png"


@dataclass
class MaterialSpec:
    name: str = "DefaultMaterial"
    base_color_factor: list[float] = field(default_factory=lambda: [0.74, 0.78, 0.84, 1.0])
    metallic_factor: float = 0.2
    roughness_factor: float = 0.55
    emissive_factor: list[float] = field(default_factory=lambda: [0.0, 0.0, 0.0])
    double_sided: bool = False
    base_color_image: TextureImage | None = None
    normal_image: TextureImage | None = None
    occlusion_image: TextureImage | None = None
    metallic_roughness_image: TextureImage | None = None


@dataclass
class JointSpec:
    name: str
    parent: int | None
    translation: tuple[float, float, float]
    world_position: tuple[float, float, float]
    rotation: tuple[float, float, float, float] | None = None
    scale: tuple[float, float, float] | None = None
    inverse_bind_matrix: tuple[float, ...] | None = None  # 16 column-major floats


@dataclass
class SkinSpec:
    name: str
    joints: list[JointSpec]
    vertex_joints: list[tuple[int, int, int, int]]
    vertex_weights: list[tuple[float, float, float, float]]


@dataclass
class AnimationTrack:
    joint_index: int
    path: str  # "translation", "rotation", "scale"
    times: list[float]
    values: list[tuple[float, ...]]


@dataclass
class AnimationSpec:
    name: str
    tracks: list[AnimationTrack]


@dataclass
class MeshData:
    vertices: list[tuple[float, float, float]]
    faces: list[tuple[int, int, int]]
    normals: list[tuple[float, float, float]] | None = None
    tangents: list[tuple[float, float, float, float]] | None = None
    uvs: list[tuple[float, float]] | None = None
    face_materials: list[int] | None = None
    materials: list[MaterialSpec] = field(default_factory=list)
    skin: SkinSpec | None = None
    animations: list[AnimationSpec] = field(default_factory=list)
    name: str = "RockoMesh"


def _is_valid_idx(val: Any, length: int) -> bool:
    return not isinstance(val, bool) and isinstance(val, int) and 0 <= val < length


def normalize_weight4(w: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    """Clamp non-negative weights and normalize so sum == 1.0 in float32."""
    clamped = [max(0.0, float(x)) if math.isfinite(x) else 0.0 for x in w]
    total = sum(clamped)
    if total <= 1e-12:
        return (1.0, 0.0, 0.0, 0.0)
    vals = [x / total for x in clamped]
    f32 = [struct.unpack("<f", struct.pack("<f", x))[0] for x in vals]
    s = sum(f32)
    best = max(range(4), key=lambda idx: f32[idx])
    f32[best] = max(0.0, f32[best] + (1.0 - s))
    return (f32[0], f32[1], f32[2], f32[3])


def _normalize_vec3(v: tuple[float, float, float]) -> tuple[float, float, float]:
    x, y, z = float(v[0]), float(v[1]), float(v[2])
    if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(z)):
        return (0.0, 1.0, 0.0)
    ln = math.hypot(x, y, z)
    if ln <= 1e-12:
        return (0.0, 1.0, 0.0)
    return (x / ln, y / ln, z / ln)


def _compute_bounds_f32(points: list[tuple[float, float, float]]) -> tuple[list[float], list[float]]:
    if not points:
        return [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]
    packed = [struct.unpack("<3f", struct.pack("<3f", float(p[0]), float(p[1]), float(p[2]))) for p in points]
    xs = [p[0] for p in packed]
    ys = [p[1] for p in packed]
    zs = [p[2] for p in packed]
    return [min(xs), min(ys), min(zs)], [max(xs), max(ys), max(zs)]


def _mat4_identity() -> list[float]:
    return [
        1.0, 0.0, 0.0, 0.0,
        0.0, 1.0, 0.0, 0.0,
        0.0, 0.0, 1.0, 0.0,
        0.0, 0.0, 0.0, 1.0,
    ]


def _mat4_mul_col(a: list[float], b: list[float]) -> list[float]:
    out = [0.0] * 16
    for c in range(4):
        for r in range(4):
            out[c * 4 + r] = sum(a[k * 4 + r] * b[c * 4 + k] for k in range(4))
    return out


def _mat4_from_trs(
    t: list[float] | None,
    q: list[float] | None,
    s: list[float] | None,
) -> list[float]:
    tx, ty, tz = (float(t[0]), float(t[1]), float(t[2])) if t and len(t) == 3 else (0.0, 0.0, 0.0)
    sx, sy, sz = (float(s[0]), float(s[1]), float(s[2])) if s and len(s) == 3 else (1.0, 1.0, 1.0)
    if q and len(q) == 4:
        qx, qy, qz, qw = float(q[0]), float(q[1]), float(q[2]), float(q[3])
        ln = math.sqrt(qx * qx + qy * qy + qz * qz + qw * qw)
        if ln > 1e-12:
            qx, qy, qz, qw = qx / ln, qy / ln, qz / ln, qw / ln
        else:
            qx, qy, qz, qw = 0.0, 0.0, 0.0, 1.0
    else:
        qx, qy, qz, qw = 0.0, 0.0, 0.0, 1.0
    xx, yy, zz = qx * qx, qy * qy, qz * qz
    xy, xz, yz = qx * qy, qx * qz, qy * qz
    wx, wy, wz = qw * qx, qw * qy, qw * qz
    return [
        (1.0 - 2.0 * (yy + zz)) * sx, (2.0 * (xy + wz)) * sx, (2.0 * (xz - wy)) * sx, 0.0,
        (2.0 * (xy - wz)) * sy, (1.0 - 2.0 * (xx + zz)) * sy, (2.0 * (yz + wx)) * sy, 0.0,
        (2.0 * (xz + wy)) * sz, (2.0 * (yz - wx)) * sz, (1.0 - 2.0 * (xx + yy)) * sz, 0.0,
        tx, ty, tz, 1.0,
    ]


def _xform_point(m: list[float], p: tuple[float, float, float]) -> tuple[float, float, float]:
    x, y, z = p
    return (
        m[0] * x + m[4] * y + m[8] * z + m[12],
        m[1] * x + m[5] * y + m[9] * z + m[13],
        m[2] * x + m[6] * y + m[10] * z + m[14],
    )


def _xform_normal(m: list[float], n: tuple[float, float, float]) -> tuple[float, float, float]:
    # Cofactor / adjugate transpose of upper-left 3x3 for proper nonuniform-scale normal transform
    a00, a10, a20 = m[0], m[1], m[2]
    a01, a11, a21 = m[4], m[5], m[6]
    a02, a12, a22 = m[8], m[9], m[10]
    c00 = a11 * a22 - a12 * a21
    c01 = -(a10 * a22 - a12 * a20)
    c02 = a10 * a21 - a11 * a20
    c10 = -(a01 * a22 - a02 * a21)
    c11 = a00 * a22 - a02 * a20
    c12 = -(a00 * a21 - a01 * a20)
    c20 = a01 * a12 - a02 * a11
    c21 = -(a00 * a12 - a02 * a10)
    c22 = a00 * a11 - a01 * a10
    nx, ny, nz = n
    return _normalize_vec3(
        (
            c00 * nx + c01 * ny + c02 * nz,
            c10 * nx + c11 * ny + c12 * nz,
            c20 * nx + c21 * ny + c22 * nz,
        )
    )


def encode_glb_scene(
    meshes: list[tuple[MeshData, dict[str, Any] | None]],
    *,
    generator: str = "rocko-3d-studio/0.7.0",
) -> bytes:
    """Encode one or more meshes (with optional node TRS transforms) into a strict glTF 2.0 GLB."""
    if not meshes:
        raise ValueError("Cannot encode empty scene")

    bin_chunks: list[bytes] = []
    bin_offset = 0
    buffer_views: list[dict[str, Any]] = []
    accessors: list[dict[str, Any]] = []
    images: list[dict[str, Any]] = []
    textures: list[dict[str, Any]] = []
    samplers: list[dict[str, Any]] = []
    materials: list[dict[str, Any]] = []
    gltf_meshes: list[dict[str, Any]] = []
    nodes: list[dict[str, Any]] = []
    skins: list[dict[str, Any]] = []
    animations: list[dict[str, Any]] = []
    root_nodes: list[int] = []

    def append_bin(data: bytes, target: int | None = None) -> int:
        nonlocal bin_offset
        pad = (-bin_offset) % 4
        if pad:
            bin_chunks.append(b"\x00" * pad)
            bin_offset += pad
        bv_idx = len(buffer_views)
        bv: dict[str, Any] = {"buffer": 0, "byteOffset": bin_offset, "byteLength": len(data)}
        if target is not None:
            bv["target"] = target
        buffer_views.append(bv)
        bin_chunks.append(data)
        bin_offset += len(data)
        return bv_idx

    def add_texture_image(img: TextureImage) -> int:
        if not samplers:
            samplers.append({"magFilter": 9729, "minFilter": 9987, "wrapS": 10497, "wrapT": 10497})
        if not img.png_bytes.startswith(PNG_SIG):
            raise ValueError(f"Texture {img.name} is not a valid PNG")
        bv_idx = append_bin(img.png_bytes)
        img_idx = len(images)
        images.append({"name": img.name, "bufferView": bv_idx, "mimeType": img.mime_type})
        tex_idx = len(textures)
        textures.append({"sampler": 0, "source": img_idx})
        return tex_idx

    def add_material(mat: MaterialSpec, *, has_uv: bool) -> int:
        uses_tex = any(
            x is not None
            for x in (mat.base_color_image, mat.normal_image, mat.occlusion_image, mat.metallic_roughness_image)
        )
        if uses_tex and not has_uv:
            raise ValueError(f"Material '{mat.name}' binds textures but primitive lacks TEXCOORD_0")
        pbr: dict[str, Any] = {
            "baseColorFactor": [max(0.0, min(1.0, float(c))) for c in (mat.base_color_factor + [1.0])[:4]],
            "metallicFactor": max(0.0, min(1.0, float(mat.metallic_factor))),
            "roughnessFactor": max(0.0, min(1.0, float(mat.roughness_factor))),
        }
        if mat.base_color_image is not None:
            pbr["baseColorTexture"] = {"index": add_texture_image(mat.base_color_image)}
        if mat.metallic_roughness_image is not None:
            pbr["metallicRoughnessTexture"] = {"index": add_texture_image(mat.metallic_roughness_image)}
        entry: dict[str, Any] = {"name": mat.name, "pbrMetallicRoughness": pbr}
        if mat.normal_image is not None:
            entry["normalTexture"] = {"index": add_texture_image(mat.normal_image)}
        if mat.occlusion_image is not None:
            entry["occlusionTexture"] = {"index": add_texture_image(mat.occlusion_image)}
        if any(abs(float(x)) > 1e-6 for x in mat.emissive_factor[:3]):
            entry["emissiveFactor"] = [max(0.0, min(1.0, float(x))) for x in mat.emissive_factor[:3]]
        if mat.double_sided:
            entry["doubleSided"] = True
        mid = len(materials)
        materials.append(entry)
        return mid

    for mesh, transform in meshes:
        if not mesh.vertices or not mesh.faces:
            raise ValueError(f"Mesh '{mesh.name}' has no vertices or faces")
        vcount = len(mesh.vertices)
        if vcount > MAX_VERTICES or len(mesh.faces) > MAX_FACES:
            raise ValueError("Mesh exceeds safety vertex/face limits")
        for p in mesh.vertices:
            if not (math.isfinite(p[0]) and math.isfinite(p[1]) and math.isfinite(p[2])):
                raise ValueError("Non-finite vertex position")
        for tri in mesh.faces:
            if not (0 <= tri[0] < vcount and 0 <= tri[1] < vcount and 0 <= tri[2] < vcount):
                raise ValueError(f"Out-of-range face index in mesh '{mesh.name}'")

        has_uv = mesh.uvs is not None and len(mesh.uvs) == vcount
        mesh_mats = list(mesh.materials) if mesh.materials else [MaterialSpec()]
        mat_index_map: list[int] = [add_material(m, has_uv=has_uv) for m in mesh_mats]

        pos_bytes = b"".join(struct.pack("<3f", float(p[0]), float(p[1]), float(p[2])) for p in mesh.vertices)
        pos_min, pos_max = _compute_bounds_f32(mesh.vertices)
        pos_bv = append_bin(pos_bytes, target=34962)
        pos_acc = len(accessors)
        accessors.append(
            {
                "bufferView": pos_bv,
                "componentType": 5126,
                "type": "VEC3",
                "count": vcount,
                "min": pos_min,
                "max": pos_max,
            }
        )
        attrs: dict[str, int] = {"POSITION": pos_acc}

        if mesh.normals is not None and len(mesh.normals) == vcount:
            norm_clean = [_normalize_vec3(n) for n in mesh.normals]
            norm_bytes = b"".join(struct.pack("<3f", *n) for n in norm_clean)
            norm_bv = append_bin(norm_bytes, target=34962)
            norm_acc = len(accessors)
            accessors.append({"bufferView": norm_bv, "componentType": 5126, "type": "VEC3", "count": vcount})
            attrs["NORMAL"] = norm_acc

        if has_uv and mesh.uvs is not None:
            uv_bytes = b"".join(
                struct.pack("<2f", float(u) if math.isfinite(u) else 0.0, float(v) if math.isfinite(v) else 0.0)
                for u, v in mesh.uvs
            )
            uv_bv = append_bin(uv_bytes, target=34962)
            uv_acc = len(accessors)
            accessors.append({"bufferView": uv_bv, "componentType": 5126, "type": "VEC2", "count": vcount})
            attrs["TEXCOORD_0"] = uv_acc

        if mesh.tangents is not None and len(mesh.tangents) == vcount:
            tan_bytes = bytearray()
            for t in mesh.tangents:
                tx, ty, tz = _normalize_vec3((t[0], t[1], t[2]))
                tw = -1.0 if float(t[3]) < 0.0 else 1.0
                tan_bytes.extend(struct.pack("<4f", tx, ty, tz, tw))
            tan_bv = append_bin(bytes(tan_bytes), target=34962)
            tan_acc = len(accessors)
            accessors.append({"bufferView": tan_bv, "componentType": 5126, "type": "VEC4", "count": vcount})
            attrs["TANGENT"] = tan_acc

        skin_idx: int | None = None
        joint_node_indices: list[int] = []
        if mesh.skin is not None and mesh.skin.joints:
            skin = mesh.skin
            jcount = len(skin.joints)
            if len(skin.vertex_joints) != vcount or len(skin.vertex_weights) != vcount:
                raise ValueError("Skin vertex_joints/vertex_weights must match vertex count")
            j_bytes = bytearray()
            w_bytes = bytearray()
            for vj, vw in zip(skin.vertex_joints, skin.vertex_weights):
                clamped_j = tuple(max(0, min(jcount - 1, int(idx))) for idx in vj)
                norm_w = normalize_weight4(vw)
                j_bytes.extend(struct.pack("<4H", *clamped_j))
                w_bytes.extend(struct.pack("<4f", *norm_w))
            j_bv = append_bin(bytes(j_bytes), target=34962)
            j_acc = len(accessors)
            accessors.append({"bufferView": j_bv, "componentType": 5123, "type": "VEC4", "count": vcount})
            w_bv = append_bin(bytes(w_bytes), target=34962)
            w_acc = len(accessors)
            accessors.append({"bufferView": w_bv, "componentType": 5126, "type": "VEC4", "count": vcount})
            attrs["JOINTS_0"] = j_acc
            attrs["WEIGHTS_0"] = w_acc

            base_joint_node = len(nodes)
            joint_node_indices = [base_joint_node + i for i in range(jcount)]
            children_map: dict[int, list[int]] = {}
            skeleton_root = joint_node_indices[0]
            for i, joint in enumerate(skin.joints):
                if joint.parent is not None and 0 <= joint.parent < jcount:
                    children_map.setdefault(joint.parent, []).append(joint_node_indices[i])
                elif joint.parent is None and i == 0:
                    skeleton_root = joint_node_indices[0]

            for i, joint in enumerate(skin.joints):
                jnode: dict[str, Any] = {
                    "name": joint.name,
                    "translation": [float(joint.translation[0]), float(joint.translation[1]), float(joint.translation[2])],
                }
                if joint.rotation is not None and len(joint.rotation) == 4:
                    jnode["rotation"] = [float(c) for c in joint.rotation]
                if joint.scale is not None and len(joint.scale) == 3:
                    jnode["scale"] = [float(c) for c in joint.scale]
                if i in children_map:
                    jnode["children"] = children_map[i]
                nodes.append(jnode)
                if joint.parent is None:
                    root_nodes.append(joint_node_indices[i])

            ibm_bytes = bytearray()
            for joint in skin.joints:
                if joint.inverse_bind_matrix is not None and len(joint.inverse_bind_matrix) == 16:
                    ibm_bytes.extend(struct.pack("<16f", *(float(x) for x in joint.inverse_bind_matrix)))
                else:
                    wx, wy, wz = joint.world_position
                    ibm_bytes.extend(
                        struct.pack(
                            "<16f",
                            1.0, 0.0, 0.0, 0.0,
                            0.0, 1.0, 0.0, 0.0,
                            0.0, 0.0, 1.0, 0.0,
                            -float(wx), -float(wy), -float(wz), 1.0,
                        )
                    )
            ibm_bv = append_bin(bytes(ibm_bytes))
            ibm_acc = len(accessors)
            accessors.append({"bufferView": ibm_bv, "componentType": 5126, "type": "MAT4", "count": jcount})
            skin_idx = len(skins)
            skins.append(
                {
                    "name": skin.name,
                    "inverseBindMatrices": ibm_acc,
                    "skeleton": skeleton_root,
                    "joints": joint_node_indices,
                }
            )

        groups: dict[int, list[tuple[int, int, int]]] = {}
        if mesh.face_materials is not None and len(mesh.face_materials) == len(mesh.faces):
            for tri, local_mid in zip(mesh.faces, mesh.face_materials):
                safe_mid = int(local_mid) if 0 <= int(local_mid) < len(mat_index_map) else 0
                groups.setdefault(safe_mid, []).append(tri)
        else:
            groups[0] = list(mesh.faces)

        primitives: list[dict[str, Any]] = []
        for local_mid in sorted(groups):
            gtris = groups[local_mid]
            use_u32 = vcount > 65535
            if use_u32:
                ibytes = b"".join(struct.pack("<3I", *t) for t in gtris)
                ctype = 5125
            else:
                ibytes = b"".join(struct.pack("<3H", *t) for t in gtris)
                ctype = 5123
            ibv = append_bin(ibytes, target=34963)
            iacc = len(accessors)
            accessors.append({"bufferView": ibv, "componentType": ctype, "type": "SCALAR", "count": len(gtris) * 3})
            primitives.append({"attributes": dict(attrs), "indices": iacc, "material": mat_index_map[local_mid]})

        mesh_idx = len(gltf_meshes)
        gltf_meshes.append({"name": mesh.name, "primitives": primitives})
        mesh_node: dict[str, Any] = {"name": mesh.name, "mesh": mesh_idx}
        if skin_idx is not None:
            mesh_node["skin"] = skin_idx
        if transform:
            if "translation" in transform:
                mesh_node["translation"] = [float(x) for x in transform["translation"][:3]]
            if "rotation" in transform:
                qx, qy, qz, qw = [float(x) for x in transform["rotation"][:4]]
                ql = math.sqrt(qx * qx + qy * qy + qz * qz + qw * qw)
                if ql <= 1e-12 or not math.isfinite(ql):
                    raise ValueError("Invalid zero-length or non-finite rotation quaternion")
                mesh_node["rotation"] = [qx / ql, qy / ql, qz / ql, qw / ql]
            if "scale" in transform:
                mesh_node["scale"] = [float(x) for x in transform["scale"][:3]]
        mesh_node_idx = len(nodes)
        nodes.append(mesh_node)
        root_nodes.append(mesh_node_idx)

        for anim in mesh.animations:
            samplers_out: list[dict[str, Any]] = []
            channels_out: list[dict[str, Any]] = []
            seen_targets: set[tuple[int, str]] = set()
            for track in anim.tracks:
                if not track.times or len(track.times) != len(track.values):
                    continue
                if len(track.times) > MAX_KEYFRAMES:
                    raise ValueError("Animation exceeds maximum keyframe count")
                if joint_node_indices:
                    if not (0 <= track.joint_index < len(joint_node_indices)):
                        continue
                    target_node = joint_node_indices[track.joint_index]
                else:
                    target_node = mesh_node_idx
                if (target_node, track.path) in seen_targets:
                    continue
                seen_targets.add((target_node, track.path))
                times_f32 = [struct.unpack("<f", struct.pack("<f", float(t)))[0] for t in track.times]
                if any((not math.isfinite(t)) or t < 0.0 for t in times_f32):
                    raise ValueError("Animation timestamps must be finite and >= 0")
                if any(times_f32[i] >= times_f32[i + 1] for i in range(len(times_f32) - 1)):
                    raise ValueError("Animation timestamps must be strictly increasing in float32")
                t_bytes = b"".join(struct.pack("<f", t) for t in times_f32)
                t_bv = append_bin(t_bytes)
                t_acc = len(accessors)
                accessors.append(
                    {
                        "bufferView": t_bv,
                        "componentType": 5126,
                        "type": "SCALAR",
                        "count": len(times_f32),
                        "min": [times_f32[0]],
                        "max": [times_f32[-1]],
                    }
                )
                if track.path == "rotation":
                    v_bytes = bytearray()
                    for q in track.values:
                        qx, qy, qz, qw = float(q[0]), float(q[1]), float(q[2]), float(q[3])
                        if not (math.isfinite(qx) and math.isfinite(qy) and math.isfinite(qz) and math.isfinite(qw)):
                            raise ValueError("Non-finite animation quaternion")
                        ql = math.sqrt(qx * qx + qy * qy + qz * qz + qw * qw)
                        if ql <= 1e-12:
                            raise ValueError("Zero-length animation quaternion")
                        v_bytes.extend(struct.pack("<4f", qx / ql, qy / ql, qz / ql, qw / ql))
                    v_type = "VEC4"
                else:
                    v_bytes = bytearray()
                    for vec in track.values:
                        if not all(math.isfinite(float(c)) for c in vec[:3]):
                            raise ValueError("Non-finite animation vector")
                        v_bytes.extend(struct.pack("<3f", float(vec[0]), float(vec[1]), float(vec[2])))
                    v_type = "VEC3"
                v_bv = append_bin(bytes(v_bytes))
                v_acc = len(accessors)
                accessors.append({"bufferView": v_bv, "componentType": 5126, "type": v_type, "count": len(track.values)})
                s_idx = len(samplers_out)
                samplers_out.append({"input": t_acc, "interpolation": "LINEAR", "output": v_acc})
                channels_out.append({"sampler": s_idx, "target": {"node": target_node, "path": track.path}})
            if channels_out:
                animations.append({"name": anim.name, "samplers": samplers_out, "channels": channels_out})

    bin_body = b"".join(bin_chunks)
    bin_pad = (-len(bin_body)) % 4
    bin_padded = bin_body + (b"\x00" * bin_pad)

    doc: dict[str, Any] = {
        "asset": {"version": "2.0", "generator": generator},
        "scene": 0,
        "scenes": [{"nodes": root_nodes}],
        "nodes": nodes,
        "meshes": gltf_meshes,
        "materials": materials,
        "buffers": [{"byteLength": len(bin_body)}],
        "bufferViews": buffer_views,
        "accessors": accessors,
    }
    if images:
        doc["images"] = images
    if textures:
        doc["textures"] = textures
    if samplers:
        doc["samplers"] = samplers
    if skins:
        doc["skins"] = skins
    if animations:
        doc["animations"] = animations

    json_body = json.dumps(doc, separators=(",", ":"), allow_nan=False).encode("utf-8")
    json_pad = (-len(json_body)) % 4
    json_padded = json_body + (b" " * json_pad)
    total_len = 12 + 8 + len(json_padded) + 8 + len(bin_padded)
    return (
        struct.pack("<4sII", GLB_MAGIC, GLB_VERSION, total_len)
        + struct.pack("<II", len(json_padded), CHUNK_JSON)
        + json_padded
        + struct.pack("<II", len(bin_padded), CHUNK_BIN)
        + bin_padded
    )


def encode_glb(mesh: MeshData, *, generator: str = "rocko-3d-studio/0.7.0") -> bytes:
    return encode_glb_scene([(mesh, None)], generator=generator)


def write_glb(path: Path, mesh: MeshData, *, generator: str = "rocko-3d-studio/0.7.0") -> bytes:
    raw = encode_glb(mesh, generator=generator)
    ver = verify_glb_bytes(raw)
    if not ver["valid"]:
        raise ValueError("Encoded GLB failed verification: " + "; ".join(ver["errors"][:3]))
    durable_io.atomic_write_bytes(path, raw)
    return raw


def write_glb_scene(
    path: Path,
    meshes: list[tuple[MeshData, dict[str, Any] | None]],
    *,
    generator: str = "rocko-3d-studio/0.7.0",
) -> bytes:
    raw = encode_glb_scene(meshes, generator=generator)
    ver = verify_glb_bytes(raw)
    if not ver["valid"]:
        raise ValueError("Encoded scene GLB failed verification: " + "; ".join(ver["errors"][:3]))
    durable_io.atomic_write_bytes(path, raw)
    return raw


def encode_obj(mesh: MeshData) -> bytes:
    lines: list[str] = [f"# Exported by Rocko 3D Studio v0.7.0 ({mesh.name})"]
    for x, y, z in mesh.vertices:
        lines.append(f"v {x:.6g} {y:.6g} {z:.6g}")
    has_uv = mesh.uvs is not None and len(mesh.uvs) == len(mesh.vertices)
    has_norm = mesh.normals is not None and len(mesh.normals) == len(mesh.vertices)
    if has_uv:
        for u, v in mesh.uvs or []:
            lines.append(f"vt {u:.6g} {v:.6g}")
    if has_norm:
        for nx, ny, nz in mesh.normals or []:
            lines.append(f"vn {nx:.6g} {ny:.6g} {nz:.6g}")
    last_mid = None
    for fi, (a, b, c) in enumerate(mesh.faces):
        if mesh.face_materials is not None and fi < len(mesh.face_materials):
            mid = mesh.face_materials[fi]
            if mid != last_mid:
                mname = mesh.materials[mid].name if 0 <= mid < len(mesh.materials) else f"mat_{mid}"
                safe_mname = "".join(ch if ch.isalnum() or ch in "_-" else "_" for ch in mname)
                lines.append(f"usemtl {safe_mname}")
                last_mid = mid
        ia, ib, ic = a + 1, b + 1, c + 1
        if has_uv and has_norm:
            lines.append(f"f {ia}/{ia}/{ia} {ib}/{ib}/{ib} {ic}/{ic}/{ic}")
        elif has_uv:
            lines.append(f"f {ia}/{ia} {ib}/{ib} {ic}/{ic}")
        elif has_norm:
            lines.append(f"f {ia}//{ia} {ib}//{ib} {ic}//{ic}")
        else:
            lines.append(f"f {ia} {ib} {ic}")
    return ("\n".join(lines) + "\n").encode("utf-8")


def write_obj(path: Path, mesh: MeshData) -> bytes:
    raw = encode_obj(mesh)
    parsed = _read_obj_bytes(raw, name=mesh.name)
    if not parsed.vertices or not parsed.faces:
        raise ValueError("Encoded OBJ failed roundtrip check")
    durable_io.atomic_write_bytes(path, raw)
    return raw


def encode_stl_binary(mesh: MeshData) -> bytes:
    header = bytearray(80)
    header[:23] = b"Rocko 3D Studio v0.7.0 "
    out = bytearray(header)
    out.extend(struct.pack("<I", len(mesh.faces)))
    verts = mesh.vertices
    for a, b, c in mesh.faces:
        pa, pb, pc = verts[a], verts[b], verts[c]
        ux, uy, uz = pb[0] - pa[0], pb[1] - pa[1], pb[2] - pa[2]
        vx, vy, vz = pc[0] - pa[0], pc[1] - pa[1], pc[2] - pa[2]
        nx, ny, nz = _normalize_vec3((uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx))
        out.extend(struct.pack("<12fH", nx, ny, nz, *pa, *pb, *pc, 0))
    return bytes(out)


def write_stl_binary(path: Path, mesh: MeshData) -> bytes:
    raw = encode_stl_binary(mesh)
    parsed = _read_stl_bytes(raw, name=mesh.name)
    if len(parsed.faces) != len(mesh.faces):
        raise ValueError("Encoded STL failed roundtrip check")
    durable_io.atomic_write_bytes(path, raw)
    return raw


def _denorm_component(val: int | float, ctype: int) -> float:
    if ctype == 5121:
        return val / 255.0
    if ctype == 5123:
        return val / 65535.0
    if ctype == 5120:
        return max(val / 127.0, -1.0)
    if ctype == 5122:
        return max(val / 32767.0, -1.0)
    return float(val)


def _read_accessor(doc: dict[str, Any], buffers: dict[int, bytes], acc_idx: int) -> list[Any]:
    accessors = doc.get("accessors", [])
    views = doc.get("bufferViews", [])
    if not _is_valid_idx(acc_idx, len(accessors)):
        raise ValueError(f"Invalid accessor index: {acc_idx!r}")
    acc = accessors[acc_idx]
    bv_idx = acc.get("bufferView")
    if not _is_valid_idx(bv_idx, len(views)):
        raise ValueError(f"Accessor {acc_idx} has invalid bufferView index: {bv_idx!r}")
    bv = views[bv_idx]
    buf_idx = bv.get("buffer", 0)
    if isinstance(buf_idx, bool) or not isinstance(buf_idx, int) or buf_idx not in buffers:
        raise ValueError(f"bufferView {bv_idx} references unavailable buffer {buf_idx!r}")
    raw = buffers[buf_idx]

    bv_offset = bv.get("byteOffset", 0)
    bv_length = bv.get("byteLength")
    acc_offset = acc.get("byteOffset", 0)
    stride = bv.get("byteStride", 0)
    count = acc.get("count")
    ctype = acc.get("componentType")
    atype = acc.get("type")
    normalized = bool(acc.get("normalized", False))

    if any(isinstance(x, bool) or not isinstance(x, int) or x < 0 for x in (bv_offset, bv_length, acc_offset, stride, count)):
        raise ValueError(f"Accessor {acc_idx} has negative/non-integer layout parameters")
    if count > MAX_FACES * 3:
        raise ValueError(f"Accessor {acc_idx} count {count} exceeds resource limit")
    if ctype not in _COMP_FMT or atype not in _TYPE_COUNT:
        raise ValueError(f"Accessor {acc_idx} has unsupported componentType/type")

    cfmt, csize = _COMP_FMT[ctype]
    ccnt = _TYPE_COUNT[atype]
    elem_size = ccnt * csize
    step = stride or elem_size
    if step < elem_size:
        raise ValueError(f"bufferView {bv_idx} byteStride ({step}) < element size ({elem_size})")
    if bv_offset + bv_length > len(raw):
        raise ValueError(f"bufferView {bv_idx} exceeds buffer byteLength")
    if count > 0 and acc_offset + (count - 1) * step + elem_size > bv_length:
        raise ValueError(f"Accessor {acc_idx} exceeds declared bufferView byteLength")

    base_off = bv_offset + acc_offset
    out: list[Any] = []
    for i in range(count):
        vals = struct.unpack_from(f"<{ccnt}{cfmt}", raw, base_off + i * step)
        if normalized and ctype != 5126:
            vals = tuple(_denorm_component(v, ctype) for v in vals)
        out.append(vals[0] if ccnt == 1 else vals)
    return out


def parse_glb_raw(raw: bytes) -> tuple[dict[str, Any], bytes]:
    if len(raw) > MAX_MESH_FILE_BYTES:
        raise ValueError("GLB exceeds 64 MiB limit")
    if len(raw) < 20 or raw[:4] != GLB_MAGIC:
        raise ValueError("Invalid GLB magic header")
    version, total_len = struct.unpack_from("<II", raw, 4)
    if version != GLB_VERSION:
        raise ValueError(f"Unsupported GLB version: {version}")
    if total_len != len(raw) or total_len % 4 != 0:
        raise ValueError(f"GLB total length ({total_len}) invalid or unaligned")
    json_len, json_type = struct.unpack_from("<II", raw, 12)
    if json_type != CHUNK_JSON or json_len % 4 != 0 or 20 + json_len > len(raw):
        raise ValueError("Invalid or unaligned GLB JSON chunk")
    doc = json.loads(raw[20 : 20 + json_len].decode("utf-8"))
    if not isinstance(doc, dict):
        raise ValueError("GLB JSON root must be an object")

    offset = 20 + json_len
    bin_data = b""
    seen_bin = False
    while offset < len(raw):
        if offset + 8 > len(raw):
            raise ValueError("Truncated GLB chunk header")
        clen, ctype = struct.unpack_from("<II", raw, offset)
        if clen % 4 != 0 or offset + 8 + clen > len(raw):
            raise ValueError("Invalid or unaligned GLB chunk")
        payload = raw[offset + 8 : offset + 8 + clen]
        if ctype == CHUNK_BIN:
            if seen_bin:
                raise ValueError("Duplicate GLB BIN chunk")
            bin_data = payload
            seen_bin = True
        offset += 8 + clen

    bufs = doc.get("buffers", [])
    if bufs and isinstance(bufs[0], dict) and "uri" not in bufs[0]:
        decl_len = bufs[0].get("byteLength", 0)
        if isinstance(decl_len, bool) or not isinstance(decl_len, int) or decl_len < 0:
            raise ValueError("Invalid buffers[0].byteLength")
        if decl_len > len(bin_data) or (len(bin_data) - decl_len) > 3:
            raise ValueError("GLB BIN chunk length disagrees with buffers[0].byteLength")
    return doc, bin_data


def verify_glb_bytes(raw: bytes) -> dict[str, Any]:
    """Deeply validate a GLB binary: container, bounds, semantic types, skin weights, UVs, materials, animations."""
    errors: list[str] = []
    stats: dict[str, Any] = {
        "bytes": len(raw),
        "mesh_count": 0,
        "primitive_count": 0,
        "vertex_count": 0,
        "triangle_count": 0,
        "material_count": 0,
        "texture_count": 0,
        "image_count": 0,
        "has_normals": False,
        "has_uvs": False,
        "has_skin": False,
        "joint_count": 0,
        "animation_count": 0,
        "min_weight_sum": None,
        "max_weight_sum": None,
    }
    try:
        doc, bin_data = parse_glb_raw(raw)
    except Exception as exc:
        return {"valid": False, "errors": [str(exc)], "stats": stats}

    if doc.get("asset", {}).get("version") != "2.0":
        errors.append("glTF asset.version must be '2.0'")
        return {"valid": False, "errors": errors, "stats": stats}

    buffers = {0: bin_data}
    accessors = doc.get("accessors", [])
    views = doc.get("bufferViews", [])
    materials = doc.get("materials", [])
    images = doc.get("images", [])
    textures = doc.get("textures", [])
    skins = doc.get("skins", [])
    nodes = doc.get("nodes", [])
    anims = doc.get("animations", [])
    meshes = doc.get("meshes", [])

    stats["mesh_count"] = len(meshes)
    stats["material_count"] = len(materials)
    stats["texture_count"] = len(textures)
    stats["image_count"] = len(images)
    stats["animation_count"] = len(anims)

    for img_idx, img in enumerate(images):
        bv_idx = img.get("bufferView")
        if bv_idx is not None:
            if not _is_valid_idx(bv_idx, len(views)):
                errors.append(f"images[{img_idx}].bufferView out of range")
            else:
                bv = views[bv_idx]
                off = int(bv.get("byteOffset", 0))
                blen = int(bv.get("byteLength", 0))
                if off < 0 or blen <= 0 or off + blen > len(bin_data):
                    errors.append(f"images[{img_idx}] bufferView out of buffer bounds")
                else:
                    chunk = bin_data[off : off + blen]
                    if img.get("mimeType") == "image/png" and not chunk.startswith(PNG_SIG):
                        errors.append(f"images[{img_idx}] missing PNG signature")

    for tex_idx, tex in enumerate(textures):
        src = tex.get("source")
        if src is not None and not _is_valid_idx(src, len(images)):
            errors.append(f"textures[{tex_idx}].source out of range")

    mat_needs_uv: dict[int, bool] = {}
    for mat_idx, mat in enumerate(materials):
        pbr = mat.get("pbrMetallicRoughness", {})
        needs_uv = False
        for key in ("baseColorTexture", "metallicRoughnessTexture"):
            tinfo = pbr.get(key)
            if isinstance(tinfo, dict):
                needs_uv = True
                if not _is_valid_idx(tinfo.get("index"), len(textures)):
                    errors.append(f"materials[{mat_idx}].{key} index out of range")
        for key in ("normalTexture", "occlusionTexture", "emissiveTexture"):
            tinfo = mat.get(key)
            if isinstance(tinfo, dict):
                needs_uv = True
                if not _is_valid_idx(tinfo.get("index"), len(textures)):
                    errors.append(f"materials[{mat_idx}].{key} index out of range")
        mat_needs_uv[mat_idx] = needs_uv

    # Map mesh index -> joint counts of skins bound to that mesh via nodes
    mesh_skin_joint_limits: dict[int, int] = {}
    for s_idx, sk in enumerate(skins):
        joints = sk.get("joints", [])
        if not joints:
            errors.append(f"skins[{s_idx}] has no joints")
        stats["has_skin"] = True
        stats["joint_count"] += len(joints)
        for jn in joints:
            if not _is_valid_idx(jn, len(nodes)):
                errors.append(f"skins[{s_idx}] joint node {jn} out of range")
        ibm_idx = sk.get("inverseBindMatrices")
        if ibm_idx is not None:
            if not _is_valid_idx(ibm_idx, len(accessors)):
                errors.append(f"skins[{s_idx}] invalid inverseBindMatrices index")
            else:
                acc = accessors[ibm_idx]
                if acc.get("componentType") != 5126 or acc.get("type") != "MAT4":
                    errors.append(f"skins[{s_idx}] inverseBindMatrices must be FLOAT MAT4")
                try:
                    ibms = _read_accessor(doc, buffers, ibm_idx)
                    if len(ibms) != len(joints):
                        errors.append(f"skins[{s_idx}] inverseBindMatrices count != joints count")
                except Exception as exc:
                    errors.append(f"skins[{s_idx}] inverseBindMatrices unreadable: {exc}")

    for nd in nodes:
        m_i = nd.get("mesh")
        s_i = nd.get("skin")
        if _is_valid_idx(m_i, len(meshes)) and _is_valid_idx(s_i, len(skins)):
            jc = len(skins[s_i].get("joints", []))
            mesh_skin_joint_limits[m_i] = min(mesh_skin_joint_limits.get(m_i, jc), jc)

    min_w_sum: float | None = None
    max_w_sum: float | None = None
    seen_pos_accessors: set[int] = set()
    for m_idx, mesh in enumerate(meshes):
        skin_limit = mesh_skin_joint_limits.get(m_idx)
        for p_idx, prim in enumerate(mesh.get("primitives", [])):
            stats["primitive_count"] += 1
            attrs = prim.get("attributes", {})
            if "POSITION" not in attrs:
                errors.append(f"meshes[{m_idx}].primitives[{p_idx}] missing POSITION")
                continue
            pos_idx = attrs["POSITION"]
            if not _is_valid_idx(pos_idx, len(accessors)):
                errors.append(f"POSITION accessor index {pos_idx} out of range")
                continue
            pos_acc = accessors[pos_idx]
            if pos_acc.get("componentType") != 5126 or pos_acc.get("type") != "VEC3":
                errors.append(f"POSITION accessor {pos_idx} must be FLOAT VEC3")
                continue
            try:
                pts = _read_accessor(doc, buffers, pos_idx)
            except Exception as exc:
                errors.append(f"POSITION accessor {pos_idx} unreadable: {exc}")
                continue
            vcount = len(pts)
            if pos_idx not in seen_pos_accessors:
                seen_pos_accessors.add(pos_idx)
                stats["vertex_count"] += vcount
            if vcount == 0:
                errors.append(f"POSITION accessor {pos_idx} is empty")
                continue

            # Explicit finiteness check across EVERY vertex coordinate (NaN-safe!)
            if any(not (math.isfinite(p[0]) and math.isfinite(p[1]) and math.isfinite(p[2])) for p in pts):
                errors.append(f"POSITION accessor {pos_idx} contains non-finite coordinates")
            else:
                acc_min = pos_acc.get("min")
                acc_max = pos_acc.get("max")
                if not (
                    isinstance(acc_min, list)
                    and len(acc_min) == 3
                    and isinstance(acc_max, list)
                    and len(acc_max) == 3
                    and all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in (*acc_min, *acc_max))
                ):
                    errors.append(f"POSITION accessor {pos_idx} missing valid finite min/max bounds")
                else:
                    real_min = [min(p[a] for p in pts) for a in range(3)]
                    real_max = [max(p[a] for p in pts) for a in range(3)]
                    for a in range(3):
                        if abs(real_min[a] - acc_min[a]) > 1e-4 or abs(real_max[a] - acc_max[a]) > 1e-4:
                            errors.append(f"POSITION accessor {pos_idx} min/max mismatch on axis {a}")
                            break

            mid = prim.get("material")
            if mid is not None:
                if not _is_valid_idx(mid, len(materials)):
                    errors.append(f"meshes[{m_idx}].primitives[{p_idx}] invalid material index {mid}")
                elif mat_needs_uv.get(mid) and "TEXCOORD_0" not in attrs:
                    errors.append(f"meshes[{m_idx}].primitives[{p_idx}] uses textured material without TEXCOORD_0")

            if "indices" in prim:
                i_idx = prim["indices"]
                if not _is_valid_idx(i_idx, len(accessors)):
                    errors.append(f"indices accessor {i_idx} out of range")
                else:
                    i_acc = accessors[i_idx]
                    if i_acc.get("type") != "SCALAR" or i_acc.get("componentType") not in (5121, 5123, 5125):
                        errors.append(f"indices accessor {i_idx} must be unsigned integer SCALAR")
                    try:
                        idxs = _read_accessor(doc, buffers, i_idx)
                        if len(idxs) % 3 != 0:
                            errors.append(f"meshes[{m_idx}].primitives[{p_idx}] indices count not multiple of 3")
                        stats["triangle_count"] += len(idxs) // 3
                        if idxs and (min(idxs) < 0 or max(idxs) >= vcount):
                            errors.append(f"meshes[{m_idx}].primitives[{p_idx}] index out of bounds")
                    except Exception as exc:
                        errors.append(f"indices accessor unreadable: {exc}")
            else:
                stats["triangle_count"] += vcount // 3

            if "NORMAL" in attrs:
                stats["has_normals"] = True
                n_idx = attrs["NORMAL"]
                if not _is_valid_idx(n_idx, len(accessors)) or accessors[n_idx].get("componentType") != 5126 or accessors[n_idx].get("type") != "VEC3":
                    errors.append("NORMAL accessor must be FLOAT VEC3")
                else:
                    try:
                        nrms = _read_accessor(doc, buffers, n_idx)
                        if len(nrms) != vcount:
                            errors.append("NORMAL count != POSITION count")
                        else:
                            bad_n = sum(
                                1
                                for n in nrms
                                if not all(math.isfinite(c) for c in n) or abs(math.hypot(*n) - 1.0) > 0.05
                            )
                            if bad_n:
                                errors.append(f"NORMAL contains {bad_n} non-unit/non-finite vectors")
                    except Exception as exc:
                        errors.append(f"NORMAL accessor unreadable: {exc}")

            if "TEXCOORD_0" in attrs:
                stats["has_uvs"] = True
                uv_idx = attrs["TEXCOORD_0"]
                if not _is_valid_idx(uv_idx, len(accessors)) or accessors[uv_idx].get("type") != "VEC2":
                    errors.append("TEXCOORD_0 accessor must be VEC2")
                else:
                    try:
                        uvs = _read_accessor(doc, buffers, uv_idx)
                        if len(uvs) != vcount:
                            errors.append("TEXCOORD_0 count != POSITION count")
                        elif any(not (math.isfinite(u[0]) and math.isfinite(u[1])) for u in uvs):
                            errors.append("TEXCOORD_0 contains non-finite coordinates")
                    except Exception as exc:
                        errors.append(f"TEXCOORD_0 accessor unreadable: {exc}")

            if "JOINTS_0" in attrs or "WEIGHTS_0" in attrs:
                if "JOINTS_0" not in attrs or "WEIGHTS_0" not in attrs:
                    errors.append("Primitive must provide both JOINTS_0 and WEIGHTS_0")
                else:
                    j_idx, w_idx = attrs["JOINTS_0"], attrs["WEIGHTS_0"]
                    if (
                        not _is_valid_idx(j_idx, len(accessors))
                        or not _is_valid_idx(w_idx, len(accessors))
                        or accessors[j_idx].get("type") != "VEC4"
                        or accessors[j_idx].get("componentType") not in (5121, 5123)
                        or accessors[w_idx].get("type") != "VEC4"
                        or accessors[w_idx].get("componentType") not in (5126, 5121, 5123)
                    ):
                        errors.append("JOINTS_0/WEIGHTS_0 have invalid glTF accessor types")
                    else:
                        try:
                            jvals = _read_accessor(doc, buffers, j_idx)
                            wvals = _read_accessor(doc, buffers, w_idx)
                            if len(jvals) != vcount or len(wvals) != vcount:
                                errors.append("JOINTS_0/WEIGHTS_0 count != POSITION count")
                            else:
                                for j4, w4 in zip(jvals, wvals):
                                    if skin_limit is not None and any(j < 0 or j >= skin_limit for j in j4):
                                        errors.append("JOINTS_0 contains out-of-range joint index for mesh skin")
                                        break
                                    if any((not math.isfinite(x)) or x < -1e-5 for x in w4):
                                        errors.append("WEIGHTS_0 contains negative or non-finite weight")
                                        break
                                    wsum = sum(w4)
                                    min_w_sum = wsum if min_w_sum is None else min(min_w_sum, wsum)
                                    max_w_sum = wsum if max_w_sum is None else max(max_w_sum, wsum)
                                    if abs(wsum - 1.0) > 1e-3:
                                        errors.append(f"WEIGHTS_0 sum {wsum:.5f} != 1.0")
                                        break
                        except Exception as exc:
                            errors.append(f"Skin accessors unreadable: {exc}")

    for a_idx, anim in enumerate(anims):
        asamplers = anim.get("samplers", [])
        seen_ch: set[tuple[int, str]] = set()
        for c_idx, ch in enumerate(anim.get("channels", [])):
            s_idx = ch.get("sampler")
            tgt = ch.get("target", {})
            node_i = tgt.get("node")
            path_s = str(tgt.get("path") or "")
            if not _is_valid_idx(s_idx, len(asamplers)):
                errors.append(f"animations[{a_idx}].channels[{c_idx}] invalid sampler")
                continue
            if not _is_valid_idx(node_i, len(nodes)):
                errors.append(f"animations[{a_idx}].channels[{c_idx}] invalid target node")
                continue
            if (node_i, path_s) in seen_ch:
                errors.append(f"animations[{a_idx}] duplicate target channel ({node_i}, {path_s})")
            seen_ch.add((node_i, path_s))
            try:
                smp = asamplers[s_idx]
                tvals = _read_accessor(doc, buffers, smp["input"])
                ovals = _read_accessor(doc, buffers, smp["output"])
                if len(tvals) != len(ovals) or not tvals:
                    errors.append(f"animations[{a_idx}].samplers[{s_idx}] input/output mismatch")
                elif any((not math.isfinite(t)) or t < 0.0 for t in tvals):
                    errors.append(f"animations[{a_idx}].samplers[{s_idx}] invalid timestamps")
                elif any(tvals[i] >= tvals[i + 1] for i in range(len(tvals) - 1)):
                    errors.append(f"animations[{a_idx}].samplers[{s_idx}] timestamps not strictly increasing")
            except Exception as exc:
                errors.append(f"animations[{a_idx}].samplers[{s_idx}] unreadable: {exc}")

    stats["min_weight_sum"] = round(min_w_sum, 6) if min_w_sum is not None else None
    stats["max_weight_sum"] = round(max_w_sum, 6) if max_w_sum is not None else None
    return {"valid": not errors, "errors": errors, "stats": stats}


def verify_glb(path: Path) -> dict[str, Any]:
    safe_p = safe_fs.validate_safe_path(path)
    if safe_p.stat().st_size > MAX_MESH_FILE_BYTES:
        return {"valid": False, "errors": ["GLB exceeds 64 MiB limit"], "stats": {}}
    raw = safe_p.read_bytes()
    durable_io.evict_page_cache(safe_p)
    return verify_glb_bytes(raw)


def _extract_embedded_texture(doc: dict[str, Any], buffers: dict[int, bytes], tex_info: Any) -> TextureImage | None:
    if not isinstance(tex_info, dict):
        return None
    textures = doc.get("textures", [])
    images = doc.get("images", [])
    views = doc.get("bufferViews", [])
    t_idx = tex_info.get("index")
    if not _is_valid_idx(t_idx, len(textures)):
        return None
    src_idx = textures[t_idx].get("source")
    if not _is_valid_idx(src_idx, len(images)):
        return None
    img = images[src_idx]
    bv_idx = img.get("bufferView")
    if not _is_valid_idx(bv_idx, len(views)):
        return None
    bv = views[bv_idx]
    buf_idx = bv.get("buffer", 0)
    if buf_idx not in buffers:
        return None
    off = int(bv.get("byteOffset", 0))
    blen = int(bv.get("byteLength", 0))
    raw = buffers[buf_idx][off : off + blen]
    if not raw.startswith(PNG_SIG):
        return None
    return TextureImage(name=str(img.get("name") or f"tex_{src_idx}"), png_bytes=raw, mime_type="image/png")


def _read_gltf_doc(doc: dict[str, Any], buffers: dict[int, bytes], name: str = "LoadedMesh") -> MeshData:
    all_verts: list[tuple[float, float, float]] = []
    all_faces: list[tuple[int, int, int]] = []
    all_normals: list[tuple[float, float, float]] = []
    all_tangents: list[tuple[float, float, float, float]] = []
    all_uvs: list[tuple[float, float]] = []
    all_joints: list[tuple[int, int, int, int]] = []
    all_weights: list[tuple[float, float, float, float]] = []
    face_mats: list[int] = []
    has_normals = True
    has_tangents = True
    has_uvs = True
    has_skin_attrs = True

    mat_specs: list[MaterialSpec] = []
    for m in doc.get("materials", []):
        pbr = m.get("pbrMetallicRoughness", {})
        bcf = pbr.get("baseColorFactor", [1.0, 1.0, 1.0, 1.0])
        mat_specs.append(
            MaterialSpec(
                name=str(m.get("name") or f"Material_{len(mat_specs)}"),
                base_color_factor=[float(x) for x in bcf[:4]],
                metallic_factor=float(pbr.get("metallicFactor", 1.0)),
                roughness_factor=float(pbr.get("roughnessFactor", 1.0)),
                emissive_factor=[float(x) for x in m.get("emissiveFactor", [0.0, 0.0, 0.0])[:3]],
                double_sided=bool(m.get("doubleSided", False)),
                base_color_image=_extract_embedded_texture(doc, buffers, pbr.get("baseColorTexture")),
                metallic_roughness_image=_extract_embedded_texture(doc, buffers, pbr.get("metallicRoughnessTexture")),
                normal_image=_extract_embedded_texture(doc, buffers, m.get("normalTexture")),
                occlusion_image=_extract_embedded_texture(doc, buffers, m.get("occlusionTexture")),
            )
        )
    if not mat_specs:
        mat_specs.append(MaterialSpec())

    # Evaluate active scene graph transforms for mesh instances
    meshes_list = doc.get("meshes", [])
    nodes_list = doc.get("nodes", [])
    scenes_list = doc.get("scenes", [])
    instances: list[tuple[int, list[float], int | None]] = []

    if scenes_list and nodes_list:
        active_scene = doc.get("scene", 0)
        if not _is_valid_idx(active_scene, len(scenes_list)):
            active_scene = 0
        visiting: set[int] = set()

        def visit_node(n_idx: int, parent_m: list[float]) -> None:
            if not _is_valid_idx(n_idx, len(nodes_list)) or n_idx in visiting:
                return
            visiting.add(n_idx)
            nd = nodes_list[n_idx]
            if "matrix" in nd and isinstance(nd["matrix"], list) and len(nd["matrix"]) == 16:
                local_m = [float(x) for x in nd["matrix"]]
            else:
                local_m = _mat4_from_trs(nd.get("translation"), nd.get("rotation"), nd.get("scale"))
            world_m = _mat4_mul_col(parent_m, local_m)
            m_idx = nd.get("mesh")
            s_idx = nd.get("skin")
            if _is_valid_idx(m_idx, len(meshes_list)):
                # Skinned meshes stay in bind-pose space (skin drives deformation)
                eff_m = _mat4_identity() if s_idx is not None else world_m
                instances.append((m_idx, eff_m, s_idx if isinstance(s_idx, int) else None))
            for ch in nd.get("children", []):
                visit_node(ch, world_m)
            visiting.remove(n_idx)

        for root_n in scenes_list[active_scene].get("nodes", []):
            visit_node(root_n, _mat4_identity())
    if not instances:
        instances = [(i, _mat4_identity(), None) for i in range(len(meshes_list))]

    active_skin_idx: int | None = None
    for inst_i, (m_idx, world_m, s_idx) in enumerate(instances):
        if s_idx is not None and active_skin_idx is None:
            active_skin_idx = s_idx
        mesh_obj = meshes_list[m_idx]
        # Share decoded vertex blocks across primitives in the same mesh instance when attributes match!
        prim_attr_cache: dict[tuple[Any, ...], tuple[int, int]] = {}
        is_ident = all(abs(world_m[k] - _mat4_identity()[k]) < 1e-7 for k in range(16))

        for prim in mesh_obj.get("primitives", []):
            attrs = prim.get("attributes", {})
            if "POSITION" not in attrs:
                continue
            sig = (
                inst_i,
                attrs.get("POSITION"),
                attrs.get("NORMAL"),
                attrs.get("TANGENT"),
                attrs.get("TEXCOORD_0"),
                attrs.get("JOINTS_0"),
                attrs.get("WEIGHTS_0"),
            )
            cached = prim_attr_cache.get(sig)
            if cached is not None:
                base, p_vcount = cached
            else:
                pts = _read_accessor(doc, buffers, attrs["POSITION"])
                p_vcount = len(pts)
                if len(all_verts) + p_vcount > MAX_VERTICES:
                    raise ValueError("Imported mesh exceeds MAX_VERTICES limit")
                base = len(all_verts)
                for p in pts:
                    pt = (float(p[0]), float(p[1]), float(p[2]))
                    if not (math.isfinite(pt[0]) and math.isfinite(pt[1]) and math.isfinite(pt[2])):
                        raise ValueError("Imported mesh contains non-finite vertex coordinate")
                    all_verts.append(pt if is_ident else _xform_point(world_m, pt))

                if "NORMAL" in attrs and has_normals:
                    nrms = _read_accessor(doc, buffers, attrs["NORMAL"])
                    if len(nrms) != p_vcount:
                        has_normals = False
                    else:
                        for n in nrms:
                            nv = (float(n[0]), float(n[1]), float(n[2]))
                            all_normals.append(_normalize_vec3(nv) if is_ident else _xform_normal(world_m, nv))
                else:
                    has_normals = False

                if "TANGENT" in attrs and has_tangents:
                    tans = _read_accessor(doc, buffers, attrs["TANGENT"])
                    if len(tans) != p_vcount:
                        has_tangents = False
                    else:
                        all_tangents.extend((float(t[0]), float(t[1]), float(t[2]), float(t[3])) for t in tans)
                else:
                    has_tangents = False

                if "TEXCOORD_0" in attrs and has_uvs:
                    uvs = _read_accessor(doc, buffers, attrs["TEXCOORD_0"])
                    if len(uvs) != p_vcount:
                        has_uvs = False
                    else:
                        all_uvs.extend((float(u[0]), float(u[1])) for u in uvs)
                else:
                    has_uvs = False

                if "JOINTS_0" in attrs and "WEIGHTS_0" in attrs and has_skin_attrs:
                    jvs = _read_accessor(doc, buffers, attrs["JOINTS_0"])
                    wvs = _read_accessor(doc, buffers, attrs["WEIGHTS_0"])
                    if len(jvs) != p_vcount or len(wvs) != p_vcount:
                        has_skin_attrs = False
                    else:
                        all_joints.extend((int(j[0]), int(j[1]), int(j[2]), int(j[3])) for j in jvs)
                        all_weights.extend(
                            normalize_weight4((float(w[0]), float(w[1]), float(w[2]), float(w[3]))) for w in wvs
                        )
                else:
                    has_skin_attrs = False
                prim_attr_cache[sig] = (base, p_vcount)

            mid = prim.get("material", 0)
            if not _is_valid_idx(mid, len(mat_specs)):
                mid = 0
            if "indices" in prim:
                idxs = _read_accessor(doc, buffers, prim["indices"])
                if len(all_faces) + len(idxs) // 3 > MAX_FACES:
                    raise ValueError("Imported mesh exceeds MAX_FACES limit")
                for t in range(0, len(idxs) - 2, 3):
                    a, b, c = int(idxs[t]), int(idxs[t + 1]), int(idxs[t + 2])
                    if not (0 <= a < p_vcount and 0 <= b < p_vcount and 0 <= c < p_vcount):
                        raise ValueError("Imported mesh primitive has out-of-range vertex index")
                    all_faces.append((base + a, base + b, base + c))
                    face_mats.append(mid)
            else:
                if len(all_faces) + p_vcount // 3 > MAX_FACES:
                    raise ValueError("Imported mesh exceeds MAX_FACES limit")
                for t in range(0, p_vcount - 2, 3):
                    all_faces.append((base + t, base + t + 1, base + t + 2))
                    face_mats.append(mid)

    skin_spec: SkinSpec | None = None
    node_to_jidx: dict[int, int] = {}
    skins_list = doc.get("skins", [])
    if has_skin_attrs and skins_list:
        s_pick = active_skin_idx if (active_skin_idx is not None and _is_valid_idx(active_skin_idx, len(skins_list))) else 0
        sk = skins_list[s_pick]
        jnode_list = list(sk.get("joints", []))
        node_to_jidx = {nidx: jidx for jidx, nidx in enumerate(jnode_list)}
        parent_of: dict[int, int] = {}
        for jidx, nidx in enumerate(jnode_list):
            if _is_valid_idx(nidx, len(nodes_list)):
                for ch in nodes_list[nidx].get("children", []):
                    if ch in node_to_jidx:
                        parent_of[node_to_jidx[ch]] = jidx
        ibms = _read_accessor(doc, buffers, sk["inverseBindMatrices"]) if "inverseBindMatrices" in sk else []
        joints_out: list[JointSpec] = []
        for jidx, nidx in enumerate(jnode_list):
            node = nodes_list[nidx]
            tr = node.get("translation", [0.0, 0.0, 0.0])
            rot = node.get("rotation")
            scl = node.get("scale")
            ibm_tuple = tuple(float(x) for x in ibms[jidx]) if jidx < len(ibms) else None
            if ibm_tuple is not None:
                wpos = (-ibm_tuple[12], -ibm_tuple[13], -ibm_tuple[14])
            else:
                wpos = (float(tr[0]), float(tr[1]), float(tr[2]))
            joints_out.append(
                JointSpec(
                    name=str(node.get("name") or f"Joint_{jidx}"),
                    parent=parent_of.get(jidx),
                    translation=(float(tr[0]), float(tr[1]), float(tr[2])),
                    world_position=wpos,
                    rotation=(float(rot[0]), float(rot[1]), float(rot[2]), float(rot[3])) if isinstance(rot, list) and len(rot) == 4 else None,
                    scale=(float(scl[0]), float(scl[1]), float(scl[2])) if isinstance(scl, list) and len(scl) == 3 else None,
                    inverse_bind_matrix=ibm_tuple,
                )
            )
        if joints_out and len(all_joints) == len(all_verts):
            skin_spec = SkinSpec(
                name=str(sk.get("name") or "Armature"),
                joints=joints_out,
                vertex_joints=all_joints,
                vertex_weights=all_weights,
            )

    # Preserve existing glTF animations mapped to skin joints
    animations_out: list[AnimationSpec] = []
    for a_idx, anim in enumerate(doc.get("animations", [])):
        asamplers = anim.get("samplers", [])
        tracks_out: list[AnimationTrack] = []
        for ch in anim.get("channels", []):
            s_i = ch.get("sampler")
            tgt = ch.get("target", {})
            n_i = tgt.get("node")
            path_s = str(tgt.get("path") or "")
            if path_s not in ("translation", "rotation", "scale") or not _is_valid_idx(s_i, len(asamplers)):
                continue
            j_idx = node_to_jidx.get(n_i)
            if j_idx is None:
                continue
            smp = asamplers[s_i]
            tvals = [float(t) for t in _read_accessor(doc, buffers, smp["input"])]
            ovals = [tuple(float(c) for c in v) for v in _read_accessor(doc, buffers, smp["output"])]
            if len(tvals) == len(ovals) and len(tvals) >= 2:
                tracks_out.append(AnimationTrack(joint_index=j_idx, path=path_s, times=tvals, values=ovals))
        if tracks_out:
            animations_out.append(AnimationSpec(name=str(anim.get("name") or f"Anim_{a_idx}"), tracks=tracks_out))

    return MeshData(
        vertices=all_verts,
        faces=all_faces,
        normals=all_normals if (has_normals and len(all_normals) == len(all_verts)) else None,
        tangents=all_tangents if (has_tangents and len(all_tangents) == len(all_verts)) else None,
        uvs=all_uvs if (has_uvs and len(all_uvs) == len(all_verts)) else None,
        face_materials=face_mats if len(face_mats) == len(all_faces) else None,
        materials=mat_specs,
        skin=skin_spec,
        animations=animations_out,
        name=name,
    )


def _read_obj_bytes(raw: bytes, name: str = "LoadedOBJ") -> MeshData:
    if len(raw) > MAX_MESH_FILE_BYTES:
        raise ValueError("OBJ exceeds 64 MiB limit")
    verts: list[tuple[float, float, float]] = []
    vts: list[tuple[float, float]] = []
    vns: list[tuple[float, float, float]] = []
    faces: list[tuple[int, int, int]] = []
    out_verts: list[tuple[float, float, float]] = []
    out_uvs: list[tuple[float, float]] = []
    out_norms: list[tuple[float, float, float]] = []
    combo_map: dict[tuple[int, int, int], int] = {}
    has_any_vt = False
    has_any_vn = False

    for line in raw.decode("utf-8-sig", errors="replace").splitlines():
        fields = line.partition("#")[0].split()
        if not fields:
            continue
        kind, vals = fields[0], fields[1:]
        if kind == "v" and len(vals) >= 3:
            pt = (float(vals[0]), float(vals[1]), float(vals[2]))
            if not all(math.isfinite(c) for c in pt):
                raise ValueError("Non-finite vertex in OBJ")
            verts.append(pt)
            if len(verts) > MAX_VERTICES:
                raise ValueError("OBJ exceeds MAX_VERTICES limit")
        elif kind == "vt" and len(vals) >= 2:
            uv_p = (float(vals[0]), float(vals[1]))
            if not (math.isfinite(uv_p[0]) and math.isfinite(uv_p[1])):
                raise ValueError("Non-finite UV in OBJ")
            vts.append(uv_p)
        elif kind == "vn" and len(vals) >= 3:
            nv = (float(vals[0]), float(vals[1]), float(vals[2]))
            if not all(math.isfinite(c) for c in nv):
                raise ValueError("Non-finite normal in OBJ")
            vns.append(nv)
        elif kind == "f" and len(vals) >= 3:
            poly: list[int] = []
            for tok in vals:
                parts = tok.split("/")
                vi = int(parts[0])
                vi = vi - 1 if vi > 0 else len(verts) + vi
                if not (0 <= vi < len(verts)):
                    raise ValueError("Invalid OBJ vertex index")
                ti = -1
                if len(parts) >= 2 and parts[1]:
                    ti = int(parts[1])
                    ti = ti - 1 if ti > 0 else len(vts) + ti
                    if 0 <= ti < len(vts):
                        has_any_vt = True
                    else:
                        ti = -1
                ni = -1
                if len(parts) >= 3 and parts[2]:
                    ni = int(parts[2])
                    ni = ni - 1 if ni > 0 else len(vns) + ni
                    if 0 <= ni < len(vns):
                        has_any_vn = True
                    else:
                        ni = -1
                key = (vi, ti, ni)
                idx = combo_map.get(key)
                if idx is None:
                    idx = len(out_verts)
                    if idx >= MAX_VERTICES:
                        raise ValueError("OBJ exceeds MAX_VERTICES limit")
                    combo_map[key] = idx
                    out_verts.append(verts[vi])
                    out_uvs.append(vts[ti] if ti >= 0 else (0.0, 0.0))
                    out_norms.append(vns[ni] if ni >= 0 else (0.0, 1.0, 0.0))
                poly.append(idx)
            for j, k in zip(poly[1:], poly[2:]):
                faces.append((poly[0], j, k))
                if len(faces) > MAX_FACES:
                    raise ValueError("OBJ exceeds MAX_FACES limit")

    if not out_verts and verts:
        out_verts = verts
    return MeshData(
        vertices=out_verts,
        faces=faces,
        normals=out_norms if has_any_vn else None,
        uvs=out_uvs if has_any_vt else None,
        materials=[MaterialSpec()],
        name=name,
    )


def _read_stl_bytes(raw: bytes, name: str = "LoadedSTL") -> MeshData:
    if len(raw) > MAX_MESH_FILE_BYTES:
        raise ValueError("STL exceeds 64 MiB limit")
    verts: list[tuple[float, float, float]] = []
    faces: list[tuple[int, int, int]] = []
    if len(raw) >= 84 and len(raw) == 84 + 50 * struct.unpack_from("<I", raw, 80)[0]:
        tri_count = struct.unpack_from("<I", raw, 80)[0]
        if tri_count > MAX_FACES:
            raise ValueError("STL exceeds MAX_FACES limit")
        for row in struct.iter_unpack("<12f2x", raw[84:]):
            base = len(verts)
            for off in (3, 6, 9):
                pt = (float(row[off]), float(row[off + 1]), float(row[off + 2]))
                if not all(math.isfinite(c) for c in pt):
                    raise ValueError("Non-finite vertex in binary STL")
                verts.append(pt)
            faces.append((base, base + 1, base + 2))
    else:
        pts: list[tuple[float, float, float]] = []
        for line in raw.decode("ascii", errors="replace").splitlines():
            fields = line.lower().split()
            if fields[:1] == ["vertex"] and len(fields) >= 4:
                pt = (float(fields[1]), float(fields[2]), float(fields[3]))
                if not all(math.isfinite(c) for c in pt):
                    raise ValueError("Non-finite vertex in ASCII STL")
                pts.append(pt)
            elif fields == ["endfacet"] and len(pts) == 3:
                if len(faces) >= MAX_FACES:
                    raise ValueError("STL exceeds MAX_FACES limit")
                base = len(verts)
                verts.extend(pts)
                faces.append((base, base + 1, base + 2))
                pts = []
    return MeshData(vertices=verts, faces=faces, materials=[MaterialSpec()], name=name)


def read_mesh(path: Path) -> MeshData:
    """Read .glb, .gltf, .obj, or .stl from a validated safe path into MeshData."""
    safe_p = safe_fs.validate_safe_path(path)
    if safe_p.stat().st_size > MAX_MESH_FILE_BYTES:
        raise ValueError("Mesh file exceeds 64 MiB limit")
    raw = safe_p.read_bytes()
    durable_io.evict_page_cache(safe_p)
    ext = safe_p.suffix.lower()
    if ext == ".glb":
        doc, bin_data = parse_glb_raw(raw)
        return _read_gltf_doc(doc, {0: bin_data}, name=safe_p.stem)
    if ext == ".gltf":
        doc = json.loads(raw.decode("utf-8"))
        buffers: dict[int, bytes] = {}
        for idx, buf in enumerate(doc.get("buffers", [])):
            uri = buf.get("uri", "")
            if isinstance(uri, str) and uri.startswith("data:") and ";base64," in uri:
                decoded = base64.b64decode(uri.split(";base64,", 1)[1])
                if len(decoded) > MAX_BUFFER_BYTES:
                    raise ValueError("Decoded glTF buffer exceeds limit")
                buffers[idx] = decoded
        return _read_gltf_doc(doc, buffers, name=safe_p.stem)
    if ext == ".obj":
        return _read_obj_bytes(raw, name=safe_p.stem)
    if ext == ".stl":
        return _read_stl_bytes(raw, name=safe_p.stem)
    raise ValueError(f"Unsupported mesh extension: {ext}")
