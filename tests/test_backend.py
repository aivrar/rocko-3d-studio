import base64
import hashlib
import json
import sqlite3
import struct
import sys
from pathlib import Path

import tempfile
import unittest
from contextlib import closing
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import main  # noqa: E402
import runner  # noqa: E402

SAVE = dict(name="Chair", image_ref="", seed=1, steps=12, texture_size=1024, target_faces=50000)

OPT_IN_PACKS = {
    "ashen_core": ("Apache-2.0", "Lightweight Python 3.14 ModernGL offscreen 3D renderer with trimesh mesh bridge (nkieswetter/ashen-engine, Copyright 2026 Nick — preserve NOTICE)"),
    "mcp_for_blender": ("GPL-3.0 (v2.4+) / MIT (<=v2.3.4)", "User-installed external Blender MCP & CC0 Poly Haven asset bridge (ahujasid/mcp-for-blender)"),
    "meshlab": ("GPL-3.0", "User-installed external MeshLab remeshing and filtering CLI (cnr-isti-vclab/meshlab)"),
    "hunyuan3d2": ("Tencent Community (regional opt-in; excludes EU/UK/KR)", "Opt-in high-resolution image/text-to-3D GPU backend (Tencent-Hunyuan/Hunyuan3D-2)"),
    "hy_motion": ("Tencent Community (regional opt-in; excludes EU/UK/KR)", "Opt-in text-to-3D character animation GPU backend (Tencent-Hunyuan/HY-Motion-1.0)"),
    "nerfstudio": ("Apache-2.0", "Opt-in NeRF training studio (nerfstudio-project/nerfstudio)"),
}
LEGACY_PACKS = set(
    "trellis2 triposr unirig sand3d img2threejs trimesh manifold3d open3d gsplat supersplat model_viewer".split()
)


def ctx(tmp_path):
    (tmp_path / "state").mkdir()
    db = tmp_path / "state" / "app.db"
    c = sqlite3.connect(db)
    c.executescript("CREATE TABLE app_state(id INTEGER PRIMARY KEY,state_json TEXT,state_revision INTEGER,"
                    "updated_at_ns INTEGER);INSERT INTO app_state VALUES(1,'{}',0,0);")
    c.commit()
    c.close()
    return {"app_id": "rocko-3d-studio", "db_path": str(db), "read_only": False, "job_id": "j",
            "gpu_device": 0, "gpu_lease_id": "lease", "report_progress": lambda p, m: None}


def call(ctx, tool, **a):
    return main.invoke(tool, a, ctx)


def add_image(ctx, data=b"png-bytes"):
    hx = hashlib.sha256(data).hexdigest()
    inbox = Path(ctx["db_path"]).parent.parent / "data" / "inbox"
    inbox.mkdir(parents=True)
    (inbox / (hx + ".png")).write_bytes(data)
    return "sha256:" + hx


def revision(ctx):
    with closing(sqlite3.connect(ctx["db_path"])) as c:
        return c.execute("SELECT state_revision FROM app_state WHERE id=1").fetchone()[0]


def fake_ok(app, image, out, p, device, report, tag, **k):
    (out / "model.glb").write_bytes(b"glTF" + bytes(20))
    (out / "positions.f32").write_bytes(bytes(36000))
    (out / "indices.u32").write_bytes(struct.pack("<3I", 0, 1, 2))
    (out / "meta.json").write_text("{}")


class BackendTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.context = ctx(Path(temp.name))

    def test_save_list_and_watermark(self):
        ctx = self.context
        r = call(ctx, "asset_save", **SAVE)
        assert r["ok"] and r["revision"] == 1 and revision(ctx) == 1
        r2 = call(ctx, "asset_save", asset_id=r["asset_id"], expected_revision=1, **{**SAVE, "name": "Chair 2"})
        assert r2["revision"] == 2 and revision(ctx) == 2
        assert [x["name"] for x in call(ctx, "asset_list")["assets"]] == ["Chair 2"]


    def test_conflict_readonly_invalid(self):
        ctx = self.context
        aid = call(ctx, "asset_save", **SAVE)["asset_id"]
        r = call(ctx, "asset_save", asset_id=aid, expected_revision=0, **SAVE)
        assert r["error"]["code"] == "tri.revision_conflict" and r["error"]["current_revision"] == 1
        assert call(ctx, "asset_save", **{**SAVE, "texture_size": 777})["error"]["code"] == "tri.invalid"
        assert call(ctx, "preflight", asset_id="../x")["error"]["code"] == "tri.invalid"
        ctx["read_only"] = True
        assert call(ctx, "asset_save", **SAVE)["error"]["code"] == "tri.read_only"


    def test_preflight_and_runtime_missing(self):
        ctx = self.context
        aid = call(ctx, "asset_save", **SAVE)["asset_id"]
        assert call(ctx, "preflight", asset_id=aid)["ready"] is False
        aid = call(ctx, "asset_save", **{**SAVE, "image_ref": add_image(ctx)})["asset_id"]
        msgs = [i["message"] for i in call(ctx, "preflight", asset_id=aid)["issues"]]
        assert any("Runtime missing" in m for m in msgs) and not any("Image" in m for m in msgs)
        assert call(ctx, "generate_3d", asset_id=aid)["error"]["code"] == "runtime.missing"
        assert call(ctx, "runtime_status")["ready"] is False
        ctx["gpu_lease_id"] = None
        assert call(ctx, "generate_3d", asset_id=aid)["error"]["code"] == "tri.gpu_lease_required"


    def test_generate_preview_export(self):
        ctx = self.context
        aid = call(ctx, "asset_save", **{**SAVE, "image_ref": add_image(ctx)})["asset_id"]
        self.enterContext(patch.object(runner, "missing", lambda d: []))
        self.enterContext(patch.object(runner, "run", fake_ok))
        g = call(ctx, "generate_3d", asset_id=aid)
        assert g["ok"] and g["relative_path"] == f"data/assets/{aid}/model.glb"
        assert call(ctx, "asset_list")["assets"][0]["status"] == "ready"
        got, off = b"", 0
        while True:
            r = call(ctx, "mesh_preview", asset_id=aid, part="positions", offset=off)
            assert len(r["base64"]) <= 24000 and r["vertex_count"] == 3000 and r["triangle_count"] == 1
            got += base64.b64decode(r["base64"])
            off = r["next_offset"]
            if r["done"]:
                break
        assert len(got) == 36000
        e = call(ctx, "asset_export", asset_id=aid)
        assert e["sha256"] == g["sha256"] and e["bytes"] == 24 and e["format"] == "glb"
        (Path(ctx["db_path"]).parent.parent / e["relative_path"]).write_bytes(b"glTFx")
        assert call(ctx, "asset_export", asset_id=aid)["error"]["code"] == "tri.integrity"


    def test_generate_failure_marks_failed(self):
        ctx = self.context
        aid = call(ctx, "asset_save", **{**SAVE, "image_ref": add_image(ctx)})["asset_id"]
        self.enterContext(patch.object(runner, "missing", lambda d: []))

        def boom(*a, **k):
            raise runner.JobError("exit 1")
        self.enterContext(patch.object(runner, "run", boom))
        assert call(ctx, "generate_3d", asset_id=aid)["error"]["code"] == "tri.generation_failed"
        assert call(ctx, "asset_list")["assets"][0]["status"] == "failed"
        assert call(ctx, "asset_export", asset_id=aid)["error"]["code"] == "tri.not_generated"

    @property
    def root(self):
        return Path(self.context["db_path"]).parent.parent

    def success(self, tool, **params):
        result = call(self.context, tool, **params)
        self.assertTrue(result["ok"], result)
        self.assertLess(len(json.dumps(result).encode()), 36000)
        manifest = json.loads((Path(__file__).parents[1] / "rocko-app.json").read_text())
        schema = next(t for t in manifest["tools"] if t["name"] == tool)
        self.check_output_keys(result, schema["output_schema"])
        return result

    def check_output_keys(self, value, schema):
        if isinstance(value, dict):
            properties = schema["properties"]
            self.assertFalse(value.keys() - properties.keys())
            self.assertFalse(set(schema.get("required", ())) - value.keys())
            for key, child in value.items():
                self.check_output_keys(child, properties[key])
        elif isinstance(value, list):
            for child in value:
                self.check_output_keys(child, schema["items"])

    def test_manifest_object_schemas_are_strict(self):
        manifest = json.loads((Path(__file__).parents[1] / "rocko-app.json").read_text())
        self.assertEqual(manifest["version"], "0.3.2")
        self.assertCountEqual([tool["name"] for tool in manifest["tools"]], main.TOOLS.keys())

        def check(schema):
            if schema["type"] == "object":
                self.assertIs(schema["additionalProperties"], False)
                for child in schema["properties"].values():
                    check(child)
            elif schema["type"] == "array":
                check(schema["items"])

        for tool in manifest["tools"]:
            with self.subTest(tool=tool["name"]):
                check(tool["input_schema"])
                check(tool["output_schema"])

    def test_catalog_and_plans(self):
        self.context["read_only"] = True
        packs = self.success("backend_catalog")["backends"]
        self.assertCountEqual([p["name"] for p in packs], LEGACY_PACKS | OPT_IN_PACKS.keys())
        for pack in packs:
            with self.subTest(backend=pack["name"]):
                self.assertFalse(pack["ready"])
                self.assertTrue(pack["missing"])
                if pack["name"] in OPT_IN_PACKS:
                    self.assertEqual((pack["license"], pack["role"]), OPT_IN_PACKS[pack["name"]])
                    self.assertTrue(pack["opt_in_notice"])
                else:
                    self.assertNotIn("opt_in_notice", pack)
                if pack["name"] in {"hunyuan3d2", "hy_motion"}:
                    for region in ("EU", "UK", "KR"):
                        self.assertIn(region, pack["opt_in_notice"])
        for engine in ("sand3d", "img2threejs"):
            self.assertTrue(self.success("procedural_3d_generate", backend=engine)["plan"])
        self.assertFalse(call(self.context, "procedural_3d_generate")["ok"])
        self.assertFalse((self.root / "data").exists())

    def test_catalog_staging_uses_file_metadata(self):
        runtime = self.root / "data/runtime"
        for name in (LEGACY_PACKS | OPT_IN_PACKS.keys()) - {"trellis2"}:
            folder = runtime / name
            folder.mkdir(parents=True)
            marker = "model-viewer.min.js" if name == "model_viewer" else "entrypoint"
            (folder / marker).write_text("raise AssertionError('backend marker was executed')")
            if name in {"triposr", "unirig"}:
                (folder / "weights").write_bytes(b"fixture")
        for relative in ("venv/bin/python", "src/source", "cache/hf/hub/weights"):
            path = runtime / relative
            path.parent.mkdir(parents=True)
            path.touch()
        with patch.object(Path, "open", side_effect=AssertionError("probe read a file")), \
                patch("subprocess.Popen", side_effect=AssertionError("probe launched a process")):
            result = call(self.context, "backend_catalog")
        self.assertTrue(result["ok"], result)
        self.assertEqual(len(result["backends"]), 17)
        self.assertTrue(all(p["ready"] and not p["missing"] for p in result["backends"]))
        (runtime / "ashen_core/entrypoint").write_bytes(b"")
        plan = self.success("ashen_render_plan", shape="cube")
        self.assertEqual(plan["backend"]["missing"], ["entrypoint"])
        (runtime / "ashen_core/entrypoint").write_text("locally staged")
        plan = self.success("ashen_render_plan", shape="cube")
        self.assertTrue(plan["ready"])
        self.assertEqual(plan["backend"], next(
            p for p in self.success("backend_catalog")["backends"] if p["name"] == "ashen_core"
        ))

    def test_ashen_procedural_plan(self):
        self.context["read_only"] = True
        params = dict(shape="pyramid", size=4, width=800, height=600,
                      camera={"position": [2, 3, 4], "fov_degrees": 55}, light={"intensity": 0.5})
        plan = self.success("ashen_render_plan", **params)
        self.assertEqual(plan, self.success("ashen_render_plan", **params))
        self.assertFalse(plan["ready"])
        self.assertEqual(plan["backend"]["name"], "ashen_core")
        self.assertIn("NOTICE", plan["backend"]["opt_in_notice"])
        self.assertEqual(plan["source"]["shape"], "pyramid")
        self.assertEqual(plan["source"]["size"], 4)
        self.assertEqual(plan["source"]["vertices"][0], [-2, -2, -2])
        self.assertEqual(len(plan["source"]["faces"]), 6)
        self.assertEqual((plan["width"], plan["height"]), (800, 600))
        self.assertEqual(plan["camera"], {"position": [2, 3, 4], "target": [0, 0, 0], "fov_degrees": 55})
        self.assertEqual(plan["light"], {"direction": [-1, -2, -3], "intensity": 0.5})
        self.assertEqual(plan["bridge"]["call"], "ashen_core.geometry.triangles(vertices, faces)")
        self.assertTrue(plan["bridge"]["steps"] and plan["plan"])
        self.assertFalse((self.root / "data").exists())

    def test_ashen_mesh_plans(self):
        inbox = self.root / "data/inbox"
        inbox.mkdir(parents=True)
        for extension in ("obj", "glb", "stl", "OBJ"):
            path = inbox / ("fixture." + extension)
            path.touch()
            with self.subTest(extension=extension):
                relative_path = path.relative_to(self.root).as_posix()
                with patch.object(Path, "open", side_effect=AssertionError("planner opened a file")), \
                        patch("subprocess.Popen", side_effect=AssertionError("planner ran a process")):
                    result = call(self.context, "ashen_render_plan", relative_path=relative_path)
                self.assertEqual(result, self.success("ashen_render_plan", relative_path=relative_path))
                self.assertEqual(result["source"], {"relative_path": relative_path, "format": extension.lower()})
                self.assertIn("trimesh", result["bridge"]["steps"][0])
        generated = self.success("procedural_3d_generate")
        self.success("ashen_render_plan", relative_path=generated["relative_path"])
        asset_path = f"data/assets/{'a' * 32}/model.glb"
        (self.root / asset_path).parent.mkdir(parents=True)
        (self.root / asset_path).touch()
        self.assertEqual(self.success("ashen_render_plan", relative_path=asset_path)["source"]["format"], "glb")

    def test_ashen_rejects_invalid_inputs(self):
        inbox = self.root / "data/inbox"
        inbox.mkdir(parents=True)
        (inbox / "mesh.obj").touch()
        (inbox / "mesh.ply").touch()
        (inbox / "directory.stl").mkdir()
        invalid = [
            {}, {"shape": "sphere"}, {"shape": None}, {"relative_path": []},
            {"shape": "cube", "relative_path": "data/inbox/mesh.obj"},
            {"relative_path": "data/inbox/mesh.obj", "size": 2},
        ]
        invalid += [{"relative_path": path} for path in (
            "data/inbox/missing.obj", "data/inbox/mesh.ply", "data/inbox/directory.stl",
            "data/inbox/../inbox/mesh.obj", str(inbox / "mesh.obj"), "https://example.org/mesh.obj",
            r"data\inbox\mesh.obj",
        )]
        invalid += [dict(shape="cube", **options) for options in (
            {"size": 0}, {"size": True}, {"size": 1001}, {"shape_scale": 3}, {"width": 4097}, {"height": 1.5},
            {"camera": []}, {"camera": {"extra": 3}}, {"camera": {"target": [1, 2]}},
            {"camera": {"target": [0, False, 0]}}, {"camera": {"position": [0, 0, 0]}},
            {"camera": {"position": [10**1000, 0, 0]}}, {"camera": {"fov_degrees": float("nan")}},
            {"camera": {"fov_degrees": 180}}, {"light": "sun"}, {"light": {"position": [1, 2, 3]}},
            {"light": {"direction": [0, 0, 0]}}, {"light": {"direction": [1, "2", 3]}},
            {"light": {"intensity": float("inf")}}, {"light": {"intensity": -1}},
        )]
        for arguments in invalid:
            with self.subTest(arguments=arguments):
                result = call(self.context, "ashen_render_plan", **arguments)
                self.assertEqual(result.get("error", {}).get("code"), "tri.invalid", result)

    def test_ashen_rejects_symlinked_inputs_and_markers(self):
        external = self.root / "elsewhere"
        external.mkdir()
        mesh = external / "mesh.obj"
        mesh.touch()
        marker = external / "entrypoint"
        marker.write_text("fixture")
        inbox = self.root / "data/inbox"
        inbox.mkdir(parents=True)
        runtime = self.root / "data/runtime"
        runtime.mkdir()
        nerfstudio = runtime / "nerfstudio"
        nerfstudio.mkdir()
        try:
            (inbox / "link.obj").symlink_to(mesh)
            (self.root / "data/procedural").symlink_to(external, target_is_directory=True)
            (runtime / "ashen_core").symlink_to(external, target_is_directory=True)
            (nerfstudio / "entrypoint").symlink_to(marker)
        except OSError as error:
            self.skipTest(f"symlinks unavailable: {error}")
        for path in ("data/inbox/link.obj", "data/procedural/mesh.obj"):
            self.assertEqual(call(self.context, "ashen_render_plan", relative_path=path)["error"]["code"], "tri.invalid")
        packs = {p["name"]: p for p in self.success("backend_catalog")["backends"]}
        for name in ("ashen_core", "nerfstudio"):
            self.assertFalse(packs[name]["ready"])
            self.assertEqual(packs[name]["missing"], ["entrypoint"])

    def test_rig(self):
        aid = self.success("asset_save", **{**SAVE, "image_ref": add_image(self.context)})["asset_id"]
        with patch.object(runner, "missing", return_value=[]), patch.object(runner, "run", fake_ok):
            export = self.success("generate_3d", asset_id=aid)
        self.assertFalse(self.success("rig_plan", asset_id=aid)["ready"])
        folder = self.root / "data/runtime/unirig"
        folder.mkdir(parents=True)
        for name in ("entrypoint", "weights"):
            (folder / name).write_bytes(b"fixture")
        self.assertTrue(self.success("rig_plan", asset_id=aid)["ready"])
        self.assertFalse(call(self.context, "rig_plan", asset_id=aid, max_bones=257)["ok"])
        (self.root / export["relative_path"]).write_bytes(b"changed")
        self.assertEqual(call(self.context, "rig_plan", asset_id=aid)["error"]["code"], "tri.integrity")

    def test_mesh_roundtrip(self):
        for shape, count in (("cube", 12), ("pyramid", 6)):
            mesh = self.success("procedural_3d_generate", shape=shape, size=4)
            report = self.success("mesh_repair", relative_path=mesh["relative_path"])
            self.assertTrue(report["watertight"] and report["winding_consistent"])
            self.assertEqual(report["bounds_min"], [-2]*3)
            self.assertEqual(report["triangle_count"], count)
            out = self.success("procedural_3d_generate", shape=shape, format="gltf")
            raw = (self.root / out["relative_path"]).read_bytes()
            self.assertEqual(hashlib.sha256(raw).hexdigest(), out["sha256"])
            buf = json.loads(raw)["buffers"][0]
            self.assertEqual(len(base64.b64decode(buf["uri"].split(",")[1])), buf["byteLength"])
            self.assertEqual(buf["byteLength"], report["vertex_count"]*12 + count*6)

    def test_stl_and_invalid_input(self):
        folder = self.root / "data/inbox"
        folder.mkdir(parents=True)
        path = folder / "one.stl"
        for payload in (b"solid\nfacet normal 0 0 1\nouter loop\nvertex 0 0 0\nvertex 1 0 0\n"
                        b"vertex 0 1 0\nendloop\nendfacet\nendsolid",
                        bytes(80)+struct.pack("<I12fH", 1, 0,0,1, 0,0,0, 1,0,0, 0,1,0, 0)):
            path.write_bytes(payload)
            report = self.success("mesh_repair", relative_path="data/inbox/one.stl")
            self.assertFalse(report["watertight"])
            self.assertEqual(report["boundary_edges"], 3)
            self.assertEqual(report["normal_count"], 1)
        (folder / "bad.obj").write_text("v 0 0 0\nf 1 2 3")
        for name in ("bad.obj", "../inbox/one.stl"):
            self.assertFalse(call(self.context, "mesh_repair", relative_path="data/inbox/"+name)["ok"])

    def test_splats(self):
        folder = self.root / "data/inbox"
        folder.mkdir(parents=True)
        path = folder / "cloud.splat"
        path.write_bytes(bytes(64))
        self.assertEqual(self.success("splat_inspect", relative_path="data/inbox/cloud.splat")["vertex_count"], 2)
        path.write_bytes(bytes(33))
        self.assertFalse(call(self.context, "splat_inspect", relative_path="data/inbox/cloud.splat")["ok"])
        (folder / "cloud.ply").write_bytes(b"ply\nformat ascii 1.0\nelement vertex 1\nproperty float x\n"
                                         b"property float y\nproperty float z\nend_header\n1 2 3\n")
        report = self.success("splat_inspect", relative_path="data/inbox/cloud.ply")
        self.assertEqual(report["properties"], ["x", "y", "z"])
        self.assertFalse(report["gaussian"])

    def test_procedural_attaches_glb_and_preview_to_asset(self):
        missing = call(self.context, "procedural_3d_generate", shape="cube", asset_id="0" * 32)
        self.assertFalse(missing["ok"])
        self.assertEqual(missing["error"]["code"], "tri.not_found")
        saved = self.success("asset_save", name="Procedural Cube", image_ref="", seed=1,
                             steps=12, texture_size=1024, target_faces=10000)
        aid = saved["asset_id"]
        gen = self.success("procedural_3d_generate", shape="cube", size=2, format="obj", asset_id=aid)
        self.assertEqual(gen["asset_id"], aid)
        self.assertEqual(gen["asset_relative_path"], f"data/assets/{aid}/model.glb")
        glb_path = self.root / gen["asset_relative_path"]
        self.assertTrue(glb_path.read_bytes().startswith(b"glTF"))
        exported = self.success("asset_export", asset_id=aid)
        self.assertEqual(exported["sha256"], gen["asset_sha256"])
        pos = self.success("mesh_preview", asset_id=aid, part="positions", offset=0)
        idx = self.success("mesh_preview", asset_id=aid, part="indices", offset=0)
        self.assertEqual(len(base64.b64decode(pos["base64"])), 8 * 12)
        self.assertEqual(len(base64.b64decode(idx["base64"])), 12 * 12)
        rig = self.success("rig_plan", asset_id=aid, skeleton="generic")
        self.assertEqual(rig["sha256"], gen["asset_sha256"])
        mats = self.success("mesh_preview", asset_id=aid, part="materials", offset=0)
        self.assertEqual(mats["base64"], "")
        self.assertTrue(mats["done"])

    def test_valkyrie_drone_showcase_mesh_and_pbr_glb(self):
        saved = self.success("asset_save", name="Valkyrie MK-IV Recon Drone", image_ref="", seed=42,
                             steps=12, texture_size=2048, target_faces=50000)
        aid = saved["asset_id"]
        gen = self.success("procedural_3d_generate", shape="valkyrie_drone", size=2, format="obj", asset_id=aid)
        self.assertGreaterEqual(gen["triangle_count"], 2500)
        self.assertLessEqual(gen["triangle_count"], 8000)
        report = self.success("mesh_repair", relative_path=gen["relative_path"])
        self.assertTrue(report["watertight"])
        self.assertTrue(report["winding_consistent"])
        self.assertEqual(report["degenerate_faces"], 0)
        self.assertEqual(report["boundary_edges"], 0)
        self.assertEqual(report["nonmanifold_edges"], 0)

        # Verify multi-material PBR GLB header & embedded glTF JSON
        glb_bytes = (self.root / gen["asset_relative_path"]).read_bytes()
        self.assertTrue(glb_bytes.startswith(b"glTF"))
        json_len = struct.unpack_from("<I", glb_bytes, 12)[0]
        doc = json.loads(glb_bytes[20:20 + json_len].decode("utf-8"))
        self.assertEqual(len(doc["materials"]), 5)
        self.assertEqual(len(doc["meshes"][0]["primitives"]), 5)
        for prim in doc["meshes"][0]["primitives"]:
            self.assertIn("NORMAL", prim["attributes"])
            self.assertIn("POSITION", prim["attributes"])

        # Verify streamed materials.u8 matches triangle_count
        mat_bytes, off = b"", 0
        while True:
            r = self.success("mesh_preview", asset_id=aid, part="materials", offset=off)
            mat_bytes += base64.b64decode(r["base64"])
            off = r["next_offset"]
            if r["done"]:
                break
        self.assertEqual(len(mat_bytes), gen["triangle_count"])
        self.assertEqual(set(mat_bytes), {0, 1, 2, 3, 4})

        exported = self.success("asset_export", asset_id=aid)
        self.assertEqual(exported["sha256"], gen["asset_sha256"])
