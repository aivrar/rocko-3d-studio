"""Pure-Python 3D mesh LOD & game-engine budget analyzer (STL, OBJ, GLTF, GLB).

Strictly read-only (data.read / workspace.read), zero external dependencies,
and enforces off-C:, symlink/junction, traversal, and size safety boundaries.
"""
from __future__ import annotations

import base64
from collections import Counter
from contextlib import closing
import json
import math
import os
from pathlib import Path
import re
import stat
import struct
from typing import Any

import runtimes
import store
from store import Fail

SUPPORTED_EXTENSIONS = frozenset({".stl", ".obj", ".gltf", ".glb"})
MAX_FILE_BYTES = 64 * 1024 * 1024       # 64 MiB hard file cap
MAX_TEXT_PARSE_BYTES = 32 * 1024 * 1024  # 32 MiB cap for OBJ / ASCII STL / GLTF JSON
MAX_TOPOLOGY_TRIANGLES = 250_000         # Full edge/degenerate check up to 250k tris

DENIED_PATH_SEGMENTS = frozenset(
    {
        ".git",
        ".aws",
        ".ssh",
        ".gnupg",
        ".codex",
        ".agents",
        ".recovery",
        "secret",
        "secrets",
        "credential",
        "credentials",
        "tokens",
        "private",
    }
)

ENGINE_BUDGETS: tuple[tuple[str, str, int], ...] = (
    ("mobile_web", "Mobile Web", 15_000),
    ("desktop_webgpu", "Desktop WebGPU", 80_000),
    ("hero_prop", "Hero Prop", 200_000),
)

_GLTF_COMPONENT_FMT: dict[int, tuple[str, int]] = {
    5120: ("b", 1),
    5121: ("B", 1),
    5122: ("h", 2),
    5123: ("H", 2),
    5125: ("I", 4),
    5126: ("f", 4),
}
_GLTF_TYPE_COUNTS: dict[str, int] = {
    "SCALAR": 1,
    "VEC2": 2,
    "VEC3": 3,
    "VEC4": 4,
    "MAT2": 4,
    "MAT3": 9,
    "MAT4": 16,
}


def _check_denied_segments(path: Path) -> None:
    start = 1 if (path.drive or path.root) else 0
    for seg in path.parts[start:]:
        low = seg.lower().rstrip(" .")
        if (
            not low
            or low in DENIED_PATH_SEGMENTS
            or low.startswith((".env", "secrets.", "credentials."))
        ):
            raise Fail("tri.unsafe_path", f"Protected or unsafe path segment: {seg}")


def _assert_regular_no_symlink(path: Path) -> int:
    if runtimes._is_symlink_or_junction(path):
        raise Fail("tri.unsafe_path", f"Symlinks are prohibited: {path.name}")
    try:
        info = path.lstat()
    except OSError as exc:
        raise Fail("tri.not_found", f"Mesh file not found: {path.name}") from exc
    if not stat.S_ISREG(info.st_mode):
        raise Fail("tri.invalid", f"Target is not a regular file: {path.name}")
    if info.st_size <= 0:
        raise Fail("tri.invalid", "Mesh file is empty")
    if info.st_size > MAX_FILE_BYTES:
        raise Fail(
            "tri.invalid",
            f"Mesh file exceeds {MAX_FILE_BYTES // (1024 * 1024)} MiB analysis limit",
        )
    return int(info.st_size)


def _resolve_input(args: dict[str, Any], ctx: dict[str, Any]) -> tuple[Path, dict[str, Any]]:
    allowed_keys = {"asset_id", "relative_path", "path"}
    extra = sorted(set(args) - allowed_keys)
    if extra:
        raise Fail("tri.invalid", f"Unknown argument: {extra[0]}")

    provided = [k for k in ("asset_id", "relative_path", "path") if args.get(k) not in (None, "")]
    if len(provided) != 1:
        raise Fail(
            "tri.invalid",
            "Provide exactly one of asset_id, relative_path, or path",
        )

    app_root = runtimes.validate_safe_path(Path(ctx["db_path"]).parent.parent)
    data_dir = runtimes.validate_safe_path(app_root / "data")
    mode = provided[0]

    if mode == "asset_id":
        aid = args["asset_id"]
        if not isinstance(aid, str) or not store.ID_RE.fullmatch(aid):
            raise Fail("tri.invalid", "asset_id must be 32 lowercase hex characters")
        with closing(store.connect(ctx["db_path"], True)) as conn:
            row = store.get(conn, aid)
        if row is None:
            raise Fail("tri.not_found", "Asset not found")
        target = runtimes.validate_safe_path(data_dir / "assets" / aid / "model.glb")
        if not target.is_file():
            raise Fail("tri.not_generated", "No generated model.glb for this asset")
        size = _assert_regular_no_symlink(target)
        return target, {
            "kind": "asset_id",
            "asset_id": aid,
            "path": f"data/assets/{aid}/model.glb",
            "bytes": size,
        }

    if mode == "relative_path":
        rel = args["relative_path"]
        if not isinstance(rel, str) or not rel.strip() or len(rel) > 240:
            raise Fail("tri.invalid", "relative_path must be a non-empty bounded string")
        rel = rel.strip()
        if ":" in rel or "\\" in rel or rel.startswith("/") or "\x00" in rel or any(ord(c) < 32 for c in rel):
            raise Fail("tri.unsafe_path", "relative_path must be a forward-slash relative path")
        if runtimes._is_c_drive_string(rel) or ".." in rel.split("/"):
            raise Fail("tri.unsafe_path", "Disallowed drive or traversal in relative_path")

        if rel.startswith("data/"):
            ok_data = bool(
                re.fullmatch(r"data/(inbox|procedural|renders)/[A-Za-z0-9_-][A-Za-z0-9_.-]{0,160}", rel)
                or re.fullmatch(r"data/assets/[0-9a-f]{32}/[A-Za-z0-9_-][A-Za-z0-9_.-]{0,80}", rel)
            )
            if not ok_data:
                raise Fail(
                    "tri.unsafe_path",
                    "App-relative paths must be under data/inbox, data/procedural, data/renders, or data/assets/<id>/",
                )
            target = runtimes.validate_safe_path(app_root / rel)
            if not target.is_relative_to(data_dir):
                raise Fail("tri.unsafe_path", "Path escapes app data directory")
        else:
            ws_raw = ctx.get("workspace_root")
            if not ws_raw:
                raise Fail(
                    "tri.unsafe_path",
                    "Non-data relative_path requires workspace_root context; use data/... or a safe off-C: path",
                )
            ws_root = runtimes.validate_safe_path(ws_raw, require_absolute=True)
            target = runtimes.validate_safe_path(ws_root / rel)
            if not target.is_relative_to(ws_root):
                raise Fail("tri.unsafe_path", "relative_path escapes workspace_root")

        _check_denied_segments(target)
        if target.suffix.lower() not in SUPPORTED_EXTENSIONS:
            raise Fail(
                "tri.invalid",
                f"Unsupported mesh format '{target.suffix.lower()}'. Expected .stl, .obj, .gltf, or .glb",
            )
        size = _assert_regular_no_symlink(target)
        return target, {"kind": "relative_path", "path": rel, "bytes": size}

    # mode == "path"
    raw_path = args["path"]
    if not isinstance(raw_path, str) or not raw_path.strip() or len(raw_path) > 512:
        raise Fail("tri.invalid", "path must be a non-empty bounded string")
    raw_clean = raw_path.strip()
    if "~" in raw_clean or raw_clean.replace("\\", "/").startswith("//") or ":" in re.sub(r"^[A-Za-z]:[/\\]", "", raw_clean):
        raise Fail("tri.unsafe_path", "UNC, stream, drive-relative and tilde paths are prohibited")
    if runtimes._is_c_drive_string(raw_clean):
        raise Fail("tri.unsafe_path", "C: drive paths (/mnt/c, C:\\) are prohibited")

    candidate = Path(raw_clean)
    if not candidate.is_absolute():
        ws_raw = ctx.get("workspace_root")
        base = runtimes.validate_safe_path(ws_raw, require_absolute=True) if ws_raw else app_root
        target = runtimes.validate_safe_path(base / raw_clean)
        if not target.is_relative_to(base):
            raise Fail("tri.unsafe_path", "Relative path escapes base root")
    else:
        target = runtimes.validate_safe_path(raw_clean, require_absolute=True)

    _check_denied_segments(target)
    if target.suffix.lower() not in SUPPORTED_EXTENSIONS:
        raise Fail(
            "tri.invalid",
            f"Unsupported mesh format '{target.suffix.lower()}'. Expected .stl, .obj, .gltf, or .glb",
        )
    size = _assert_regular_no_symlink(target)
    return target, {"kind": "path", "path": str(target), "bytes": size}


def _round_vec3(v: tuple[float, float, float]) -> list[float]:
    return [round(float(v[0]), 6), round(float(v[1]), 6), round(float(v[2]), 6)]


def _finite_vec3(vals: tuple[float, float, float]) -> bool:
    return all(math.isfinite(x) and abs(x) <= 1e15 for x in vals)


def _triangle_topology(
    vertices: list[tuple[float, float, float]],
    triangles: list[tuple[int, int, int]],
) -> tuple[int, int, int, bool]:
    """Compute degenerate faces, boundary edges, and non-manifold edges on welded positions."""
    if not triangles:
        return 0, 0, 0, False
    weld_map: dict[tuple[float, float, float], int] = {}
    vid_remap: list[int] = []
    for x, y, z in vertices:
        key = (round(x, 6), round(y, 6), round(z, 6))
        wid = weld_map.get(key)
        if wid is None:
            wid = len(weld_map)
            weld_map[key] = wid
        vid_remap.append(wid)

    edges: Counter[tuple[int, int]] = Counter()
    degenerate = 0
    for i, j, k in triangles:
        wi, wj, wk = vid_remap[i], vid_remap[j], vid_remap[k]
        if wi == wj or wj == wk or wk == wi:
            degenerate += 1
            continue
        ax, ay, az = vertices[i]
        bx, by, bz = vertices[j]
        cx, cy, cz = vertices[k]
        ux, uy, uz = bx - ax, by - ay, bz - az
        vx, vy, vz = cx - ax, cy - ay, cz - az
        nx = uy * vz - uz * vy
        ny = uz * vx - ux * vz
        nz = ux * vy - uy * vx
        if (nx * nx + ny * ny + nz * nz) <= 1e-24:
            degenerate += 1
        for a, b in ((wi, wj), (wj, wk), (wk, wi)):
            edges[(a, b) if a < b else (b, a)] += 1

    boundary = sum(1 for c in edges.values() if c == 1)
    nonmanifold = sum(1 for c in edges.values() if c > 2)
    watertight = bool(edges) and boundary == 0 and nonmanifold == 0 and degenerate == 0
    return degenerate, boundary, nonmanifold, watertight


def _bounds_from_vertices(
    vertices: list[tuple[float, float, float]]
) -> tuple[list[float], list[float], list[float], float]:
    if not vertices:
        return [0.0, 0.0, 0.0], [0.0, 0.0, 0.0], [0.0, 0.0, 0.0], 0.0
    min_x = min_y = min_z = math.inf
    max_x = max_y = max_z = -math.inf
    for x, y, z in vertices:
        if x < min_x:
            min_x = x
        if x > max_x:
            max_x = x
        if y < min_y:
            min_y = y
        if y > max_y:
            max_y = y
        if z < min_z:
            min_z = z
        if z > max_z:
            max_z = z
    ext = (max_x - min_x, max_y - min_y, max_z - min_z)
    diag = round(math.hypot(ext[0], ext[1], ext[2]), 6)
    return _round_vec3((min_x, min_y, min_z)), _round_vec3((max_x, max_y, max_z)), _round_vec3(ext), diag


def _analyze_stl(path: Path, size: int) -> dict[str, Any]:
    with path.open("rb") as fh:
        header = fh.read(84)

    # The 80-byte binary label is arbitrary, even when it resembles ASCII STL.
    tri_count_hdr = struct.unpack_from("<I", header, 80)[0] if len(header) == 84 else 0
    is_bin = size == 84 + 50 * tri_count_hdr
    if is_bin:
        if tri_count_hdr == 0:
            raise Fail("tri.invalid", "Binary STL contains zero triangles")
        if tri_count_hdr <= MAX_TOPOLOGY_TRIANGLES:
            raw = path.read_bytes()
            lookup: dict[tuple[float, float, float], int] = {}
            vertices: list[tuple[float, float, float]] = []
            triangles: list[tuple[int, int, int]] = []
            for row in struct.iter_unpack("<12f2x", raw[84:]):
                tri_idx = []
                for off in (3, 6, 9):
                    pt = (float(row[off]), float(row[off + 1]), float(row[off + 2]))
                    if not _finite_vec3(pt):
                        raise Fail("tri.invalid", "Non-finite vertex coordinate in binary STL")
                    vid = lookup.get(pt)
                    if vid is None:
                        vid = len(vertices)
                        lookup[pt] = vid
                        vertices.append(pt)
                    tri_idx.append(vid)
                triangles.append((tri_idx[0], tri_idx[1], tri_idx[2]))
            deg, bnd, nm, wt = _triangle_topology(vertices, triangles)
            bmin, bmax, ext, diag = _bounds_from_vertices(vertices)
            return {
                "format": "stl_binary",
                "vertex_count": len(vertices),
                "triangle_count": len(triangles),
                "normal_count": len(triangles),
                "uv_count": 0,
                "mesh_count": 1,
                "material_count": 0,
                "bounds_min": bmin,
                "bounds_max": bmax,
                "extents": ext,
                "diagonal": diag,
                "topology_analyzed": True,
                "degenerate_faces": deg,
                "boundary_edges": bnd,
                "nonmanifold_edges": nm,
                "watertight": wt,
            }
        # Large binary STL fast streaming pass (exact bounds + degenerate count)
        min_x = min_y = min_z = math.inf
        max_x = max_y = max_z = -math.inf
        deg = 0
        with path.open("rb") as fh:
            fh.seek(84)
            chunk_tris = 8192
            while True:
                buf = fh.read(chunk_tris * 50)
                if not buf:
                    break
                for row in struct.iter_unpack("<12f2x", buf):
                    ax, ay, az = row[3], row[4], row[5]
                    bx, by, bz = row[6], row[7], row[8]
                    cx, cy, cz = row[9], row[10], row[11]
                    for x, y, z in ((ax, ay, az), (bx, by, bz), (cx, cy, cz)):
                        if not _finite_vec3((x, y, z)):
                            raise Fail("tri.invalid", "Non-finite vertex coordinate in binary STL")
                        if x < min_x:
                            min_x = x
                        if x > max_x:
                            max_x = x
                        if y < min_y:
                            min_y = y
                        if y > max_y:
                            max_y = y
                        if z < min_z:
                            min_z = z
                        if z > max_z:
                            max_z = z
                    ux, uy, uz = bx - ax, by - ay, bz - az
                    vx, vy, vz = cx - ax, cy - ay, cz - az
                    nx = uy * vz - uz * vy
                    ny = uz * vx - ux * vz
                    nz = ux * vy - uy * vx
                    if (nx * nx + ny * ny + nz * nz) <= 1e-24:
                        deg += 1
        ext = (max_x - min_x, max_y - min_y, max_z - min_z)
        return {
            "format": "stl_binary",
            "vertex_count": tri_count_hdr * 3,
            "triangle_count": tri_count_hdr,
            "normal_count": tri_count_hdr,
            "uv_count": 0,
            "mesh_count": 1,
            "material_count": 0,
            "bounds_min": _round_vec3((min_x, min_y, min_z)),
            "bounds_max": _round_vec3((max_x, max_y, max_z)),
            "extents": _round_vec3(ext),
            "diagonal": round(math.hypot(*ext), 6),
            "topology_analyzed": False,
            "degenerate_faces": deg,
            "boundary_edges": 0,
            "nonmanifold_edges": 0,
            "watertight": False,
        }

    # ASCII STL
    if size > MAX_TEXT_PARSE_BYTES:
        raise Fail("tri.invalid", "ASCII STL exceeds 32 MiB limit")
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise Fail("tri.invalid", "Malformed ASCII STL encoding") from exc

    if "\x00" in text:
        raise Fail("tri.invalid", "Malformed STL header or triangle count")
    in_solid = False
    lookup = {}
    vertices = []
    triangles = []
    normals = 0
    in_facet = False
    facet_pts: list[int] = []
    for line in text.splitlines():
        parts = line.strip().split()
        if not parts:
            continue
        head_tok = parts[0].lower()
        if head_tok == "solid" and not in_solid:
            in_solid = True
        elif head_tok == "endsolid" and in_solid and not in_facet:
            in_solid = False
        elif head_tok == "facet" and in_solid and not in_facet:
            if len(parts) != 5 or parts[1].lower() != "normal":
                raise Fail("tri.invalid", "Malformed ASCII STL facet")
            try:
                if not all(math.isfinite(float(x)) for x in parts[2:]):
                    raise ValueError
            except ValueError as exc:
                raise Fail("tri.invalid", "Invalid ASCII STL normal") from exc
            in_facet = True
            facet_pts = []
            normals += 1
        elif head_tok == "vertex" and len(parts) == 4:
            if not in_facet or len(facet_pts) >= 3:
                raise Fail("tri.invalid", "Unexpected vertex in ASCII STL")
            try:
                pt = (float(parts[1]), float(parts[2]), float(parts[3]))
            except ValueError as exc:
                raise Fail("tri.invalid", "Invalid vertex float in ASCII STL") from exc
            if not _finite_vec3(pt):
                raise Fail("tri.invalid", "Non-finite vertex coordinate in ASCII STL")
            vid = lookup.get(pt)
            if vid is None:
                vid = len(vertices)
                lookup[pt] = vid
                vertices.append(pt)
            facet_pts.append(vid)
        elif head_tok == "endfacet":
            if not in_facet or len(facet_pts) != 3:
                raise Fail("tri.invalid", "Incomplete facet in ASCII STL")
            triangles.append((facet_pts[0], facet_pts[1], facet_pts[2]))
            in_facet = False
            facet_pts = []
            if len(triangles) > MAX_TOPOLOGY_TRIANGLES:
                raise Fail("tri.invalid", f"ASCII STL exceeds {MAX_TOPOLOGY_TRIANGLES} triangle limit")
        elif not (in_facet and [v.lower() for v in parts] in (["outer", "loop"], ["endloop"])):
            raise Fail("tri.invalid", "Malformed ASCII STL structure")
    if in_solid or in_facet or not triangles:
        raise Fail("tri.invalid", "Truncated or empty ASCII STL")

    deg, bnd, nm, wt = _triangle_topology(vertices, triangles)
    bmin, bmax, ext, diag = _bounds_from_vertices(vertices)
    return {
        "format": "stl_ascii",
        "vertex_count": len(vertices),
        "triangle_count": len(triangles),
        "normal_count": normals,
        "uv_count": 0,
        "mesh_count": 1,
        "material_count": 0,
        "bounds_min": bmin,
        "bounds_max": bmax,
        "extents": ext,
        "diagonal": diag,
        "topology_analyzed": True,
        "degenerate_faces": deg,
        "boundary_edges": bnd,
        "nonmanifold_edges": nm,
        "watertight": wt,
    }


def _analyze_obj(path: Path, size: int) -> dict[str, Any]:
    if size > MAX_TEXT_PARSE_BYTES:
        raise Fail("tri.invalid", "OBJ file exceeds 32 MiB analysis limit")
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise Fail("tri.invalid", "Malformed OBJ UTF-8 encoding") from exc

    vertices: list[tuple[float, float, float]] = []
    triangles: list[tuple[int, int, int]] = []
    normal_count = 0
    uv_count = 0
    materials: set[str] = set()
    objects: set[str] = set()

    for line in text.splitlines():
        fields = line.partition("#")[0].split()
        if not fields:
            continue
        kind, vals = fields[0], fields[1:]
        if kind == "v":
            if len(vals) < 3:
                raise Fail("tri.invalid", "OBJ vertex requires 3 coordinates")
            try:
                pt = (float(vals[0]), float(vals[1]), float(vals[2]))
            except ValueError as exc:
                raise Fail("tri.invalid", "Invalid OBJ vertex coordinate") from exc
            if not _finite_vec3(pt):
                raise Fail("tri.invalid", "Non-finite OBJ vertex coordinate")
            vertices.append(pt)
        elif kind == "vn":
            normal_count += 1
        elif kind == "vt":
            uv_count += 1
        elif kind == "usemtl" and vals:
            materials.add(vals[0])
        elif kind == "o" and vals:
            objects.add(vals[0])
        elif kind == "f":
            if not (3 <= len(vals) <= 1024):
                raise Fail("tri.invalid", "Invalid OBJ polygon face")
            poly: list[int] = []
            for tok in vals:
                parts = tok.split("/")
                if len(parts) > 3 or not parts[-1]:
                    raise Fail("tri.invalid", "Malformed OBJ face reference")
                for slot, (value, count) in enumerate(zip(parts, (len(vertices), uv_count, normal_count))):
                    if slot == 1 and not value:
                        continue  # v//vn
                    try:
                        idx = int(value)
                    except ValueError as exc:
                        raise Fail("tri.invalid", "Invalid OBJ face index") from exc
                    if not idx or not -count <= idx <= count:
                        raise Fail("tri.invalid", "Out-of-range OBJ face index")
                    if slot == 0:
                        poly.append(idx - 1 if idx > 0 else count + idx)
            for j, k in zip(poly[1:], poly[2:]):
                triangles.append((poly[0], j, k))

    if not vertices or not triangles:
        raise Fail("tri.invalid", "OBJ contains no valid triangles")

    bmin, bmax, ext, diag = _bounds_from_vertices(vertices)
    if len(triangles) <= MAX_TOPOLOGY_TRIANGLES:
        deg, bnd, nm, wt = _triangle_topology(vertices, triangles)
        topo_ok = True
    else:
        deg = bnd = nm = 0
        wt = False
        topo_ok = False

    return {
        "format": "obj",
        "vertex_count": len(vertices),
        "triangle_count": len(triangles),
        "normal_count": normal_count,
        "uv_count": uv_count,
        "mesh_count": max(1, len(objects)),
        "material_count": len(materials),
        "bounds_min": bmin,
        "bounds_max": bmax,
        "extents": ext,
        "diagonal": diag,
        "topology_analyzed": topo_ok,
        "degenerate_faces": deg,
        "boundary_edges": bnd,
        "nonmanifold_edges": nm,
        "watertight": wt,
    }


def _uint(value: Any) -> int:
    if type(value) is not int or not 0 <= value <= 0xFFFFFFFF:
        raise Fail("tri.invalid", "Expected unsigned glTF integer")
    return value


def _decode_gltf_inline_buffers(doc: dict[str, Any], glb_bin: bytes | None) -> dict[int, bytes]:
    buffers: dict[int, bytes] = {}
    for idx, buf in enumerate(doc.get("buffers", [])):
        length = _uint(buf.get("byteLength"))
        uri = buf.get("uri")
        if uri is None:
            if idx or glb_bin is None or not length <= len(glb_bin) <= length + 3:
                raise Fail("tri.invalid", "Missing or malformed GLB binary buffer")
            buffers[idx] = glb_bin[:length]
        elif not isinstance(uri, str):
            raise Fail("tri.invalid", "Malformed glTF buffer URI")
        elif uri.startswith("data:") and ";base64," in uri:
            try:
                buffers[idx] = base64.b64decode(uri.split(";base64,", 1)[1], validate=True)
            except ValueError as exc:
                raise Fail("tri.invalid", "Invalid glTF base64 buffer") from exc
            if len(buffers[idx]) != length:
                raise Fail("tri.invalid", "Incorrect glTF buffer length")
    return buffers


def _read_gltf_accessor(
    doc: dict[str, Any],
    buffers: dict[int, bytes],
    acc_idx: int,
) -> list[Any] | None:
    acc = doc["accessors"][acc_idx]
    if "bufferView" not in acc or "sparse" in acc:
        return None
    views = doc.get("bufferViews", [])
    bv_idx = _uint(acc["bufferView"])
    if bv_idx >= len(views):
        raise Fail("tri.invalid", "Invalid glTF bufferView reference")
    bv = views[bv_idx]
    buf_idx = _uint(bv.get("buffer"))
    if buf_idx >= len(doc.get("buffers", [])):
        raise Fail("tri.invalid", "Invalid glTF buffer reference")
    cfmt, csize = _GLTF_COMPONENT_FMT[acc["componentType"]]
    comp_cnt = _GLTF_TYPE_COUNTS[acc["type"]]
    count = acc["count"]
    start = _uint(bv.get("byteOffset", 0))
    end = start + _uint(bv.get("byteLength"))
    offset = start + _uint(acc.get("byteOffset", 0))
    elem_size = comp_cnt * csize
    step = _uint(bv.get("byteStride", elem_size))
    if (step < elem_size or offset + (count - 1) * step + elem_size > end
            or end > doc["buffers"][buf_idx]["byteLength"]):
        raise Fail("tri.invalid", "glTF accessor exceeds buffer view")
    raw = buffers.get(buf_idx)
    if raw is None:
        return None
    out: list[Any] = []
    unpack = struct.Struct(f"<{comp_cnt}{cfmt}").unpack_from
    for i in range(count):
        vals = unpack(raw, offset + i * step)
        out.append(vals[0] if comp_cnt == 1 else vals)
    return out


def _analyze_gltf_doc(doc: dict[str, Any], fmt_name: str, glb_bin: bytes | None) -> dict[str, Any]:
    if not isinstance(doc, dict):
        raise Fail("tri.invalid", f"Invalid {fmt_name.upper()} root document")
    asset = doc.get("asset")
    if not isinstance(asset, dict) or asset.get("version") != "2.0":
        raise Fail("tri.invalid", "Expected glTF 2.0 asset")
    for key in ("meshes", "accessors", "buffers", "bufferViews", "materials"):
        items = doc.get(key, [])
        if not isinstance(items, list) or not all(isinstance(x, dict) for x in items):
            raise Fail("tri.invalid", f"Malformed glTF {key}")
    accessors = doc.get("accessors", [])
    meshes = doc.get("meshes", [])
    materials = doc.get("materials", [])

    def acc_count(idx: Any, shape: str) -> int:
        if _uint(idx) >= len(accessors):
            raise Fail("tri.invalid", "Invalid glTF accessor reference")
        acc = accessors[idx]
        component = _uint(acc.get("componentType"))
        allowed = (5121, 5123, 5125) if shape == "SCALAR" else _GLTF_COMPONENT_FMT
        count = _uint(acc.get("count"))
        if not count or acc.get("type") != shape or component not in allowed:
            raise Fail("tri.invalid", "Invalid glTF accessor shape, component or count")
        return count

    total_verts = 0
    total_tris = 0
    total_normals = 0
    total_uvs = 0
    seen_pos_acc: set[int] = set()
    seen_nrm_acc: set[int] = set()
    seen_uv_acc: set[int] = set()

    hdr_min = [math.inf, math.inf, math.inf]
    hdr_max = [-math.inf, -math.inf, -math.inf]
    has_hdr_bounds = False

    prim_entries: list[tuple[int, int | None, int]] = []

    for mesh_def in meshes:
        if not isinstance(mesh_def.get("primitives"), list):
            raise Fail("tri.invalid", "Malformed glTF primitive array")
        for prim in mesh_def["primitives"]:
            if not isinstance(prim, dict) or not isinstance(prim.get("attributes"), dict):
                raise Fail("tri.invalid", "Malformed glTF primitive")
            attrs = prim["attributes"]
            pos_idx = attrs.get("POSITION")
            p_cnt = acc_count(pos_idx, "VEC3")
            if pos_idx not in seen_pos_acc:
                seen_pos_acc.add(pos_idx)
                total_verts += p_cnt
                p_acc = accessors[pos_idx]
                pmin = p_acc.get("min")
                pmax = p_acc.get("max")
                if pmin is not None or pmax is not None:
                    if (not isinstance(pmin, list) or not isinstance(pmax, list)
                            or len(pmin) != 3 or len(pmax) != 3
                            or not all(type(v) in (int, float) and abs(v) <= 1e15 for v in pmin + pmax)
                            or any(lo > hi for lo, hi in zip(pmin, pmax))):
                        raise Fail("tri.invalid", "Invalid glTF position bounds")
                    has_hdr_bounds = True
                    for axis in range(3):
                        hdr_min[axis] = min(hdr_min[axis], float(pmin[axis]))
                        hdr_max[axis] = max(hdr_max[axis], float(pmax[axis]))

            nrm_idx = attrs.get("NORMAL")
            if "NORMAL" in attrs:
                if acc_count(nrm_idx, "VEC3") != p_cnt:
                    raise Fail("tri.invalid", "Mismatched glTF normal count")
                if nrm_idx not in seen_nrm_acc:
                    seen_nrm_acc.add(nrm_idx)
                    total_normals += p_cnt

            uv_idx = attrs.get("TEXCOORD_0")
            if "TEXCOORD_0" in attrs:
                if acc_count(uv_idx, "VEC2") != p_cnt:
                    raise Fail("tri.invalid", "Mismatched glTF UV count")
                if uv_idx not in seen_uv_acc:
                    seen_uv_acc.add(uv_idx)
                    total_uvs += p_cnt

            mode = _uint(prim.get("mode", 4))
            if mode < 4:
                continue
            idx_acc = prim.get("indices")
            elem_cnt = acc_count(idx_acc, "SCALAR") if "indices" in prim else p_cnt
            if mode > 6 or elem_cnt < 3 or (mode == 4 and elem_cnt % 3):
                raise Fail("tri.invalid", "Malformed glTF triangle primitive")
            tris = elem_cnt // 3 if mode == 4 else elem_cnt - 2
            total_tris += tris
            prim_entries.append((pos_idx, idx_acc, mode))

    if not total_tris:
        raise Fail("tri.invalid", f"{fmt_name.upper()} contains no triangles")

    # Attempt inline buffer decode for exact topology + bounds when bounded
    buffers = _decode_gltf_inline_buffers(doc, glb_bin)
    all_verts: list[tuple[float, float, float]] = []
    all_tris: list[tuple[int, int, int]] = []
    decoded_ok = bool(buffers) and total_tris <= MAX_TOPOLOGY_TRIANGLES and total_verts <= 3 * MAX_TOPOLOGY_TRIANGLES

    if decoded_ok:
        pos_cache: dict[int, tuple[int, int]] = {}
        for pos_idx, idx_acc, mode in prim_entries:
            if pos_idx in pos_cache:
                base, p_len = pos_cache[pos_idx]
            else:
                pts = _read_gltf_accessor(doc, buffers, pos_idx)
                if pts is None:
                    decoded_ok = False
                    break
                base = len(all_verts)
                for p in pts:
                    pt = (float(p[0]), float(p[1]), float(p[2]))
                    if not _finite_vec3(pt):
                        raise Fail("tri.invalid", "Invalid glTF vertex coordinate")
                    all_verts.append(pt)
                p_len = len(pts)
                pos_cache[pos_idx] = (base, p_len)

            if idx_acc is not None:
                idxs = _read_gltf_accessor(doc, buffers, idx_acc)
                if idxs is None:
                    decoded_ok = False
                    break
                seq = [int(i) for i in idxs]
            else:
                seq = list(range(p_len))

            if any(i < 0 or i >= p_len for i in seq):
                raise Fail("tri.invalid", "Out-of-range glTF vertex index")

            if mode == 4:
                for t in range(0, len(seq) - 2, 3):
                    all_tris.append((base + seq[t], base + seq[t + 1], base + seq[t + 2]))
            elif mode == 5:
                for t in range(len(seq) - 2):
                    if t % 2 == 0:
                        all_tris.append((base + seq[t], base + seq[t + 1], base + seq[t + 2]))
                    else:
                        all_tris.append((base + seq[t + 1], base + seq[t], base + seq[t + 2]))
            elif mode == 6:
                for t in range(1, len(seq) - 1):
                    all_tris.append((base + seq[0], base + seq[t], base + seq[t + 1]))

    if decoded_ok and all_verts and all_tris:
        deg, bnd, nm, wt = _triangle_topology(all_verts, all_tris)
        bmin, bmax, ext, diag = _bounds_from_vertices(all_verts)
        topo_analyzed = True
    else:
        deg = bnd = nm = 0
        wt = False
        topo_analyzed = False
        if has_hdr_bounds:
            ext_t = (hdr_max[0] - hdr_min[0], hdr_max[1] - hdr_min[1], hdr_max[2] - hdr_min[2])
            bmin = _round_vec3((hdr_min[0], hdr_min[1], hdr_min[2]))
            bmax = _round_vec3((hdr_max[0], hdr_max[1], hdr_max[2]))
            ext = _round_vec3(ext_t)
            diag = round(math.hypot(*ext_t), 6)
        else:
            bmin = [0.0, 0.0, 0.0]
            bmax = [0.0, 0.0, 0.0]
            ext = [0.0, 0.0, 0.0]
            diag = 0.0

    return {
        "format": fmt_name,
        "vertex_count": total_verts,
        "triangle_count": total_tris,
        "normal_count": total_normals,
        "uv_count": total_uvs,
        "mesh_count": len(meshes),
        "material_count": len(materials) if isinstance(materials, list) else 0,
        "bounds_min": bmin,
        "bounds_max": bmax,
        "extents": ext,
        "diagonal": diag,
        "topology_analyzed": topo_analyzed,
        "degenerate_faces": deg,
        "boundary_edges": bnd,
        "nonmanifold_edges": nm,
        "watertight": wt,
    }


def _analyze_glb(path: Path, size: int) -> dict[str, Any]:
    with path.open("rb") as fh:
        hdr = fh.read(20)
        if len(hdr) < 20:
            raise Fail("tri.invalid", "Truncated GLB header")
        magic, version, total_len, json_len, json_type = struct.unpack("<4sIIII", hdr)
        if magic != b"glTF" or version != 2 or json_type != 0x4E4F534A:
            raise Fail("tri.invalid", "Invalid GLB 2.0 header or missing JSON chunk")
        if total_len != size or json_len % 4 or json_len == 0 or 20 + json_len > size or json_len > MAX_TEXT_PARSE_BYTES:
            raise Fail("tri.invalid", "Malformed GLB chunk length")
        json_raw = fh.read(json_len)
        glb_bin: bytes | None = None
        while fh.tell() < size:
            chunk = fh.read(8)
            if len(chunk) != 8:
                raise Fail("tri.invalid", "Truncated GLB chunk header")
            length, kind = struct.unpack("<II", chunk)
            if length % 4 or fh.tell() + length > size or kind == 0x4E4F534A:
                raise Fail("tri.invalid", "Malformed GLB chunk")
            if kind == 0x004E4942:
                if fh.tell() != 28 + json_len:
                    raise Fail("tri.invalid", "Unexpected GLB BIN chunk")
                glb_bin = fh.read(length)
            else:
                fh.seek(length, os.SEEK_CUR)
    try:
        doc = json.loads(
            json_raw.decode("utf-8"),
            parse_constant=lambda bad: (_ for _ in ()).throw(ValueError(f"Non-finite JSON: {bad}")),
        )
    except (ValueError, RecursionError) as exc:
        raise Fail("tri.invalid", f"Malformed GLB JSON chunk: {exc}") from exc
    return _analyze_gltf_doc(doc, "glb", glb_bin)


def _analyze_gltf(path: Path, size: int) -> dict[str, Any]:
    if size > MAX_TEXT_PARSE_BYTES:
        raise Fail("tri.invalid", "GLTF JSON exceeds 32 MiB analysis limit")
    raw = path.read_bytes()
    try:
        doc = json.loads(
            raw.decode("utf-8-sig"),
            parse_constant=lambda bad: (_ for _ in ()).throw(ValueError(f"Non-finite JSON: {bad}")),
        )
    except (ValueError, RecursionError) as exc:
        raise Fail("tri.invalid", f"Malformed GLTF JSON: {exc}") from exc
    return _analyze_gltf_doc(doc, "gltf", None)


def _evaluate_budgets(
    tri_count: int,
    normal_count: int,
    uv_count: int,
    deg: int,
    nm: int,
    bnd: int,
    topo_analyzed: bool,
    fmt_name: str,
) -> tuple[list[dict[str, Any]], str, list[dict[str, Any]], list[str]]:
    verdicts: list[dict[str, Any]] = []
    recommended_tier = "exceeds_hero_prop"
    for tier, label, max_tris in ENGINE_BUDGETS:
        within = tri_count <= max_tris
        util = round((tri_count / max_tris) * 100.0, 2)
        over_by = max(0, tri_count - max_tris)
        red_pct = 0.0 if within or tri_count <= 0 else round((1.0 - (max_tris / tri_count)) * 100.0, 1)
        if not within:
            status = "over_budget"
        elif util > 85.0:
            status = "warn"
        else:
            status = "pass"
        verdicts.append(
            {
                "tier": tier,
                "label": label,
                "max_triangles": max_tris,
                "within_budget": within,
                "status": status,
                "utilization_pct": util,
                "over_by_triangles": over_by,
                "reduction_pct_needed": red_pct,
            }
        )
        if within and recommended_tier == "exceeds_hero_prop":
            recommended_tier = tier

    # Concrete LOD chain targets
    lod0 = min(tri_count, 200_000) if tri_count > 0 else 0
    lod1 = min(max(500, int(round(tri_count * 0.45))), 80_000, lod0) if tri_count > 1000 else max(1, int(round(tri_count * 0.5)))
    lod2 = min(max(250, int(round(tri_count * 0.18))), 15_000, lod1) if tri_count > 500 else max(1, int(round(tri_count * 0.25)))
    lod_targets = [
        {
            "level": "LOD0",
            "target_triangles": lod0,
            "reduction_pct": 0.0 if tri_count <= 0 else round(max(0.0, (1.0 - lod0 / tri_count) * 100.0), 1),
            "use_case": "Hero closeup / cinematic turntable",
        },
        {
            "level": "LOD1",
            "target_triangles": lod1,
            "reduction_pct": 0.0 if tri_count <= 0 else round(max(0.0, (1.0 - lod1 / tri_count) * 100.0), 1),
            "use_case": "Desktop WebGPU / mid-distance gameplay",
        },
        {
            "level": "LOD2",
            "target_triangles": lod2,
            "reduction_pct": 0.0 if tri_count <= 0 else round(max(0.0, (1.0 - lod2 / tri_count) * 100.0), 1),
            "use_case": "Mobile Web / instanced crowd & distant props",
        },
    ]

    advice: list[str] = []
    if tri_count > 200_000:
        pct_hero = round((1.0 - 200_000 / tri_count) * 100.0, 1)
        pct_desk = round((1.0 - 80_000 / tri_count) * 100.0, 1)
        pct_mob = round((1.0 - 15_000 / tri_count) * 100.0, 1)
        advice.append(
            f"Exceeds Hero Prop ceiling (200k tris): decimate by >= {pct_hero}% for Hero LOD0, "
            f"{pct_desk}% for Desktop WebGPU (<=80k), and {pct_mob}% for Mobile Web (<=15k); bake high-poly detail into tangent-space normal maps."
        )
    elif tri_count > 80_000:
        pct_desk = round((1.0 - 80_000 / tri_count) * 100.0, 1)
        pct_mob = round((1.0 - 15_000 / tri_count) * 100.0, 1)
        advice.append(
            f"Fits Hero Prop (<=200k) but exceeds Desktop WebGPU (80k): generate LOD1 via ~{pct_desk}% quadric decimation "
            f"and a Mobile LOD2 via ~{pct_mob}% reduction (<=15k tris)."
        )
    elif tri_count > 15_000:
        pct_mob = round((1.0 - 15_000 / tri_count) * 100.0, 1)
        advice.append(
            f"Fits Desktop WebGPU (<=80k) & Hero Prop; for Mobile Web (<=15k) add a {pct_mob}% reduced LOD1/LOD2 with silhouette-preserving decimation."
        )
    else:
        advice.append(
            f"Passes all three engine budgets ({tri_count:,} tris <= 15k Mobile Web ceiling); optionally add a 50% LOD1 (~{lod1:,} tris) for batched instancing."
        )

    if deg > 0:
        advice.append(
            f"Remove {deg:,} degenerate (zero-area) triangle(s) before baking normals or decimating (run mesh_repair or weld duplicate vertices)."
        )
    if nm > 0:
        advice.append(
            f"Repair {nm:,} non-manifold edge(s) shared by >2 faces to avoid skinning, shadow-volume, and quadric-decimation artifacts."
        )
    if topo_analyzed and bnd > 0:
        advice.append(
            f"Detected {bnd:,} open boundary edge(s); confirm intentional open shell or cap holes for watertight physics/printing."
        )
    if not topo_analyzed:
        if fmt_name in ("gltf", "glb"):
            advice.append("Header-only analysis. Topology requires supported inline geometry within the analysis limits.")
        else:
            advice.append(f"Mesh exceeds {MAX_TOPOLOGY_TRIANGLES:,} triangles. Decimate before checking manifold topology.")
    if uv_count == 0:
        advice.append(
            "No UV coordinates (TEXCOORD_0) detected; unwrap UVs before PBR texture baking or engine lightmapping."
        )
    if normal_count == 0:
        advice.append(
            "No vertex normals detected; compute split-crease smooth normals (~40-45 deg) before GLB export."
        )

    return verdicts, recommended_tier, lod_targets, advice


def mesh_budget_analyze(args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    """Analyze STL, OBJ, GLTF, or GLB geometry counts, AABB, topology hints, and engine budgets."""
    target, src_info = _resolve_input(args, ctx)
    ext = target.suffix.lower()
    size = src_info["bytes"]

    if ext == ".stl":
        parsed = _analyze_stl(target, size)
    elif ext == ".obj":
        parsed = _analyze_obj(target, size)
    elif ext == ".glb":
        parsed = _analyze_glb(target, size)
    elif ext == ".gltf":
        parsed = _analyze_gltf(target, size)
    else:
        raise Fail("tri.invalid", f"Unsupported mesh extension: {ext}")

    src_out = dict(src_info, format=parsed["format"])
    verdicts, recommended_tier, lod_targets, lod_advice = _evaluate_budgets(
        tri_count=parsed["triangle_count"],
        normal_count=parsed["normal_count"],
        uv_count=parsed["uv_count"],
        deg=parsed["degenerate_faces"],
        nm=parsed["nonmanifold_edges"],
        bnd=parsed["boundary_edges"],
        topo_analyzed=parsed["topology_analyzed"],
        fmt_name=parsed["format"],
    )

    return {
        "source": src_out,
        "vertex_count": parsed["vertex_count"],
        "triangle_count": parsed["triangle_count"],
        "normal_count": parsed["normal_count"],
        "uv_count": parsed["uv_count"],
        "has_normals": parsed["normal_count"] > 0,
        "has_uvs": parsed["uv_count"] > 0,
        "mesh_count": parsed["mesh_count"],
        "material_count": parsed["material_count"],
        "bounds_min": parsed["bounds_min"],
        "bounds_max": parsed["bounds_max"],
        "extents": parsed["extents"],
        "diagonal": parsed["diagonal"],
        "topology_analyzed": parsed["topology_analyzed"],
        "degenerate_faces": parsed["degenerate_faces"],
        "boundary_edges": parsed["boundary_edges"],
        "nonmanifold_edges": parsed["nonmanifold_edges"],
        "watertight": parsed["watertight"],
        "recommended_tier": recommended_tier,
        "budgets": verdicts,
        "lod_targets": lod_targets,
        "lod_advice": lod_advice,
    }
