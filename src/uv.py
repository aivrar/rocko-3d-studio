"""Pure-Python deterministic UV unwrapping & island packing (box, chart, planar, cylindrical)."""
from __future__ import annotations

from collections import deque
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


def _face_normal(verts, tri):
    p0, p1, p2 = verts[tri[0]], verts[tri[1]], verts[tri[2]]
    return _norm(_cross(_sub(p1, p0), _sub(p2, p0)))


def _project_axis_uv(pt: tuple[float, float, float], axis: int) -> tuple[float, float]:
    x, y, z = pt
    if axis == 0:
        return (-z, y)
    if axis == 1:
        return (z, y)
    if axis == 2:
        return (x, -z)
    if axis == 3:
        return (x, z)
    if axis == 4:
        return (x, y)
    return (-x, y)


def _dominant_box_axis(n: tuple[float, float, float]) -> int:
    ax, ay, az = abs(n[0]), abs(n[1]), abs(n[2])
    if ax >= ay and ax >= az:
        return 0 if n[0] >= 0.0 else 1
    if ay >= ax and ay >= az:
        return 2 if n[1] >= 0.0 else 3
    return 4 if n[2] >= 0.0 else 5


def _basis_from_normal(n: tuple[float, float, float]) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    nn = _norm(n)
    ref = (0.0, 1.0, 0.0) if abs(nn[1]) < 0.9 else (1.0, 0.0, 0.0)
    u = _norm(_cross(ref, nn))
    v = _norm(_cross(nn, u))
    return u, v


def _tri_uv_area(uv0, uv1, uv2) -> float:
    return abs((uv1[0] - uv0[0]) * (uv2[1] - uv0[1]) - (uv1[1] - uv0[1]) * (uv2[0] - uv0[0])) * 0.5


def _split_connected_face_groups(faces: list[tuple[int, int, int]], subset: list[int]) -> list[list[int]]:
    """Split a face subset into edge-connected islands so disconnected parallel panels don't overlap."""
    sub_set = set(subset)
    edge_faces: dict[tuple[int, int], list[int]] = {}
    for fi in subset:
        a, b, c = faces[fi]
        for u, v in ((a, b), (b, c), (c, a)):
            edge_faces.setdefault((min(u, v), max(u, v)), []).append(fi)
    adj: dict[int, list[int]] = {fi: [] for fi in subset}
    for flist in edge_faces.values():
        if len(flist) == 2:
            f0, f1 = flist
            adj[f0].append(f1)
            adj[f1].append(f0)
    visited: set[int] = set()
    groups: list[list[int]] = []
    for fi in subset:
        if fi in visited or fi not in sub_set:
            continue
        q = deque([fi])
        visited.add(fi)
        comp: list[int] = []
        while q:
            cur = q.popleft()
            comp.append(cur)
            for nb in adj[cur]:
                if nb not in visited:
                    visited.add(nb)
                    q.append(nb)
        groups.append(comp)
    return groups


def _shelf_pack_charts(
    charts: list[dict[str, Any]],
    *,
    margin: float = 0.02,
) -> list[dict[str, Any]]:
    """Deterministically shelf-pack 2D UV charts into [pad, 1 - pad]^2 with guaranteed positive cells."""
    if not charts:
        return []
    cols_est = max(1, int(math.ceil(math.sqrt(len(charts)))))
    # Clamp pad so even dense atlases always have strictly positive cell sizes
    max_feasible_pad = 0.35 / (cols_est + 1)
    pad = max(0.0005, min(float(margin), max_feasible_pad))

    for ch in charts:
        us = [uv[0] for uv in ch["raw_uvs"].values()]
        vs = [uv[1] for uv in ch["raw_uvs"].values()]
        min_u, max_u = min(us), max(us)
        min_v, max_v = min(vs), max(vs)
        ch["min_u"] = min_u
        ch["min_v"] = min_v
        ch["w"] = max(1e-5, max_u - min_u)
        ch["h"] = max(1e-5, max_v - min_v)

    ordered = sorted(charts, key=lambda c: (-c["h"], -c["w"], c["id"]))
    total_area = sum(c["w"] * c["h"] for c in ordered)
    max_w = max(c["w"] for c in ordered)
    max_h = max(c["h"] for c in ordered)
    side = max(math.sqrt(total_area * 1.45), max_w, max_h)

    def try_pack(atlas_side: float) -> list[tuple[float, float, float, float]] | None:
        usable = 1.0 - 2.0 * pad
        scale = usable / max(atlas_side, 1e-6)
        cursor_x = pad
        cursor_y = pad
        row_h = 0.0
        placements: list[tuple[float, float, float, float]] = []
        for ch in ordered:
            sw = ch["w"] * scale
            sh = ch["h"] * scale
            if cursor_x + sw > 1.0 - pad + 1e-9:
                cursor_x = pad
                cursor_y += row_h + pad
                row_h = 0.0
            if cursor_x + sw > 1.0 - pad + 1e-9 or cursor_y + sh > 1.0 - pad + 1e-9:
                return None
            placements.append((cursor_x, cursor_y, sw, sh))
            cursor_x += sw + pad
            row_h = max(row_h, sh)
        return placements

    placements = None
    for _ in range(28):
        placements = try_pack(side)
        if placements is not None:
            break
        side *= 1.18
    if placements is None:
        cols = max(1, int(math.ceil(math.sqrt(len(ordered)))))
        rows = max(1, int(math.ceil(len(ordered) / cols)))
        gpad = min(pad, 0.25 / (max(cols, rows) + 1))
        cell_w = max(1e-4, (1.0 - gpad * (cols + 1)) / cols)
        cell_h = max(1e-4, (1.0 - gpad * (rows + 1)) / rows)
        placements = []
        for idx, ch in enumerate(ordered):
            r, c = divmod(idx, cols)
            x0 = gpad + c * (cell_w + gpad)
            y0 = gpad + r * (cell_h + gpad)
            sc = min(cell_w / ch["w"], cell_h / ch["h"])
            placements.append((x0, y0, ch["w"] * sc, ch["h"] * sc))

    for ch, (px, py, sw, sh) in zip(ordered, placements):
        sc_u = sw / ch["w"]
        sc_v = sh / ch["h"]
        packed_uvs: dict[int, tuple[float, float]] = {}
        for vi, (u, v) in ch["raw_uvs"].items():
            nu = max(0.0, min(1.0, px + (u - ch["min_u"]) * sc_u))
            nv = max(0.0, min(1.0, py + (v - ch["min_v"]) * sc_v))
            packed_uvs[vi] = (nu, nv)
        ch["packed_uvs"] = packed_uvs
        ch["rect"] = [round(px, 5), round(py, 5), round(sw, 5), round(sh, 5)]
    return ordered


def _build_split_mesh(
    mesh: MeshData,
    face_charts: list[dict[str, Any]],
) -> tuple[MeshData, float]:
    """Duplicate vertices cleanly along chart/seam boundaries to emit valid 1:1 TEXCOORD_0."""
    new_verts: list[tuple[float, float, float]] = []
    new_norms: list[tuple[float, float, float]] | None = [] if mesh.normals is not None else None
    new_uvs: list[tuple[float, float]] = []
    new_faces: list[tuple[int, int, int]] = []
    new_face_mats: list[int] | None = [] if mesh.face_materials is not None else None
    new_joints: list[tuple[int, int, int, int]] | None = [] if mesh.skin is not None else None
    new_weights: list[tuple[float, float, float, float]] | None = [] if mesh.skin is not None else None

    total_uv_area = 0.0
    for ch in face_charts:
        local_map: dict[int, int] = {}
        uv_map: dict[int, tuple[float, float]] = ch["packed_uvs"]
        for fi in ch["faces"]:
            tri = mesh.faces[fi]
            mapped: list[int] = []
            for vi in tri:
                nidx = local_map.get(vi)
                if nidx is None:
                    nidx = len(new_verts)
                    local_map[vi] = nidx
                    new_verts.append(mesh.vertices[vi])
                    if new_norms is not None and mesh.normals is not None:
                        new_norms.append(mesh.normals[vi])
                    new_uvs.append(uv_map[vi])
                    if new_joints is not None and new_weights is not None and mesh.skin is not None:
                        new_joints.append(mesh.skin.vertex_joints[vi])
                        new_weights.append(mesh.skin.vertex_weights[vi])
                mapped.append(nidx)
            new_faces.append((mapped[0], mapped[1], mapped[2]))
            total_uv_area += _tri_uv_area(new_uvs[mapped[0]], new_uvs[mapped[1]], new_uvs[mapped[2]])
            if new_face_mats is not None and mesh.face_materials is not None:
                new_face_mats.append(mesh.face_materials[fi])

    new_skin: SkinSpec | None = None
    if mesh.skin is not None and new_joints is not None and new_weights is not None:
        new_skin = SkinSpec(
            name=mesh.skin.name,
            joints=list(mesh.skin.joints),
            vertex_joints=new_joints,
            vertex_weights=new_weights,
        )

    out_mesh = MeshData(
        vertices=new_verts,
        faces=new_faces,
        normals=new_norms,
        uvs=new_uvs,
        face_materials=new_face_mats,
        materials=list(mesh.materials) if mesh.materials else [gltf_io.MaterialSpec()],
        skin=new_skin,
        animations=list(mesh.animations),
        name=mesh.name,
    )
    return out_mesh, total_uv_area


def unwrap_mesh(
    mesh: MeshData,
    *,
    method: str = "box",
    island_margin: float = 0.02,
    angle_threshold_deg: float = 45.0,
) -> tuple[MeshData, dict[str, Any]]:
    """Deterministically unwrap UVs onto `mesh`, returning (uv_mesh, uv_report)."""
    if not mesh.vertices or not mesh.faces:
        raise ValueError("Cannot unwrap empty mesh")
    method_l = method.lower()
    if method_l not in ("box", "chart", "planar", "cylindrical"):
        raise ValueError(f"Unsupported UV unwrap method: {method}")

    verts = mesh.vertices
    faces = mesh.faces
    fnorms = [_face_normal(verts, tri) for tri in faces]
    charts: list[dict[str, Any]] = []

    if method_l == "box":
        buckets: dict[int, list[int]] = {}
        for fi, fn in enumerate(fnorms):
            buckets.setdefault(_dominant_box_axis(fn), []).append(fi)
        cid = 0
        for axis in sorted(buckets):
            # Split disconnected surfaces facing the same axis into separate islands!
            for comp in _split_connected_face_groups(faces, buckets[axis]):
                raw_uvs: dict[int, tuple[float, float]] = {}
                for fi in comp:
                    for vi in faces[fi]:
                        if vi not in raw_uvs:
                            raw_uvs[vi] = _project_axis_uv(verts[vi], axis)
                charts.append({"id": cid, "label": f"box_axis_{axis}_{cid}", "faces": comp, "raw_uvs": raw_uvs})
                cid += 1

    elif method_l == "planar":
        avg_n = _norm(
            (
                sum(n[0] for n in fnorms),
                sum(n[1] for n in fnorms),
                sum(n[2] for n in fnorms),
            )
        )
        u_ax, v_ax = _basis_from_normal(avg_n)
        raw_uvs = {vi: (_dot(verts[vi], u_ax), _dot(verts[vi], v_ax)) for vi in range(len(verts))}
        charts.append({"id": 0, "label": "planar_0", "faces": list(range(len(faces))), "raw_uvs": raw_uvs})

    elif method_l == "cylindrical":
        xs = [p[0] for p in verts]
        ys = [p[1] for p in verts]
        zs = [p[2] for p in verts]
        cx = (min(xs) + max(xs)) * 0.5
        cz = (min(zs) + max(zs)) * 0.5
        min_y = min(ys)
        span_y = max(1e-5, max(ys) - min_y)
        pad = max(0.002, min(0.08, float(island_margin)))
        usable = 1.0 - 2.0 * pad

        # Continuous angular unwrap: resolve seam-crossing triangles into [0..1.5] then map cleanly to [pad..1-pad]
        tri_uvs: list[list[tuple[float, float]]] = []
        max_u_seen = 1.0
        for tri in faces:
            raw_u = []
            raw_v = []
            for vi in tri:
                p = verts[vi]
                ang = math.atan2(p[2] - cz, p[0] - cx)
                raw_u.append((ang + math.pi) / (2.0 * math.pi))
                raw_v.append((p[1] - min_y) / span_y)
            if (max(raw_u) - min(raw_u)) > 0.5:
                raw_u = [u + 1.0 if u < 0.5 else u for u in raw_u]
                max_u_seen = max(max_u_seen, max(raw_u))
            tri_uvs.append(list(zip(raw_u, raw_v)))

        new_verts: list[tuple[float, float, float]] = []
        new_norms: list[tuple[float, float, float]] | None = [] if mesh.normals is not None else None
        new_uvs: list[tuple[float, float]] = []
        new_faces: list[tuple[int, int, int]] = []
        new_face_mats: list[int] | None = [] if mesh.face_materials is not None else None
        new_joints: list[tuple[int, int, int, int]] | None = [] if mesh.skin is not None else None
        new_weights: list[tuple[float, float, float, float]] | None = [] if mesh.skin is not None else None
        vert_cache: dict[tuple[int, int, int], int] = {}
        total_uv_area = 0.0

        for fi, tri in enumerate(faces):
            mapped: list[int] = []
            for corner, vi in enumerate(tri):
                ru, rv = tri_uvs[fi][corner]
                u_packed = pad + max(0.0, min(1.0, ru / max_u_seen)) * usable
                v_packed = pad + max(0.0, min(1.0, rv)) * usable
                key = (vi, int(round(u_packed * 100000)), int(round(v_packed * 100000)))
                nidx = vert_cache.get(key)
                if nidx is None:
                    nidx = len(new_verts)
                    vert_cache[key] = nidx
                    new_verts.append(verts[vi])
                    if new_norms is not None and mesh.normals is not None:
                        new_norms.append(mesh.normals[vi])
                    new_uvs.append((u_packed, v_packed))
                    if new_joints is not None and new_weights is not None and mesh.skin is not None:
                        new_joints.append(mesh.skin.vertex_joints[vi])
                        new_weights.append(mesh.skin.vertex_weights[vi])
                mapped.append(nidx)
            new_faces.append((mapped[0], mapped[1], mapped[2]))
            total_uv_area += _tri_uv_area(new_uvs[mapped[0]], new_uvs[mapped[1]], new_uvs[mapped[2]])
            if new_face_mats is not None and mesh.face_materials is not None:
                new_face_mats.append(mesh.face_materials[fi])

        new_skin = None
        if mesh.skin is not None and new_joints is not None and new_weights is not None:
            new_skin = SkinSpec(
                name=mesh.skin.name,
                joints=list(mesh.skin.joints),
                vertex_joints=new_joints,
                vertex_weights=new_weights,
            )
        out_mesh = MeshData(
            vertices=new_verts,
            faces=new_faces,
            normals=new_norms,
            uvs=new_uvs,
            face_materials=new_face_mats,
            materials=list(mesh.materials) if mesh.materials else [gltf_io.MaterialSpec()],
            skin=new_skin,
            animations=list(mesh.animations),
            name=mesh.name,
        )
        us = [u[0] for u in new_uvs]
        vs = [u[1] for u in new_uvs]
        report = {
            "method": "cylindrical",
            "island_count": 1,
            "uv_vertex_count": len(new_uvs),
            "coverage_pct": round(min(100.0, total_uv_area * 100.0), 2),
            "uv_bounds_min": [round(min(us), 5), round(min(vs), 5)],
            "uv_bounds_max": [round(max(us), 5), round(max(vs), 5)],
            "islands": [
                {
                    "id": 0,
                    "label": "cylindrical_body",
                    "face_count": len(new_faces),
                    "rect": [round(pad, 5), round(pad, 5), round(usable, 5), round(usable, 5)],
                }
            ],
        }
        return out_mesh, report

    else:
        cos_thresh = math.cos(math.radians(max(5.0, min(175.0, float(angle_threshold_deg)))))
        edge_faces: dict[tuple[int, int], list[int]] = {}
        for fi, (a, b, c) in enumerate(faces):
            for u, v in ((a, b), (b, c), (c, a)):
                edge_faces.setdefault((min(u, v), max(u, v)), []).append(fi)
        adj: list[list[int]] = [[] for _ in range(len(faces))]
        for flist in edge_faces.values():
            if len(flist) == 2:
                f0, f1 = flist
                adj[f0].append(f1)
                adj[f1].append(f0)

        visited = [False] * len(faces)
        cid = 0
        for start in range(len(faces)):
            if visited[start]:
                continue
            seed_n = fnorms[start]
            q = deque([start])
            visited[start] = True
            group: list[int] = []
            while q:
                cur = q.popleft()
                group.append(cur)
                for nxt in adj[cur]:
                    if not visited[nxt] and _dot(fnorms[nxt], seed_n) >= cos_thresh:
                        visited[nxt] = True
                        q.append(nxt)
            avg_n = _norm(
                (
                    sum(fnorms[f][0] for f in group),
                    sum(fnorms[f][1] for f in group),
                    sum(fnorms[f][2] for f in group),
                )
            )
            u_ax, v_ax = _basis_from_normal(avg_n)
            raw_uvs = {}
            for fi in group:
                for vi in faces[fi]:
                    if vi not in raw_uvs:
                        raw_uvs[vi] = (_dot(verts[vi], u_ax), _dot(verts[vi], v_ax))
            charts.append({"id": cid, "label": f"chart_{cid}", "faces": group, "raw_uvs": raw_uvs})
            cid += 1

    packed = _shelf_pack_charts(charts, margin=island_margin)
    out_mesh, uv_area = _build_split_mesh(mesh, packed)
    us = [u[0] for u in (out_mesh.uvs or [(0.0, 0.0)])]
    vs = [u[1] for u in (out_mesh.uvs or [(0.0, 0.0)])]
    island_summaries = [
        {
            "id": int(ch["id"]),
            "label": str(ch["label"]),
            "face_count": len(ch["faces"]),
            "rect": ch["rect"],
        }
        for ch in packed[:64]
    ]
    report = {
        "method": method_l,
        "island_count": len(packed),
        "uv_vertex_count": len(out_mesh.uvs or []),
        "coverage_pct": round(min(100.0, uv_area * 100.0), 2),
        "uv_bounds_min": [round(min(us), 5), round(min(vs), 5)],
        "uv_bounds_max": [round(max(us), 5), round(max(vs), 5)],
        "islands": island_summaries,
    }
    return out_mesh, report
