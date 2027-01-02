"""Pure-Python deterministic PBR texture baker (normal, AO, curvature, roughness, base_color).

Rasterizes UV-space triangle charts directly to stdlib zlib PNGs with UV-gutter
edge dilation, UV-derivative tangent bases for normal maps, and neutral glTF
material multipliers on texture-backed channels.
"""
from __future__ import annotations

import math
from pathlib import Path
import struct
from typing import Any
import zlib

from gltf_io import MaterialSpec, MeshData, TextureImage
from rocko_core import durable_io

VALID_MAPS = ("normal", "ao", "curvature", "roughness", "base_color")


def encode_png_rgb(width: int, height: int, rgb_bytes: bytes | bytearray) -> bytes:
    """Encode an 8-bit RGB image to a valid PNG using stdlib zlib only."""
    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    stride = width * 3
    raw = bytearray()
    for y in range(height):
        raw.append(0)
        off = y * stride
        raw.extend(rgb_bytes[off : off + stride])
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(bytes(raw), 6))
        + chunk(b"IEND", b"")
    )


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


def _compute_vertex_metrics(mesh: MeshData) -> tuple[
    list[tuple[float, float, float]],
    list[float],
    list[float],
    list[tuple[float, float, float]],
]:
    verts = mesh.vertices
    faces = mesh.faces
    vcount = len(verts)
    fnorms: list[tuple[float, float, float]] = []
    v_accum = [[0.0, 0.0, 0.0] for _ in range(vcount)]
    v_faces: list[list[int]] = [[] for _ in range(vcount)]

    for fi, (a, b, c) in enumerate(faces):
        pa, pb, pc = verts[a], verts[b], verts[c]
        cr = _cross(_sub(pb, pa), _sub(pc, pa))
        fn = _norm(cr)
        fnorms.append(fn)
        for vi in (a, b, c):
            v_accum[vi][0] += cr[0]
            v_accum[vi][1] += cr[1]
            v_accum[vi][2] += cr[2]
            v_faces[vi].append(fi)

    smooth_n = (
        [_norm(n) for n in mesh.normals]
        if (mesh.normals is not None and len(mesh.normals) == vcount)
        else [_norm(tuple(acc)) for acc in v_accum]
    )

    ys = [p[1] for p in verts]
    min_y, max_y = min(ys), max(ys)
    span_y = max(1e-5, max_y - min_y)
    xs = [p[0] for p in verts]
    zs = [p[2] for p in verts]
    cx = (min(xs) + max(xs)) * 0.5
    cy = (min_y + max_y) * 0.5
    cz = (min(zs) + max(zs)) * 0.5

    ao_vals: list[float] = [0.85] * vcount
    curv_vals: list[float] = [0.5] * vcount

    for vi in range(vcount):
        p = verts[vi]
        n = smooth_n[vi]
        h_norm = max(0.0, min(1.0, (p[1] - min_y) / span_y))
        ground_ao = 0.58 + 0.42 * (h_norm ** 0.55)
        hemi = 0.72 + 0.28 * (n[1] * 0.5 + 0.5)
        outward = _norm((p[0] - cx, p[1] - cy, p[2] - cz))
        cavity = 0.76 + 0.24 * max(0.0, min(1.0, _dot(n, outward) * 0.5 + 0.5))

        inc = v_faces[vi]
        if inc:
            avg_dot = sum(_dot(n, fnorms[fi]) for fi in inc) / len(inc)
            signed_curv = (1.0 - max(-1.0, min(1.0, avg_dot))) * (1.0 if _dot(n, outward) >= 0.0 else -1.0)
            curv_vals[vi] = max(0.0, min(1.0, 0.5 + signed_curv * 0.9))
            ao_vals[vi] = max(0.22, min(1.0, ground_ao * hemi * cavity * (0.85 + 0.15 * max(0.0, avg_dot))))
        else:
            ao_vals[vi] = max(0.25, min(1.0, ground_ao * hemi))

    return smooth_n, ao_vals, curv_vals, fnorms


def _dilate_gutter(rgb: bytearray, mask: bytearray, width: int, height: int, passes: int = 3) -> None:
    cur_mask = bytearray(mask)
    for _ in range(passes):
        next_mask = bytearray(cur_mask)
        updates: list[tuple[int, int, int, int]] = []
        for y in range(height):
            row = y * width
            for x in range(width):
                idx = row + x
                if cur_mask[idx]:
                    continue
                r = g = b = cnt = 0
                for dy in (-1, 0, 1):
                    ny = y + dy
                    if ny < 0 or ny >= height:
                        continue
                    nrow = ny * width
                    for dx in (-1, 0, 1):
                        nx = x + dx
                        if nx < 0 or nx >= width:
                            continue
                        nidx = nrow + nx
                        if cur_mask[nidx]:
                            po = nidx * 3
                            r += rgb[po]
                            g += rgb[po + 1]
                            b += rgb[po + 2]
                            cnt += 1
                if cnt:
                    updates.append((idx, r // cnt, g // cnt, b // cnt))
                    next_mask[idx] = 1
        for idx, r, g, b in updates:
            po = idx * 3
            rgb[po] = r
            rgb[po + 1] = g
            rgb[po + 2] = b
        cur_mask = next_mask


def _u8(val: float) -> int:
    return max(0, min(255, int(round(val * 255.0))))


def _uv_tangent_basis(
    pa: tuple[float, float, float],
    pb: tuple[float, float, float],
    pc: tuple[float, float, float],
    uva: tuple[float, float],
    uvb: tuple[float, float],
    uvc: tuple[float, float],
    fn: tuple[float, float, float],
) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    """Compute UV-derivative orthonormal tangent/bitangent basis for accurate tangent-space normal maps."""
    e1 = _sub(pb, pa)
    e2 = _sub(pc, pa)
    du1, dv1 = uvb[0] - uva[0], uvb[1] - uva[1]
    du2, dv2 = uvc[0] - uva[0], uvc[1] - uva[1]
    det = du1 * dv2 - du2 * dv1
    if abs(det) > 1e-12:
        inv = 1.0 / det
        t_raw = ((dv2 * e1[0] - dv1 * e2[0]) * inv, (dv2 * e1[1] - dv1 * e2[1]) * inv, (dv2 * e1[2] - dv1 * e2[2]) * inv)
        b_raw = ((-du2 * e1[0] + du1 * e2[0]) * inv, (-du2 * e1[1] + du1 * e2[1]) * inv, (-du2 * e1[2] + du1 * e2[2]) * inv)
        # Gram-Schmidt orthogonalize T against face normal
        dnt = _dot(fn, t_raw)
        t_ortho = (t_raw[0] - fn[0] * dnt, t_raw[1] - fn[1] * dnt, t_raw[2] - fn[2] * dnt)
        if math.hypot(*t_ortho) > 1e-9:
            t_ax = _norm(t_ortho)
            hand = -1.0 if _dot(_cross(fn, t_ax), b_raw) < 0.0 else 1.0
            b_ax = _cross(fn, t_ax)
            b_ax = (b_ax[0] * hand, b_ax[1] * hand, b_ax[2] * hand)
            return t_ax, _norm(b_ax)
    ref = (0.0, 1.0, 0.0) if abs(fn[1]) < 0.9 else (1.0, 0.0, 0.0)
    t_ax = _norm(_cross(ref, fn))
    return t_ax, _norm(_cross(fn, t_ax))


def bake_pbr_maps(
    mesh: MeshData,
    *,
    maps: list[str] | tuple[str, ...] = ("normal", "ao", "curvature", "roughness"),
    resolution: int = 256,
    base_roughness: float = 0.45,
    base_metallic: float = 0.15,
    base_color: tuple[float, float, float] | None = None,
    output_dir: Path | None = None,
) -> tuple[MeshData, dict[str, Any]]:
    """Bake deterministic PBR maps in glTF UV space (origin top-left) and bind into glTF PBR material."""
    if mesh.uvs is None or len(mesh.uvs) != len(mesh.vertices):
        raise ValueError("Mesh must have valid TEXCOORD_0 UVs before texture baking (run uv_unwrap first)")
    res = max(32, min(1024, int(resolution)))
    req_maps = [m.lower() for m in maps]
    for m in req_maps:
        if m not in VALID_MAPS:
            raise ValueError(f"Unsupported bake map {m!r}; expected one of {VALID_MAPS}")

    smooth_n, ao_vals, curv_vals, fnorms = _compute_vertex_metrics(mesh)
    uvs = mesh.uvs
    verts = mesh.vertices
    faces = mesh.faces

    mat_palette = mesh.materials or [MaterialSpec()]
    default_bc = base_color or tuple(mat_palette[0].base_color_factor[:3])

    bg_defaults = {
        "normal": (128, 128, 255),
        "ao": (235, 235, 235),
        "curvature": (128, 128, 128),
        "roughness": (255, _u8(base_roughness), _u8(base_metallic)),
        "base_color": (_u8(default_bc[0]), _u8(default_bc[1]), _u8(default_bc[2])),
    }

    buffers: dict[str, bytearray] = {}
    for m in req_maps:
        br, bg, bb = bg_defaults[m]
        buffers[m] = bytearray(bytes((br, bg, bb)) * (res * res))
    mask = bytearray(res * res)

    for fi, (ia, ib, ic) in enumerate(faces):
        # glTF 2.0 UV convention: (0, 0) is top-left of texture image
        u0, v0 = uvs[ia][0] * (res - 1), uvs[ia][1] * (res - 1)
        u1, v1 = uvs[ib][0] * (res - 1), uvs[ib][1] * (res - 1)
        u2, v2 = uvs[ic][0] * (res - 1), uvs[ic][1] * (res - 1)

        area = (u1 - u0) * (v2 - v0) - (v1 - v0) * (u2 - u0)
        if abs(area) < 1e-6:
            continue
        inv_area = 1.0 / area
        xmin = max(0, int(math.floor(min(u0, u1, u2))))
        xmax = min(res - 1, int(math.ceil(max(u0, u1, u2))))
        ymin = max(0, int(math.floor(min(v0, v1, v2))))
        ymax = min(res - 1, int(math.ceil(max(v0, v1, v2))))

        na, nb, nc = smooth_n[ia], smooth_n[ib], smooth_n[ic]
        fn = fnorms[fi]
        t_ax, b_ax = _uv_tangent_basis(verts[ia], verts[ib], verts[ic], uvs[ia], uvs[ib], uvs[ic], fn)

        aa, ab, ac = ao_vals[ia], ao_vals[ib], ao_vals[ic]
        ca, cb, cc = curv_vals[ia], curv_vals[ib], curv_vals[ic]

        if mesh.face_materials is not None and fi < len(mesh.face_materials):
            mid = mesh.face_materials[fi]
            m_obj = mat_palette[mid] if 0 <= mid < len(mat_palette) else mat_palette[0]
            face_bc = tuple(m_obj.base_color_factor[:3])
            face_rough = float(m_obj.roughness_factor)
            face_metal = float(m_obj.metallic_factor)
        else:
            face_bc = default_bc
            face_rough = base_roughness
            face_metal = base_metallic

        for py in range(ymin, ymax + 1):
            fy = py + 0.5
            row_off = py * res
            for px in range(xmin, xmax + 1):
                fx = px + 0.5
                w0 = ((u1 - fx) * (v2 - fy) - (v1 - fy) * (u2 - fx)) * inv_area
                if w0 < -1e-4:
                    continue
                w1 = ((u2 - fx) * (v0 - fy) - (v2 - fy) * (u0 - fx)) * inv_area
                if w1 < -1e-4:
                    continue
                w2 = 1.0 - w0 - w1
                if w2 < -1e-4:
                    continue
                idx = row_off + px
                po = idx * 3
                mask[idx] = 1

                ao = max(0.0, min(1.0, w0 * aa + w1 * ab + w2 * ac))
                curv = max(0.0, min(1.0, w0 * ca + w1 * cb + w2 * cc))

                if "normal" in buffers:
                    interp_n = _norm(
                        (
                            w0 * na[0] + w1 * nb[0] + w2 * nc[0],
                            w0 * na[1] + w1 * nb[1] + w2 * nc[1],
                            w0 * na[2] + w1 * nb[2] + w2 * nc[2],
                        )
                    )
                    tx = _dot(interp_n, t_ax)
                    ty = _dot(interp_n, b_ax)
                    tz = max(0.15, _dot(interp_n, fn))
                    tn = _norm((tx, ty, tz))
                    buf = buffers["normal"]
                    buf[po] = _u8(tn[0] * 0.5 + 0.5)
                    buf[po + 1] = _u8(tn[1] * 0.5 + 0.5)
                    buf[po + 2] = _u8(tn[2] * 0.5 + 0.5)

                if "ao" in buffers:
                    v8 = _u8(ao)
                    buf = buffers["ao"]
                    buf[po] = v8
                    buf[po + 1] = v8
                    buf[po + 2] = v8

                if "curvature" in buffers:
                    v8 = _u8(curv)
                    buf = buffers["curvature"]
                    buf[po] = v8
                    buf[po + 1] = v8
                    buf[po + 2] = v8

                if "roughness" in buffers:
                    mod_rough = max(0.05, min(0.98, face_rough + (0.5 - curv) * 0.16 + (1.0 - ao) * 0.12))
                    buf = buffers["roughness"]
                    buf[po] = _u8(ao)
                    buf[po + 1] = _u8(mod_rough)
                    buf[po + 2] = _u8(face_metal)

                if "base_color" in buffers:
                    edge_hi = 0.92 + 0.16 * curv
                    shade = (0.78 + 0.22 * ao) * edge_hi
                    buf = buffers["base_color"]
                    buf[po] = _u8(max(0.0, min(1.0, face_bc[0] * shade)))
                    buf[po + 1] = _u8(max(0.0, min(1.0, face_bc[1] * shade)))
                    buf[po + 2] = _u8(max(0.0, min(1.0, face_bc[2] * shade)))

    covered_px = sum(mask)
    baked_pngs: dict[str, bytes] = {}
    written_files: dict[str, dict[str, Any]] = {}
    for m, buf in buffers.items():
        _dilate_gutter(buf, mask, res, res, passes=3)
        png_bytes = encode_png_rgb(res, res, buf)
        baked_pngs[m] = png_bytes
        if output_dir is not None:
            out_file = output_dir / f"{m}.png"
            durable_io.atomic_write_bytes(out_file, png_bytes)
            written_files[m] = {"path": out_file, "bytes": len(png_bytes)}

    # Use neutral 1.0 factors on texture-backed channels so PBR values are never double-multiplied!
    has_bc_tex = "base_color" in baked_pngs
    has_mr_tex = "roughness" in baked_pngs
    baked_mat = MaterialSpec(
        name=f"{mesh.name}_BakedPBR",
        base_color_factor=[1.0, 1.0, 1.0, 1.0] if has_bc_tex else [float(default_bc[0]), float(default_bc[1]), float(default_bc[2]), 1.0],
        metallic_factor=1.0 if has_mr_tex else float(base_metallic),
        roughness_factor=1.0 if has_mr_tex else float(base_roughness),
        base_color_image=TextureImage("base_color", baked_pngs["base_color"]) if has_bc_tex else None,
        normal_image=TextureImage("normal", baked_pngs["normal"]) if "normal" in baked_pngs else None,
        occlusion_image=TextureImage("ao", baked_pngs["ao"]) if "ao" in baked_pngs else None,
        metallic_roughness_image=TextureImage("metallic_roughness", baked_pngs["roughness"]) if has_mr_tex else None,
    )

    out_mesh = MeshData(
        vertices=list(mesh.vertices),
        faces=list(mesh.faces),
        normals=smooth_n,
        tangents=mesh.tangents,
        uvs=list(mesh.uvs),
        face_materials=[0] * len(mesh.faces),
        materials=[baked_mat],
        skin=mesh.skin,
        animations=list(mesh.animations),
        name=mesh.name,
    )
    meta = {
        "resolution": res,
        "maps_baked": list(req_maps),
        "texel_coverage_pct": round((covered_px / max(1, res * res)) * 100.0, 2),
        "written_files": written_files,
        "png_bytes": {k: len(v) for k, v in baked_pngs.items()},
    }
    return out_mesh, meta
