"""Offline asset tools. Optional pack checks never import or execute pack code."""
import base64
import hashlib
import json
import math
import re
import stat
import struct
import subprocess
import time
import uuid
from collections import Counter
from contextlib import closing
from pathlib import Path

import gltf_io
import mesh_pipeline
from rocko_core import durable_io, safe_fs
import runner
import runtimes
import showcase_mesh
import store
from store import Fail


PACKS = {
    "trellis2": ("MIT", "Image to textured GLB"),
    "triposr": ("MIT", "Low-VRAM image reconstruction"),
    "unirig": ("MIT", "Skeleton and skin weights"),
    "sand3d": ("Apache-2.0", "Python procedural modeling"),
    "img2threejs": ("Apache-2.0", "Three.js scene generation"),
    "trimesh": ("MIT", "Mesh validation and conversion"),
    "manifold3d": ("Apache-2.0", "Solid repair"),
    "open3d": ("MIT", "Quadric decimation"),
    "gsplat": ("Apache-2.0", "Gaussian training"),
    "supersplat": ("MIT", "Splat viewing and editing"),
    "model_viewer": ("Apache-2.0", "GLB preview"),
    "rocko_renderer": ("MIT", "Native MIT offscreen PBR/ModernGL + Z-buffered software 3D renderer (beauty, clay, wireframe, normal, depth, turntable)"),
    "rocko_viewport": ("MIT", "Native MIT offline WebGL2 Cook-Torrance GGX PBR + Studio IBL 3D viewport with Canvas2D fallback"),
    "mcp_for_blender": ("GPL-3.0 (v2.4+) / MIT (<=v2.3.4)", "User-installed external Blender MCP & CC0 Poly Haven asset bridge (ahujasid/mcp-for-blender)"),
    "meshlab": ("GPL-3.0", "User-installed external MeshLab remeshing and filtering CLI (cnr-isti-vclab/meshlab)"),
    "hunyuan3d2": ("Tencent Community (regional opt-in; excludes EU/UK/KR)", "Opt-in high-resolution image/text-to-3D GPU backend (Tencent-Hunyuan/Hunyuan3D-2)"),
    "hy_motion": ("Tencent Community (regional opt-in; excludes EU/UK/KR)", "Opt-in text-to-3D character animation GPU backend (Tencent-Hunyuan/HY-Motion-1.0)"),
    "nerfstudio": ("Apache-2.0", "Opt-in NeRF training studio (nerfstudio-project/nerfstudio)"),
}

TENCENT_NOTICE = "External regional opt-in. The license excludes the EU, UK, and KR. Check eligibility before use."
OPT_IN_NOTICES = {
    "mcp_for_blender": "Use a user-installed Blender MCP and check the license for its installed version.",
    "meshlab": "Use a user-installed external MeshLab under GPL-3.0.",
    "hunyuan3d2": TENCENT_NOTICE,
    "hy_motion": TENCENT_NOTICE,
    "nerfstudio": "Use a user-installed external Nerfstudio under Apache-2.0.",
}


def require(condition, message):
    if not condition:
        raise Fail("tri.invalid", message)


def choice(a, key, choices):
    value = a.get(key, choices[0])
    require(value in choices, "Unsupported " + key)
    return value


def limit(a, key, default, high):
    value = a.get(key, default)
    require(type(value) is int and 1 <= value <= high, f"{key} must be 1..{high}")
    return value


def data_root(ctx):
    return Path(ctx["db_path"]).parent.parent / "data"


def local_file_stat(path, folders):
    junction_tag = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", None)
    try:
        for folder in folders:
            info = folder.lstat()
            if (not stat.S_ISDIR(info.st_mode)
                    or getattr(info, "st_reparse_tag", 0) == junction_tag):
                return None
        info = path.lstat()
    except OSError:
        return None
    return info if stat.S_ISREG(info.st_mode) else None


def probe(data, name):
    license_id, role = PACKS[name]
    notice = OPT_IN_NOTICES.get(name)
    if name in ("rocko_renderer", "rocko_viewport"):
        missing = []
    elif name == "trellis2":
        missing = runner.missing(data)
    elif name in runtimes.INSTALLABLE_BACKENDS and runtimes.probe_managed_ready_lstat_only(name, data):
        missing = []
    elif notice:
        runtime = data / "runtime"
        folder = runtime / name
        marker = local_file_stat(folder / "entrypoint", (data, runtime, folder))
        missing = [] if marker and marker.st_size > 0 else ["entrypoint"]
    else:
        folder = data / "runtime" / name
        files = ["model-viewer.min.js"] if name == "model_viewer" else ["entrypoint"]
        if name in ("triposr", "unirig"):
            files.append("weights")
        missing = [f for f in files if not (folder / f).is_file() or not (folder / f).stat().st_size]
    result = dict(name=name, license=license_id, role=role, ready=not missing, missing=missing)
    if notice:
        result["opt_in_notice"] = notice
    return result


def backend_catalog(a, ctx):
    return {"backends": [probe(data_root(ctx), name) for name in PACKS]}


def rig_job(a, ctx, exported):
    bones = limit(a, "max_bones", 64, 256)
    skeleton = choice(a, "skeleton", ("humanoid", "quadruped", "generic"))
    backend = probe(data_root(ctx), "unirig")
    return dict(backend=backend, ready=backend["ready"], relative_path=exported["relative_path"],
                sha256=exported["sha256"], skeleton=skeleton, max_bones=bones, max_influences=4,
                plan=["Check TRELLIS.2 GLB scale, rest pose and topology",
                      f"Infer a rooted {skeleton} hierarchy with UniRig, up to {bones} bones",
                      "Bind skin, normalize the strongest four weights per vertex",
                      "Test joint bends and export a separate rigged GLB for Rocko Game Studio"])


def primitive(shape, size):
    if shape == "valkyrie_drone":
        points, faces, _ = showcase_mesh.build_valkyrie_drone(size)
        return points, faces
    r = size / 2
    ring = [(-r, -r, -r), (r, -r, -r), (r, -r, r), (-r, -r, r)]
    points = ring + ([(0, r, 0)] if shape == "pyramid" else [(x, r, z) for x, _, z in ring])
    faces = [(0, 1, 2), (0, 2, 3)]
    for i in range(4):
        j = (i + 1) % 4
        if shape == "pyramid":
            faces.append((i, 4, j))
        else:
            faces.extend([(i, i+4, j+4), (i, j+4, j)])
    if shape == "cube":
        faces.extend([(4, 6, 5), (4, 7, 6)])
    return points, faces


def procedural_mesh(shape, size):
    if shape == "valkyrie_drone":
        return showcase_mesh.build_valkyrie_drone(size)
    points, faces = primitive(shape, size)
    return points, faces, None


def encode_mesh(points, faces, fmt):
    if fmt == "obj":
        lines = ["v %g %g %g" % p for p in points]
        lines += [f"f {i+1} {j+1} {k+1}" for i, j, k in faces]
        return ("\n".join(lines) + "\n").encode("ascii")
    vertices = b"".join(struct.pack("<3f", *p) for p in points)
    indices = b"".join(struct.pack("<3H", *f) for f in faces)
    uri = "data:application/octet-stream;base64," + base64.b64encode(vertices + indices).decode()
    doc = {
        "asset": {"version": "2.0"}, "scene": 0, "scenes": [{"nodes": [0]}],
        "nodes": [{"mesh": 0}],
        "meshes": [{"primitives": [{"attributes": {"POSITION": 0}, "indices": 1}]}],
        "buffers": [{"byteLength": len(vertices + indices), "uri": uri}],
        "bufferViews": [{"buffer": 0, "byteLength": len(vertices), "target": 34962},
                        {"buffer": 0, "byteOffset": len(vertices), "byteLength": len(indices), "target": 34963}],
        "accessors": [{"bufferView": 0, "componentType": 5126, "type": "VEC3", "count": len(points),
                       "min": list(map(min, zip(*points))), "max": list(map(max, zip(*points)))},
                      {"bufferView": 1, "componentType": 5123, "type": "SCALAR", "count": len(faces)*3}],
    }
    return json.dumps(doc).encode()


def preview_buffers(points, faces):
    positions = b"".join(struct.pack("<3f", *p) for p in points)
    indices = b"".join(struct.pack("<3I", *f) for f in faces)
    return positions, indices


def encode_glb(points, faces, face_materials=None):
    if face_materials is None:
        positions, indices = preview_buffers(points, faces)
        bin_body = positions + indices
        bin_pad = (-len(bin_body)) % 4
        bin_chunk = bin_body + (b"\x00" * bin_pad)
        doc = {
            "asset": {"version": "2.0", "generator": "rocko-3d-studio"},
            "scene": 0,
            "scenes": [{"nodes": [0]}],
            "nodes": [{"mesh": 0}],
            "meshes": [{"primitives": [{"attributes": {"POSITION": 0}, "indices": 1}]}],
            "buffers": [{"byteLength": len(bin_body)}],
            "bufferViews": [
                {"buffer": 0, "byteOffset": 0, "byteLength": len(positions), "target": 34962},
                {"buffer": 0, "byteOffset": len(positions), "byteLength": len(indices), "target": 34963},
            ],
            "accessors": [
                {
                    "bufferView": 0,
                    "componentType": 5126,
                    "type": "VEC3",
                    "count": len(points),
                    "min": [float(v) for v in map(min, zip(*points))],
                    "max": [float(v) for v in map(max, zip(*points))],
                },
                {
                    "bufferView": 1,
                    "componentType": 5125,
                    "type": "SCALAR",
                    "count": len(faces) * 3,
                },
            ],
        }
    else:
        # Multi-material PBR GLB with split-crease smooth vertex normals
        pos_list, nrm_list, tri_list = showcase_mesh.compute_split_normals(points, faces, crease_deg=42.0)
        pos_bytes = b"".join(struct.pack("<3f", *p) for p in pos_list)
        nrm_bytes = b"".join(struct.pack("<3f", *n) for n in nrm_list)
        buffer_views = [
            {"buffer": 0, "byteOffset": 0, "byteLength": len(pos_bytes), "target": 34962},
            {"buffer": 0, "byteOffset": len(pos_bytes), "byteLength": len(nrm_bytes), "target": 34962},
        ]
        accessors = [
            {
                "bufferView": 0,
                "componentType": 5126,
                "type": "VEC3",
                "count": len(pos_list),
                "min": [float(v) for v in map(min, zip(*pos_list))],
                "max": [float(v) for v in map(max, zip(*pos_list))],
            },
            {
                "bufferView": 1,
                "componentType": 5126,
                "type": "VEC3",
                "count": len(nrm_list),
            },
        ]
        bin_parts = [pos_bytes, nrm_bytes]
        offset = len(pos_bytes) + len(nrm_bytes)
        groups = {}
        for tri, mid in zip(tri_list, face_materials):
            groups.setdefault(int(mid), []).append(tri)
        primitives = []
        for mid in sorted(groups):
            gtris = groups[mid]
            ibytes = b"".join(struct.pack("<3I", *t) for t in gtris)
            bv_idx = len(buffer_views)
            acc_idx = len(accessors)
            buffer_views.append({"buffer": 0, "byteOffset": offset, "byteLength": len(ibytes), "target": 34963})
            accessors.append({"bufferView": bv_idx, "componentType": 5125, "type": "SCALAR", "count": len(gtris) * 3})
            bin_parts.append(ibytes)
            offset += len(ibytes)
            primitives.append({"attributes": {"POSITION": 0, "NORMAL": 1}, "indices": acc_idx, "material": mid})
        materials = [
            {
                "name": m["name"],
                "pbrMetallicRoughness": {
                    "baseColorFactor": m["baseColorFactor"],
                    "metallicFactor": m["metallicFactor"],
                    "roughnessFactor": m["roughnessFactor"],
                },
                "emissiveFactor": m["emissiveFactor"],
            }
            for m in showcase_mesh.MATERIAL_PALETTE
        ]
        bin_body = b"".join(bin_parts)
        bin_pad = (-len(bin_body)) % 4
        bin_chunk = bin_body + (b"\x00" * bin_pad)
        doc = {
            "asset": {"version": "2.0", "generator": "rocko-3d-studio"},
            "scene": 0,
            "scenes": [{"nodes": [0]}],
            "nodes": [{"name": "ValkyrieReconDrone", "mesh": 0}],
            "meshes": [{"name": "ValkyrieReconDroneMesh", "primitives": primitives}],
            "materials": materials,
            "buffers": [{"byteLength": len(bin_body)}],
            "bufferViews": buffer_views,
            "accessors": accessors,
        }
    json_body = json.dumps(doc, separators=(",", ":")).encode("utf-8")
    json_pad = (-len(json_body)) % 4
    json_chunk = json_body + (b" " * json_pad)
    total = 12 + 8 + len(json_chunk) + 8 + len(bin_chunk)
    return (
        struct.pack("<4sII", b"glTF", 2, total)
        + struct.pack("<II", len(json_chunk), 0x4E4F534A)
        + json_chunk
        + struct.pack("<II", len(bin_chunk), 0x004E4942)
        + bin_chunk
    )


def procedural_3d_generate(a, ctx):
    backend = choice(a, "backend", ("stdlib", "sand3d", "img2threejs"))
    shape = choice(a, "shape", ("cube", "pyramid", "valkyrie_drone"))
    size = limit(a, "size", 1, 1000)
    fmt = choice(a, "format", ("obj", "gltf"))
    aid = a.get("asset_id")
    if aid is not None:
        require(isinstance(aid, str) and bool(store.ID_RE.fullmatch(aid)),
                "asset_id must be 32 lowercase hex characters")
    data = data_root(ctx)
    result = dict(shape=shape, size=size, format=fmt)
    if backend != "stdlib":
        pack = probe(data, backend)
        action = ("Construct the primitive in a sand3d Python scene" if backend == "sand3d"
                  else "Generate Three.js geometry with img2threejs and review the code offline")
        return dict(result, backend=pack, ready=pack["ready"],
                    plan=[action, f"Center a {size} unit {shape} at the origin", f"Export {fmt} and check scale"])
    if ctx.get("read_only"):
        raise Fail("tri.read_only", "App is in read-only mode")
    if aid is not None:
        with closing(store.connect(ctx["db_path"], True)) as c:
            if store.get(c, aid) is None:
                raise Fail("tri.not_found", "Asset not found")
    folder = data / "procedural"
    require(folder.resolve().parent == data.resolve() and data.resolve().parent == data.parent.resolve()
            and folder.resolve().drive.lower() != "c:" and not safe_fs.is_symlink_or_reparse(folder)
            and not safe_fs.is_symlink_or_reparse(data),
            "Unsafe output directory")
    points, faces, face_materials = procedural_mesh(shape, size)
    payload = encode_mesh(points, faces, fmt)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (uuid.uuid4().hex + "." + fmt)
    durable_io.atomic_write_bytes(path, payload)
    out_result = dict(result, relative_path="data/procedural/" + path.name, bytes=len(payload),
                      sha256=hashlib.sha256(payload).hexdigest(), vertex_count=len(points), triangle_count=len(faces))
    if aid is not None:
        assets_dir = data / "assets"
        adir = assets_dir / aid
        require(not safe_fs.is_symlink_or_reparse(data) and not safe_fs.is_symlink_or_reparse(assets_dir)
                and not safe_fs.is_symlink_or_reparse(adir)
                and adir.resolve().parent.parent == data.resolve()
                and adir.resolve().drive.lower() != "c:", "Unsafe asset directory")
        glb_bytes = encode_glb(points, faces, face_materials=face_materials)
        positions, indices = preview_buffers(points, faces)
        meta_obj = {
            "source": "procedural",
            "shape": shape,
            "size": size,
            "vertex_count": len(points),
            "triangle_count": len(faces),
        }
        if face_materials is not None:
            meta_obj["materials"] = showcase_mesh.MATERIAL_PALETTE
        meta_bytes = json.dumps(meta_obj).encode("utf-8")
        adir.mkdir(parents=True, exist_ok=True)
        durable_io.atomic_write_bytes(adir / "model.glb", glb_bytes)
        durable_io.atomic_write_bytes(adir / "positions.f32", positions)
        durable_io.atomic_write_bytes(adir / "indices.u32", indices)
        durable_io.atomic_write_bytes(adir / "meta.json", meta_bytes)
        if face_materials is not None:
            durable_io.atomic_write_bytes(adir / "materials.u8", bytes(face_materials))
        elif (adir / "materials.u8").is_file():
            (adir / "materials.u8").unlink()
        glb_sha = hashlib.sha256(glb_bytes).hexdigest()
        with closing(store.connect(ctx["db_path"], False)) as c:
            store.write(c, "procedural", lambda x: store.set_status(x, aid, "ready", glb_sha))
        out_result.update(asset_id=aid, asset_relative_path=f"data/assets/{aid}/model.glb", asset_sha256=glb_sha)
    else:
        store.bump_state(ctx.get("db_path"), "procedural", path.name)
    return out_result


def source(a, ctx, extensions, *, allow_generated=False):
    rel = a.get("relative_path")
    local = isinstance(rel, str) and re.fullmatch(
        r"data/(inbox|procedural|revisions)/[A-Za-z0-9_-][A-Za-z0-9_.-]{0,127}", rel
    )
    generated = allow_generated and isinstance(rel, str) and (
        bool(re.fullmatch(r"data/assets/[0-9a-f]{32}/model\.glb", rel))
        or bool(re.fullmatch(r"data/(exports|lods)/[A-Za-z0-9_-][A-Za-z0-9_.-]{0,119}/[A-Za-z0-9_-][A-Za-z0-9_.-]{0,119}", rel))
    )
    message = ("Choose a mesh in data/inbox, data/procedural, data/revisions, or a generated model.glb"
               if allow_generated else "Choose a file in data/inbox or data/procedural")
    require(local or generated, message)
    data = data_root(ctx)
    p = data.parent / rel
    require(p.suffix.lower() in extensions, "Missing or unsupported input")
    if allow_generated:
        if generated:
            folders = (data, p.parent.parent, p.parent)
        else:
            folders = (data, p.parent)
        require(local_file_stat(p, folders), "Missing or unsupported input")
    else:
        require(not safe_fs.is_symlink_or_reparse(data) and not safe_fs.is_symlink_or_reparse(p.parent)
                and not safe_fs.is_symlink_or_reparse(p)
                and p.resolve().parent.parent == data.resolve() and p.is_file(),
                "Missing or unsupported input")
    return p


def render_options(a, key, defaults):
    options = a.get(key, {})
    require(isinstance(options, dict) and options.keys() <= defaults.keys(), f"Invalid {key} options")
    return defaults | options


def render_number(value, label, low, high):
    require(type(value) in (int, float) and low <= value <= high, f"{label} must be a number in {low}..{high}")
    return value


def render_vector(value, label):
    require(isinstance(value, list) and len(value) == 3, f"{label} must have three coordinates")
    return [render_number(component, label, -1000000, 1000000) for component in value]


def ashen_render_plan(a, ctx):
    """Plan an offline native MIT Rocko 3D render without executing the renderer (legacy tool name preserved)."""
    require(a.keys() <= {"relative_path", "shape", "size", "camera", "light", "width", "height", "pass_mode", "turntable_frames"},
            "Unknown render option")
    require(("relative_path" in a) != ("shape" in a), "Provide exactly one of relative_path or shape")
    if "shape" in a:
        shape = choice(a, "shape", ("cube", "pyramid", "valkyrie_drone"))
        size = limit(a, "size", 1, 1000)
        vertices, faces = primitive(shape, size)
        verts_list = list(map(list, vertices))
        faces_list = list(map(list, faces))
        inline_bytes = len(
            json.dumps({"vertices": verts_list, "faces": faces_list}, separators=(",", ":")).encode("utf-8")
        )
        if shape != "valkyrie_drone" and inline_bytes <= 8192:
            mesh = dict(
                shape=shape,
                size=size,
                vertices=verts_list,
                faces=faces_list,
                vertex_count=len(verts_list),
                face_count=len(faces_list),
                inline_geometry_omitted=False,
            )
            prepare = "Use the source vertices and zero-based triangle faces from the procedural primitive."
        else:
            mesh = dict(
                shape=shape,
                size=size,
                vertex_count=len(verts_list),
                face_count=len(faces_list),
                inline_geometry_omitted=True,
            )
            prepare = (
                f"Inline geometry omitted for large procedural shape '{shape}' ({len(verts_list)} verts, "
                f"{len(faces_list)} faces) to stay within stdout budget; call rocko_render_execute(shape='{shape}') "
                "or procedural_3d_generate + mesh_preview to render or stream geometry."
            )
    else:
        require("size" not in a, "size is only supported for procedural shapes")
        path = source(a, ctx, (".obj", ".glb", ".gltf", ".stl"), allow_generated=True)
        mesh = dict(relative_path=a["relative_path"], format=path.suffix.lower()[1:])
        prepare = ("Load the local mesh with the built-in pure-Python parser (or trimesh with external "
                   "resource resolution disabled). Normalize bounds and triangulate into vertices and faces.")

    camera = render_options(a, "camera", dict(position=[3, 2, 3], target=[0, 0, 0], fov_degrees=45))
    for key in ("position", "target"):
        camera[key] = render_vector(camera[key], f"camera.{key}")
    require(camera["position"] != camera["target"], "Camera position and target must differ")
    camera["fov_degrees"] = render_number(camera["fov_degrees"], "camera.fov_degrees", 1, 179)
    light = render_options(a, "light", dict(direction=[-1, -2, -3], intensity=1))
    light["direction"] = render_vector(light["direction"], "light.direction")
    require(any(light["direction"]), "Light direction must be nonzero")
    light["intensity"] = render_number(light["intensity"], "light.intensity", 0, 10)
    width = limit(a, "width", 512, 4096)
    height = limit(a, "height", 512, 4096)
    pass_mode = choice(a, "pass_mode", ("beauty", "clay", "wireframe", "normal", "depth"))
    turntable_frames = limit(a, "turntable_frames", 1, 72)
    backend = probe(data_root(ctx), "rocko_renderer")
    return dict(
        source=mesh, camera=camera, light=light, width=width, height=height,
        pass_mode=pass_mode, turntable_frames=turntable_frames,
        backend=backend, ready=backend["ready"],
        bridge=dict(call="rocko_renderer.render_scene(vertices, faces)", steps=[prepare]),
        plan=[
            "Center the camera coordinates on the mesh bounds and scale them by the mesh bounding radius.",
            "Use +Y as camera up, or +Z for a vertical view. Normalize the directional light vector.",
            f"Render {pass_mode} pass ({turntable_frames} frame(s)) using the built-in MIT rocko_renderer engine.",
        ],
    )


def _png_dimensions(raw: bytes):
    if len(raw) < 24 or raw[:8] != b"\x89PNG\r\n\x1a\n" or raw[12:16] != b"IHDR":
        return None
    return struct.unpack_from(">II", raw, 16)


def rocko_render_execute(a, ctx, *, migrated_from=None):
    """Render a local mesh or procedural shape to PNG (and optional turntable) via built-in MIT rocko_renderer."""
    if ctx.get("read_only"):
        raise Fail("tri.read_only", "App is in read-only mode")
    allowed_keys = {
        "relative_path", "shape", "size", "width", "height",
        "samples", "pass_mode", "turntable_frames", "turntable_video",
        "camera", "light", "output_name", "timeout_seconds",
    }
    require(a.keys() <= allowed_keys, "Unknown render option")
    require(("relative_path" in a) != ("shape" in a), "Provide exactly one of relative_path or shape")

    data = runtimes.validate_safe_path(data_root(ctx))
    width = limit(a, "width", 1280, 4096)
    height = limit(a, "height", 720, 4096)
    require(width >= 64 and height >= 64, "width and height must be at least 64 pixels")
    samples = limit(a, "samples", 1, 16)
    pass_mode = choice(a, "pass_mode", ("beauty", "clay", "wireframe", "normal", "depth"))
    turntable_frames = limit(a, "turntable_frames", 1, 72)
    turntable_video = a.get("turntable_video", False)
    require(isinstance(turntable_video, bool), "turntable_video must be a boolean")
    timeout_seconds = limit(a, "timeout_seconds", 120, 300)
    require(timeout_seconds >= 5, "timeout_seconds must be 5..300")

    camera = render_options(a, "camera", dict(position=[2.4, 1.5, 2.4], target=[0.0, 0.0, 0.0], fov_degrees=42))
    for key in ("position", "target"):
        camera[key] = render_vector(camera[key], f"camera.{key}")
    require(camera["position"] != camera["target"], "Camera position and target must differ")
    camera["fov_degrees"] = render_number(camera["fov_degrees"], "camera.fov_degrees", 1, 179)

    light = render_options(a, "light", dict(direction=[-1.0, -1.8, -2.2], intensity=1.1))
    light["direction"] = render_vector(light["direction"], "light.direction")
    require(any(light["direction"]), "Light direction must be nonzero")
    light["intensity"] = render_number(light["intensity"], "light.intensity", 0, 10)

    out_name = a.get("output_name")
    if out_name is not None:
        require(isinstance(out_name, str) and bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,115}", out_name.strip())),
                "Invalid output_name")
        stem = out_name.strip()
        filename = stem if stem.lower().endswith(".png") else stem + ".png"
    else:
        filename = f"rocko_{uuid.uuid4().hex[:12]}.png"

    renders_dir = runtimes.validate_safe_path(data / "renders")
    require(renders_dir.parent == data, "Unsafe renders directory")
    renders_dir.mkdir(parents=True, exist_ok=True)
    out_png = runtimes.validate_safe_path(renders_dir / filename)
    require(out_png.parent == renders_dir, "Unsafe render output path")

    paths = runtimes.backend_paths("rocko_renderer", data)
    spec = {
        "output_path": str(out_png),
        "width": width,
        "height": height,
        "samples": samples,
        "pass_mode": pass_mode,
        "turntable_frames": turntable_frames,
        "turntable_video": turntable_video,
        "camera": camera,
        "light": light,
    }

    if "shape" in a:
        shape = choice(a, "shape", ("cube", "pyramid", "valkyrie_drone"))
        size = limit(a, "size", 1, 1000)
        pts, faces, face_mats = procedural_mesh(shape, size)
        spec["vertices"] = [list(p) for p in pts]
        spec["faces"] = [list(f) for f in faces]
        if face_mats is not None:
            spec["face_materials"] = list(face_mats)
        source_info = {"shape": shape, "size": size}
    else:
        require("size" not in a, "size is only supported for procedural shapes")
        mesh_path = source(a, ctx, (".obj", ".glb", ".gltf", ".stl"), allow_generated=True)
        spec["mesh_path"] = str(runtimes.validate_safe_path(mesh_path))
        source_info = {"relative_path": a["relative_path"], "format": mesh_path.suffix.lower()[1:]}

    paths["tmp_dir"].mkdir(parents=True, exist_ok=True)
    runtimes.prune_stale_tmp(paths["tmp_dir"])
    spec_path = runtimes.validate_safe_path(paths["tmp_dir"] / f"rocko_spec_{uuid.uuid4().hex[:10]}.json")
    spec_path.write_text(json.dumps(spec), encoding="utf-8")

    host_py = runtimes._resolve_host_python()
    renderer_script = Path(__file__).resolve().with_name("rocko_renderer.py")
    env = runtimes._build_isolated_env(paths["tmp_dir"], paths["cache_dir"])
    env["PYTHONNOUSERSITE"] = "1"

    started = time.monotonic()
    try:
        proc = subprocess.run(
            [host_py, str(renderer_script), str(spec_path)],
            cwd=str(renders_dir),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise Fail("runtime.timeout", f"Rocko 3D render timed out after {timeout_seconds}s")
    except OSError as exc:
        raise Fail("runtime.render_failed", f"Failed to start Rocko 3D renderer: {exc}")
    finally:
        spec_path.unlink(missing_ok=True)

    if proc.returncode != 0:
        err_detail = (proc.stderr or proc.stdout or "").strip()[:500]
        raise Fail("runtime.render_failed", f"Rocko 3D render failed (exit {proc.returncode}): {err_detail}")

    meta_out = None
    for line in reversed((proc.stdout or "").splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                meta_out = json.loads(line)
                break
            except ValueError:
                pass
    if not isinstance(meta_out, dict):
        raise Fail("runtime.render_failed", "Rocko 3D renderer did not emit a valid JSON result")
    if not out_png.is_file():
        raise Fail("runtime.render_failed", "Rocko 3D renderer did not write the output PNG")

    raw_png = out_png.read_bytes()
    runtimes.evict_page_cache(out_png)
    dims = _png_dimensions(raw_png)
    if dims is None:
        raise Fail("runtime.render_failed", "Rendered file is not a valid PNG image")
    actual_w, actual_h = dims
    logs_text = str(meta_out.get("logs") or "")
    if proc.stderr and proc.stderr.strip():
        logs_text = (logs_text + "\n" + proc.stderr.strip()).strip()
    if len(logs_text) > 4000:
        logs_text = logs_text[:3985] + "\n...[truncated]"

    app_dir = data.parent
    rel_frames = []
    for fp in meta_out.get("frame_paths") or []:
        try:
            rel_frames.append(Path(fp).relative_to(app_dir).as_posix())
        except ValueError:
            pass
    vid_rel = ""
    raw_vid = str(meta_out.get("turntable_video_path") or "")
    if raw_vid:
        try:
            vid_rel = Path(raw_vid).relative_to(app_dir).as_posix()
        except ValueError:
            vid_rel = ""

    store.bump_state(ctx.get("db_path"), "render", out_png.name)
    out = {
        "relative_path": f"data/renders/{out_png.name}",
        "bytes": len(raw_png),
        "sha256": hashlib.sha256(raw_png).hexdigest(),
        "width": int(actual_w),
        "height": int(actual_h),
        "samples": samples,
        "pass_mode": str(meta_out.get("pass_mode") or pass_mode),
        "turntable_frames": int(meta_out.get("turntable_frames") or turntable_frames),
        "frame_paths": rel_frames,
        "turntable_video_path": vid_rel,
        "renderer_used": str(meta_out.get("renderer_used") or "rocko_renderer.software_stdlib"),
        "fallback_used": bool(meta_out.get("fallback_used", False)),
        "ashen_module": "rocko_renderer",
        "vertex_count": int(meta_out.get("vertex_count") or 0),
        "triangle_count": int(meta_out.get("triangle_count") or 0),
        "elapsed_seconds": round(float(meta_out.get("elapsed_seconds") or (time.monotonic() - started)), 3),
        "logs": logs_text,
        "source": source_info,
    }
    if migrated_from:
        out["migrated_from"] = migrated_from
    return out


def ashen_render_execute(a, ctx):
    """Backwards-compatible alias routing legacy ashen_render_execute calls to native MIT rocko_renderer."""
    return rocko_render_execute(a, ctx, migrated_from="ashen_core")


def vector(fields):
    require(len(fields) == 3, "Expected three coordinates")
    v = tuple(map(float, fields))
    require(all(abs(x) <= 1e15 for x in v), "Invalid coordinate")
    return v


def parse_obj(raw):
    vertices, faces, normals = [], [], []
    for line in raw.decode("utf-8-sig").splitlines():
        fields = line.partition("#")[0].split()
        if not fields:
            continue
        kind, values = fields[0], fields[1:]
        if kind == "v":
            vertices.append(vector(values[:3]))
        elif kind == "vn":
            normals.append(vector(values))
        elif kind == "f":
            require(3 <= len(values) <= 1024, "Invalid polygon")
            polygon = []
            for token in values:
                parts = token.split("/")
                index = int(parts[0])
                index = index - 1 if index > 0 else len(vertices) + index
                require(0 <= index < len(vertices), "Invalid vertex index")
                if len(parts) == 3 and parts[2]:
                    n = int(parts[2])
                    require(n != 0 and abs(n) <= len(normals), "Invalid normal index")
                polygon.append(index)
            faces.extend((polygon[0], j, k) for j, k in zip(polygon[1:], polygon[2:]))
        require(max(len(vertices), len(faces), len(normals)) <= 100000, "Mesh limit exceeded")
    return vertices, faces, normals


def parse_stl(raw):
    lookup, faces, normals = {}, [], []

    def facet(normal, points):
        require(len(points) == 3 and len(faces) < 100000, "Invalid or oversized STL")
        normals.append(vector(normal))
        faces.append(tuple(lookup.setdefault(p, len(lookup)) for p in points))

    if len(raw) >= 84 and len(raw) == 84 + 50 * struct.unpack_from("<I", raw, 80)[0]:
        for row in struct.iter_unpack("<12f2x", raw[84:]):
            facet(row[:3], [vector(row[i:i+3]) for i in (3, 6, 9)])
    else:
        normal = None
        for line in raw.decode("ascii").splitlines():
            fields = line.lower().split()
            if fields[:2] == ["facet", "normal"]:
                require(normal is None, "Incomplete STL facet")
                normal, points = fields[2:], []
            elif fields[:1] == ["vertex"]:
                require(normal is not None and len(points) < 3, "Unexpected STL vertex")
                points.append(vector(fields[1:]))
            elif fields == ["endfacet"]:
                require(normal is not None, "Unexpected endfacet")
                facet(normal, points)
                normal = None
        require(normal is None, "Truncated STL")
    return list(lookup), faces, normals


def mesh_repair(a, ctx):
    mode = choice(a, "mode", ("inspect", "execute"))
    fmt = choice(a, "format", ("glb", "obj", "stl", "gltf"))
    target = limit(a, "target_faces", 50000, 500000)

    if "asset_id" in a and "relative_path" not in a:
        aid = a["asset_id"]
        require(isinstance(aid, str) and bool(store.ID_RE.fullmatch(aid)), "asset_id must be 32 lowercase hex characters")
        p = safe_fs.assert_within_root(data_root(ctx) / "assets" / aid / "model.glb", data_root(ctx))
        require(p.is_file(), "Missing asset model.glb")
        source_rel = f"data/assets/{aid}/model.glb"
    else:
        aid = a.get("asset_id")
        if aid is not None:
            require(isinstance(aid, str) and bool(store.ID_RE.fullmatch(aid)), "asset_id must be 32 lowercase hex characters")
        p = source(a, ctx, (".obj", ".stl", ".glb", ".gltf"), allow_generated=True)
        source_rel = a["relative_path"]

    if mode == "execute":
        out = mesh_pipeline.execute_mesh_repair(
            a, ctx, p, source_rel, fmt=fmt, target_faces=target, asset_id=aid
        )
        out["backends"] = [probe(data_root(ctx), n) for n in ("trimesh", "manifold3d", "open3d")]
        out["plan"] = [
            f"Executed non-destructive repair revision {out['revision_id']} ({out['output_relative_path']})",
            "Welded coincident vertices, removed degenerate/duplicate faces, oriented winding, and recomputed normals",
            f"Verified output {out['format'].upper()} bounds and topology",
        ]
        return out
    with p.open("rb") as f:
        raw = f.read(8 * 1024**2 + 1)
    require(len(raw) <= 8 * 1024**2, "Mesh exceeds 8 MiB")
    ext = p.suffix.lower()
    try:
        if ext == ".obj":
            vertices, faces, normals = parse_obj(raw)
        elif ext == ".stl":
            vertices, faces, normals = parse_stl(raw)
        else:
            mdata = gltf_io.read_mesh(p)
            vertices, faces, normals = mdata.vertices, mdata.faces, mdata.normals or []
    except ValueError:
        raise Fail("tri.invalid", "Malformed mesh data")
    require(vertices and faces, "Expected triangles")
    edges, balance = Counter(), Counter()
    degenerate = 0
    for i, j, k in faces:
        x, y, z = (b-a for a, b in zip(vertices[i], vertices[j]))
        u, v, w = (b-a for a, b in zip(vertices[i], vertices[k]))
        if not any((y*w-z*v, z*u-x*w, x*v-y*u)):
            degenerate += 1
        for start, end in ((i,j), (j,k), (k,i)):
            edge = (min(start,end), max(start,end))
            edges[edge] += 1
            balance[edge] += 1 if start < end else -1
    boundary = sum(n == 1 for n in edges.values())
    nonmanifold = sum(n > 2 for n in edges.values())
    winding = all(balance[e] == 0 for e, count in edges.items() if count == 2)
    invalid_normals = sum(not math.isclose(math.hypot(*n), 1, abs_tol=.001) for n in normals)
    return dict(mode="inspect", vertex_count=len(vertices), triangle_count=len(faces), degenerate_faces=degenerate,
                boundary_edges=boundary, nonmanifold_edges=nonmanifold,
                watertight=not (boundary or nonmanifold or degenerate), winding_consistent=winding,
                normal_count=len(normals), non_unit_normals=invalid_normals,
                bounds_min=list(map(min, zip(*vertices))), bounds_max=list(map(max, zip(*vertices))),
                backends=[probe(data_root(ctx), n) for n in ("trimesh", "manifold3d", "open3d")],
                plan=["Remove degenerate faces and orient normals with trimesh",
                      "Close holes and validate solids with manifold3d",
                      f"Use Open3D quadric decimation above {target} triangles",
                      f"Export a new {fmt} with trimesh and recheck bounds"])


def splat_inspect(a, ctx):
    p = source(a, ctx, (".ply", ".splat"))
    size = p.stat().st_size
    fmt = p.suffix.lower()[1:]
    properties = []
    if fmt == "splat":
        require(size and size % 32 == 0, "Expected complete 32-byte splats")
        encoding, count, offset = "packed32", size // 32, 0
    else:
        with p.open("rb") as f:
            header = f.read(65536)
        match = re.search(rb"(?m)^end_header\r?\n", header)
        require(match, "Missing PLY header within 64 KiB")
        offset = match.end()
        try:
            lines = header[:offset].decode("ascii").splitlines()
        except UnicodeError:
            raise Fail("tri.invalid", "Invalid PLY header")
        require(lines[0] == "ply" and offset < size, "Invalid or empty PLY")
        encoding, count, vertex = "", 0, False
        for line in lines:
            parts = line.split()
            if parts[:1] == ["format"] and len(parts) == 3 and parts[2] == "1.0":
                encoding = parts[1]
            elif parts[:1] == ["element"]:
                vertex = parts[1:2] == ["vertex"]
                if vertex:
                    require(len(parts) == 3 and re.fullmatch("[0-9]{1,12}", parts[2]), "Invalid vertex count")
                    count = int(parts[2])
            elif vertex and parts[:1] == ["property"]:
                require(len(parts) == 3 and re.fullmatch("[a-zA-Z0-9_]{1,64}", parts[2])
                        and len(properties) < 256, "Unsupported vertex property")
                properties.append(parts[2])
        require(encoding in ("ascii", "binary_little_endian", "binary_big_endian")
                and count and {"x","y","z"}.issubset(properties), "Invalid PLY metadata")
    return dict(format=fmt, encoding=encoding, vertex_count=count, bytes=size, header_bytes=offset,
                properties=properties, gaussian=fmt == "splat" or {"opacity","scale_0","rot_0"}.issubset(properties),
                backends=[probe(data_root(ctx), name) for name in ("supersplat", "gsplat")],
                plan=["Inspect scale and prune outliers in SuperSplat for Gaussian inputs",
                      "For gsplat training, supply calibrated source views and reserve GPU capacity",
                      "Compare held-out views and export a separate Gaussian PLY"])
