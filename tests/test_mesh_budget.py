"""Unit tests for mesh_budget_analyze and v0.4.5 strict-CSP UI / contract checks."""
from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import re
import sqlite3
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import main  # noqa: E402
import mesh_budget  # noqa: E402


def _make_ctx(app_root: Path, workspace_root: Path | None = None) -> dict:
    (app_root / "state").mkdir(parents=True, exist_ok=True)
    db = app_root / "state" / "app.db"
    c = sqlite3.connect(db)
    c.executescript(
        "CREATE TABLE app_state(id INTEGER PRIMARY KEY,state_json TEXT,state_revision INTEGER,"
        "updated_at_ns INTEGER);INSERT INTO app_state VALUES(1,'{}',0,0);"
    )
    c.commit()
    c.close()
    ctx = {
        "app_id": "rocko-3d-studio",
        "db_path": str(db),
        "read_only": False,
        "job_id": "budget-test",
        "gpu_device": 0,
        "gpu_lease_id": "lease",
        "report_progress": lambda p, m: None,
    }
    if workspace_root is not None:
        ctx["workspace_root"] = str(workspace_root)
    return ctx


def _build_binary_stl(tris: list[tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]]]) -> bytes:
    buf = bytearray(80)
    buf[:12] = b"RockoTestSTL"
    buf.extend(struct.pack("<I", len(tris)))
    for a, b, c in tris:
        buf.extend(struct.pack("<12fH", 0.0, 0.0, 1.0, *a, *b, *c, 0))
    return bytes(buf)


class MeshBudgetAnalyzeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp_root = Path(tmp.name)
        self.app_root = self.tmp_root / "rocko-3d-studio"
        self.app_root.mkdir()
        self.ws_root = self.tmp_root / "workspace"
        self.ws_root.mkdir()
        self.shared_root = self.tmp_root / "_shared_runtimes"
        self.enterContext(patch.dict(os.environ, {"ROCKO_SHARED_RUNTIMES_DIR": str(self.shared_root)}))
        self.ctx = _make_ctx(self.app_root, self.ws_root)
        self.manifest = json.loads((ROOT / "rocko-app.json").read_text(encoding="utf-8"))

    def _check_schema(self, value, schema):
        if isinstance(value, dict):
            props = schema["properties"]
            self.assertFalse(set(value) - set(props), f"Unexpected keys: {set(value) - set(props)}")
            self.assertFalse(set(schema.get("required", ())) - set(value))
            for k, v in value.items():
                self._check_schema(v, props[k])
        elif isinstance(value, list):
            for item in value:
                self._check_schema(item, schema["items"])

    def _call_ok(self, **args):
        res = main.invoke("mesh_budget_analyze", args, self.ctx)
        self.assertTrue(res["ok"], res)
        self.assertLess(len(json.dumps(res).encode("utf-8")), 36_000)
        tool_spec = next(t for t in self.manifest["tools"] if t["name"] == "mesh_budget_analyze")
        self._check_schema(res, tool_spec["output_schema"])
        return res

    def test_analyze_saved_asset_valkyrie_drone_glb_read_only(self):
        saved = main.invoke(
            "asset_save",
            {"name": "Valkyrie Drone", "image_ref": "", "seed": 42, "steps": 12, "texture_size": 1024, "target_faces": 50000},
            self.ctx,
        )
        aid = saved["asset_id"]
        gen = main.invoke(
            "procedural_3d_generate",
            {"shape": "valkyrie_drone", "size": 2, "format": "obj", "asset_id": aid},
            self.ctx,
        )
        self.assertTrue(gen["ok"], gen)

        # Must work under read_only=True
        self.ctx["read_only"] = True
        rep = self._call_ok(asset_id=aid)
        self.assertEqual(rep["source"]["kind"], "asset_id")
        self.assertEqual(rep["source"]["format"], "glb")
        self.assertEqual(rep["triangle_count"], gen["triangle_count"])
        self.assertGreater(rep["normal_count"], 0)
        self.assertTrue(rep["has_normals"])
        self.assertEqual(rep["uv_count"], 0)
        self.assertFalse(rep["has_uvs"])
        self.assertEqual(rep["material_count"], 5)
        self.assertTrue(rep["topology_analyzed"])
        self.assertEqual(rep["degenerate_faces"], 0)
        self.assertEqual(rep["nonmanifold_edges"], 0)
        self.assertTrue(rep["watertight"])
        self.assertGreater(rep["diagonal"], 0.0)
        self.assertEqual(rep["recommended_tier"], "mobile_web")
        self.assertEqual([b["tier"] for b in rep["budgets"]], ["mobile_web", "desktop_webgpu", "hero_prop"])
        self.assertTrue(all(b["within_budget"] for b in rep["budgets"]))
        self.assertTrue(any("UV" in tip for tip in rep["lod_advice"]))

    def test_analyze_ascii_and_binary_stl_with_degenerate_and_nonmanifold_hints(self):
        inbox = self.app_root / "data" / "inbox"
        inbox.mkdir(parents=True, exist_ok=True)

        # ASCII STL with 3 triangles sharing edge (0,0,0)-(1,0,0) -> non-manifold + 1 degenerate triangle
        ascii_stl = (
            "solid demo\n"
            "  facet normal 0 0 1\n    outer loop\n      vertex 0 0 0\n      vertex 1 0 0\n      vertex 0 1 0\n    endloop\n  endfacet\n"
            "  facet normal 0 0 1\n    outer loop\n      vertex 0 0 0\n      vertex 1 0 0\n      vertex 0 -1 0\n    endloop\n  endfacet\n"
            "  facet normal 0 1 0\n    outer loop\n      vertex 0 0 0\n      vertex 1 0 0\n      vertex 0 0 1\n    endloop\n  endfacet\n"
            "  facet normal 0 0 0\n    outer loop\n      vertex 0 0 0\n      vertex 0.5 0 0\n      vertex 1 0 0\n    endloop\n  endfacet\n"
            "endsolid demo\n"
        )
        (inbox / "nonmanifold.stl").write_text(ascii_stl, encoding="ascii")
        rep_ascii = self._call_ok(relative_path="data/inbox/nonmanifold.stl")
        self.assertEqual(rep_ascii["source"]["format"], "stl_ascii")
        self.assertEqual(rep_ascii["triangle_count"], 4)
        self.assertEqual(rep_ascii["normal_count"], 4)
        self.assertEqual(rep_ascii["uv_count"], 0)
        self.assertEqual(rep_ascii["degenerate_faces"], 1)
        self.assertGreaterEqual(rep_ascii["nonmanifold_edges"], 1)
        self.assertFalse(rep_ascii["watertight"])
        self.assertEqual(rep_ascii["extents"], [1.0, 2.0, 1.0])
        self.assertTrue(any("degenerate" in a.lower() for a in rep_ascii["lod_advice"]))
        self.assertTrue(any("non-manifold" in a.lower() for a in rep_ascii["lod_advice"]))

        # Binary STL (watertight tetrahedron) via safe off-C: absolute path
        p0, p1, p2, p3 = (0.0, 0.0, 0.0), (2.0, 0.0, 0.0), (0.0, 3.0, 0.0), (0.0, 0.0, 4.0)
        tet_bytes = _build_binary_stl([(p0, p2, p1), (p0, p1, p3), (p1, p2, p3), (p2, p0, p3)])
        bin_path = self.ws_root / "tet.stl"
        bin_path.write_bytes(tet_bytes)
        rep_bin = self._call_ok(path=str(bin_path))
        self.assertEqual(rep_bin["source"]["format"], "stl_binary")
        self.assertEqual(rep_bin["vertex_count"], 4)
        self.assertEqual(rep_bin["triangle_count"], 4)
        self.assertTrue(rep_bin["watertight"])
        self.assertEqual(rep_bin["extents"], [2.0, 3.0, 4.0])
        self.assertAlmostEqual(rep_bin["diagonal"], (4 + 9 + 16) ** 0.5, places=5)

    def test_analyze_obj_with_normals_uvs_and_materials_in_workspace(self):
        obj_text = (
            "o Panel\n"
            "usemtl Steel\n"
            "v 0 0 0\nv 4 0 0\nv 4 2 0\nv 0 2 0\n"
            "vt 0 0\nvt 1 0\nvt 1 1\nvt 0 1\n"
            "vn 0 0 1\n"
            "f 1/1/1 2/2/1 3/3/1 4/4/1\n"
        )
        (self.ws_root / "panel.obj").write_text(obj_text, encoding="utf-8")
        rep = self._call_ok(relative_path="panel.obj")
        self.assertEqual(rep["source"]["format"], "obj")
        self.assertEqual(rep["vertex_count"], 4)
        self.assertEqual(rep["triangle_count"], 2)  # quad fan-triangulated
        self.assertEqual(rep["normal_count"], 1)
        self.assertEqual(rep["uv_count"], 4)
        self.assertTrue(rep["has_normals"] and rep["has_uvs"])
        self.assertEqual(rep["material_count"], 1)
        self.assertEqual(rep["extents"], [4.0, 2.0, 0.0])

    def test_analyze_gltf_embedded_and_header_only_budget_tiers(self):
        # 1. Embedded glTF from procedural generator
        gen = main.invoke("procedural_3d_generate", {"shape": "cube", "size": 4, "format": "gltf"}, self.ctx)
        self.assertTrue(gen["ok"], gen)
        rep_emb = self._call_ok(relative_path=gen["relative_path"])
        self.assertEqual(rep_emb["source"]["format"], "gltf")
        self.assertEqual(rep_emb["triangle_count"], 12)
        self.assertTrue(rep_emb["topology_analyzed"])
        self.assertTrue(rep_emb["watertight"])
        self.assertEqual(rep_emb["extents"], [4.0, 4.0, 4.0])

        # 2. Header-only glTF files testing all 4 budget tier verdicts:
        #    14,000 (mobile_web), 45,000 (desktop_webgpu), 120,000 (hero_prop), 260,000 (exceeds_hero_prop)
        cases = [
            (14_000, "mobile_web", ["warn", "pass", "pass"]),
            (45_000, "desktop_webgpu", ["over_budget", "pass", "pass"]),
            (120_000, "hero_prop", ["over_budget", "over_budget", "pass"]),
            (260_000, "exceeds_hero_prop", ["over_budget", "over_budget", "over_budget"]),
        ]
        for tri_count, expected_rec, expected_statuses in cases:
            with self.subTest(tri_count=tri_count):
                doc = {
                    "asset": {"version": "2.0"},
                    "meshes": [{"primitives": [{"attributes": {"POSITION": 0, "NORMAL": 1, "TEXCOORD_0": 2}, "indices": 3}]}],
                    "materials": [{"name": "Mat0"}],
                    "buffers": [{"byteLength": 1024, "uri": "external.bin"}],
                    "accessors": [
                        {"componentType": 5126, "type": "VEC3", "count": tri_count // 2, "min": [-1, 0, -2], "max": [3, 5, 2]},
                        {"componentType": 5126, "type": "VEC3", "count": tri_count // 2},
                        {"componentType": 5126, "type": "VEC2", "count": tri_count // 2},
                        {"componentType": 5125, "type": "SCALAR", "count": tri_count * 3},
                    ],
                }
                fp = self.ws_root / f"tier_{tri_count}.gltf"
                fp.write_text(json.dumps(doc), encoding="utf-8")
                rep = self._call_ok(path=str(fp))
                self.assertEqual(rep["triangle_count"], tri_count)
                self.assertEqual(rep["normal_count"], tri_count // 2)
                self.assertEqual(rep["uv_count"], tri_count // 2)
                self.assertFalse(rep["topology_analyzed"])
                self.assertEqual(rep["extents"], [4.0, 5.0, 4.0])
                self.assertEqual(rep["recommended_tier"], expected_rec)
                self.assertEqual([b["status"] for b in rep["budgets"]], expected_statuses)
                self.assertEqual(len(rep["lod_targets"]), 3)
                self.assertTrue(rep["lod_advice"])

    def test_security_rejects_c_drive_traversal_symlinks_and_bad_args(self):
        # Missing / ambiguous arguments
        self.assertEqual(main.invoke("mesh_budget_analyze", {}, self.ctx)["error"]["code"], "tri.invalid")
        self.assertEqual(
            main.invoke("mesh_budget_analyze", {"asset_id": "a" * 32, "path": str(self.ws_root / "a.obj")}, self.ctx)["error"]["code"],
            "tri.invalid",
        )
        # C: drive & traversal rejected
        for bad in (r"C:\Users\mesh.obj", "c:/mesh.stl", "/mnt/c/mesh.glb", "../escape.obj"):
            res = main.invoke("mesh_budget_analyze", {"path": bad}, self.ctx)
            self.assertFalse(res["ok"], bad)
            self.assertEqual(res["error"]["code"], "tri.unsafe_path", res)

        for bad_rel in ("data/inbox/../evil.obj", "data/runtime/evil.glb", "../outside.stl"):
            res = main.invoke("mesh_budget_analyze", {"relative_path": bad_rel}, self.ctx)
            self.assertFalse(res["ok"], bad_rel)
            self.assertEqual(res["error"]["code"], "tri.unsafe_path", res)

        # Unsupported extension rejected
        txt_file = self.ws_root / "notes.txt"
        txt_file.write_text("hello", encoding="utf-8")
        self.assertEqual(main.invoke("mesh_budget_analyze", {"path": str(txt_file)}, self.ctx)["error"]["code"], "tri.invalid")

        # Symlink rejected (real symlink when OS allows, plus mocked lstat/junction guard)
        real_obj = self.ws_root / "real.obj"
        real_obj.write_text("v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n", encoding="utf-8")
        link_obj = self.ws_root / "link.obj"
        try:
            link_obj.symlink_to(real_obj)
        except OSError:
            with patch.object(mesh_budget.runtimes, "_is_symlink_or_junction", side_effect=lambda p: p.name == "real.obj"):
                res_sym = main.invoke("mesh_budget_analyze", {"path": str(real_obj)}, self.ctx)
            self.assertFalse(res_sym["ok"])
            self.assertEqual(res_sym["error"]["code"], "tri.unsafe_path")
        else:
            res_sym = main.invoke("mesh_budget_analyze", {"path": str(link_obj)}, self.ctx)
            self.assertFalse(res_sym["ok"])
            self.assertEqual(res_sym["error"]["code"], "tri.unsafe_path")

    def _reject(self, name, payload):
        (self.ws_root / name).write_bytes(payload)
        result = main.invoke("mesh_budget_analyze", {"relative_path": name}, dict(self.ctx, read_only=True))
        self.assertEqual(result.get("error", {}).get("code"), "tri.invalid", result)

    def test_stl_label_streaming_and_truncation(self):
        data = _build_binary_stl([((0, 0, 0), (1, 0, 0), (0, 1, 0))])
        data = b"solid facet normal".ljust(80) + data[80:]
        (self.ws_root / "label.stl").write_bytes(data)
        self.ctx["read_only"] = True
        self.assertEqual(self._call_ok(relative_path="label.stl")["source"]["format"], "stl_binary")
        with patch.object(mesh_budget, "MAX_TOPOLOGY_TRIANGLES", 0):
            self._reject("nan.stl", data[:96] + struct.pack("<f", float("nan")) + data[100:])
        self._reject("short.stl", data[:-1])
        self._reject("zero.stl", _build_binary_stl([]))
        facet = b"facet normal 0 0 1\nouter loop\nvertex 0 0 0\nvertex 1 0 0\nvertex 0 1 0\nendloop\nendfacet\n"
        self._reject("header.stl", facet + b"endsolid\n")
        self._reject("footer.stl", b"solid\n" + facet)
        self._reject("normal.stl", b"solid\n" + facet.replace(b"normal 0", b"normal NaN") + b"endsolid\n")
        self._reject("empty.stl", b"solid\nendsolid\n")

    def test_obj_face_references(self):
        vertices = b"v 0 0 0\nv 1 0 0\nv 0 1 0\nvn 0 0 1\n"
        self._reject("empty.obj", vertices)
        for face in (b"0", b"1/1", b"1//2", b"1//bad", b"1///1"):
            self._reject("bad.obj", vertices + b"f 2 3 " + face)
        (self.ws_root / "negative.obj").write_bytes(vertices + b"f -3//1 -2//1 -1//1")
        self.assertEqual(self._call_ok(relative_path="negative.obj")["triangle_count"], 1)

    def test_gltf_malformed_metadata_and_no_faces(self):
        position = {"count": 3, "type": "VEC3", "componentType": 5126}
        primitive = {"attributes": {"POSITION": 0}}
        doc = {"asset": {"version": "2.0"}, "accessors": [position], "meshes": [{"primitives": [primitive]}]}
        for change in ({"asset": {}}, {"buffers": 1}, {"meshes": [{"primitives": 1}]}):
            self._reject("bad.gltf", json.dumps(doc | change).encode())
        for change in ({"count": 2}, {"count": 4}, {"count": 10**400}, {"type": "SCALAR"},
                       {"min": [-1e308, 0, 0], "max": [1e308, 0, 0]}):
            self._reject("bad.gltf", json.dumps(doc | {"accessors": [position | change]}).encode())
        for change in ({"mode": 0}, {"mode": []}, {"indices": False}, {"indices": 0}):
            doc["meshes"][0]["primitives"] = [primitive | change]
            self._reject("bad.gltf", json.dumps(doc).encode())
        self._reject("deep.gltf", b"[" * 3000 + b"]" * 3000)

    def test_gltf_inline_view_and_index_bounds(self):
        raw = struct.pack("<9f3B", 0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 1, 3)
        buffer = {"byteLength": len(raw), "uri": "data:application/octet-stream;base64," + base64.b64encode(raw).decode()}
        doc = {"asset": {"version": "2.0"}, "buffers": [buffer],
               "bufferViews": [{"buffer": 0, "byteLength": 36}, {"buffer": 0, "byteOffset": 36, "byteLength": 3}],
               "accessors": [{"bufferView": 0, "count": 3, "type": "VEC3", "componentType": 5126},
                             {"bufferView": 1, "count": 3, "type": "SCALAR", "componentType": 5121}],
               "meshes": [{"primitives": [{"attributes": {"POSITION": 0}, "indices": 1}]}]}
        self._reject("index.gltf", json.dumps(doc).encode())
        del doc["meshes"][0]["primitives"][0]["indices"]
        doc["bufferViews"][0]["byteLength"] = 35
        self._reject("view.gltf", json.dumps(doc).encode())
        doc["bufferViews"][0]["byteLength"] = 36
        buffer["uri"] += "!"
        self._reject("encoding.gltf", json.dumps(doc).encode())

    def test_glb_container_lengths(self):
        body = json.dumps({"asset": {"version": "2.0"}, "meshes": [{"primitives": [{"attributes": {"POSITION": 0}}]}],
                           "accessors": [{"count": 3, "type": "VEC3", "componentType": 5126}]}).encode()
        body += b" " * (-len(body) % 4)
        for delta, tail in ((-4, b""), (0, b"x"), (0, struct.pack("<I4s", 16, b"BIN\x00"))):
            header = struct.pack("<4sIII4s", b"glTF", 2, 20 + len(body) + len(tail) + delta, len(body), b"JSON")
            self._reject("length.glb", header + body + tail)

    def test_windows_stream_and_drive_relative_paths(self):
        for key in ("relative_path", "path"):
            for value in ("mesh.txt:stream.obj", "E:mesh.obj", r"/\server\share\mesh.obj"):
                result = main.invoke("mesh_budget_analyze", {key: value}, self.ctx)
                self.assertEqual(result["error"]["code"], "tri.unsafe_path", result)

    def test_ui_strict_csp_and_budget_readout_present(self):
        html = (ROOT / "ui" / "index.html").read_text(encoding="utf-8")
        app_js = (ROOT / "ui" / "app.js").read_text(encoding="utf-8")
        css = (ROOT / "ui" / "shell.css").read_text(encoding="utf-8")

        # Strict CSP: explicit meta policy, zero <style>, zero style=, zero inline on*= handlers, zero innerHTML
        self.assertIn('http-equiv="Content-Security-Policy"', html)
        self.assertIn("default-src 'none'", html)
        self.assertIn("script-src 'self'", html)
        self.assertIn("style-src 'self'", html)
        self.assertNotIn("unsafe-inline", html)
        self.assertNotIn("unsafe-eval", html)
        self.assertNotIn("<style", html.lower())
        self.assertNotRegex(html, r"\sstyle\s*=")
        self.assertNotRegex(html, r"\son[a-z]+\s*=")
        self.assertNotIn("innerHTML", app_js)
        self.assertNotIn(".style.", app_js)

        self.assertIn('href="shell.css"', html)
        message = app_js.split("function renderMeshBudgetMessage", 1)[1].split("async function", 1)[0]
        for panel in ("budget-kpis", "budget-tiers", "budget-lods"):
            self.assertIn(panel, message)
        self.assertIn("$(id)?.replaceChildren()", message)

        # Budget panel wired cleanly
        self.assertIn("mesh_budget_analyze", html)
        self.assertIn("mesh_budget_analyze", app_js)
        self.assertIn("tabular-nums", css)

    def test_wave10_gltf_scene_graph_instancing_parent_child_trs_and_matrix_transforms(self):
        # Build a watertight unit tetrahedron mesh (4 vertices, 4 triangles) in [0,1]x[0,1]x[0,1]
        verts = [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)]
        tris = [(0, 2, 1), (0, 1, 3), (1, 2, 3), (2, 0, 3)]
        pos_bytes = b"".join(struct.pack("<3f", *v) for v in verts)
        idx_bytes = b"".join(struct.pack("<3H", *t) for t in tris)
        raw = pos_bytes + idx_bytes
        buf = {
            "byteLength": len(raw),
            "uri": "data:application/octet-stream;base64," + base64.b64encode(raw).decode("ascii"),
        }
        # Node 0 (parent): scale=[2, 2, 2], children=[1, 2]
        # Node 1 (child A): translation=[0, 0, 0], mesh=0 -> world [0..2, 0..2, 0..2]
        # Node 2 (child B): matrix translating by [5, 0, 0] in local space -> parent scale makes world +[10, 0, 0] -> [10..12, 0..2, 0..2]
        # Node 3 (child C, rotated 90 deg around Z): rotation=[0, 0, sin(45), cos(45)], translation=[0, 0, 0], mesh=0
        #   under identity root -> rotates (1,0,0) to (0,1,0) and (0,1,0) to (-1,0,0) -> x in [-1, 0], y in [0, 1], z in [0, 1]
        # Plus an unused mesh 1 NOT referenced by active scene 0 (must NOT be counted!)
        s45 = 0.5 ** 0.5
        mat_tx5 = [
            1.0, 0.0, 0.0, 0.0,
            0.0, 1.0, 0.0, 0.0,
            0.0, 0.0, 1.0, 0.0,
            5.0, 0.0, 0.0, 1.0,
        ]
        doc = {
            "asset": {"version": "2.0"},
            "scene": 0,
            "scenes": [
                {"nodes": [0, 3]},
                {"nodes": [4]},
            ],
            "nodes": [
                {"scale": [2.0, 2.0, 2.0], "children": [1, 2]},
                {"mesh": 0},
                {"matrix": mat_tx5, "mesh": 0},
                {"rotation": [0.0, 0.0, s45, s45], "mesh": 0},
                {"mesh": 1},
            ],
            "buffers": [buf],
            "bufferViews": [
                {"buffer": 0, "byteOffset": 0, "byteLength": len(pos_bytes)},
                {"buffer": 0, "byteOffset": len(pos_bytes), "byteLength": len(idx_bytes)},
            ],
            "accessors": [
                {"bufferView": 0, "componentType": 5126, "type": "VEC3", "count": 4, "min": [0, 0, 0], "max": [1, 1, 1]},
                {"bufferView": 1, "componentType": 5123, "type": "SCALAR", "count": 12},
            ],
            "meshes": [
                {"primitives": [{"attributes": {"POSITION": 0}, "indices": 1}]},
                {"primitives": [{"attributes": {"POSITION": 0}, "indices": 1}]},
            ],
        }
        fp = self.ws_root / "scene_instanced.gltf"
        fp.write_text(json.dumps(doc), encoding="utf-8")
        rep = self._call_ok(relative_path="scene_instanced.gltf")

        # 3 instances of mesh 0 (4 tris each) = 12 instanced tris; unused mesh 1 ignored!
        self.assertEqual(rep["mesh_count"], 3)
        self.assertEqual(rep["triangle_count"], 12)
        self.assertEqual(rep["vertex_count"], 12)
        # Topology computed ONCE per unique mesh -> still watertight with 0 degenerate / non-manifold edges!
        self.assertTrue(rep["topology_analyzed"])
        self.assertTrue(rep["watertight"])
        self.assertEqual(rep["degenerate_faces"], 0)
        self.assertEqual(rep["nonmanifold_edges"], 0)
        # World AABB spans [-1, 12] in X, [0, 2] in Y, [0, 2] in Z!
        self.assertEqual(rep["bounds_min"], [-1.0, 0.0, 0.0])
        self.assertEqual(rep["bounds_max"], [12.0, 2.0, 2.0])
        self.assertEqual(rep["extents"], [13.0, 2.0, 2.0])

        # Active scene=1 selects only node 4 (1 instance, identity bounds [0,1]^3)
        doc_s1 = dict(doc, scene=1)
        fp1 = self.ws_root / "scene_1.gltf"
        fp1.write_text(json.dumps(doc_s1), encoding="utf-8")
        rep1 = self._call_ok(relative_path="scene_1.gltf")
        self.assertEqual(rep1["triangle_count"], 4)
        self.assertEqual(rep1["extents"], [1.0, 1.0, 1.0])

        # Header-only glTF WITH scene graph transforms accessor min/max bounds accurately!
        hdr_doc = {
            "asset": {"version": "2.0"},
            "scene": 0,
            "scenes": [{"nodes": [0]}],
            "nodes": [
                {"translation": [10.0, 0.0, 0.0], "children": [1]},
                {"scale": [3.0, 2.0, 4.0], "mesh": 0},
            ],
            "buffers": [{"byteLength": 1024, "uri": "external.bin"}],
            "accessors": [
                {"componentType": 5126, "type": "VEC3", "count": 4, "min": [0, 0, 0], "max": [1, 1, 1]},
                {"componentType": 5123, "type": "SCALAR", "count": 12},
            ],
            "meshes": [{"primitives": [{"attributes": {"POSITION": 0}, "indices": 1}]}],
        }
        fp_hdr = self.ws_root / "scene_hdr.gltf"
        fp_hdr.write_text(json.dumps(hdr_doc), encoding="utf-8")
        rep_hdr = self._call_ok(relative_path="scene_hdr.gltf")
        self.assertFalse(rep_hdr["topology_analyzed"])
        self.assertEqual(rep_hdr["bounds_min"], [10.0, 0.0, 0.0])
        self.assertEqual(rep_hdr["bounds_max"], [13.0, 2.0, 4.0])
        self.assertEqual(rep_hdr["extents"], [3.0, 2.0, 4.0])

        # Cyclic node hierarchy must be rejected cleanly
        cyc_doc = dict(doc, scenes=[{"nodes": [0]}], nodes=[{"children": [1]}, {"children": [0], "mesh": 0}])
        self._reject("cycle.gltf", json.dumps(cyc_doc).encode("utf-8"))


if __name__ == "__main__":
    unittest.main()
