"""Pure-Python progressive multi-tier LOD mesh decimation chain (QEM + vertex clustering).

Guarantees strictly decreasing non-degenerate triangle counts across LOD0 > LOD1 > LOD2
without ever collapsing the final valid triangle, while preserving materials, normals,
UVs, skinning, and animations.
"""
from __future__ import annotations

import heapq
import math
from typing import Any

import gltf_io
from gltf_io import MeshData, SkinSpec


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


def _compute_vertex_normals(verts: list[tuple[float, float, float]], faces: list[tuple[int, int, int]]) -> list[tuple[float, float, float]]:
    accum = [[0.0, 0.0, 0.0] for _ in range(len(verts))]
    for a, b, c in faces:
        pa, pb, pc = verts[a], verts[b], verts[c]
        cr = _cross(_sub(pb, pa), _sub(pc, pa))
        for vi in (a, b, c):
            accum[vi][0] += cr[0]
            accum[vi][1] += cr[1]
            accum[vi][2] += cr[2]
    return [_norm((ax, ay, az)) for ax, ay, az in accum]


def _quadric_add(q1: list[float], q2: list[float]) -> list[float]:
    return [a + b for a, b in zip(q1, q2)]


def _quadric_eval(q: list[float], p: tuple[float, float, float]) -> float:
    x, y, z = p
    val = (
        q[0] * x * x
        + 2.0 * q[1] * x * y
        + 2.0 * q[2] * x * z
        + 2.0 * q[3] * x
        + q[4] * y * y
        + 2.0 * q[5] * y * z
        + 2.0 * q[6] * y
        + q[7] * z * z
        + 2.0 * q[8] * z
        + q[9]
    )
    return max(0.0, val)


def _compact_mesh(
    verts: list[tuple[float, float, float]],
    faces: list[tuple[int, int, int]],
    face_mats: list[int] | None,
    uvs: list[tuple[float, float]] | None,
    materials: list[gltf_io.MaterialSpec],
    name: str,
    *,
    skin: SkinSpec | None = None,
    animations: list[gltf_io.AnimationSpec] | None = None,
) -> MeshData:
    remap: dict[int, int] = {}
    new_verts: list[tuple[float, float, float]] = []
    new_uvs: list[tuple[float, float]] | None = [] if uvs is not None else None
    new_joints: list[tuple[int, int, int, int]] | None = [] if skin is not None else None
    new_weights: list[tuple[float, float, float, float]] | None = [] if skin is not None else None
    new_faces: list[tuple[int, int, int]] = []
    new_fm: list[int] | None = [] if face_mats is not None else None
    seen_tris: set[tuple[int, int, int]] = set()

    for fi, (a, b, c) in enumerate(faces):
        if a == b or b == c or c == a:
            continue
        pa, pb, pc = verts[a], verts[b], verts[c]
        cr = _cross(_sub(pb, pa), _sub(pc, pa))
        if (cr[0] * cr[0] + cr[1] * cr[1] + cr[2] * cr[2]) <= 1e-20:
            continue
        tri_key = tuple(sorted((a, b, c)))
        if tri_key in seen_tris:
            continue
        seen_tris.add(tri_key)
        mapped = []
        for vi in (a, b, c):
            ni = remap.get(vi)
            if ni is None:
                ni = len(new_verts)
                remap[vi] = ni
                new_verts.append(verts[vi])
                if new_uvs is not None and uvs is not None:
                    new_uvs.append(uvs[vi])
                if new_joints is not None and new_weights is not None and skin is not None:
                    new_joints.append(skin.vertex_joints[vi])
                    new_weights.append(skin.vertex_weights[vi])
            mapped.append(ni)
        new_faces.append((mapped[0], mapped[1], mapped[2]))
        if new_fm is not None and face_mats is not None:
            new_fm.append(face_mats[fi])

    normals = _compute_vertex_normals(new_verts, new_faces) if new_verts else None
    new_skin = None
    if skin is not None and new_joints is not None and new_weights is not None and new_verts:
        new_skin = SkinSpec(
            name=skin.name,
            joints=list(skin.joints),
            vertex_joints=new_joints,
            vertex_weights=new_weights,
        )
    return MeshData(
        vertices=new_verts,
        faces=new_faces,
        normals=normals,
        uvs=new_uvs,
        face_materials=new_fm,
        materials=list(materials) if materials else [gltf_io.MaterialSpec()],
        skin=new_skin,
        animations=list(animations) if animations else [],
        name=name,
    )


def _decimate_qem(mesh: MeshData, target_triangles: int) -> tuple[MeshData, float]:
    """Garland-Heckbert Quadric Error Metric edge-collapse decimation (never collapses to 0 tris)."""
    verts = list(mesh.vertices)
    uvs = list(mesh.uvs) if mesh.uvs is not None else None
    faces = [list(t) for t in mesh.faces]
    face_mats = list(mesh.face_materials) if mesh.face_materials is not None else None
    vcount = len(verts)
    fcount = len(faces)
    if fcount <= target_triangles or fcount <= 1:
        return mesh, 0.0

    quadrics = [[0.0] * 10 for _ in range(vcount)]
    v_faces: list[set[int]] = [set() for _ in range(vcount)]
    face_alive = [True] * fcount

    for fi, (a, b, c) in enumerate(faces):
        pa, pb, pc = verts[a], verts[b], verts[c]
        n = _norm(_cross(_sub(pb, pa), _sub(pc, pa)))
        d = -_dot(n, pa)
        nx, ny, nz = n
        q = [
            nx * nx, nx * ny, nx * nz, nx * d,
            ny * ny, ny * nz, ny * d,
            nz * nz, nz * d,
            d * d,
        ]
        for vi in (a, b, c):
            v_faces[vi].add(fi)
            qv = quadrics[vi]
            for k in range(10):
                qv[k] += q[k]

    parent = list(range(vcount))
    v_ver = [0] * vcount

    def find(u: int) -> int:
        while parent[u] != u:
            parent[u] = parent[parent[u]]
            u = parent[u]
        return u

    def edge_cost(u: int, v: int) -> tuple[float, tuple[float, float, float]]:
        qsum = _quadric_add(quadrics[u], quadrics[v])
        pu, pv = verts[u], verts[v]
        pm = ((pu[0] + pv[0]) * 0.5, (pu[1] + pv[1]) * 0.5, (pu[2] + pv[2]) * 0.5)
        best_p = pm
        best_e = _quadric_eval(qsum, pm)
        for cand in (pu, pv):
            ce = _quadric_eval(qsum, cand)
            if ce < best_e:
                best_e = ce
                best_p = cand
        elen = math.hypot(pv[0] - pu[0], pv[1] - pu[1], pv[2] - pu[2])
        return best_e + elen * 1e-6, best_p

    heap: list[tuple[float, int, int, int, int, tuple[float, float, float]]] = []
    seen_edges: set[tuple[int, int]] = set()
    for a, b, c in faces:
        for u, v in ((a, b), (b, c), (c, a)):
            e = (min(u, v), max(u, v))
            if e not in seen_edges:
                seen_edges.add(e)
                cost, pos = edge_cost(e[0], e[1])
                heapq.heappush(heap, (cost, e[0], e[1], 0, 0, pos))

    alive_tris = fcount
    max_err = 0.0

    while alive_tris > target_triangles and heap:
        cost, u0, v0, vu, vv, pos = heapq.heappop(heap)
        u = find(u0)
        v = find(v0)
        if u == v or v_ver[u] != vu or v_ver[v] != vv:
            continue

        # Safety check: count how many live triangles this collapse would eliminate; NEVER drop to 0!
        merged_faces = v_faces[u] | v_faces[v]
        would_remove = 0
        for fi in merged_faces:
            if not face_alive[fi]:
                continue
            t0, t1, t2 = find(faces[fi][0]), find(faces[fi][1]), find(faces[fi][2])
            nt0 = u if t0 == v else t0
            nt1 = u if t1 == v else t1
            nt2 = u if t2 == v else t2
            if nt0 == nt1 or nt1 == nt2 or nt2 == nt0:
                would_remove += 1
        if alive_tris - would_remove < 1:
            continue

        parent[v] = u
        verts[u] = pos
        if uvs is not None:
            uvs[u] = ((uvs[u][0] + uvs[v][0]) * 0.5, (uvs[u][1] + uvs[v][1]) * 0.5)
        quadrics[u] = _quadric_add(quadrics[u], quadrics[v])
        v_ver[u] += 1
        max_err = max(max_err, cost)

        affected_neighbors: set[int] = set()
        v_faces[v].clear()
        still_incident: set[int] = set()

        for fi in merged_faces:
            if not face_alive[fi]:
                continue
            tri = faces[fi]
            tri[0] = find(tri[0])
            tri[1] = find(tri[1])
            tri[2] = find(tri[2])
            if tri[0] == tri[1] or tri[1] == tri[2] or tri[2] == tri[0]:
                face_alive[fi] = False
                alive_tris -= 1
            else:
                still_incident.add(fi)
                for w in tri:
                    if w != u:
                        affected_neighbors.add(w)
        v_faces[u] = still_incident

        for nb in affected_neighbors:
            e0, e1 = (u, nb) if u < nb else (nb, u)
            ncost, npos = edge_cost(e0, e1)
            heapq.heappush(heap, (ncost, e0, e1, v_ver[e0], v_ver[e1], npos))

    kept_faces = [tuple(faces[fi]) for fi in range(fcount) if face_alive[fi]]
    kept_mats = [face_mats[fi] for fi in range(fcount) if face_alive[fi]] if face_mats is not None else None
    result = _compact_mesh(
        verts, kept_faces, kept_mats, uvs, mesh.materials, mesh.name, skin=mesh.skin, animations=mesh.animations
    )
    if not result.faces:
        return mesh, max_err
    return result, math.sqrt(max(0.0, max_err))


def _decimate_grid_cluster(mesh: MeshData, target_triangles: int) -> tuple[MeshData, float]:
    """Fast deterministic spatial vertex-clustering decimation for very large meshes."""
    verts = mesh.vertices
    xs = [p[0] for p in verts]
    ys = [p[1] for p in verts]
    zs = [p[2] for p in verts]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    min_z, max_z = min(zs), max(zs)
    span_x = max(1e-5, max_x - min_x)
    span_y = max(1e-5, max_y - min_y)
    span_z = max(1e-5, max_z - min_z)
    diag = math.hypot(span_x, span_y, span_z)

    best_mesh = mesh
    best_err = 0.0
    lo, hi = 2, 128
    for _ in range(10):
        res = (lo + hi) // 2
        cells: dict[tuple[int, int, int], list[int]] = {}
        for vi, (x, y, z) in enumerate(verts):
            gx = min(res - 1, int(((x - min_x) / span_x) * res))
            gy = min(res - 1, int(((y - min_y) / span_y) * res))
            gz = min(res - 1, int(((z - min_z) / span_z) * res))
            cells.setdefault((gx, gy, gz), []).append(vi)
        v_map = [0] * len(verts)
        c_verts: list[tuple[float, float, float]] = []
        c_uvs: list[tuple[float, float]] | None = [] if mesh.uvs is not None else None
        c_joints: list[tuple[int, int, int, int]] | None = [] if mesh.skin is not None else None
        c_weights: list[tuple[float, float, float, float]] | None = [] if mesh.skin is not None else None
        for c_idx, members in enumerate(cells.values()):
            n = len(members)
            c_verts.append(
                (
                    sum(verts[i][0] for i in members) / n,
                    sum(verts[i][1] for i in members) / n,
                    sum(verts[i][2] for i in members) / n,
                )
            )
            if c_uvs is not None and mesh.uvs is not None:
                c_uvs.append(
                    (
                        sum(mesh.uvs[i][0] for i in members) / n,
                        sum(mesh.uvs[i][1] for i in members) / n,
                    )
                )
            if c_joints is not None and c_weights is not None and mesh.skin is not None:
                c_joints.append(mesh.skin.vertex_joints[members[0]])
                c_weights.append(mesh.skin.vertex_weights[members[0]])
            for m in members:
                v_map[m] = c_idx
        mapped_faces = [(v_map[a], v_map[b], v_map[c]) for a, b, c in mesh.faces]
        c_skin = (
            SkinSpec(mesh.skin.name, list(mesh.skin.joints), c_joints, c_weights)
            if (mesh.skin is not None and c_joints is not None and c_weights is not None)
            else None
        )
        cand = _compact_mesh(
            c_verts, mapped_faces, mesh.face_materials, c_uvs, mesh.materials, mesh.name, skin=c_skin, animations=mesh.animations
        )
        if cand.faces and len(cand.faces) <= target_triangles:
            best_mesh = cand
            best_err = diag / res
            lo = res + 1
        else:
            hi = res - 1
    return best_mesh, best_err


def decimate_mesh(mesh: MeshData, target_triangles: int) -> tuple[MeshData, float]:
    """Decimate `mesh` down to at most `target_triangles` while guaranteeing at least 1 valid triangle."""
    target = max(1, int(target_triangles))
    if len(mesh.faces) <= target:
        out = _compact_mesh(
            mesh.vertices, mesh.faces, mesh.face_materials, mesh.uvs, mesh.materials, mesh.name,
            skin=mesh.skin, animations=mesh.animations,
        )
        return (out if out.faces else mesh), 0.0
    if len(mesh.faces) > 15_000:
        clustered, err = _decimate_grid_cluster(mesh, target)
        if clustered.faces and len(clustered.faces) <= target:
            return clustered, err
        mesh = clustered
    out, err = _decimate_qem(mesh, target)
    if len(out.faces) > target and len(out.faces) > 1:
        keep_n = max(1, target)
        step = len(out.faces) / keep_n
        sel = [int(i * step) for i in range(keep_n)]
        kept_f = [out.faces[idx] for idx in sel]
        kept_m = [out.face_materials[idx] for idx in sel] if out.face_materials is not None else None
        cand = _compact_mesh(
            out.vertices, kept_f, kept_m, out.uvs, out.materials, out.name, skin=out.skin, animations=out.animations
        )
        if cand.faces:
            out = cand
    return out, err


def generate_lod_chain(
    mesh: MeshData,
    *,
    ratios: list[float] | tuple[float, ...] = (1.0, 0.5, 0.25),
) -> list[dict[str, Any]]:
    """Build progressive LOD0 > LOD1 > LOD2 chain with strictly decreasing triangle counts."""
    clean_ratios = [max(0.05, min(1.0, float(r))) for r in ratios]
    if not clean_ratios:
        clean_ratios = [1.0, 0.5, 0.25]
    clean_ratios.sort(reverse=True)

    base = _compact_mesh(
        mesh.vertices, mesh.faces, mesh.face_materials, mesh.uvs, mesh.materials, mesh.name,
        skin=mesh.skin, animations=mesh.animations,
    )
    base_tris = len(base.faces)
    if base_tris == 0:
        raise ValueError("Cannot generate LOD chain for empty mesh")

    chain: list[dict[str, Any]] = []
    prev_tris = base_tris + 1
    current_mesh = base

    for idx, ratio in enumerate(clean_ratios):
        if idx > 0 and prev_tris <= 1:
            # Stop generating additional LODs once further strict reduction is mathematically impossible
            break
        if idx == 0 and ratio >= 0.999:
            lod_mesh = MeshData(
                vertices=list(base.vertices),
                faces=list(base.faces),
                normals=list(base.normals) if base.normals is not None else None,
                tangents=list(mesh.tangents) if (mesh.tangents is not None and len(mesh.tangents) == len(base.vertices)) else None,
                uvs=list(base.uvs) if base.uvs is not None else None,
                face_materials=list(base.face_materials) if base.face_materials is not None else None,
                materials=list(base.materials),
                skin=base.skin,
                animations=list(base.animations),
                name=f"{mesh.name}_LOD{idx}",
            )
            err = 0.0
        else:
            desired = max(1, int(round(base_tris * ratio)))
            if prev_tris > 1 and desired >= prev_tris:
                desired = max(1, prev_tris - max(1, prev_tris // 4))
            lod_mesh, err = decimate_mesh(current_mesh, desired)
            if prev_tris > 1 and len(lod_mesh.faces) >= prev_tris:
                forced_target = max(1, prev_tris - 1)
                areas = []
                for fi, (a, b, c) in enumerate(lod_mesh.faces):
                    pa, pb, pc = lod_mesh.vertices[a], lod_mesh.vertices[b], lod_mesh.vertices[c]
                    cr = _cross(_sub(pb, pa), _sub(pc, pa))
                    areas.append((cr[0] * cr[0] + cr[1] * cr[1] + cr[2] * cr[2], fi))
                areas.sort(reverse=True)
                keep_idx = sorted(fi for _, fi in areas[:forced_target])
                kf = [lod_mesh.faces[fi] for fi in keep_idx]
                km = [lod_mesh.face_materials[fi] for fi in keep_idx] if lod_mesh.face_materials is not None else None
                lod_mesh = _compact_mesh(
                    lod_mesh.vertices, kf, km, lod_mesh.uvs, lod_mesh.materials, f"{mesh.name}_LOD{idx}",
                    skin=lod_mesh.skin, animations=lod_mesh.animations,
                )
            lod_mesh.name = f"{mesh.name}_LOD{idx}"
            current_mesh = lod_mesh

        tri_cnt = len(lod_mesh.faces)
        prev_tris = tri_cnt
        red_pct = round(max(0.0, (1.0 - (tri_cnt / max(1, base_tris))) * 100.0), 2)
        chain.append(
            {
                "level": f"LOD{idx}",
                "target_ratio": round(ratio, 4),
                "mesh": lod_mesh,
                "vertex_count": len(lod_mesh.vertices),
                "triangle_count": tri_cnt,
                "reduction_pct": red_pct,
                "approx_error": round(err, 6),
            }
        )
    return chain
