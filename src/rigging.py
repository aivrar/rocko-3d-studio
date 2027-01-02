"""Pure-Python deterministic skeleton generator, skinning (JOINTS_0/WEIGHTS_0), and animation retargeter."""
from __future__ import annotations

import math
from typing import Any

import gltf_io
from gltf_io import AnimationSpec, AnimationTrack, JointSpec, MeshData, SkinSpec

# Normalized bone templates in [x in -0.5..0.5, y in 0..1, z in -0.5..0.5]
_HUMANOID_TEMPLATE: list[tuple[str, int | None, tuple[float, float, float]]] = [
    ("Hips", None, (0.0, 0.52, 0.0)),
    ("Spine", 0, (0.0, 0.62, 0.0)),
    ("Chest", 1, (0.0, 0.74, 0.0)),
    ("Neck", 2, (0.0, 0.84, 0.0)),
    ("Head", 3, (0.0, 0.93, 0.0)),
    ("LeftShoulder", 2, (-0.11, 0.80, 0.0)),
    ("LeftUpperArm", 5, (-0.24, 0.78, 0.0)),
    ("LeftLowerArm", 6, (-0.38, 0.66, 0.0)),
    ("LeftHand", 7, (-0.48, 0.54, 0.0)),
    ("RightShoulder", 2, (0.11, 0.80, 0.0)),
    ("RightUpperArm", 9, (0.24, 0.78, 0.0)),
    ("RightLowerArm", 10, (0.38, 0.66, 0.0)),
    ("RightHand", 11, (0.48, 0.54, 0.0)),
    ("LeftUpperLeg", 0, (-0.12, 0.48, 0.0)),
    ("LeftLowerLeg", 13, (-0.13, 0.25, 0.0)),
    ("LeftFoot", 14, (-0.13, 0.05, 0.06)),
    ("RightUpperLeg", 0, (0.12, 0.48, 0.0)),
    ("RightLowerLeg", 16, (0.13, 0.25, 0.0)),
    ("RightFoot", 17, (0.13, 0.05, 0.06)),
]

_QUADRUPED_TEMPLATE: list[tuple[str, int | None, tuple[float, float, float]]] = [
    ("Pelvis", None, (0.0, 0.58, -0.22)),
    ("Spine", 0, (0.0, 0.62, 0.0)),
    ("Chest", 1, (0.0, 0.64, 0.22)),
    ("Neck", 2, (0.0, 0.74, 0.34)),
    ("Head", 3, (0.0, 0.82, 0.44)),
    ("TailBase", 0, (0.0, 0.60, -0.36)),
    ("TailTip", 5, (0.0, 0.54, -0.48)),
    ("FrontLeftShoulder", 2, (-0.16, 0.56, 0.24)),
    ("FrontLeftLeg", 7, (-0.18, 0.30, 0.24)),
    ("FrontLeftPaw", 8, (-0.18, 0.05, 0.28)),
    ("FrontRightShoulder", 2, (0.16, 0.56, 0.24)),
    ("FrontRightLeg", 10, (0.18, 0.30, 0.24)),
    ("FrontRightPaw", 11, (0.18, 0.05, 0.28)),
    ("BackLeftHip", 0, (-0.16, 0.54, -0.24)),
    ("BackLeftLeg", 13, (-0.18, 0.28, -0.26)),
    ("BackLeftPaw", 14, (-0.18, 0.05, -0.22)),
    ("BackRightHip", 0, (0.16, 0.54, -0.24)),
    ("BackRightLeg", 16, (0.18, 0.28, -0.26)),
    ("BackRightPaw", 17, (0.18, 0.05, -0.22)),
]

_PROP_TEMPLATE: list[tuple[str, int | None, tuple[float, float, float]]] = [
    ("Root", None, (0.0, 0.50, 0.0)),
    ("Body", 0, (0.0, 0.55, 0.0)),
    ("Top", 1, (0.0, 0.88, 0.0)),
    ("LeftWing", 1, (-0.38, 0.52, 0.0)),
    ("RightWing", 1, (0.38, 0.52, 0.0)),
    ("FrontNose", 1, (0.0, 0.50, 0.38)),
    ("RearTail", 1, (0.0, 0.50, -0.38)),
]

_TEMPLATES = {
    "humanoid": _HUMANOID_TEMPLATE,
    "quadruped": _QUADRUPED_TEMPLATE,
    "prop": _PROP_TEMPLATE,
    "generic": _PROP_TEMPLATE,
}

# Canonical bone alias mapping (Mixamo, HY-Motion, Blender, VRM -> canonical names)
_BONE_ALIASES: dict[str, str] = {
    "hips": "Hips",
    "pelvis": "Hips",
    "root": "Root",
    "spine": "Spine",
    "spine1": "Spine",
    "spine2": "Chest",
    "chest": "Chest",
    "upperchest": "Chest",
    "neck": "Neck",
    "head": "Head",
    "leftshoulder": "LeftShoulder",
    "shoulder_l": "LeftShoulder",
    "l_shoulder": "LeftShoulder",
    "leftarm": "LeftUpperArm",
    "leftupperarm": "LeftUpperArm",
    "upperarm_l": "LeftUpperArm",
    "l_upperarm": "LeftUpperArm",
    "leftforearm": "LeftLowerArm",
    "leftlowerarm": "LeftLowerArm",
    "lowerarm_l": "LeftLowerArm",
    "lefthand": "LeftHand",
    "hand_l": "LeftHand",
    "rightshoulder": "RightShoulder",
    "shoulder_r": "RightShoulder",
    "r_shoulder": "RightShoulder",
    "rightarm": "RightUpperArm",
    "rightupperarm": "RightUpperArm",
    "upperarm_r": "RightUpperArm",
    "r_upperarm": "RightUpperArm",
    "rightforearm": "RightLowerArm",
    "rightlowerarm": "RightLowerArm",
    "lowerarm_r": "RightLowerArm",
    "righthand": "RightHand",
    "hand_r": "RightHand",
    "leftupleg": "LeftUpperLeg",
    "leftupperleg": "LeftUpperLeg",
    "thigh_l": "LeftUpperLeg",
    "leftleg": "LeftLowerLeg",
    "leftlowerleg": "LeftLowerLeg",
    "calf_l": "LeftLowerLeg",
    "leftfoot": "LeftFoot",
    "foot_l": "LeftFoot",
    "rightupleg": "RightUpperLeg",
    "rightupperleg": "RightUpperLeg",
    "thigh_r": "RightUpperLeg",
    "rightleg": "RightLowerLeg",
    "rightlowerleg": "RightLowerLeg",
    "calf_r": "RightLowerLeg",
    "rightfoot": "RightFoot",
    "foot_r": "RightFoot",
    "body": "Body",
    "top": "Top",
    "leftwing": "LeftWing",
    "rightwing": "RightWing",
    "frontnose": "FrontNose",
    "reartail": "RearTail",
    "tailbase": "TailBase",
    "tailtip": "TailTip",
    "frontleftleg": "FrontLeftLeg",
    "frontrightleg": "FrontRightLeg",
    "backleftleg": "BackLeftLeg",
    "backrightleg": "BackRightLeg",
}


def _canonical_bone_name(raw: str) -> str:
    clean = raw.strip()
    if ":" in clean:
        clean = clean.rsplit(":", 1)[1]
    key = "".join(ch for ch in clean.lower() if ch.isalnum() or ch == "_")
    return _BONE_ALIASES.get(key, _BONE_ALIASES.get(key.replace("_", ""), clean))


def _dist_point_to_segment(
    p: tuple[float, float, float],
    a: tuple[float, float, float],
    b: tuple[float, float, float],
) -> float:
    abx, aby, abz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
    apx, apy, apz = p[0] - a[0], p[1] - a[1], p[2] - a[2]
    ab_len2 = abx * abx + aby * aby + abz * abz
    if ab_len2 <= 1e-12:
        return math.hypot(apx, apy, apz)
    t = max(0.0, min(1.0, (apx * abx + apy * aby + apz * abz) / ab_len2))
    cx, cy, cz = a[0] + abx * t, a[1] + aby * t, a[2] + abz * t
    return math.hypot(p[0] - cx, p[1] - cy, p[2] - cz)


def _euler_xyz_to_quat(rx_deg: float, ry_deg: float, rz_deg: float) -> tuple[float, float, float, float]:
    hx = math.radians(rx_deg) * 0.5
    hy = math.radians(ry_deg) * 0.5
    hz = math.radians(rz_deg) * 0.5
    cx, sx = math.cos(hx), math.sin(hx)
    cy, sy = math.cos(hy), math.sin(hy)
    cz, sz = math.cos(hz), math.sin(hz)
    x = sx * cy * cz + cx * sy * sz
    y = cx * sy * cz - sx * cy * sz
    z = cx * cy * sz + sx * sy * cz
    w = cx * cy * cz - sx * sy * sz
    ln = math.sqrt(x * x + y * y + z * z + w * w) or 1.0
    return (x / ln, y / ln, z / ln, w / ln)


def generate_rig(
    mesh: MeshData,
    *,
    skeleton: str = "humanoid",
    max_bones: int = 64,
    max_influences: int = 4,
    falloff_power: float = 2.6,
) -> tuple[MeshData, dict[str, Any]]:
    """Generate a fitted rooted skeleton and normalized JOINTS_0/WEIGHTS_0 skinning."""
    if not mesh.vertices or not mesh.faces:
        raise ValueError("Cannot rig empty mesh")
    skel_key = skeleton.lower()
    if skel_key not in _TEMPLATES:
        raise ValueError(f"Unsupported skeleton template: {skeleton}")
    max_inf = max(1, min(4, int(max_influences)))
    template = _TEMPLATES[skel_key][: max(1, min(len(_TEMPLATES[skel_key]), int(max_bones)))]

    xs = [p[0] for p in mesh.vertices]
    ys = [p[1] for p in mesh.vertices]
    zs = [p[2] for p in mesh.vertices]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    min_z, max_z = min(zs), max(zs)
    cx = (min_x + max_x) * 0.5
    cz = (min_z + max_z) * 0.5
    span_x = max(1e-4, max_x - min_x)
    span_y = max(1e-4, max_y - min_y)
    span_z = max(1e-4, max_z - min_z)
    diag = math.hypot(span_x, span_y, span_z) or 1.0

    # Fit joint world positions into mesh AABB
    world_positions: list[tuple[float, float, float]] = []
    joints: list[JointSpec] = []
    for idx, (jname, parent_idx, (nx, ny, nz)) in enumerate(template):
        wx = cx + nx * span_x
        wy = min_y + ny * span_y
        wz = cz + nz * span_z
        wpos = (wx, wy, wz)
        world_positions.append(wpos)
        if parent_idx is not None and parent_idx < idx:
            pw = world_positions[parent_idx]
            local_t = (wx - pw[0], wy - pw[1], wz - pw[2])
        else:
            parent_idx = None
            local_t = wpos
        joints.append(JointSpec(name=jname, parent=parent_idx, translation=local_t, world_position=wpos))

    # Build bone capsules (each bone spans from itself to its first child, or parent->self for leaf)
    children_of: dict[int, list[int]] = {}
    for i, j in enumerate(joints):
        if j.parent is not None:
            children_of.setdefault(j.parent, []).append(i)

    segments: list[tuple[tuple[float, float, float], tuple[float, float, float], int]] = []
    for i, j in enumerate(joints):
        p0 = j.world_position
        kids = children_of.get(i)
        if kids:
            # Average child endpoint for branch bones, or single child for limb bones
            kx = sum(joints[k].world_position[0] for k in kids) / len(kids)
            ky = sum(joints[k].world_position[1] for k in kids) / len(kids)
            kz = sum(joints[k].world_position[2] for k in kids) / len(kids)
            p1 = (kx, ky, kz)
        elif j.parent is not None:
            pw = joints[j.parent].world_position
            p1 = (p0[0] + (p0[0] - pw[0]) * 0.25, p0[1] + (p0[1] - pw[1]) * 0.25, p0[2] + (p0[2] - pw[2]) * 0.25)
        else:
            p1 = p0
        # Side tag: -1 left, +1 right, 0 center
        low_n = j.name.lower()
        side = -1 if "left" in low_n else (1 if "right" in low_n else 0)
        segments.append((p0, p1, side))

    eps = max(1e-5, diag * 0.015)
    v_joints: list[tuple[int, int, int, int]] = []
    v_weights: list[tuple[float, float, float, float]] = []
    bone_vert_counts = [0] * len(joints)
    min_w_sum = 1e9
    max_w_sum = -1e9

    for p in mesh.vertices:
        rel_x = p[0] - cx
        scores: list[tuple[float, int]] = []
        for j_idx, (seg_a, seg_b, side) in enumerate(segments):
            d = _dist_point_to_segment(p, seg_a, seg_b)
            # Soft lateral penalty so left limbs don't bleed heavily into right side of mesh
            if side != 0 and abs(rel_x) > span_x * 0.05:
                if (side < 0 and rel_x > 0) or (side > 0 and rel_x < 0):
                    d += span_x * 0.35
            w = 1.0 / ((d + eps) ** falloff_power)
            scores.append((w, j_idx))
        scores.sort(key=lambda item: (-item[0], item[1]))
        top = scores[:max_inf]
        j4 = [0, 0, 0, 0]
        w4 = [0.0, 0.0, 0.0, 0.0]
        for slot, (w_val, j_idx) in enumerate(top):
            j4[slot] = j_idx
            w4[slot] = w_val
        norm_w = gltf_io.normalize_weight4((w4[0], w4[1], w4[2], w4[3]))
        wsum = sum(norm_w)
        min_w_sum = min(min_w_sum, wsum)
        max_w_sum = max(max_w_sum, wsum)
        v_joints.append((j4[0], j4[1], j4[2], j4[3]))
        v_weights.append(norm_w)
        bone_vert_counts[j4[0]] += 1

    skin = SkinSpec(
        name=f"{mesh.name}_{skel_key}_Armature",
        joints=joints,
        vertex_joints=v_joints,
        vertex_weights=v_weights,
    )
    out_mesh = MeshData(
        vertices=list(mesh.vertices),
        faces=list(mesh.faces),
        normals=list(mesh.normals) if mesh.normals is not None else None,
        tangents=list(mesh.tangents) if mesh.tangents is not None else None,
        uvs=list(mesh.uvs) if mesh.uvs is not None else None,
        face_materials=list(mesh.face_materials) if mesh.face_materials is not None else None,
        materials=list(mesh.materials) if mesh.materials else [gltf_io.MaterialSpec()],
        skin=skin,
        animations=list(mesh.animations),
        name=mesh.name,
    )
    bones_summary = [
        {
            "index": i,
            "name": j.name,
            "parent": j.parent if j.parent is not None else -1,
            "world_position": [round(c, 5) for c in j.world_position],
            "primary_vertices": bone_vert_counts[i],
        }
        for i, j in enumerate(joints)
    ]
    report = {
        "skeleton": skel_key,
        "joint_count": len(joints),
        "max_influences": max_inf,
        "vertex_count": len(mesh.vertices),
        "min_weight_sum": round(min_w_sum, 6),
        "max_weight_sum": round(max_w_sum, 6),
        "bones": bones_summary,
    }
    return out_mesh, report


def _preset_clip_curves(preset: str, duration: float, fps: int) -> dict[str, Any]:
    """Generate deterministic Mixamo-compatible motion curves for built-in presets."""
    steps = max(2, int(round(duration * fps)) + 1)
    times = [round((duration * i) / (steps - 1), 5) for i in range(steps)]
    tracks: dict[str, dict[str, list[tuple[float, ...]]]] = {}

    def add_rot(bone: str, fn):
        tracks.setdefault(bone, {})["rotation"] = [fn(i / (steps - 1)) for i in range(steps)]

    def add_trans(bone: str, fn):
        tracks.setdefault(bone, {})["translation"] = [fn(i / (steps - 1)) for i in range(steps)]

    if preset == "idle":
        add_rot("Spine", lambda u: _euler_xyz_to_quat(2.5 * math.sin(2 * math.pi * u), 0.0, 0.0))
        add_rot("Chest", lambda u: _euler_xyz_to_quat(3.0 * math.sin(2 * math.pi * u), 2.0 * math.cos(2 * math.pi * u), 0.0))
        add_rot("Head", lambda u: _euler_xyz_to_quat(-1.5 * math.sin(2 * math.pi * u), 4.0 * math.sin(2 * math.pi * u), 0.0))
        add_rot("Body", lambda u: _euler_xyz_to_quat(2.0 * math.sin(2 * math.pi * u), 3.0 * math.cos(2 * math.pi * u), 0.0))
        add_trans("Hips", lambda u: (0.0, 0.012 * math.sin(2 * math.pi * u), 0.0))
        add_trans("Root", lambda u: (0.0, 0.018 * math.sin(2 * math.pi * u), 0.0))
    elif preset == "walk":
        add_trans("Hips", lambda u: (0.0, 0.025 * abs(math.sin(2 * math.pi * u)), 0.0))
        add_rot("Hips", lambda u: _euler_xyz_to_quat(0.0, 6.0 * math.sin(2 * math.pi * u), 2.5 * math.sin(2 * math.pi * u)))
        add_rot("LeftUpperLeg", lambda u: _euler_xyz_to_quat(28.0 * math.sin(2 * math.pi * u), 0.0, 0.0))
        add_rot("LeftLowerLeg", lambda u: _euler_xyz_to_quat(-24.0 * max(0.0, -math.sin(2 * math.pi * u)), 0.0, 0.0))
        add_rot("RightUpperLeg", lambda u: _euler_xyz_to_quat(-28.0 * math.sin(2 * math.pi * u), 0.0, 0.0))
        add_rot("RightLowerLeg", lambda u: _euler_xyz_to_quat(-24.0 * max(0.0, math.sin(2 * math.pi * u)), 0.0, 0.0))
        add_rot("LeftUpperArm", lambda u: _euler_xyz_to_quat(-18.0 * math.sin(2 * math.pi * u), 0.0, 0.0))
        add_rot("RightUpperArm", lambda u: _euler_xyz_to_quat(18.0 * math.sin(2 * math.pi * u), 0.0, 0.0))
        add_rot("FrontLeftLeg", lambda u: _euler_xyz_to_quat(24.0 * math.sin(2 * math.pi * u), 0.0, 0.0))
        add_rot("FrontRightLeg", lambda u: _euler_xyz_to_quat(-24.0 * math.sin(2 * math.pi * u), 0.0, 0.0))
        add_rot("BackLeftLeg", lambda u: _euler_xyz_to_quat(-24.0 * math.sin(2 * math.pi * u), 0.0, 0.0))
        add_rot("BackRightLeg", lambda u: _euler_xyz_to_quat(24.0 * math.sin(2 * math.pi * u), 0.0, 0.0))
        add_rot("Body", lambda u: _euler_xyz_to_quat(4.0 * math.sin(4 * math.pi * u), 0.0, 5.0 * math.sin(2 * math.pi * u)))
    elif preset == "run":
        add_trans("Hips", lambda u: (0.0, 0.055 * abs(math.sin(2 * math.pi * u)), 0.0))
        add_rot("Spine", lambda u: _euler_xyz_to_quat(12.0, 8.0 * math.sin(2 * math.pi * u), 0.0))
        add_rot("LeftUpperLeg", lambda u: _euler_xyz_to_quat(48.0 * math.sin(2 * math.pi * u), 0.0, 0.0))
        add_rot("LeftLowerLeg", lambda u: _euler_xyz_to_quat(-52.0 * max(0.0, -math.sin(2 * math.pi * u)), 0.0, 0.0))
        add_rot("RightUpperLeg", lambda u: _euler_xyz_to_quat(-48.0 * math.sin(2 * math.pi * u), 0.0, 0.0))
        add_rot("RightLowerLeg", lambda u: _euler_xyz_to_quat(-52.0 * max(0.0, math.sin(2 * math.pi * u)), 0.0, 0.0))
        add_rot("LeftUpperArm", lambda u: _euler_xyz_to_quat(-38.0 * math.sin(2 * math.pi * u), 0.0, 0.0))
        add_rot("RightUpperArm", lambda u: _euler_xyz_to_quat(38.0 * math.sin(2 * math.pi * u), 0.0, 0.0))
        add_rot("Body", lambda u: _euler_xyz_to_quat(10.0, 0.0, 8.0 * math.sin(2 * math.pi * u)))
    elif preset == "wave":
        add_rot("RightShoulder", lambda u: _euler_xyz_to_quat(0.0, 0.0, 22.0))
        add_rot("RightUpperArm", lambda u: _euler_xyz_to_quat(0.0, 0.0, 85.0 + 10.0 * math.sin(4 * math.pi * u)))
        add_rot("RightLowerArm", lambda u: _euler_xyz_to_quat(0.0, 0.0, 35.0 * math.sin(4 * math.pi * u)))
        add_rot("Head", lambda u: _euler_xyz_to_quat(0.0, 8.0 * math.sin(2 * math.pi * u), 4.0 * math.sin(2 * math.pi * u)))
        add_rot("RightWing", lambda u: _euler_xyz_to_quat(0.0, 0.0, 20.0 * math.sin(4 * math.pi * u)))
    else:  # turntable_hover
        add_trans("Root", lambda u: (0.0, 0.04 * math.sin(2 * math.pi * u), 0.0))
        add_rot("Root", lambda u: _euler_xyz_to_quat(0.0, 360.0 * u, 0.0))
        add_trans("Hips", lambda u: (0.0, 0.03 * math.sin(2 * math.pi * u), 0.0))
        add_rot("Hips", lambda u: _euler_xyz_to_quat(0.0, 360.0 * u, 0.0))
        add_rot("LeftWing", lambda u: _euler_xyz_to_quat(0.0, 0.0, 6.0 * math.sin(4 * math.pi * u)))
        add_rot("RightWing", lambda u: _euler_xyz_to_quat(0.0, 0.0, -6.0 * math.sin(4 * math.pi * u)))

    return {"name": preset, "times": times, "tracks": tracks, "source_hip_height": 1.0}


def retarget_animation(
    mesh: MeshData,
    *,
    preset: str | None = None,
    clip_data: dict[str, Any] | None = None,
    clip_name: str | None = None,
    duration_seconds: float = 2.0,
    fps: int = 24,
) -> tuple[MeshData, dict[str, Any]]:
    """Retarget a preset or Mixamo/HY-Motion keyframe clip onto the mesh's skeleton & embed in glTF."""
    if mesh.skin is None or not mesh.skin.joints:
        raise ValueError("Target mesh has no skeleton/skin (run rig_execute first)")
    eff_fps = max(4, min(60, int(fps)))
    eff_dur = max(0.2, min(30.0, float(duration_seconds)))

    joints = mesh.skin.joints
    # Build canonical lookup -> target joint index
    target_by_canon: dict[str, int] = {}
    target_by_exact: dict[str, int] = {}
    for idx, j in enumerate(joints):
        target_by_exact[j.name.lower()] = idx
        target_by_canon[_canonical_bone_name(j.name).lower()] = idx

    root_y = max(0.05, abs(joints[0].world_position[1]))
    mapped_bones: list[str] = []
    unmapped_bones: list[str] = []
    anim_tracks: list[AnimationTrack] = []
    times: list[float] = []

    if clip_data is not None:
        raw_name = str(clip_name or clip_data.get("name") or "retargeted_clip")
        src_hip = float(clip_data.get("source_hip_height") or 1.0)
        scale_ratio = root_y / max(0.05, src_hip)

        # Support format A: {"times": [...], "tracks": {"Bone": {"rotation": [...], "translation": [...]}}}
        # Support format B: {"keyframes": [{"time": 0.0, "bones": {"Hips": {"rotation": [...], "translation": [...]}}}]}
        if "keyframes" in clip_data and isinstance(clip_data["keyframes"], list):
            kfs = sorted(clip_data["keyframes"], key=lambda k: float(k.get("time", 0.0)))
            times = [float(k.get("time", i / eff_fps)) for i, k in enumerate(kfs)]
            bone_rot_map: dict[str, list[tuple[float, float, float, float]]] = {}
            bone_tr_map: dict[str, list[tuple[float, float, float]]] = {}
            all_src_bones: set[str] = set()
            for kf in kfs:
                for bname in (kf.get("bones") or {}).keys():
                    all_src_bones.add(str(bname))
            for bname in sorted(all_src_bones):
                rots: list[tuple[float, float, float, float]] = []
                trs: list[tuple[float, float, float]] = []
                has_r = False
                has_t = False
                for kf in kfs:
                    bval = (kf.get("bones") or {}).get(bname, {})
                    if "rotation" in bval and isinstance(bval["rotation"], list):
                        rv = bval["rotation"]
                        if len(rv) == 4:
                            rots.append((float(rv[0]), float(rv[1]), float(rv[2]), float(rv[3])))
                            has_r = True
                        elif len(rv) == 3:
                            rots.append(_euler_xyz_to_quat(float(rv[0]), float(rv[1]), float(rv[2])))
                            has_r = True
                        else:
                            rots.append((0.0, 0.0, 0.0, 1.0))
                    else:
                        rots.append((0.0, 0.0, 0.0, 1.0))
                    if "translation" in bval and isinstance(bval["translation"], list) and len(bval["translation"]) == 3:
                        tv = bval["translation"]
                        trs.append((float(tv[0]), float(tv[1]), float(tv[2])))
                        has_t = True
                    else:
                        trs.append((0.0, 0.0, 0.0))
                if has_r:
                    bone_rot_map[bname] = rots
                if has_t:
                    bone_tr_map[bname] = trs
            tracks_dict: dict[str, dict[str, list[Any]]] = {}
            for bname in all_src_bones:
                d: dict[str, list[Any]] = {}
                if bname in bone_rot_map:
                    d["rotation"] = bone_rot_map[bname]
                if bname in bone_tr_map:
                    d["translation"] = bone_tr_map[bname]
                if d:
                    tracks_dict[bname] = d
        else:
            times = [float(t) for t in clip_data.get("times", [])]
            tracks_dict = dict(clip_data.get("tracks") or {})
        eff_dur = max(times) if times else eff_dur
    else:
        preset_key = (preset or "idle").lower()
        if preset_key not in ("idle", "walk", "run", "wave", "turntable_hover"):
            raise ValueError(f"Unsupported animation preset: {preset}")
        generated = _preset_clip_curves(preset_key, eff_dur, eff_fps)
        raw_name = str(clip_name or generated["name"])
        times = generated["times"]
        tracks_dict = generated["tracks"]
        scale_ratio = 1.0

    if len(times) < 2:
        raise ValueError("Animation clip requires at least 2 keyframes")
    if len(times) > gltf_io.MAX_KEYFRAMES:
        raise ValueError("Animation clip exceeds maximum keyframe limit")
    if any((not math.isfinite(t)) or t < 0.0 for t in times):
        raise ValueError("Animation timestamps must be finite and >= 0")
    if any(times[i] >= times[i + 1] for i in range(len(times) - 1)):
        raise ValueError("Animation timestamps must be strictly increasing")

    seen_channels: set[tuple[int, str]] = set()
    for src_bone in sorted(tracks_dict.keys()):
        channels = tracks_dict[src_bone]
        canon = _canonical_bone_name(src_bone).lower()
        t_idx = target_by_exact.get(src_bone.lower())
        if t_idx is None:
            t_idx = target_by_canon.get(canon)
        if t_idx is None:
            unmapped_bones.append(src_bone)
            continue
        target_joint = joints[t_idx]
        if target_joint.name not in mapped_bones:
            mapped_bones.append(target_joint.name)

        if "rotation" in channels and (t_idx, "rotation") not in seen_channels:
            rvals = []
            for item in channels["rotation"]:
                if len(item) == 4:
                    rvals.append((float(item[0]), float(item[1]), float(item[2]), float(item[3])))
                elif len(item) == 3:
                    rvals.append(_euler_xyz_to_quat(float(item[0]), float(item[1]), float(item[2])))
            if len(rvals) == len(times):
                seen_channels.add((t_idx, "rotation"))
                anim_tracks.append(AnimationTrack(joint_index=t_idx, path="rotation", times=list(times), values=rvals))

        if "translation" in channels and (t_idx, "translation") not in seen_channels:
            base_t = target_joint.translation
            tvals = [
                (
                    base_t[0] + float(v[0]) * scale_ratio,
                    base_t[1] + float(v[1]) * scale_ratio,
                    base_t[2] + float(v[2]) * scale_ratio,
                )
                for v in channels["translation"]
                if len(v) == 3
            ]
            if len(tvals) == len(times):
                seen_channels.add((t_idx, "translation"))
                anim_tracks.append(AnimationTrack(joint_index=t_idx, path="translation", times=list(times), values=tvals))

    if not anim_tracks:
        if clip_data is not None:
            raise ValueError("No animation tracks in imported clip matched any joint on the target skeleton")
        fallback_rots = [_euler_xyz_to_quat(0.0, 12.0 * math.sin(2.0 * math.pi * i / (len(times) - 1)), 0.0) for i in range(len(times))]
        anim_tracks.append(AnimationTrack(joint_index=0, path="rotation", times=list(times), values=fallback_rots))
        mapped_bones.append(joints[0].name)

    anim_spec = AnimationSpec(name=raw_name, tracks=anim_tracks)
    new_anims = [a for a in mesh.animations if a.name != raw_name] + [anim_spec]
    out_mesh = MeshData(
        vertices=list(mesh.vertices),
        faces=list(mesh.faces),
        normals=list(mesh.normals) if mesh.normals is not None else None,
        tangents=list(mesh.tangents) if mesh.tangents is not None else None,
        uvs=list(mesh.uvs) if mesh.uvs is not None else None,
        face_materials=list(mesh.face_materials) if mesh.face_materials is not None else None,
        materials=list(mesh.materials) if mesh.materials else [gltf_io.MaterialSpec()],
        skin=mesh.skin,
        animations=new_anims,
        name=mesh.name,
    )
    report = {
        "clip_name": raw_name,
        "duration_seconds": round(float(times[-1] - times[0]), 4),
        "fps": eff_fps,
        "keyframe_count": len(times),
        "channel_count": len(anim_tracks),
        "mapped_bones": mapped_bones,
        "unmapped_bones": unmapped_bones[:32],
    }
    return out_mesh, report
