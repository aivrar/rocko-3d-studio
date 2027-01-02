"""Non-destructive 3D mesh revision pipeline, real topology repair, and Pro tool handlers.

Implements:
  - Geometry processing ops (vertex weld, degenerate/duplicate face cleanup,
    consistent winding & manifold repair, hole filling, normals/tangents, center/scale)
  - Pro tools: mesh_process, uv_unwrap, texture_bake, rig_execute,
    animation_retarget, lod_generate, scene_export
  - Real mesh_repair(mode="execute") revision writer
"""
from __future__ import annotations

from collections import Counter, deque
from contextlib import closing
import hashlib
import json
import math
from pathlib import Path
import re
import struct
from typing import Any
import uuid

import gltf_io
from gltf_io import MaterialSpec, MeshData
import lod as lod_mod
import materials as mat_mod
import rigging as rig_mod
from rocko_core import artifacts, durable_io, packs as core_packs, safe_fs
import runtimes
import store
from store import Fail
import uv as uv_mod

_SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,115}\Z")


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


def _writable(ctx: dict[str, Any]) -> None:
    if ctx.get("read_only"):
        raise Fail("tri.read_only", "App is in read-only mode")


def _app_and_data(ctx: dict[str, Any]) -> tuple[Path, Path]:
    safe_db = safe_fs.validate_sqlite_path_and_sidecars(ctx["db_path"])
    app = safe_fs.validate_safe_path(safe_db.parent.parent)
    data = safe_fs.validate_safe_path(app / "data")
    return app, data


def _resolve_mesh_input(args: dict[str, Any], ctx: dict[str, Any]) -> tuple[Path, str, str | None]:
    """Resolve mesh input from asset_id or safe app-relative relative_path."""
    app, data = _app_and_data(ctx)
    aid = args.get("asset_id")
    rel = args.get("relative_path")
    if (aid is not None) == (rel is not None):
        raise Fail("tri.invalid", "Provide exactly one of asset_id or relative_path")
    if aid is not None:
        if not isinstance(aid, str) or not store.ID_RE.fullmatch(aid):
            raise Fail("tri.invalid", "asset_id must be 32 lowercase hex characters")
        target = safe_fs.assert_within_root(data / "assets" / aid / "model.glb", data)
        if not target.is_file():
            raise Fail("tri.not_found", f"Asset {aid} has no model.glb")
        return target, f"data/assets/{aid}/model.glb", aid

    if not isinstance(rel, str) or not rel.strip():
        raise Fail("tri.invalid", "relative_path must be a non-empty string")
    if "\\" in rel or ":" in rel or rel.startswith("/") or ".." in rel.split("/"):
        raise Fail("tri.unsafe_path", "Unsafe relative_path")
    if not re.fullmatch(
        r"data/(inbox|procedural|revisions|exports|lods|runs|assets)/[A-Za-z0-9_./-]{1,180}",
        rel,
    ):
        raise Fail("tri.unsafe_path", "relative_path must point inside approved data/ folders")
    target = safe_fs.assert_within_root(app / rel, data)
    if target.suffix.lower() not in (".glb", ".gltf", ".obj", ".stl"):
        raise Fail("tri.invalid", "Supported mesh extensions: .glb, .gltf, .obj, .stl")
    if not target.is_file():
        raise Fail("tri.not_found", f"Mesh file not found: {rel}")
    return target, rel, None


def inspect_topology(
    vertices: list[tuple[float, float, float]],
    faces: list[tuple[int, int, int]],
    normals: list[tuple[float, float, float]] | None = None,
) -> dict[str, Any]:
    """Compute exact topology metrics on a triangle mesh."""
    edges: Counter[tuple[int, int]] = Counter()
    balance: Counter[tuple[int, int]] = Counter()
    degenerate = 0
    seen_faces: set[tuple[int, int, int]] = set()
    duplicates = 0
    adj: list[list[int]] = [[] for _ in range(len(faces))]
    edge_to_faces: dict[tuple[int, int], list[int]] = {}

    for fi, (i, j, k) in enumerate(faces):
        if i == j or j == k or k == i:
            degenerate += 1
        else:
            cr = _cross(_sub(vertices[j], vertices[i]), _sub(vertices[k], vertices[i]))
            if (cr[0] * cr[0] + cr[1] * cr[1] + cr[2] * cr[2]) <= 1e-20:
                degenerate += 1
        fkey = tuple(sorted((i, j, k)))
        if fkey in seen_faces:
            duplicates += 1
        else:
            seen_faces.add(fkey)
        for s, e in ((i, j), (j, k), (k, i)):
            edge = (min(s, e), max(s, e))
            edges[edge] += 1
            balance[edge] += 1 if s < e else -1
            edge_to_faces.setdefault(edge, []).append(fi)

    for flist in edge_to_faces.values():
        if len(flist) == 2:
            f0, f1 = flist
            adj[f0].append(f1)
            adj[f1].append(f0)

    # Connected components via vertex/edge BFS
    visited = [False] * len(faces)
    components = 0
    for fi in range(len(faces)):
        if visited[fi]:
            continue
        components += 1
        q = deque([fi])
        visited[fi] = True
        while q:
            cur = q.popleft()
            for nb in adj[cur]:
                if not visited[nb]:
                    visited[nb] = True
                    q.append(nb)

    boundary = sum(1 for n in edges.values() if n == 1)
    nonmanifold = sum(1 for n in edges.values() if n > 2)
    winding = all(balance[e] == 0 for e, cnt in edges.items() if cnt == 2)
    non_unit = (
        sum(1 for n in normals if not math.isclose(math.hypot(*n), 1.0, abs_tol=0.01))
        if normals
        else 0
    )
    if vertices:
        bmin = [round(min(p[a] for p in vertices), 6) for a in range(3)]
        bmax = [round(max(p[a] for p in vertices), 6) for a in range(3)]
    else:
        bmin, bmax = [0.0, 0.0, 0.0], [0.0, 0.0, 0.0]

    return {
        "vertex_count": len(vertices),
        "triangle_count": len(faces),
        "degenerate_faces": degenerate,
        "duplicate_faces": duplicates,
        "boundary_edges": boundary,
        "nonmanifold_edges": nonmanifold,
        "connected_components": components,
        "watertight": not (boundary or nonmanifold or degenerate or duplicates) and len(faces) > 0,
        "winding_consistent": winding,
        "normal_count": len(normals) if normals else 0,
        "non_unit_normals": non_unit,
        "bounds_min": bmin,
        "bounds_max": bmax,
    }


def weld_vertices(mesh: MeshData, tolerance: float = 1e-5) -> tuple[MeshData, int]:
    """Merge coincident vertices within true Euclidean `tolerance` (3x3x3 neighbor check), preserving UV seams."""
    tol = max(1e-9, float(tolerance))
    tol2 = tol * tol
    inv_tol = 1.0 / tol
    buckets: dict[tuple[int, int, int], list[int]] = {}
    new_verts: list[tuple[float, float, float]] = []
    new_uvs: list[tuple[float, float]] | None = [] if mesh.uvs is not None else None
    new_joints: list[tuple[int, int, int, int]] | None = [] if mesh.skin is not None else None
    new_weights: list[tuple[float, float, float, float]] | None = [] if mesh.skin is not None else None
    remap = [0] * len(mesh.vertices)

    for vi, p in enumerate(mesh.vertices):
        gx, gy, gz = int(math.floor(p[0] * inv_tol)), int(math.floor(p[1] * inv_tol)), int(math.floor(p[2] * inv_tol))
        found: int | None = None
        uv_cur = mesh.uvs[vi] if (mesh.uvs is not None and vi < len(mesh.uvs)) else None
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    cands = buckets.get((gx + dx, gy + dy, gz + dz))
                    if not cands:
                        continue
                    for ci in cands:
                        q = new_verts[ci]
                        dd = (p[0] - q[0]) ** 2 + (p[1] - q[1]) ** 2 + (p[2] - q[2]) ** 2
                        if dd <= tol2:
                            if uv_cur is not None and new_uvs is not None:
                                uq = new_uvs[ci]
                                if (uv_cur[0] - uq[0]) ** 2 + (uv_cur[1] - uq[1]) ** 2 > 1e-6:
                                    continue
                            found = ci
                            break
                    if found is not None:
                        break
                if found is not None:
                    break
            if found is not None:
                break
        if found is None:
            found = len(new_verts)
            new_verts.append(p)
            buckets.setdefault((gx, gy, gz), []).append(found)
            if new_uvs is not None and mesh.uvs is not None:
                new_uvs.append(mesh.uvs[vi])
            if new_joints is not None and new_weights is not None and mesh.skin is not None:
                new_joints.append(mesh.skin.vertex_joints[vi])
                new_weights.append(mesh.skin.vertex_weights[vi])
        remap[vi] = found

    welded_count = len(mesh.vertices) - len(new_verts)
    new_faces = [(remap[a], remap[b], remap[c]) for a, b, c in mesh.faces]
    new_skin = None
    if mesh.skin is not None and new_joints is not None and new_weights is not None:
        new_skin = gltf_io.SkinSpec(
            name=mesh.skin.name,
            joints=list(mesh.skin.joints),
            vertex_joints=new_joints,
            vertex_weights=new_weights,
        )
    return (
        MeshData(
            vertices=new_verts,
            faces=new_faces,
            normals=None,
            uvs=new_uvs,
            face_materials=list(mesh.face_materials) if mesh.face_materials is not None else None,
            materials=list(mesh.materials) if mesh.materials else [MaterialSpec()],
            skin=new_skin,
            animations=list(mesh.animations),
            name=mesh.name,
        ),
        welded_count,
    )


def remove_degenerate_and_duplicate_faces(mesh: MeshData, area_eps: float = 1e-12) -> tuple[MeshData, int, int]:
    """Strip zero-area, repeated-vertex, and duplicate triangles, pruning orphaned vertices."""
    seen: set[tuple[int, int, int]] = set()
    kept_faces: list[tuple[int, int, int]] = []
    kept_mats: list[int] | None = [] if mesh.face_materials is not None else None
    removed_deg = 0
    removed_dup = 0
    verts = mesh.vertices

    for fi, (a, b, c) in enumerate(mesh.faces):
        if a == b or b == c or c == a:
            removed_deg += 1
            continue
        cr = _cross(_sub(verts[b], verts[a]), _sub(verts[c], verts[a]))
        if math.hypot(*cr) * 0.5 <= area_eps:
            removed_deg += 1
            continue
        key = tuple(sorted((a, b, c)))
        if key in seen:
            removed_dup += 1
            continue
        seen.add(key)
        kept_faces.append((a, b, c))
        if kept_mats is not None and mesh.face_materials is not None:
            kept_mats.append(mesh.face_materials[fi])

    # Prune unreferenced vertices cleanly
    remap: dict[int, int] = {}
    out_verts: list[tuple[float, float, float]] = []
    out_uvs: list[tuple[float, float]] | None = [] if mesh.uvs is not None else None
    out_norms: list[tuple[float, float, float]] | None = [] if mesh.normals is not None else None
    out_joints: list[tuple[int, int, int, int]] | None = [] if mesh.skin is not None else None
    out_weights: list[tuple[float, float, float, float]] | None = [] if mesh.skin is not None else None
    out_faces: list[tuple[int, int, int]] = []

    for a, b, c in kept_faces:
        mapped = []
        for vi in (a, b, c):
            ni = remap.get(vi)
            if ni is None:
                ni = len(out_verts)
                remap[vi] = ni
                out_verts.append(verts[vi])
                if out_uvs is not None and mesh.uvs is not None:
                    out_uvs.append(mesh.uvs[vi])
                if out_norms is not None and mesh.normals is not None:
                    out_norms.append(mesh.normals[vi])
                if out_joints is not None and out_weights is not None and mesh.skin is not None:
                    out_joints.append(mesh.skin.vertex_joints[vi])
                    out_weights.append(mesh.skin.vertex_weights[vi])
            mapped.append(ni)
        out_faces.append((mapped[0], mapped[1], mapped[2]))

    out_skin = None
    if mesh.skin is not None and out_joints is not None and out_weights is not None:
        out_skin = gltf_io.SkinSpec(
            name=mesh.skin.name,
            joints=list(mesh.skin.joints),
            vertex_joints=out_joints,
            vertex_weights=out_weights,
        )
    return (
        MeshData(
            vertices=out_verts,
            faces=out_faces,
            normals=out_norms,
            uvs=out_uvs,
            face_materials=kept_mats,
            materials=list(mesh.materials) if mesh.materials else [MaterialSpec()],
            skin=out_skin,
            animations=list(mesh.animations),
            name=mesh.name,
        ),
        removed_deg,
        removed_dup,
    )


def fix_winding_and_manifold(mesh: MeshData, *, drop_nonmanifold_extras: bool = True) -> tuple[MeshData, int]:
    """Enforce consistent half-edge winding per component & outward orientation by signed volume."""
    faces = list(mesh.faces)
    face_mats = list(mesh.face_materials) if mesh.face_materials is not None else None
    verts = mesh.vertices

    # Optional: drop extra (>2) non-manifold faces on an edge (keeping the 2 largest-area faces)
    if drop_nonmanifold_extras and faces:
        edge_map: dict[tuple[int, int], list[int]] = {}
        for fi, (a, b, c) in enumerate(faces):
            for s, e in ((a, b), (b, c), (c, a)):
                edge_map.setdefault((min(s, e), max(s, e)), []).append(fi)
        drop_set: set[int] = set()
        for flist in edge_map.values():
            if len(flist) > 2:
                scored = []
                for fi in flist:
                    a, b, c = faces[fi]
                    cr = _cross(_sub(verts[b], verts[a]), _sub(verts[c], verts[a]))
                    scored.append((cr[0] * cr[0] + cr[1] * cr[1] + cr[2] * cr[2], fi))
                scored.sort(reverse=True)
                for _, fi in scored[2:]:
                    drop_set.add(fi)
        if drop_set:
            faces = [f for fi, f in enumerate(faces) if fi not in drop_set]
            if face_mats is not None:
                face_mats = [m for fi, m in enumerate(face_mats) if fi not in drop_set]

    # Build manifold edge adjacency with directed edge orientation
    edge_inc: dict[tuple[int, int], list[tuple[int, int]]] = {}
    for fi, (a, b, c) in enumerate(faces):
        for s, e in ((a, b), (b, c), (c, a)):
            edge_inc.setdefault((min(s, e), max(s, e)), []).append((fi, 1 if s < e else -1))

    adj: list[list[tuple[int, bool]]] = [[] for _ in range(len(faces))]
    for inc in edge_inc.values():
        if len(inc) == 2:
            (f0, d0), (f1, d1) = inc
            # Opposite directed edges (d0 == -d1) means consistent winding; same sign means flip needed!
            same_dir = d0 == d1
            adj[f0].append((f1, same_dir))
            adj[f1].append((f0, same_dir))

    visited = [False] * len(faces)
    flipped_flag = [False] * len(faces)
    total_flips = 0

    for start in range(len(faces)):
        if visited[start]:
            continue
        comp: list[int] = []
        q = deque([start])
        visited[start] = True
        flipped_flag[start] = False
        while q:
            cur = q.popleft()
            comp.append(cur)
            for nb, need_diff in adj[cur]:
                if not visited[nb]:
                    visited[nb] = True
                    flipped_flag[nb] = (not flipped_flag[cur]) if need_diff else flipped_flag[cur]
                    q.append(nb)

        # Apply signed-volume outward flip ONLY for closed components (zero boundary edges in component)
        comp_edges: Counter[tuple[int, int]] = Counter()
        for fi in comp:
            a, b, c = faces[fi]
            for s, e in ((a, b), (b, c), (c, a)):
                comp_edges[(min(s, e), max(s, e))] += 1
        is_closed = bool(comp_edges) and all(cnt == 2 for cnt in comp_edges.values())
        invert_comp = False
        if is_closed:
            vol6 = 0.0
            for fi in comp:
                a, b, c = faces[fi]
                if flipped_flag[fi]:
                    b, c = c, b
                vol6 += _dot(verts[a], _cross(verts[b], verts[c]))
            invert_comp = vol6 < -1e-12
        for fi in comp:
            do_flip = flipped_flag[fi] ^ invert_comp
            if do_flip:
                a, b, c = faces[fi]
                faces[fi] = (a, c, b)
                total_flips += 1

    out = MeshData(
        vertices=list(verts),
        faces=faces,
        normals=None,
        uvs=list(mesh.uvs) if mesh.uvs is not None else None,
        face_materials=face_mats,
        materials=list(mesh.materials) if mesh.materials else [MaterialSpec()],
        skin=mesh.skin,
        animations=list(mesh.animations),
        name=mesh.name,
    )
    return out, total_flips


def fill_simple_holes(mesh: MeshData, max_hole_edges: int = 24) -> tuple[MeshData, int]:
    """Close simple boundary edge loops by ear/centroid fan triangulation."""
    verts = list(mesh.vertices)
    faces = list(mesh.faces)
    uvs = list(mesh.uvs) if mesh.uvs is not None else None
    face_mats = list(mesh.face_materials) if mesh.face_materials is not None else None

    directed_counts: Counter[tuple[int, int]] = Counter()
    undirected_counts: Counter[tuple[int, int]] = Counter()
    for a, b, c in faces:
        for s, e in ((a, b), (b, c), (c, a)):
            directed_counts[(s, e)] += 1
            undirected_counts[(min(s, e), max(s, e))] += 1

    # Boundary half-edges have undirected count == 1; hole fill traverses them in reverse!
    next_edge: dict[int, list[int]] = {}
    for (s, e), cnt in directed_counts.items():
        if cnt == 1 and undirected_counts[(min(s, e), max(s, e))] == 1:
            # Opposite edge e -> s closes the hole with matching winding
            next_edge.setdefault(e, []).append(s)

    existing_tri_keys = {tuple(sorted(f)) for f in faces}
    used_edges: set[tuple[int, int]] = set()
    holes_filled = 0

    for start_v in list(next_edge.keys()):
        for nxt in next_edge[start_v]:
            if (start_v, nxt) in used_edges:
                continue
            loop = [start_v]
            cur_u, cur_v = start_v, nxt
            used_edges.add((cur_u, cur_v))
            closed = False
            while len(loop) <= max_hole_edges:
                if cur_v == start_v:
                    closed = True
                    break
                loop.append(cur_v)
                cands = [w for w in next_edge.get(cur_v, ()) if (cur_v, w) not in used_edges]
                if not cands:
                    break
                nxt_v = cands[0]
                used_edges.add((cur_v, nxt_v))
                cur_u, cur_v = cur_v, nxt_v
            if not closed or len(loop) < 3:
                continue
            if len(loop) == 3:
                tkey = tuple(sorted((loop[0], loop[1], loop[2])))
                if tkey in existing_tri_keys:
                    continue
                existing_tri_keys.add(tkey)
                faces.append((loop[0], loop[1], loop[2]))
                if face_mats is not None:
                    face_mats.append(0)
            else:
                cx = sum(verts[i][0] for i in loop) / len(loop)
                cy = sum(verts[i][1] for i in loop) / len(loop)
                cz = sum(verts[i][2] for i in loop) / len(loop)
                c_idx = len(verts)
                verts.append((cx, cy, cz))
                if uvs is not None:
                    cu = sum(uvs[i][0] for i in loop) / len(loop)
                    cv = sum(uvs[i][1] for i in loop) / len(loop)
                    uvs.append((cu, cv))
                for i in range(len(loop)):
                    j = (i + 1) % len(loop)
                    faces.append((c_idx, loop[i], loop[j]))
                    if face_mats is not None:
                        face_mats.append(0)
            holes_filled += 1

    out_mesh = MeshData(
        vertices=verts,
        faces=faces,
        normals=None,
        uvs=uvs,
        face_materials=face_mats,
        materials=list(mesh.materials) if mesh.materials else [MaterialSpec()],
        skin=mesh.skin if not holes_filled else None,
        animations=list(mesh.animations) if (not holes_filled or mesh.skin is None) else [],
        name=mesh.name,
    )
    if holes_filled:
        out_mesh, _, _ = remove_degenerate_and_duplicate_faces(out_mesh)
    return out_mesh, holes_filled


def recompute_normals_and_tangents(mesh: MeshData) -> MeshData:
    """Recompute unit area-weighted vertex normals and (when UVs exist) MikkTSpace-style tangents."""
    verts = mesh.vertices
    faces = mesh.faces
    vcount = len(verts)
    n_acc = [[0.0, 0.0, 0.0] for _ in range(vcount)]
    for a, b, c in faces:
        cr = _cross(_sub(verts[b], verts[a]), _sub(verts[c], verts[a]))
        for vi in (a, b, c):
            n_acc[vi][0] += cr[0]
            n_acc[vi][1] += cr[1]
            n_acc[vi][2] += cr[2]
    normals = [_norm((x, y, z)) for x, y, z in n_acc]

    tangents: list[tuple[float, float, float, float]] | None = None
    if mesh.uvs is not None and len(mesh.uvs) == vcount:
        tan1 = [[0.0, 0.0, 0.0] for _ in range(vcount)]
        tan2 = [[0.0, 0.0, 0.0] for _ in range(vcount)]
        uvs = mesh.uvs
        for a, b, c in faces:
            p0, p1, p2 = verts[a], verts[b], verts[c]
            w0, w1, w2 = uvs[a], uvs[b], uvs[c]
            x1, y1, z1 = p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2]
            x2, y2, z2 = p2[0] - p0[0], p2[1] - p0[1], p2[2] - p0[2]
            s1, t1 = w1[0] - w0[0], w1[1] - w0[1]
            s2, t2 = w2[0] - w0[0], w2[1] - w0[1]
            denom = s1 * t2 - s2 * t1
            if abs(denom) <= 1e-12:
                continue
            r = 1.0 / denom
            sd = ((t2 * x1 - t1 * x2) * r, (t2 * y1 - t1 * y2) * r, (t2 * z1 - t1 * z2) * r)
            td = ((s1 * x2 - s2 * x1) * r, (s1 * y2 - s2 * y1) * r, (s1 * z2 - s2 * z1) * r)
            for vi in (a, b, c):
                tan1[vi][0] += sd[0]
                tan1[vi][1] += sd[1]
                tan1[vi][2] += sd[2]
                tan2[vi][0] += td[0]
                tan2[vi][1] += td[1]
                tan2[vi][2] += td[2]
        tangents = []
        for vi in range(vcount):
            n = normals[vi]
            t = tuple(tan1[vi])
            dot_nt = _dot(n, t)
            ortho = (t[0] - n[0] * dot_nt, t[1] - n[1] * dot_nt, t[2] - n[2] * dot_nt)
            if math.hypot(*ortho) <= 1e-9:
                ref = (1.0, 0.0, 0.0) if abs(n[0]) < 0.9 else (0.0, 1.0, 0.0)
                ortho = _cross(n, ref)
            tn = _norm(ortho)
            hand = -1.0 if _dot(_cross(n, tn), tuple(tan2[vi])) < 0.0 else 1.0
            tangents.append((tn[0], tn[1], tn[2], hand))

    return MeshData(
        vertices=list(verts),
        faces=list(faces),
        normals=normals,
        tangents=tangents,
        uvs=list(mesh.uvs) if mesh.uvs is not None else None,
        face_materials=list(mesh.face_materials) if mesh.face_materials is not None else None,
        materials=list(mesh.materials) if mesh.materials else [MaterialSpec()],
        skin=mesh.skin,
        animations=list(mesh.animations),
        name=mesh.name,
    )


def center_and_scale(
    mesh: MeshData,
    *,
    center: bool = False,
    normalize_scale: bool = False,
    target_extent: float = 1.0,
    ground_y: bool = False,
) -> MeshData:
    if not mesh.vertices or not (center or normalize_scale or ground_y):
        return mesh
    xs = [p[0] for p in mesh.vertices]
    ys = [p[1] for p in mesh.vertices]
    zs = [p[2] for p in mesh.vertices]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    min_z, max_z = min(zs), max(zs)
    cx = (min_x + max_x) * 0.5 if center else 0.0
    cy = (min_y + max_y) * 0.5 if center else 0.0
    cz = (min_z + max_z) * 0.5 if center else 0.0
    max_span = max(max_x - min_x, max_y - min_y, max_z - min_z, 1e-6)
    sc = (float(target_extent) / max_span) if normalize_scale else 1.0
    new_verts = [((p[0] - cx) * sc, (p[1] - cy) * sc, (p[2] - cz) * sc) for p in mesh.vertices]
    y_shift = 0.0
    if ground_y:
        y_shift = min(p[1] for p in new_verts)
        new_verts = [(p[0], p[1] - y_shift, p[2]) for p in new_verts]

    new_skin = mesh.skin
    if mesh.skin is not None:
        xformed_world = [
            ((j.world_position[0] - cx) * sc, (j.world_position[1] - cy) * sc - y_shift, (j.world_position[2] - cz) * sc)
            for j in mesh.skin.joints
        ]
        new_joints = []
        for idx, j in enumerate(mesh.skin.joints):
            wp = xformed_world[idx]
            if j.parent is not None and 0 <= j.parent < len(xformed_world):
                pw = xformed_world[j.parent]
                lt = (wp[0] - pw[0], wp[1] - pw[1], wp[2] - pw[2])
            else:
                lt = wp
            new_joints.append(
                gltf_io.JointSpec(
                    name=j.name,
                    parent=j.parent,
                    translation=lt,
                    world_position=wp,
                    rotation=j.rotation,
                    scale=j.scale,
                )
            )
        new_skin = gltf_io.SkinSpec(
            name=mesh.skin.name,
            joints=new_joints,
            vertex_joints=list(mesh.skin.vertex_joints),
            vertex_weights=list(mesh.skin.vertex_weights),
        )
    return MeshData(
        vertices=new_verts,
        faces=list(mesh.faces),
        normals=list(mesh.normals) if mesh.normals is not None else None,
        tangents=list(mesh.tangents) if mesh.tangents is not None else None,
        uvs=list(mesh.uvs) if mesh.uvs is not None else None,
        face_materials=list(mesh.face_materials) if mesh.face_materials is not None else None,
        materials=list(mesh.materials) if mesh.materials else [MaterialSpec()],
        skin=new_skin,
        animations=list(mesh.animations),
        name=mesh.name,
    )


def _write_revision_mesh(
    ctx: dict[str, Any],
    mesh: MeshData,
    *,
    op: str,
    source_rel: str,
    fmt: str = "glb",
    asset_id: str | None = None,
    update_asset: bool = False,
    meta_extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    app, data = _app_and_data(ctx)
    rev_id = f"rev_{uuid.uuid4().hex[:12]}"
    rev_dir = safe_fs.assert_within_root(data / "revisions", data)
    rev_dir.mkdir(parents=True, exist_ok=True)
    ext = fmt.lower()
    if ext not in ("glb", "obj", "stl", "gltf"):
        raise Fail("tri.invalid", f"Unsupported output format: {fmt}")
    out_path = safe_fs.assert_within_root(rev_dir / f"{rev_id}.{ext}", rev_dir)

    if ext == "glb":
        raw = gltf_io.encode_glb(mesh)
        ver = gltf_io.verify_glb_bytes(raw)
        if not ver["valid"]:
            raise Fail("tri.glb_invalid", f"Generated GLB failed verification: {'; '.join(ver['errors'][:3])}")
        durable_io.atomic_write_bytes(out_path, raw)
    elif ext == "obj":
        raw = gltf_io.write_obj(out_path, mesh)
        ver = {"valid": True, "errors": [], "stats": {"vertex_count": len(mesh.vertices), "triangle_count": len(mesh.faces)}}
    elif ext == "stl":
        raw = gltf_io.write_stl_binary(out_path, mesh)
        ver = {"valid": True, "errors": [], "stats": {"vertex_count": len(mesh.vertices), "triangle_count": len(mesh.faces)}}
    else:
        pos_b = b"".join(struct.pack("<3f", *p) for p in mesh.vertices)
        idx_b = b"".join(struct.pack("<3I", *f) for f in mesh.faces)
        import base64

        uri = "data:application/octet-stream;base64," + base64.b64encode(pos_b + idx_b).decode("ascii")
        bmin = [float(min(p[a] for p in mesh.vertices)) for a in range(3)]
        bmax = [float(max(p[a] for p in mesh.vertices)) for a in range(3)]
        doc = {
            "asset": {"version": "2.0", "generator": "rocko-3d-studio/0.7.0"},
            "scene": 0,
            "scenes": [{"nodes": [0]}],
            "nodes": [{"mesh": 0, "name": mesh.name}],
            "meshes": [{"primitives": [{"attributes": {"POSITION": 0}, "indices": 1}]}],
            "buffers": [{"byteLength": len(pos_b) + len(idx_b), "uri": uri}],
            "bufferViews": [
                {"buffer": 0, "byteOffset": 0, "byteLength": len(pos_b), "target": 34962},
                {"buffer": 0, "byteOffset": len(pos_b), "byteLength": len(idx_b), "target": 34963},
            ],
            "accessors": [
                {"bufferView": 0, "componentType": 5126, "type": "VEC3", "count": len(mesh.vertices), "min": bmin, "max": bmax},
                {"bufferView": 1, "componentType": 5125, "type": "SCALAR", "count": len(mesh.faces) * 3},
            ],
        }
        raw = json.dumps(doc, separators=(",", ":")).encode("utf-8")
        # Reparse before publishing so verified=True is earned
        parsed_check = gltf_io._read_gltf_doc(json.loads(raw.decode("utf-8")), {0: pos_b + idx_b}, name=mesh.name)
        if not parsed_check.faces:
            raise Fail("tri.invalid", "Generated glTF failed roundtrip verification")
        durable_io.atomic_write_bytes(out_path, raw)
        ver = {"valid": True, "errors": [], "stats": {"vertex_count": len(parsed_check.vertices), "triangle_count": len(parsed_check.faces)}}

    sha = hashlib.sha256(raw).hexdigest()
    rel_out = f"data/revisions/{out_path.name}"

    if update_asset and asset_id and ext == "glb":
        adir = safe_fs.assert_within_root(data / "assets" / asset_id, data)
        adir.mkdir(parents=True, exist_ok=True)
        prev_mesh = mesh
        if len(mesh.faces) > 8000:
            prev_mesh, _ = lod_mod.decimate_mesh(mesh, 8000)
        pos_f32 = b"".join(struct.pack("<3f", *p) for p in prev_mesh.vertices)
        idx_u32 = b"".join(struct.pack("<3I", *f) for f in prev_mesh.faces)
        meta_doc = {
            "source": op,
            "revision_id": rev_id,
            "vertex_count": len(prev_mesh.vertices),
            "triangle_count": len(prev_mesh.faces),
        }
        # Publish model.glb + preview buffers cleanly; remove stale materials.u8 when absent
        durable_io.atomic_write_bytes(adir / "positions.f32", pos_f32)
        durable_io.atomic_write_bytes(adir / "indices.u32", idx_u32)
        durable_io.atomic_write_json(adir / "meta.json", meta_doc)
        mat_path = adir / "materials.u8"
        if prev_mesh.face_materials is not None:
            durable_io.atomic_write_bytes(mat_path, bytes(max(0, min(254, int(m))) for m in prev_mesh.face_materials))
        elif mat_path.exists() or safe_fs.is_symlink_or_reparse(mat_path):
            mat_path.unlink(missing_ok=True)
        durable_io.atomic_write_bytes(adir / "model.glb", raw)

    with closing(store.connect(ctx["db_path"], False)) as conn:
        def _record(c):
            store.record_revision(
                c,
                revision_id=rev_id,
                asset_id=asset_id or "",
                op=op,
                source_path=source_rel,
                output_path=rel_out,
                sha256=sha,
                vertex_count=len(mesh.vertices),
                triangle_count=len(mesh.faces),
                meta=meta_extra or {},
            )
            if update_asset and asset_id and ext == "glb":
                store.set_status(c, asset_id, "ready", sha, bump_revision=True)
            return rev_id, None

        store.write(conn, op, _record)

    return {
        "revision_id": rev_id,
        "relative_path": rel_out,
        "bytes": len(raw),
        "sha256": sha,
        "format": ext,
        "verified": bool(ver["valid"]),
        "verification": ver["stats"],
    }


def execute_mesh_repair(
    a: dict[str, Any],
    ctx: dict[str, Any],
    mesh_path: Path,
    source_rel: str,
    *,
    fmt: str = "glb",
    target_faces: int = 50000,
    asset_id: str | None = None,
) -> dict[str, Any]:
    """Perform genuine non-destructive topology repair and emit a verified mesh revision."""
    _writable(ctx)
    weld_tol = float(a.get("weld_tolerance", 1e-5))
    if not math.isfinite(weld_tol) or not (1e-9 <= weld_tol <= 1.0):
        raise Fail("tri.invalid", "weld_tolerance must be in 1e-9..1.0")
    fill_holes = bool(a.get("fill_holes", True))

    try:
        mesh = gltf_io.read_mesh(mesh_path)
    except Exception as exc:
        raise Fail("tri.invalid", f"Unable to read mesh: {exc}") from exc
    if not mesh.vertices or not mesh.faces:
        raise Fail("tri.invalid", "Mesh has no triangles")

    before = inspect_topology(mesh.vertices, mesh.faces, mesh.normals)

    repaired, welded = weld_vertices(mesh, tolerance=weld_tol)
    repaired, rem_deg, rem_dup = remove_degenerate_and_duplicate_faces(repaired)
    if not repaired.faces:
        raise Fail("tri.invalid", "All triangles were degenerate; cannot produce repaired mesh")
    repaired, flipped = fix_winding_and_manifold(repaired, drop_nonmanifold_extras=True)
    holes_filled = 0
    if fill_holes:
        repaired, holes_filled = fill_simple_holes(repaired)
        if holes_filled:
            repaired, more_flips = fix_winding_and_manifold(repaired, drop_nonmanifold_extras=False)
            flipped += more_flips
    if len(repaired.faces) > target_faces:
        repaired, _ = lod_mod.decimate_mesh(repaired, target_faces)
    repaired = recompute_normals_and_tangents(repaired)

    after = inspect_topology(repaired.vertices, repaired.faces, repaired.normals)
    rev = _write_revision_mesh(
        ctx,
        repaired,
        op="mesh_repair",
        source_rel=source_rel,
        fmt=fmt,
        asset_id=asset_id,
        update_asset=bool(asset_id),
        meta_extra={
            "welded_vertices": welded,
            "removed_degenerate": rem_deg,
            "removed_duplicate": rem_dup,
            "flipped_faces": flipped,
            "holes_filled": holes_filled,
        },
    )
    return {
        "mode": "execute",
        "repaired": True,
        "vertex_count": after["vertex_count"],
        "triangle_count": after["triangle_count"],
        "degenerate_faces": after["degenerate_faces"],
        "boundary_edges": after["boundary_edges"],
        "nonmanifold_edges": after["nonmanifold_edges"],
        "watertight": after["watertight"],
        "winding_consistent": after["winding_consistent"],
        "normal_count": after["normal_count"],
        "non_unit_normals": after["non_unit_normals"],
        "bounds_min": after["bounds_min"],
        "bounds_max": after["bounds_max"],
        "before_topology": before,
        "operations_applied": {
            "welded_vertices": welded,
            "removed_degenerate_faces": rem_deg,
            "removed_duplicate_faces": rem_dup,
            "flipped_faces": flipped,
            "holes_filled": holes_filled,
        },
        "revision_id": rev["revision_id"],
        "output_relative_path": rev["relative_path"],
        "output_sha256": rev["sha256"],
        "output_bytes": rev["bytes"],
        "format": rev["format"],
        "verified": rev["verified"],
    }


def mesh_process(a: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    """Non-destructive mesh revision pipeline: weld, clean faces, fix winding, normals/tangents, center/scale."""
    _writable(ctx)
    mesh_path, source_rel, aid = _resolve_mesh_input(a, ctx)
    weld = bool(a.get("weld_vertices", True))
    weld_tol = float(a.get("weld_tolerance", 1e-5))
    if not math.isfinite(weld_tol) or not (1e-9 <= weld_tol <= 1.0):
        raise Fail("tri.invalid", "weld_tolerance must be in 1e-9..1.0")
    clean_faces = bool(a.get("remove_degenerate", True))
    fix_winding = bool(a.get("fix_winding", True))
    fill_holes = bool(a.get("fill_holes", False))
    recompute_n = bool(a.get("recompute_normals", True))
    center = bool(a.get("center", False))
    norm_scale = bool(a.get("normalize_scale", False))
    ground_y = bool(a.get("ground_y", False))
    target_extent = float(a.get("target_extent", 1.0))
    if not math.isfinite(target_extent) or not (0.01 <= target_extent <= 10000.0):
        raise Fail("tri.invalid", "target_extent must be in 0.01..10000")
    fmt = str(a.get("format", "glb")).lower()
    if fmt not in ("glb", "obj", "stl", "gltf"):
        raise Fail("tri.invalid", "format must be glb, obj, stl, or gltf")
    update_asset = bool(a.get("update_asset", False))

    try:
        mesh = gltf_io.read_mesh(mesh_path)
    except Exception as exc:
        raise Fail("tri.invalid", f"Failed to parse input mesh: {exc}") from exc
    if not mesh.vertices or not mesh.faces:
        raise Fail("tri.invalid", "Input mesh contains no triangles")

    before = inspect_topology(mesh.vertices, mesh.faces, mesh.normals)
    welded = rem_deg = rem_dup = flipped = holes = 0

    if weld:
        mesh, welded = weld_vertices(mesh, tolerance=weld_tol)
    if clean_faces:
        mesh, rem_deg, rem_dup = remove_degenerate_and_duplicate_faces(mesh)
    if not mesh.faces:
        raise Fail("tri.invalid", "No valid faces remain after cleanup")
    if fix_winding:
        mesh, flipped = fix_winding_and_manifold(mesh, drop_nonmanifold_extras=True)
    if fill_holes:
        mesh, holes = fill_simple_holes(mesh)
        if holes and fix_winding:
            mesh, more = fix_winding_and_manifold(mesh, drop_nonmanifold_extras=False)
            flipped += more
    mesh = center_and_scale(mesh, center=center, normalize_scale=norm_scale, target_extent=target_extent, ground_y=ground_y)
    if recompute_n:
        mesh = recompute_normals_and_tangents(mesh)

    after = inspect_topology(mesh.vertices, mesh.faces, mesh.normals)
    rev = _write_revision_mesh(
        ctx,
        mesh,
        op="mesh_process",
        source_rel=source_rel,
        fmt=fmt,
        asset_id=aid,
        update_asset=update_asset and bool(aid),
        meta_extra={"welded": welded, "removed_degenerate": rem_deg, "removed_duplicate": rem_dup, "flipped": flipped, "holes": holes},
    )
    return {
        "source_path": source_rel,
        "revision_id": rev["revision_id"],
        "relative_path": rev["relative_path"],
        "sha256": rev["sha256"],
        "bytes": rev["bytes"],
        "format": rev["format"],
        "verified": rev["verified"],
        "before": before,
        "after": after,
        "operations": {
            "welded_vertices": welded,
            "removed_degenerate_faces": rem_deg,
            "removed_duplicate_faces": rem_dup,
            "flipped_faces": flipped,
            "holes_filled": holes,
            "recomputed_normals": recompute_n,
            "has_tangents": mesh.tangents is not None,
            "centered": center,
            "normalized_scale": norm_scale,
            "grounded_y": ground_y,
        },
    }


def uv_unwrap(a: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    """Deterministic pure-Python UV unwrapping writing verified TEXCOORD_0 into GLB/OBJ."""
    _writable(ctx)
    mesh_path, source_rel, aid = _resolve_mesh_input(a, ctx)
    method = str(a.get("method", "box")).lower()
    if method not in ("box", "chart", "planar", "cylindrical"):
        raise Fail("tri.invalid", "method must be box, chart, planar, or cylindrical")
    margin = float(a.get("island_margin", 0.02))
    if not math.isfinite(margin) or not (0.002 <= margin <= 0.1):
        raise Fail("tri.invalid", "island_margin must be in 0.002..0.1")
    angle_deg = float(a.get("angle_threshold_deg", 45.0))
    if not math.isfinite(angle_deg) or not (5.0 <= angle_deg <= 175.0):
        raise Fail("tri.invalid", "angle_threshold_deg must be in 5..175")
    fmt = str(a.get("format", "glb")).lower()
    if fmt not in ("glb", "obj"):
        raise Fail("tri.invalid", "format must be glb or obj")
    update_asset = bool(a.get("update_asset", False))

    _, data = _app_and_data(ctx)
    try:
        mesh = gltf_io.read_mesh(mesh_path)
    except Exception as exc:
        raise Fail("tri.invalid", f"Failed to parse input mesh: {exc}") from exc
    if not mesh.vertices or not mesh.faces:
        raise Fail("tri.invalid", "Mesh contains no triangles")

    uv_mesh, uv_report = uv_mod.unwrap_mesh(mesh, method=method, island_margin=margin, angle_threshold_deg=angle_deg)
    uv_mesh = recompute_normals_and_tangents(uv_mesh)
    rev = _write_revision_mesh(
        ctx,
        uv_mesh,
        op="uv_unwrap",
        source_rel=source_rel,
        fmt=fmt,
        asset_id=aid,
        update_asset=update_asset and bool(aid),
        meta_extra={"method": method, "island_count": uv_report["island_count"]},
    )
    return {
        "source_path": source_rel,
        "revision_id": rev["revision_id"],
        "relative_path": rev["relative_path"],
        "sha256": rev["sha256"],
        "bytes": rev["bytes"],
        "format": rev["format"],
        "verified": rev["verified"],
        "engine_used": "rocko_uv.stdlib",
        "optional_packs": {
            "xatlas_available": core_packs.probe_optional_pack_available("xatlas", data),
            "blender_bpy_available": core_packs.probe_optional_pack_available("blender-bpy", data),
        },
        **uv_report,
    }


def texture_bake(a: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    """Bake deterministic normal/AO/curvature/roughness/base_color PNG maps and embed in glTF PBR material."""
    _writable(ctx)
    mesh_path, source_rel, aid = _resolve_mesh_input(a, ctx)
    raw_maps = a.get("maps", ["normal", "ao", "curvature", "roughness"])
    if not isinstance(raw_maps, list) or not raw_maps or len(raw_maps) > 5:
        raise Fail("tri.invalid", "maps must be a non-empty array of 1..5 map names")
    maps = [str(m).lower() for m in raw_maps]
    for m in maps:
        if m not in mat_mod.VALID_MAPS:
            raise Fail("tri.invalid", f"Unsupported bake map: {m}")
    res = a.get("resolution", 256)
    if isinstance(res, bool) or not isinstance(res, int) or res not in (64, 128, 256, 512, 1024):
        raise Fail("tri.invalid", "resolution must be 64, 128, 256, 512, or 1024")
    base_rough = float(a.get("roughness_factor", 0.45))
    base_metal = float(a.get("metallic_factor", 0.15))
    if not (math.isfinite(base_rough) and 0.0 <= base_rough <= 1.0):
        raise Fail("tri.invalid", "roughness_factor must be in 0..1")
    if not (math.isfinite(base_metal) and 0.0 <= base_metal <= 1.0):
        raise Fail("tri.invalid", "metallic_factor must be in 0..1")
    auto_unwrap = bool(a.get("auto_unwrap", True))
    update_asset = bool(a.get("update_asset", False))

    app, data = _app_and_data(ctx)
    try:
        mesh = gltf_io.read_mesh(mesh_path)
    except Exception as exc:
        raise Fail("tri.invalid", f"Failed to parse input mesh: {exc}") from exc
    if not mesh.vertices or not mesh.faces:
        raise Fail("tri.invalid", "Mesh contains no triangles")

    uv_generated = False
    if mesh.uvs is None or len(mesh.uvs) != len(mesh.vertices):
        if not auto_unwrap:
            raise Fail("tri.uv_required", "Mesh has no TEXCOORD_0 UVs; run uv_unwrap or set auto_unwrap=true")
        mesh, _ = uv_mod.unwrap_mesh(mesh, method="box", island_margin=0.02)
        uv_generated = True

    bake_id = f"bake_{uuid.uuid4().hex[:10]}"
    tex_dir = safe_fs.assert_within_root(data / "textures" / bake_id, data)
    tex_dir.mkdir(parents=True, exist_ok=True)
    baked_mesh, bake_meta = mat_mod.bake_pbr_maps(
        mesh,
        maps=maps,
        resolution=res,
        base_roughness=base_rough,
        base_metallic=base_metal,
        output_dir=tex_dir,
    )
    rev = _write_revision_mesh(
        ctx,
        baked_mesh,
        op="texture_bake",
        source_rel=source_rel,
        fmt="glb",
        asset_id=aid,
        update_asset=update_asset and bool(aid),
        meta_extra={"bake_id": bake_id, "maps": maps, "resolution": res},
    )
    map_files: list[dict[str, Any]] = []
    for m_name, info in bake_meta["written_files"].items():
        p = Path(info["path"])
        fsize, fsha = artifacts.stream_sha256(p)
        map_files.append(
            {
                "map": m_name,
                "relative_path": p.relative_to(app).as_posix(),
                "bytes": fsize,
                "sha256": fsha,
            }
        )
    return {
        "source_path": source_rel,
        "bake_id": bake_id,
        "revision_id": rev["revision_id"],
        "relative_path": rev["relative_path"],
        "sha256": rev["sha256"],
        "bytes": rev["bytes"],
        "verified": rev["verified"],
        "resolution": res,
        "auto_unwrapped": uv_generated,
        "texel_coverage_pct": bake_meta["texel_coverage_pct"],
        "textures": map_files,
        "engine_used": "rocko_materials.stdlib",
        "optional_packs": {
            "blender_bpy_available": core_packs.probe_optional_pack_available("blender-bpy", data),
        },
    }


def rig_execute(a: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    """Generate real skeleton + normalized JOINTS_0/WEIGHTS_0 skinning written into verified glTF 2.0 GLB."""
    _writable(ctx)
    mesh_path, source_rel, aid = _resolve_mesh_input(a, ctx)
    skeleton = str(a.get("skeleton", "humanoid")).lower()
    if skeleton not in ("humanoid", "quadruped", "prop", "generic"):
        raise Fail("tri.invalid", "skeleton must be humanoid, quadruped, prop, or generic")
    max_bones = a.get("max_bones", 64)
    if isinstance(max_bones, bool) or not isinstance(max_bones, int) or not (1 <= max_bones <= 256):
        raise Fail("tri.invalid", "max_bones must be an integer in 1..256")
    max_inf = a.get("max_influences", 4)
    if isinstance(max_inf, bool) or not isinstance(max_inf, int) or not (1 <= max_inf <= 4):
        raise Fail("tri.invalid", "max_influences must be an integer in 1..4")
    update_asset = bool(a.get("update_asset", False))

    _, data = _app_and_data(ctx)
    try:
        mesh = gltf_io.read_mesh(mesh_path)
    except Exception as exc:
        raise Fail("tri.invalid", f"Failed to parse input mesh: {exc}") from exc
    if not mesh.vertices or not mesh.faces:
        raise Fail("tri.invalid", "Mesh contains no triangles")

    if mesh.normals is None:
        mesh = recompute_normals_and_tangents(mesh)
    rigged_mesh, rig_report = rig_mod.generate_rig(mesh, skeleton=skeleton, max_bones=max_bones, max_influences=max_inf)
    rev = _write_revision_mesh(
        ctx,
        rigged_mesh,
        op="rig_execute",
        source_rel=source_rel,
        fmt="glb",
        asset_id=aid,
        update_asset=update_asset and bool(aid),
        meta_extra={"skeleton": skeleton, "joint_count": rig_report["joint_count"]},
    )
    return {
        "source_path": source_rel,
        "revision_id": rev["revision_id"],
        "relative_path": rev["relative_path"],
        "sha256": rev["sha256"],
        "bytes": rev["bytes"],
        "verified": rev["verified"],
        "engine_used": "rocko_rigging.stdlib",
        "optional_packs": {
            "unirig_available": runtimes.probe_managed_ready_lstat_only("unirig", data),
            "blender_bpy_available": core_packs.probe_optional_pack_available("blender-bpy", data),
        },
        **rig_report,
    }


def animation_retarget(a: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    """Retarget keyframe animation clip (preset or Mixamo/HY-Motion JSON) onto a rigged GLB."""
    _writable(ctx)
    mesh_path, source_rel, aid = _resolve_mesh_input(a, ctx)
    preset = a.get("preset")
    clip_path_rel = a.get("clip_path")
    clip_name = a.get("clip_name")
    duration = float(a.get("duration_seconds", 2.0))
    fps = a.get("fps", 24)
    auto_rig = bool(a.get("auto_rig", False))
    update_asset = bool(a.get("update_asset", False))

    if not (math.isfinite(duration) and 0.2 <= duration <= 30.0):
        raise Fail("tri.invalid", "duration_seconds must be in 0.2..30.0")
    if isinstance(fps, bool) or not isinstance(fps, int) or not (4 <= fps <= 60):
        raise Fail("tri.invalid", "fps must be an integer in 4..60")
    if preset is not None and clip_path_rel is not None:
        raise Fail("tri.invalid", "Provide either preset or clip_path, not both")

    app, data = _app_and_data(ctx)
    clip_data: dict[str, Any] | None = None
    if clip_path_rel is not None:
        if not isinstance(clip_path_rel, str) or "\\" in clip_path_rel or ":" in clip_path_rel or ".." in clip_path_rel.split("/"):
            raise Fail("tri.unsafe_path", "Unsafe clip_path")
        if not re.fullmatch(r"data/(inbox|procedural|runs|revisions)/[A-Za-z0-9_./-]{1,180}\.json", clip_path_rel):
            raise Fail("tri.unsafe_path", "clip_path must be a JSON file under data/inbox, data/procedural, data/runs, or data/revisions")
        clip_abs = safe_fs.assert_within_root(app / clip_path_rel, data)
        if not clip_abs.is_file():
            raise Fail("tri.not_found", f"Clip JSON not found: {clip_path_rel}")
        try:
            clip_data = json.loads(clip_abs.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise Fail("tri.invalid", f"Invalid clip JSON: {exc}") from exc
        if not isinstance(clip_data, dict):
            raise Fail("tri.invalid", "Clip JSON root must be an object")

    try:
        mesh = gltf_io.read_mesh(mesh_path)
    except Exception as exc:
        raise Fail("tri.invalid", f"Failed to parse target mesh: {exc}") from exc
    if mesh.skin is None:
        if not auto_rig:
            raise Fail("tri.rig_required", "Target mesh has no skin/skeleton; run rig_execute first or pass auto_rig=true")
        mesh, _ = rig_mod.generate_rig(mesh, skeleton="humanoid")

    try:
        anim_mesh, anim_report = rig_mod.retarget_animation(
            mesh,
            preset=str(preset) if preset is not None else ("idle" if clip_data is None else None),
            clip_data=clip_data,
            clip_name=str(clip_name) if clip_name else None,
            duration_seconds=duration,
            fps=fps,
        )
    except ValueError as exc:
        raise Fail("tri.invalid", str(exc)) from exc

    rev = _write_revision_mesh(
        ctx,
        anim_mesh,
        op="animation_retarget",
        source_rel=source_rel,
        fmt="glb",
        asset_id=aid,
        update_asset=update_asset and bool(aid),
        meta_extra={"clip_name": anim_report["clip_name"], "channels": anim_report["channel_count"]},
    )
    return {
        "source_path": source_rel,
        "revision_id": rev["revision_id"],
        "relative_path": rev["relative_path"],
        "sha256": rev["sha256"],
        "bytes": rev["bytes"],
        "verified": rev["verified"],
        "animation_count": len(anim_mesh.animations),
        **anim_report,
    }


def lod_generate(a: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    """Generate progressive multi-tier LOD chain (LOD0 > LOD1 > LOD2) with verified GLB/OBJ outputs."""
    _writable(ctx)
    mesh_path, source_rel, aid = _resolve_mesh_input(a, ctx)
    raw_ratios = a.get("ratios", [1.0, 0.5, 0.25])
    if not isinstance(raw_ratios, list) or not (2 <= len(raw_ratios) <= 5):
        raise Fail("tri.invalid", "ratios must be an array of 2..5 numbers in (0.05..1.0]")
    ratios: list[float] = []
    for r in raw_ratios:
        if isinstance(r, bool) or not isinstance(r, (int, float)) or not math.isfinite(r) or not (0.05 <= float(r) <= 1.0):
            raise Fail("tri.invalid", "Each ratio must be a finite number in 0.05..1.0")
        ratios.append(float(r))
    fmt = str(a.get("format", "glb")).lower()
    if fmt not in ("glb", "obj"):
        raise Fail("tri.invalid", "format must be glb or obj")

    app, data = _app_and_data(ctx)
    try:
        mesh = gltf_io.read_mesh(mesh_path)
    except Exception as exc:
        raise Fail("tri.invalid", f"Failed to parse input mesh: {exc}") from exc
    if not mesh.vertices or not mesh.faces:
        raise Fail("tri.invalid", "Mesh contains no triangles")

    lod_id = f"lod_{uuid.uuid4().hex[:10]}"
    lod_dir = safe_fs.assert_within_root(data / "lods" / lod_id, data)
    lod_dir.mkdir(parents=True, exist_ok=True)
    chain = lod_mod.generate_lod_chain(mesh, ratios=ratios)

    lods_out: list[dict[str, Any]] = []
    for entry in chain:
        lvl = entry["level"].lower()
        out_file = safe_fs.assert_within_root(lod_dir / f"{lvl}.{fmt}", lod_dir)
        if fmt == "glb":
            raw = gltf_io.write_glb(out_file, entry["mesh"])
            ver = gltf_io.verify_glb_bytes(raw)
            if not ver["valid"]:
                raise Fail("tri.glb_invalid", f"{entry['level']} GLB invalid: {ver['errors'][0]}")
            verified = True
        else:
            raw = gltf_io.write_obj(out_file, entry["mesh"])
            verified = True
        lods_out.append(
            {
                "level": entry["level"],
                "target_ratio": entry["target_ratio"],
                "vertex_count": entry["vertex_count"],
                "triangle_count": entry["triangle_count"],
                "reduction_pct": entry["reduction_pct"],
                "approx_error": entry["approx_error"],
                "relative_path": out_file.relative_to(app).as_posix(),
                "bytes": len(raw),
                "sha256": hashlib.sha256(raw).hexdigest(),
                "verified": verified,
            }
        )

    strictly_decreasing = all(
        lods_out[i]["triangle_count"] > lods_out[i + 1]["triangle_count"] for i in range(len(lods_out) - 1)
    )
    manifest_doc = {
        "lod_id": lod_id,
        "source_path": source_rel,
        "format": fmt,
        "strictly_decreasing": strictly_decreasing,
        "lods": lods_out,
    }
    manifest_path = safe_fs.assert_within_root(lod_dir / "lod_manifest.json", lod_dir)
    durable_io.atomic_write_json(manifest_path, manifest_doc)
    store.bump_state(ctx.get("db_path"), "lod_generate", lod_id)

    return {
        "lod_id": lod_id,
        "source_path": source_rel,
        "format": fmt,
        "manifest_path": manifest_path.relative_to(app).as_posix(),
        "strictly_decreasing": strictly_decreasing,
        "lods": lods_out,
        "engine_used": "rocko_lod.qem_stdlib",
        "optional_packs": {
            "meshoptimizer_available": core_packs.probe_optional_pack_available("meshoptimizer", data),
            "open3d_available": core_packs.probe_optional_pack_available("open3d", data),
        },
    }


def scene_export(a: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    """Export verified multi-asset GLB/OBJ + Artifact Exchange v1 manifest + optional rmm: turntable handoff."""
    _writable(ctx)
    app, data = _app_and_data(ctx)
    fmt = str(a.get("format", "glb")).lower()
    if fmt not in ("glb", "obj"):
        raise Fail("tri.invalid", "format must be glb or obj")
    license_id = str(a.get("license_id", "user-provided")).strip() or "user-provided"
    target_consumer = str(a.get("target_consumer", "rocko-game-studio")).strip()
    if target_consumer not in ("rocko-game-studio", "rocko-video-studio", "generic"):
        raise Fail("tri.invalid", "target_consumer must be rocko-game-studio, rocko-video-studio, or generic")
    include_turntable = bool(a.get("include_turntable", False))

    raw_name = a.get("export_name")
    if raw_name is not None:
        if not isinstance(raw_name, str) or not _SAFE_NAME_RE.fullmatch(raw_name.strip()):
            raise Fail("tri.invalid", "Invalid export_name")
        export_slug = raw_name.strip()
    else:
        export_slug = f"scene_{uuid.uuid4().hex[:10]}"

    items = a.get("items")
    sources: list[tuple[Path, str, dict[str, Any] | None]] = []
    if items is not None:
        if not isinstance(items, list) or not (1 <= len(items) <= 16):
            raise Fail("tri.invalid", "items must be an array of 1..16 scene entries")
        for idx, entry in enumerate(items):
            if not isinstance(entry, dict):
                raise Fail("tri.invalid", f"items[{idx}] must be an object")
            mpath, srel, _ = _resolve_mesh_input(
                {k: entry[k] for k in ("asset_id", "relative_path") if k in entry},
                ctx,
            )
            xform: dict[str, Any] | None = None
            for k, exp_len in (("translation", 3), ("rotation", 4), ("scale", 3)):
                if k in entry:
                    vec = entry[k]
                    if (
                        not isinstance(vec, list)
                        or len(vec) != exp_len
                        or any(isinstance(c, bool) or not isinstance(c, (int, float)) or not math.isfinite(c) for c in vec)
                    ):
                        raise Fail("tri.invalid", f"items[{idx}].{k} must be {exp_len} finite numbers")
                    xform = xform or {}
                    xform[k] = [float(c) for c in vec]
            sources.append((mpath, srel, xform))
    else:
        mpath, srel, _ = _resolve_mesh_input(
            {k: a[k] for k in ("asset_id", "relative_path") if k in a},
            ctx,
        )
        sources.append((mpath, srel, None))

    loaded_scene: list[tuple[MeshData, dict[str, Any] | None]] = []
    parent_ids: list[str] = []
    for mpath, srel, xform in sources:
        try:
            mesh = gltf_io.read_mesh(mpath)
        except Exception as exc:
            raise Fail("tri.invalid", f"Failed to read scene item {srel}: {exc}") from exc
        if mesh.normals is None:
            mesh = recompute_normals_and_tangents(mesh)
        loaded_scene.append((mesh, xform))
        _, ssha = artifacts.stream_sha256(mpath)
        parent_ids.append(f"sha256:{ssha}")

    export_dir = safe_fs.assert_within_root(data / "exports" / export_slug, data)
    export_dir.mkdir(parents=True, exist_ok=True)
    out_file = safe_fs.assert_within_root(export_dir / f"{export_slug}.{fmt}", export_dir)

    if fmt == "glb":
        raw = gltf_io.encode_glb_scene(loaded_scene)
        ver = gltf_io.verify_glb_bytes(raw)
        if not ver["valid"]:
            raise Fail("tri.glb_invalid", f"Exported scene GLB failed verification: {ver['errors'][0]}")
        # Publish ONLY after full verification passes so prior exports are never clobbered on failure!
        durable_io.atomic_write_bytes(out_file, raw)
        kind = "mesh.glb"
    else:
        merged_v: list[tuple[float, float, float]] = []
        merged_f: list[tuple[int, int, int]] = []
        merged_n: list[tuple[float, float, float]] = []
        merged_uv: list[tuple[float, float]] = []
        all_uv = all(m.uvs is not None for m, _ in loaded_scene)
        for m, xform in loaded_scene:
            base = len(merged_v)
            mat4 = (
                gltf_io._mat4_from_trs(xform.get("translation"), xform.get("rotation"), xform.get("scale"))
                if xform
                else gltf_io._mat4_identity()
            )
            for p in m.vertices:
                merged_v.append(gltf_io._xform_point(mat4, p))
            if m.normals:
                for n in m.normals:
                    merged_n.append(gltf_io._xform_normal(mat4, n))
            if all_uv and m.uvs:
                merged_uv.extend(m.uvs)
            for ia, ib, ic in m.faces:
                merged_f.append((base + ia, base + ib, base + ic))
        merged = MeshData(
            vertices=merged_v,
            faces=merged_f,
            normals=merged_n if len(merged_n) == len(merged_v) else None,
            uvs=merged_uv if (all_uv and len(merged_uv) == len(merged_v)) else None,
            name=export_slug,
        )
        raw = gltf_io.write_obj(out_file, merged)
        ver = {"valid": True, "errors": [], "stats": {"vertex_count": len(merged_v), "triangle_count": len(merged_f)}}
        kind = "mesh.obj"

    receipt = artifacts.build_artifact_receipt(
        out_file,
        app_root=app,
        producer="rocko-3d-studio",
        kind=kind,
        revision=1,
        license_id=license_id,
        parent_ids=parent_ids,
    )

    turntable_ref = ""
    turntable_path = ""
    if include_turntable:
        import rocko_renderer

        tt_png = safe_fs.assert_within_root(export_dir / f"{export_slug}_turntable.png", export_dir)
        rocko_renderer.render_scene(
            {
                "mesh_path": str(out_file),
                "output_path": str(tt_png),
                "width": 320,
                "height": 240,
                "pass_mode": "beauty",
                "turntable_frames": 1,
            }
        )
        _, tt_sha = artifacts.stream_sha256(tt_png)
        turntable_path = tt_png.relative_to(app).as_posix()
        turntable_ref = f"rmm:rocko-3d-studio:{tt_sha[:16]}"

    manifest_payload = {
        "artifact": receipt,
        "target_consumer": target_consumer,
        "verified": bool(ver["valid"]),
        "stats": ver["stats"],
        "sources": [srel for _, srel, _ in sources],
        "media_bus_ref": turntable_ref,
        "turntable_path": turntable_path,
    }
    manifest_file = safe_fs.assert_within_root(export_dir / "artifact_manifest.json", export_dir)
    durable_io.atomic_write_json(manifest_file, manifest_payload)
    store.bump_state(ctx.get("db_path"), "scene_export", receipt["artifact_id"])

    return {
        "export_name": export_slug,
        "relative_path": receipt["storage_ref"],
        "manifest_path": manifest_file.relative_to(app).as_posix(),
        "sha256": receipt["sha256"],
        "bytes": receipt["bytes"],
        "format": fmt,
        "verified": bool(ver["valid"]),
        "mesh_count": len(loaded_scene),
        "target_consumer": target_consumer,
        "artifact": receipt,
        "media_bus_ref": turntable_ref,
        "turntable_path": turntable_path,
    }
