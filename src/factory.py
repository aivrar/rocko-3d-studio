"""Offline asset tools. Optional pack checks never import or execute pack code."""
import base64
import hashlib
import json
import math
import re
import struct
import uuid
from collections import Counter
from pathlib import Path

import runner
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


def probe(data, name):
    license_id, role = PACKS[name]
    if name == "trellis2":
        missing = runner.missing(data)
    else:
        folder = data / "runtime" / name
        files = ["model-viewer.min.js"] if name == "model_viewer" else ["entrypoint"]
        if name in ("triposr", "unirig"):
            files.append("weights")
        missing = [f for f in files if not (folder / f).is_file() or not (folder / f).stat().st_size]
    return dict(name=name, license=license_id, role=role, ready=not missing, missing=missing)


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


def procedural_3d_generate(a, ctx):
    backend = choice(a, "backend", ("stdlib", "sand3d", "img2threejs"))
    shape = choice(a, "shape", ("cube", "pyramid"))
    size = limit(a, "size", 1, 1000)
    fmt = choice(a, "format", ("obj", "gltf"))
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
    folder = data / "procedural"
    require(folder.resolve().parent == data.resolve() and data.resolve().parent == data.parent.resolve()
            and folder.resolve().drive.lower() != "c:" and not folder.is_symlink() and not data.is_symlink(),
            "Unsafe output directory")
    points, faces = primitive(shape, size)
    payload = encode_mesh(points, faces, fmt)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (uuid.uuid4().hex + "." + fmt)
    with path.open("xb") as out:
        out.write(payload)
    return dict(result, relative_path="data/procedural/" + path.name, bytes=len(payload),
                sha256=hashlib.sha256(payload).hexdigest(), vertex_count=len(points), triangle_count=len(faces))


def source(a, ctx, extensions):
    rel = a.get("relative_path")
    require(isinstance(rel, str) and re.fullmatch(r"data/(inbox|procedural)/[A-Za-z0-9_-][A-Za-z0-9_.-]{0,127}", rel),
            "Choose a file in data/inbox or data/procedural")
    data = data_root(ctx)
    p = data.parent / rel
    require(p.suffix.lower() in extensions and not data.is_symlink() and not p.parent.is_symlink()
            and not p.is_symlink() and p.resolve().parent.parent == data.resolve() and p.is_file(),
            "Missing or unsupported input")
    return p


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
    p = source(a, ctx, (".obj", ".stl"))
    fmt = choice(a, "format", ("glb", "obj", "stl", "gltf"))
    target = limit(a, "target_faces", 50000, 500000)
    with p.open("rb") as f:
        raw = f.read(8 * 1024**2 + 1)
    require(len(raw) <= 8 * 1024**2, "Mesh exceeds 8 MiB")
    try:
        vertices, faces, normals = (parse_obj if p.suffix.lower() == ".obj" else parse_stl)(raw)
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
    return dict(vertex_count=len(vertices), triangle_count=len(faces), degenerate_faces=degenerate,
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
