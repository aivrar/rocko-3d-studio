"""Native MIT offscreen 3D mesh renderer for Rocko 3D Studio (`rocko_renderer`).

Zero third-party indie engine dependencies:
1. Loads `.obj`, `.glb`, `.gltf`, `.stl` (built-in pure-Python parsers, with
   optional `trimesh` when available and external resource resolution disabled)
   or procedural mesh geometry (`vertices`, `faces`, optional `face_materials`).
2. Supports 5 render passes: `beauty`, `clay`, `wireframe`, `normal`, `depth`,
   plus optional multi-frame turntable sequences (`turntable_frames` 1..72) and
   optional FFmpeg MP4 turntable encoding when `ffmpeg` is available.
3. Attempts headless ModernGL (`backend="egl"`, then default standalone context)
   when `moderngl`, `numpy`, and `PIL` are available in the environment.
4. Cleanly falls back to a deterministic perspective Z-buffered 3D software
   rasterizer (NumPy + Pillow when installed, or 100% pure-stdlib zlib PNG)
   and explicitly reports `renderer_used` and `fallback_used` in receipts.
"""

from __future__ import annotations

import base64
import io
import json
import math
import shutil
import struct
import subprocess
import sys
import time
import zlib
from pathlib import Path
from typing import Any

from rocko_core import durable_io

# Default multi-material palette matching showcase_mesh.MATERIAL_PALETTE
DEFAULT_PALETTE = [
    (0.73, 0.78, 0.85),  # Brushed Titanium
    (0.16, 0.20, 0.27),  # Matte Obsidian Carbon
    (0.18, 0.48, 0.88),  # Anodized Cobalt Trim
    (0.32, 0.38, 0.46),  # Machined Gunmetal
    (0.20, 0.90, 1.00),  # Cyan Optical Core
]
DEFAULT_BASE_COLOR = (0.68, 0.76, 0.86)
CLAY_BASE_COLOR = (0.74, 0.76, 0.80)
VALID_PASS_MODES = ("beauty", "clay", "wireframe", "normal", "depth")


def _sub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _cross(a, b):
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _norm(v):
    ln = math.hypot(v[0], v[1], v[2])
    if ln <= 1e-12:
        return (0.0, 1.0, 0.0)
    return (v[0] / ln, v[1] / ln, v[2] / ln)


def _parse_obj(raw: bytes):
    verts = []
    faces = []
    for line in raw.decode("utf-8-sig", errors="replace").splitlines():
        fields = line.partition("#")[0].split()
        if not fields:
            continue
        kind, vals = fields[0], fields[1:]
        if kind == "v" and len(vals) >= 3:
            verts.append((float(vals[0]), float(vals[1]), float(vals[2])))
        elif kind == "f" and len(vals) >= 3:
            poly = []
            for tok in vals:
                idx = int(tok.split("/")[0])
                idx = idx - 1 if idx > 0 else len(verts) + idx
                if 0 <= idx < len(verts):
                    poly.append(idx)
            for j, k in zip(poly[1:], poly[2:]):
                faces.append((poly[0], j, k))
    return verts, faces, None


def _parse_stl(raw: bytes):
    lookup: dict[tuple[float, float, float], int] = {}
    faces = []
    if len(raw) >= 84 and len(raw) == 84 + 50 * struct.unpack_from("<I", raw, 80)[0]:
        for row in struct.iter_unpack("<12f2x", raw[84:]):
            tri = []
            for off in (3, 6, 9):
                pt = (float(row[off]), float(row[off + 1]), float(row[off + 2]))
                tri.append(lookup.setdefault(pt, len(lookup)))
            faces.append(tuple(tri))
    else:
        pts: list[tuple[float, float, float]] = []
        for line in raw.decode("ascii", errors="replace").splitlines():
            fields = line.lower().split()
            if fields[:1] == ["vertex"] and len(fields) >= 4:
                pts.append((float(fields[1]), float(fields[2]), float(fields[3])))
            elif fields == ["endfacet"] and len(pts) == 3:
                faces.append(tuple(lookup.setdefault(p, len(lookup)) for p in pts))
                pts = []
    return list(lookup.keys()), faces, None


def _parse_gltf_doc(doc: dict[str, Any], buffers: dict[int, bytes]):
    accessors = doc.get("accessors", [])
    views = doc.get("bufferViews", [])
    materials = doc.get("materials", [])

    def read_accessor(acc_idx: int):
        acc = accessors[acc_idx]
        bv = views[acc["bufferView"]]
        buf_idx = int(bv.get("buffer", 0))
        bin_data = buffers.get(buf_idx, b"")
        offset = int(bv.get("byteOffset", 0)) + int(acc.get("byteOffset", 0))
        stride = int(bv.get("byteStride", 0))
        count = int(acc["count"])
        ctype = int(acc["componentType"])
        atype = acc["type"]
        fmt_map = {5121: ("B", 1), 5123: ("H", 2), 5125: ("I", 4), 5126: ("f", 4)}
        comp_cnt = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4}[atype]
        cfmt, csize = fmt_map[ctype]
        elem_size = comp_cnt * csize
        step = stride or elem_size
        out = []
        for i in range(count):
            pos = offset + i * step
            vals = struct.unpack_from(f"<{comp_cnt}{cfmt}", bin_data, pos)
            out.append(vals[0] if comp_cnt == 1 else vals)
        return out

    all_verts: list[tuple[float, float, float]] = []
    all_faces: list[tuple[int, int, int]] = []
    face_colors: list[tuple[float, float, float]] = []
    for mesh in doc.get("meshes", []):
        for prim in mesh.get("primitives", []):
            attrs = prim.get("attributes", {})
            if "POSITION" not in attrs:
                continue
            pts = read_accessor(attrs["POSITION"])
            base = len(all_verts)
            all_verts.extend((float(p[0]), float(p[1]), float(p[2])) for p in pts)
            col = DEFAULT_BASE_COLOR
            mid = prim.get("material")
            if isinstance(mid, int) and 0 <= mid < len(materials):
                pbr = materials[mid].get("pbrMetallicRoughness", {})
                bcf = pbr.get("baseColorFactor")
                if isinstance(bcf, list) and len(bcf) >= 3:
                    col = (float(bcf[0]), float(bcf[1]), float(bcf[2]))
            if "indices" in prim:
                idxs = read_accessor(prim["indices"])
                for t in range(0, len(idxs) - 2, 3):
                    all_faces.append((base + int(idxs[t]), base + int(idxs[t + 1]), base + int(idxs[t + 2])))
                    face_colors.append(col)
            else:
                for t in range(0, len(pts) - 2, 3):
                    all_faces.append((base + t, base + t + 1, base + t + 2))
                    face_colors.append(col)
    return all_verts, all_faces, face_colors


def _parse_glb(raw: bytes):
    if len(raw) < 20 or raw[:4] != b"glTF":
        raise ValueError("Invalid GLB header")
    json_len, json_type = struct.unpack_from("<II", raw, 12)
    if json_type != 0x4E4F534A:
        raise ValueError("Missing GLB JSON chunk")
    doc = json.loads(raw[20 : 20 + json_len].decode("utf-8"))
    bin_off = 20 + json_len
    bin_data = b""
    if bin_off + 8 <= len(raw):
        bin_len, bin_type = struct.unpack_from("<II", raw, bin_off)
        if bin_type == 0x004E4942:
            bin_data = raw[bin_off + 8 : bin_off + 8 + bin_len]
    return _parse_gltf_doc(doc, {0: bin_data})


def _parse_gltf(raw: bytes):
    doc = json.loads(raw.decode("utf-8"))
    buffers: dict[int, bytes] = {}
    for idx, buf in enumerate(doc.get("buffers", [])):
        uri = buf.get("uri", "")
        if isinstance(uri, str) and uri.startswith("data:") and ";base64," in uri:
            buffers[idx] = base64.b64decode(uri.split(";base64,", 1)[1])
    return _parse_gltf_doc(doc, buffers)


def _load_mesh(spec: dict[str, Any], logs: list[str]):
    if "vertices" in spec and "faces" in spec:
        verts = [tuple(map(float, v)) for v in spec["vertices"]]
        faces = [tuple(map(int, f)) for f in spec["faces"]]
        raw_mats = spec.get("face_materials")
        face_colors = None
        if isinstance(raw_mats, list) and len(raw_mats) == len(faces):
            face_colors = [DEFAULT_PALETTE[int(m) % len(DEFAULT_PALETTE)] for m in raw_mats]
        logs.append(f"Loaded procedural mesh: {len(verts)} verts, {len(faces)} tris")
        return verts, faces, face_colors

    mesh_path = Path(spec["mesh_path"])
    ext = mesh_path.suffix.lower()
    # Try trimesh first when available (with external resolver disabled)
    try:
        import trimesh

        loaded = trimesh.load(str(mesh_path), force="mesh", process=False, resolver=None)
        if hasattr(loaded, "vertices") and hasattr(loaded, "faces") and len(loaded.faces) > 0:
            verts = [(float(v[0]), float(v[1]), float(v[2])) for v in loaded.vertices]
            faces = [(int(f[0]), int(f[1]), int(f[2])) for f in loaded.faces]
            face_colors = None
            if ext == ".glb":
                try:
                    _, _, glb_cols = _parse_glb(mesh_path.read_bytes())
                    if glb_cols and len(glb_cols) == len(faces):
                        face_colors = glb_cols
                except Exception:
                    pass
            logs.append(f"Loaded {mesh_path.name} via trimesh: {len(verts)} verts, {len(faces)} tris")
            return verts, faces, face_colors
    except Exception as exc:
        logs.append(f"trimesh load note ({type(exc).__name__}: {exc}); using built-in mesh parser")

    raw = mesh_path.read_bytes()
    if ext == ".obj":
        verts, faces, face_colors = _parse_obj(raw)
    elif ext == ".stl":
        verts, faces, face_colors = _parse_stl(raw)
    elif ext == ".glb":
        verts, faces, face_colors = _parse_glb(raw)
    elif ext == ".gltf":
        verts, faces, face_colors = _parse_gltf(raw)
    else:
        raise ValueError(f"Unsupported mesh extension: {ext}")
    if not verts or not faces:
        raise ValueError("Mesh contains no renderable triangles")
    logs.append(f"Loaded {mesh_path.name} via built-in {ext} parser: {len(verts)} verts, {len(faces)} tris")
    return verts, faces, face_colors


def _normalize_mesh(verts):
    xs = [v[0] for v in verts]
    ys = [v[1] for v in verts]
    zs = [v[2] for v in verts]
    cx = (min(xs) + max(xs)) * 0.5
    cy = (min(ys) + max(ys)) * 0.5
    cz = (min(zs) + max(zs)) * 0.5
    centered = [(x - cx, y - cy, z - cz) for x, y, z in verts]
    radius = max(math.hypot(x, y, z) for x, y, z in centered) or 1.0
    inv = 1.0 / radius
    return [(x * inv, y * inv, z * inv) for x, y, z in centered]


def _look_at(eye, target, up=(0.0, 1.0, 0.0)):
    f = _norm(_sub(target, eye))
    if abs(_dot(f, up)) > 0.995:
        up = (0.0, 0.0, 1.0)
    s = _norm(_cross(f, up))
    u = _cross(s, f)
    return [
        [s[0], s[1], s[2], -_dot(s, eye)],
        [u[0], u[1], u[2], -_dot(u, eye)],
        [-f[0], -f[1], -f[2], _dot(f, eye)],
        [0.0, 0.0, 0.0, 1.0],
    ]


def _perspective(fov_deg: float, aspect: float, near: float = 0.05, far: float = 200.0):
    f = 1.0 / math.tan(math.radians(fov_deg) * 0.5)
    return [
        [f / aspect, 0.0, 0.0, 0.0],
        [0.0, f, 0.0, 0.0],
        [0.0, 0.0, (far + near) / (near - far), (2.0 * far * near) / (near - far)],
        [0.0, 0.0, -1.0, 0.0],
    ]


def _mat4_mul(a, b):
    return [
        [sum(a[r][k] * b[k][c] for k in range(4)) for c in range(4)]
        for r in range(4)
    ]


def _mat4_vec(m, v):
    x, y, z = v
    return (
        m[0][0] * x + m[0][1] * y + m[0][2] * z + m[0][3],
        m[1][0] * x + m[1][1] * y + m[1][2] * z + m[1][3],
        m[2][0] * x + m[2][1] * y + m[2][2] * z + m[2][3],
        m[3][0] * x + m[3][1] * y + m[3][2] * z + m[3][3],
    )


def _orbit_camera(camera: dict[str, Any], angle_rad: float) -> dict[str, Any]:
    if abs(angle_rad) <= 1e-9:
        return camera
    pos = camera["position"]
    tgt = camera["target"]
    dx = pos[0] - tgt[0]
    dz = pos[2] - tgt[2]
    ca = math.cos(angle_rad)
    sa = math.sin(angle_rad)
    return {
        "position": [tgt[0] + dx * ca - dz * sa, pos[1], tgt[2] + dx * sa + dz * ca],
        "target": list(tgt),
        "fov_degrees": camera["fov_degrees"],
    }


def _shade_color(normal, view_dir, base_rgb, light_dir, light_intensity, pass_mode: str = "beauty"):
    n = _norm(normal)
    v = _norm(view_dir)
    if _dot(n, v) < 0.0:
        n = (-n[0], -n[1], -n[2])

    if pass_mode == "normal":
        return (
            max(0, min(255, int(round((n[0] * 0.5 + 0.5) * 255.0)))),
            max(0, min(255, int(round((n[1] * 0.5 + 0.5) * 255.0)))),
            max(0, min(255, int(round((n[2] * 0.5 + 0.5) * 255.0)))),
        )

    if pass_mode == "wireframe":
        key = _norm((-light_dir[0], -light_dir[1], -light_dir[2]))
        ndl = max(0.0, _dot(n, key))
        fresnel = (1.0 - max(0.0, _dot(n, v))) ** 2.4
        r = 0.032 + 0.04 * ndl + 0.08 * fresnel
        g = 0.046 + 0.07 * ndl + 0.20 * fresnel
        b = 0.072 + 0.12 * ndl + 0.34 * fresnel
        return (
            max(0, min(255, int(round(r * 255.0)))),
            max(0, min(255, int(round(g * 255.0)))),
            max(0, min(255, int(round(b * 255.0)))),
        )

    eff_base = CLAY_BASE_COLOR if pass_mode == "clay" else base_rgb
    key = _norm((-light_dir[0], -light_dir[1], -light_dir[2]))
    fill = _norm((-0.65, 0.55, 0.45))
    rim = _norm((0.35, 0.45, -0.85))

    ndotl = max(0.0, _dot(n, key)) * light_intensity
    nfill = max(0.0, _dot(n, fill)) * 0.34
    hemi = 0.16 + 0.14 * max(0.0, n[1] * 0.5 + 0.5)
    half_vec = _norm((key[0] + v[0], key[1] + v[1], key[2] + v[2]))
    spec_scale = 0.18 if pass_mode == "clay" else 0.42
    spec = (max(0.0, _dot(n, half_vec)) ** 32.0) * spec_scale * light_intensity
    fresnel = ((1.0 - max(0.0, _dot(n, v))) ** 2.6) * max(0.2, _dot(n, rim) + 0.4) * (0.20 if pass_mode == "clay" else 0.28)

    r = eff_base[0] * (hemi + ndotl * 0.92 + nfill * 0.72) + spec * 0.95 + fresnel * 0.22
    g = eff_base[1] * (hemi + ndotl * 0.92 + nfill * 0.85) + spec * 0.97 + fresnel * 0.62
    b = eff_base[2] * (hemi + ndotl * 0.92 + nfill * 1.05) + spec * 1.00 + fresnel * 0.95
    out = []
    for c in (r, g, b):
        c = max(0.0, c)
        c = (c * (2.51 * c + 0.03)) / (c * (2.43 * c + 0.59) + 0.14)
        out.append(max(0, min(255, int(round((c ** (1.0 / 2.2)) * 255.0)))))
    return tuple(out)


def _render_moderngl_frames(
    verts,
    faces,
    face_colors,
    width: int,
    height: int,
    samples: int,
    cameras: list[dict[str, Any]],
    light: dict[str, Any],
    frame_paths: list[Path],
    pass_mode: str,
    logs: list[str],
) -> str:
    import moderngl
    import numpy as np
    from PIL import Image

    ctx = None
    backend_tag = "moderngl"
    gl_errors = []
    for attempt in ("egl", None):
        try:
            ctx = moderngl.create_standalone_context(backend=attempt) if attempt else moderngl.create_standalone_context()
            backend_tag = f"moderngl_{attempt}" if attempt else "moderngl"
            logs.append(f"Created ModernGL standalone context ({backend_tag}): {ctx.info.get('GL_RENDERER', 'OpenGL')}")
            break
        except Exception as exc:
            gl_errors.append(f"{attempt or 'default'}: {type(exc).__name__}: {exc}")
    if ctx is None:
        raise RuntimeError("Headless ModernGL context failed (" + "; ".join(gl_errors) + ")")

    mode_int = VALID_PASS_MODES.index(pass_mode)
    try:
        # Build flat-shaded vertex buffer (pos3, norm3, col3, bary3) per triangle
        buf = bytearray()
        barys = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
        for fi, (i, j, k) in enumerate(faces):
            p0, p1, p2 = verts[i], verts[j], verts[k]
            n = _norm(_cross(_sub(p1, p0), _sub(p2, p0)))
            col = CLAY_BASE_COLOR if pass_mode == "clay" else (face_colors[fi] if face_colors else DEFAULT_BASE_COLOR)
            for idx_c, p in enumerate((p0, p1, p2)):
                bx, by, bz = barys[idx_c]
                buf.extend(struct.pack("<12f", p[0], p[1], p[2], n[0], n[1], n[2], col[0], col[1], col[2], bx, by, bz))

        bg_prog = ctx.program(
            vertex_shader="""
                #version 330
                in vec2 in_xy;
                out vec2 v_uv;
                void main() {
                    v_uv = in_xy * 0.5 + 0.5;
                    gl_Position = vec4(in_xy, 0.9999, 1.0);
                }
            """,
            fragment_shader="""
                #version 330
                in vec2 v_uv;
                uniform int u_mode;
                out vec4 fragColor;
                void main() {
                    if (u_mode == 4) {
                        fragColor = vec4(0.0, 0.0, 0.0, 1.0);
                        return;
                    }
                    float d = length((v_uv - vec2(0.5, 0.48)) * vec2(1.4, 1.0));
                    vec3 top = vec3(0.055, 0.082, 0.135);
                    vec3 bot = vec3(0.025, 0.036, 0.060);
                    vec3 col = mix(bot, top, smoothstep(0.0, 1.0, v_uv.y));
                    col += vec3(0.03, 0.07, 0.12) * max(0.0, 1.0 - d * 1.25);
                    fragColor = vec4(col, 1.0);
                }
            """,
        )
        mesh_prog = ctx.program(
            vertex_shader="""
                #version 330
                in vec3 in_pos;
                in vec3 in_norm;
                in vec3 in_col;
                in vec3 in_bary;
                uniform mat4 u_mvp;
                out vec3 v_pos;
                out vec3 v_norm;
                out vec3 v_col;
                out vec3 v_bary;
                void main() {
                    v_pos = in_pos;
                    v_norm = in_norm;
                    v_col = in_col;
                    v_bary = in_bary;
                    gl_Position = u_mvp * vec4(in_pos, 1.0);
                }
            """,
            fragment_shader="""
                #version 330
                in vec3 v_pos;
                in vec3 v_norm;
                in vec3 v_col;
                in vec3 v_bary;
                uniform vec3 u_eye;
                uniform vec3 u_light_dir;
                uniform float u_light_int;
                uniform int u_mode;
                out vec4 fragColor;
                void main() {
                    vec3 V = normalize(u_eye - v_pos);
                    vec3 N = normalize(v_norm);
                    if (dot(N, V) < 0.0) N = -N;
                    if (u_mode == 3) {
                        fragColor = vec4(N * 0.5 + 0.5, 1.0);
                        return;
                    }
                    if (u_mode == 4) {
                        float dist = length(u_eye - v_pos);
                        float dnorm = clamp(1.0 - (dist - 1.2) / 3.6, 0.05, 1.0);
                        fragColor = vec4(vec3(dnorm), 1.0);
                        return;
                    }
                    if (u_mode == 2) {
                        vec3 d = fwidth(v_bary);
                        vec3 a3 = smoothstep(vec3(0.0), d * 1.25, v_bary);
                        float wire = 1.0 - min(min(a3.x, a3.y), a3.z);
                        float fres = pow(1.0 - max(0.0, dot(N, V)), 2.4);
                        vec3 shell = vec3(0.032, 0.046, 0.072) + vec3(0.08, 0.22, 0.36) * fres;
                        vec3 wcol = mix(vec3(0.24, 0.62, 0.96), vec3(0.45, 0.92, 1.0), fres);
                        fragColor = vec4(mix(shell, wcol, wire * 0.92), 1.0);
                        return;
                    }
                    vec3 L = normalize(-u_light_dir);
                    vec3 F = normalize(vec3(-0.65, 0.55, 0.45));
                    vec3 R = normalize(vec3(0.35, 0.45, -0.85));
                    float ndl = max(0.0, dot(N, L)) * u_light_int;
                    float nfl = max(0.0, dot(N, F)) * 0.34;
                    float hemi = 0.16 + 0.14 * (N.y * 0.5 + 0.5);
                    vec3 H = normalize(L + V);
                    float spec_scale = (u_mode == 1) ? 0.18 : 0.42;
                    float spec = pow(max(0.0, dot(N, H)), 32.0) * spec_scale * u_light_int;
                    float rim = pow(1.0 - max(0.0, dot(N, V)), 2.6) * max(0.2, dot(N, R) + 0.4) * 0.28;
                    vec3 c = v_col * (hemi + ndl * 0.92 + vec3(0.72, 0.85, 1.05) * nfl)
                           + vec3(0.95, 0.97, 1.0) * spec + vec3(0.22, 0.62, 0.95) * rim;
                    c = (c * (2.51 * c + 0.03)) / (c * (2.43 * c + 0.59) + 0.14);
                    c = pow(clamp(c, 0.0, 1.0), vec3(1.0 / 2.2));
                    fragColor = vec4(c, 1.0);
                }
            """,
        )

        quad = ctx.buffer(struct.pack("<12f", -1, -1, 1, -1, 1, 1, -1, -1, 1, 1, -1, 1))
        bg_vao = ctx.simple_vertex_array(bg_prog, quad, "in_xy")
        vbo = ctx.buffer(bytes(buf))
        mesh_vao = ctx.simple_vertex_array(mesh_prog, vbo, "in_pos", "in_norm", "in_col", "in_bary")

        eff_samples = min(max(1, int(samples)), int(ctx.max_samples or 1))
        resolve_fbo = ctx.simple_framebuffer((width, height), components=3)
        msaa_fbo = ctx.simple_framebuffer((width, height), components=3, samples=eff_samples) if eff_samples > 1 else None
        draw_fbo = msaa_fbo if msaa_fbo is not None else resolve_fbo

        bg_prog["u_mode"].value = mode_int
        mesh_prog["u_light_dir"].value = tuple(map(float, light["direction"]))
        mesh_prog["u_light_int"].value = float(light["intensity"])
        mesh_prog["u_mode"].value = mode_int

        for cam, out_path in zip(cameras, frame_paths):
            draw_fbo.use()
            ctx.viewport = (0, 0, width, height)
            ctx.clear(0.03, 0.04, 0.07, 1.0)
            ctx.disable(moderngl.DEPTH_TEST)
            bg_vao.render(moderngl.TRIANGLES)

            ctx.enable(moderngl.DEPTH_TEST)
            view = _look_at(cam["position"], cam["target"])
            proj = _perspective(cam["fov_degrees"], float(width) / max(1.0, float(height)))
            mvp = _mat4_mul(proj, view)
            mvp_col_major = np.array(mvp, dtype="f4").T
            mesh_prog["u_mvp"].write(mvp_col_major.tobytes())
            mesh_prog["u_eye"].value = tuple(map(float, cam["position"]))
            mesh_vao.render(moderngl.TRIANGLES)

            if msaa_fbo is not None:
                ctx.copy_framebuffer(resolve_fbo, msaa_fbo)
            raw = resolve_fbo.read(components=3)
            img = Image.frombytes("RGB", (width, height), raw).transpose(Image.FLIP_TOP_BOTTOM)
            buf_png = io.BytesIO()
            img.save(buf_png, format="PNG")
            durable_io.atomic_write_bytes(out_path, buf_png.getvalue())

        if msaa_fbo is not None:
            msaa_fbo.release()
        resolve_fbo.release()
        return f"rocko_renderer.{backend_tag}"
    finally:
        ctx.release()


def _write_png_stdlib(path: Path, width: int, height: int, rgb_bytes: bytearray) -> None:
    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    stride = width * 3
    raw = bytearray()
    for y in range(height):
        raw.append(0)
        row_start = y * stride
        raw.extend(rgb_bytes[row_start : row_start + stride])
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(bytes(raw), 6)) + chunk(b"IEND", b"")
    durable_io.atomic_write_bytes(path, png)


def _project_triangles(verts, faces, face_colors, width, height, camera, light, pass_mode: str):
    view = _look_at(camera["position"], camera["target"])
    proj = _perspective(camera["fov_degrees"], float(width) / max(1.0, float(height)))
    mvp = _mat4_mul(proj, view)
    eye = camera["position"]
    ldir = light["direction"]
    lint = float(light["intensity"])

    proj_pts = []
    for v in verts:
        cx, cy, cz, cw = _mat4_vec(mvp, v)
        if cw <= 1e-5:
            proj_pts.append(None)
        else:
            inv_w = 1.0 / cw
            sx = (cx * inv_w * 0.5 + 0.5) * width
            sy = (1.0 - (cy * inv_w * 0.5 + 0.5)) * height
            sz = cz * inv_w
            proj_pts.append((sx, sy, sz))

    tris = []
    for fi, (i, j, k) in enumerate(faces):
        s0, s1, s2 = proj_pts[i], proj_pts[j], proj_pts[k]
        if s0 is None or s1 is None or s2 is None:
            continue
        p0, p1, p2 = verts[i], verts[j], verts[k]
        normal = _norm(_cross(_sub(p1, p0), _sub(p2, p0)))
        center = ((p0[0] + p1[0] + p2[0]) / 3.0, (p0[1] + p1[1] + p2[1]) / 3.0, (p0[2] + p1[2] + p2[2]) / 3.0)
        view_dir = _sub(eye, center)
        col = face_colors[fi] if face_colors else DEFAULT_BASE_COLOR
        rgb = _shade_color(normal, view_dir, col, ldir, lint, pass_mode=pass_mode)
        depth = (s0[2] + s1[2] + s2[2]) / 3.0
        tris.append((depth, s0, s1, s2, rgb))
    return tris


def _render_software_frame(verts, faces, face_colors, width, height, camera, light, out_path: Path, pass_mode: str, logs: list[str]) -> str:
    tris = _project_triangles(verts, faces, face_colors, width, height, camera, light, pass_mode)

    # Tier 2a: NumPy pixel-exact Z-buffer + Pillow PNG
    try:
        import numpy as np
        from PIL import Image

        if pass_mode == "depth":
            bg = np.zeros((height, width, 3), dtype=np.uint8)
        else:
            yy = np.linspace(0.0, 1.0, height, dtype=np.float32)[:, None]
            xx = np.linspace(0.0, 1.0, width, dtype=np.float32)[None, :]
            dist = np.sqrt(((xx - 0.5) * 1.4) ** 2 + (yy - 0.48) ** 2)
            glow = np.clip(1.0 - dist * 1.25, 0.0, 1.0)
            bg = np.empty((height, width, 3), dtype=np.uint8)
            bg[:, :, 0] = np.clip((14.0 * (1.0 - yy) + 26.0 * yy + 18.0 * glow), 0, 255).astype(np.uint8)
            bg[:, :, 1] = np.clip((19.0 * (1.0 - yy) + 34.0 * yy + 32.0 * glow), 0, 255).astype(np.uint8)
            bg[:, :, 2] = np.clip((30.0 * (1.0 - yy) + 54.0 * yy + 52.0 * glow), 0, 255).astype(np.uint8)
        zbuf = np.full((height, width), np.inf, dtype=np.float32)

        for _, s0, s1, s2, rgb in tris:
            x0, y0, z0 = s0
            x1, y1, z1 = s1
            x2, y2, z2 = s2
            area = (x1 - x0) * (y2 - y0) - (y1 - y0) * (x2 - x0)
            if abs(area) < 1e-4:
                continue
            xmin = max(0, int(math.floor(min(x0, x1, x2))))
            xmax = min(width - 1, int(math.ceil(max(x0, x1, x2))))
            ymin = max(0, int(math.floor(min(y0, y1, y2))))
            ymax = min(height - 1, int(math.ceil(max(y0, y1, y2))))
            if xmin > xmax or ymin > ymax:
                continue
            gx = np.arange(xmin, xmax + 1, dtype=np.float32)[None, :] + 0.5
            gy = np.arange(ymin, ymax + 1, dtype=np.float32)[:, None] + 0.5
            inv_area = 1.0 / area
            w0 = ((x1 - gx) * (y2 - gy) - (y1 - gy) * (x2 - gx)) * inv_area
            w1 = ((x2 - gx) * (y0 - gy) - (y2 - gy) * (x0 - gx)) * inv_area
            w2 = 1.0 - w0 - w1
            inside = (w0 >= -1e-4) & (w1 >= -1e-4) & (w2 >= -1e-4)
            if not np.any(inside):
                continue
            z = w0 * z0 + w1 * z1 + w2 * z2
            sub_z = zbuf[ymin : ymax + 1, xmin : xmax + 1]
            mask = inside & (z < sub_z)
            if np.any(mask):
                sub_z[mask] = z[mask]
                if pass_mode == "wireframe":
                    sub_bg = bg[ymin : ymax + 1, xmin : xmax + 1]
                    edge_thresh = min(0.14, max(0.03, 1.8 / max(1.0, math.sqrt(abs(area)))))
                    min_bary = np.minimum(np.minimum(w0, w1), w2)
                    edge_mask = mask & (min_bary < edge_thresh)
                    sub_bg[mask] = rgb
                    if np.any(edge_mask):
                        sub_bg[edge_mask] = (92, 208, 252)
                elif pass_mode != "depth":
                    bg[ymin : ymax + 1, xmin : xmax + 1][mask] = rgb

        if pass_mode == "depth":
            finite = np.isfinite(zbuf)
            if np.any(finite):
                zmin = float(np.min(zbuf[finite]))
                zmax = float(np.max(zbuf[finite]))
                span = max(1e-5, zmax - zmin)
                norm_d = np.zeros_like(zbuf)
                norm_d[finite] = 1.0 - np.clip((zbuf[finite] - zmin) / span, 0.0, 1.0)
                vals = np.clip(norm_d * 235.0 + 20.0 * finite.astype(np.float32), 0, 255).astype(np.uint8)
                bg[:, :, 0] = vals
                bg[:, :, 1] = vals
                bg[:, :, 2] = vals

        buf_png = io.BytesIO()
        Image.fromarray(bg, mode="RGB").save(buf_png, format="PNG")
        durable_io.atomic_write_bytes(out_path, buf_png.getvalue())
        logs.append(f"Rendered {len(tris)} triangles ({pass_mode}) via NumPy Z-buffer + Pillow ({width}x{height})")
        return "rocko_renderer.software_numpy"
    except ImportError:
        pass

    # Tier 2b: 100% pure-stdlib deterministic Z-buffered triangle rasterizer + zlib PNG
    pixels = bytearray(width * height * 3)
    if pass_mode != "depth":
        for y in range(height):
            t = y / max(1, height - 1)
            r = int(26 * (1.0 - t) + 12 * t)
            g = int(34 * (1.0 - t) + 17 * t)
            b = int(54 * (1.0 - t) + 28 * t)
            row = bytes((r, g, b)) * width
            off = y * width * 3
            pixels[off : off + width * 3] = row
    zbuf = [float("inf")] * (width * height)
    zmin_hit = float("inf")
    zmax_hit = -float("inf")
    for _, s0, s1, s2, rgb in tris:
        x0, y0, z0 = s0
        x1, y1, z1 = s1
        x2, y2, z2 = s2
        area = (x1 - x0) * (y2 - y0) - (y1 - y0) * (x2 - x0)
        if abs(area) < 1e-4:
            continue
        inv_area = 1.0 / area
        xmin = max(0, int(math.floor(min(x0, x1, x2))))
        xmax = min(width - 1, int(math.ceil(max(x0, x1, x2))))
        ymin = max(0, int(math.floor(min(y0, y1, y2))))
        ymax = min(height - 1, int(math.ceil(max(y0, y1, y2))))
        rr, gg, bb = rgb
        edge_thresh = min(0.14, max(0.03, 1.8 / max(1.0, math.sqrt(abs(area)))))
        for py in range(ymin, ymax + 1):
            fy = py + 0.5
            row_idx = py * width
            for px in range(xmin, xmax + 1):
                fx = px + 0.5
                w0 = ((x1 - fx) * (y2 - fy) - (y1 - fy) * (x2 - fx)) * inv_area
                if w0 < -1e-4:
                    continue
                w1 = ((x2 - fx) * (y0 - fy) - (y2 - fy) * (x0 - fx)) * inv_area
                if w1 < -1e-4:
                    continue
                w2 = 1.0 - w0 - w1
                if w2 < -1e-4:
                    continue
                z = w0 * z0 + w1 * z1 + w2 * z2
                idx = row_idx + px
                if z < zbuf[idx]:
                    zbuf[idx] = z
                    if pass_mode == "depth":
                        if z < zmin_hit:
                            zmin_hit = z
                        if z > zmax_hit:
                            zmax_hit = z
                    else:
                        poff = idx * 3
                        if pass_mode == "wireframe" and min(w0, w1, w2) < edge_thresh:
                            pixels[poff] = 92
                            pixels[poff + 1] = 208
                            pixels[poff + 2] = 252
                        else:
                            pixels[poff] = rr
                            pixels[poff + 1] = gg
                            pixels[poff + 2] = bb

    if pass_mode == "depth" and math.isfinite(zmin_hit) and math.isfinite(zmax_hit):
        span = max(1e-5, zmax_hit - zmin_hit)
        for idx, z in enumerate(zbuf):
            if math.isfinite(z):
                val = max(20, min(255, int(round((1.0 - max(0.0, min(1.0, (z - zmin_hit) / span))) * 235.0 + 20.0))))
                poff = idx * 3
                pixels[poff] = val
                pixels[poff + 1] = val
                pixels[poff + 2] = val

    _write_png_stdlib(out_path, width, height, pixels)
    logs.append(f"Rendered {len(tris)} triangles ({pass_mode}) via pure-stdlib Z-buffer ({width}x{height})")
    return "rocko_renderer.software_stdlib"


def render_scene(spec: dict[str, Any]) -> dict[str, Any]:
    """Execute a native MIT offscreen 3D render from a validated spec dictionary."""
    started = time.monotonic()
    logs: list[str] = []

    width = int(spec.get("width", 1280))
    height = int(spec.get("height", 720))
    samples = int(spec.get("samples", 1))
    pass_mode = str(spec.get("pass_mode") or "beauty").lower()
    if pass_mode not in VALID_PASS_MODES:
        raise ValueError(f"Unsupported pass_mode {pass_mode!r}; expected one of {VALID_PASS_MODES}")
    turntable_frames = max(1, min(72, int(spec.get("turntable_frames", 1))))
    turntable_video = bool(spec.get("turntable_video", False))

    camera = spec.get("camera") or {"position": [2.4, 1.5, 2.4], "target": [0.0, 0.0, 0.0], "fov_degrees": 42}
    light = spec.get("light") or {"direction": [-1.0, -1.8, -2.2], "intensity": 1.1}
    out_path = Path(spec["output_path"])
    out_path.parent.mkdir(parents=True, exist_ok=True)

    raw_verts, faces, face_colors = _load_mesh(spec, logs)
    verts = _normalize_mesh(raw_verts)

    if turntable_frames == 1:
        cameras = [camera]
        frame_paths = [out_path]
    else:
        seq_dir = out_path.parent / f"{out_path.stem}_turntable"
        seq_dir.mkdir(parents=True, exist_ok=True)
        cameras = [_orbit_camera(camera, (2.0 * math.pi * i) / turntable_frames) for i in range(turntable_frames)]
        frame_paths = [seq_dir / f"frame_{i:03d}.png" for i in range(turntable_frames)]

    fallback_used = False
    try:
        renderer_used = _render_moderngl_frames(
            verts, faces, face_colors, width, height, samples, cameras, light, frame_paths, pass_mode, logs
        )
    except Exception as exc:
        fallback_used = True
        logs.append(f"Headless GL unavailable ({type(exc).__name__}: {exc}); using deterministic Z-buffered software rasterizer")
        renderer_used = "rocko_renderer.software_stdlib"
        for cam, fpath in zip(cameras, frame_paths):
            renderer_used = _render_software_frame(verts, faces, face_colors, width, height, cam, light, fpath, pass_mode, logs)

    if turntable_frames > 1:
        durable_io.atomic_write_bytes(out_path, frame_paths[0].read_bytes())

    turntable_video_path = ""
    if turntable_frames > 1 and turntable_video:
        ffmpeg_bin = shutil.which("ffmpeg")
        if ffmpeg_bin:
            video_out = out_path.parent / f"{out_path.stem}_turntable.mp4"
            pattern = str(frame_paths[0].parent / "frame_%03d.png")
            proc = subprocess.run(
                [
                    ffmpeg_bin,
                    "-y",
                    "-framerate",
                    "24",
                    "-i",
                    pattern,
                    "-c:v",
                    "libx264",
                    "-pix_fmt",
                    "yuv420p",
                    str(video_out),
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=60,
                check=False,
            )
            if proc.returncode == 0 and video_out.is_file():
                turntable_video_path = str(video_out)
                logs.append(f"Encoded turntable MP4 via ffmpeg: {video_out.name}")
            else:
                logs.append(f"ffmpeg turntable encode skipped (exit {proc.returncode})")
        else:
            logs.append("ffmpeg not found on PATH; returning PNG turntable frames only")

    return {
        "output_path": str(out_path),
        "width": width,
        "height": height,
        "samples": samples,
        "pass_mode": pass_mode,
        "turntable_frames": turntable_frames,
        "frame_paths": [str(p) for p in frame_paths],
        "turntable_video_path": turntable_video_path,
        "renderer_used": renderer_used,
        "fallback_used": fallback_used,
        "ashen_module": "rocko_renderer",
        "vertex_count": len(verts),
        "triangle_count": len(faces),
        "elapsed_seconds": round(time.monotonic() - started, 3),
        "logs": "\n".join(logs),
    }


def main() -> int:
    spec_path = Path(sys.argv[1])
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    result = render_scene(spec)
    sys.stdout.write(json.dumps(result) + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
