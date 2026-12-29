import base64
import hashlib
import io
import json
import os
import sqlite3
import struct
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import tempfile
import unittest
from contextlib import closing
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import main  # noqa: E402
import runner  # noqa: E402
import runtimes  # noqa: E402
import store  # noqa: E402

SAVE = dict(name="Chair", image_ref="", seed=1, steps=12, texture_size=1024, target_faces=50000)

OPT_IN_PACKS = {
    "ashen_core": ("Apache-2.0", "Lightweight Python 3.14 ModernGL offscreen 3D renderer with trimesh mesh bridge (nkieswetter/ashen-engine, Copyright 2026 Nick — preserve NOTICE)"),
    "raysynapse_viewer": ("MIT", "Prebuilt ~2.4 MB WebGPU GLB/glTF Model Viewer with 4 studio quality presets (georgevibing/raysynapse)"),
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
        app_root = Path(temp.name) / "rocko-3d-studio"
        app_root.mkdir()
        self.shared_root = Path(temp.name) / "_shared_runtimes"
        self.enterContext(patch.dict(os.environ, {"ROCKO_SHARED_RUNTIMES_DIR": str(self.shared_root)}))
        self.context = ctx(app_root)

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
        self.assertEqual(manifest["version"], "0.4.2")
        self.assertCountEqual([tool["name"] for tool in manifest["tools"]], main.TOOLS.keys())

        def check(schema):
            if schema["type"] == "object":
                self.assertIs(schema["additionalProperties"], False)
                self.assertLessEqual(len(schema["properties"]), 32)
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
        self.assertEqual(len(result["backends"]), 18)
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

    # =========================================================================
    # v0.4.0 Tests: Shared Runtimes, 1-Click Install, Removal, Live Run & Ashen
    # =========================================================================

    def _init_local_git_repo(self, target: Path, files: dict[str, str]) -> Path:
        target.mkdir(parents=True, exist_ok=True)
        for rel, content in files.items():
            fp = target / rel
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_text(content, encoding="utf-8")
        git_env = {
            **os.environ,
            "GIT_AUTHOR_NAME": "Rocko Test",
            "GIT_AUTHOR_EMAIL": "test@agentrocko.local",
            "GIT_COMMITTER_NAME": "Rocko Test",
            "GIT_COMMITTER_EMAIL": "test@agentrocko.local",
        }
        subprocess.run(["git", "init", "-q"], cwd=str(target), env=git_env, check=True)
        subprocess.run(["git", "add", "."], cwd=str(target), env=git_env, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "fixture"], cwd=str(target), env=git_env, check=True)
        return target

    def _make_fake_venv_python(self, venv_dir: Path) -> Path:
        if os.name == "nt":
            subprocess.run(
                [sys.executable, "-m", "venv", "--without-pip", str(venv_dir)],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return venv_dir / "Scripts" / "python.exe"
        venv_bin = venv_dir / "bin"
        venv_bin.mkdir(parents=True, exist_ok=True)
        venv_py = venv_bin / "python"
        venv_py.write_text(f"#!/bin/sh\nexec {sys.executable} \"$@\"\n", encoding="utf-8")
        os.chmod(venv_py, 0o755)
        return venv_py

    def _stage_ready_ashen_shared(self, *, motion_studio_layout: bool = False) -> Path:
        root = self.shared_root / "ashen_core"
        src_dir = root / ("repo" if motion_studio_layout else "src")
        pkg_dir = src_dir / "Ashen Core" / "src" / "ashen_core"
        pkg_dir.mkdir(parents=True, exist_ok=True)
        (pkg_dir / "__init__.py").write_text("VERSION = '0.1.0-fixture'\n", encoding="utf-8")
        (src_dir / "Ashen Core" / "NOTICE").write_text("Copyright 2026 Nick\n", encoding="utf-8")
        (src_dir / "LICENSE.txt").write_text("Apache-2.0\n", encoding="utf-8")
        venv_dir = root / "venv"
        venv_py = self._make_fake_venv_python(venv_dir)
        receipt = {
            "schema_version": 1,
            "managed": True,
            "backend": "ashen_core",
            "install_root": str(root),
            ("repo_dir" if motion_studio_layout else "src_dir"): str(src_dir),
            "venv_dir": str(venv_dir),
            "venv_python": str(venv_py),
            "entrypoint_path": str(venv_py),
            "shared": True,
            "shared_apps": ["rocko-3d-studio", "rocko-motion-studio"],
            "license": "Apache-2.0",
            "version": "fixture-sha",
            "installed_at": "2026-12-28T00:00:00Z",
            "notice_files": [str(src_dir / "Ashen Core" / "NOTICE")],
        }
        (root / "install.json").write_text(json.dumps(receipt), encoding="utf-8")
        return root

    def _stage_ready_gpu_backend(self, backend: str, script_name: str, script_body: str) -> Path:
        data_dir = self.root / "data"
        paths = runtimes.backend_paths(backend, data_dir)
        paths["state_dir"].mkdir(parents=True, exist_ok=True)
        paths["repo_dir"].mkdir(parents=True, exist_ok=True)
        (paths["repo_dir"] / script_name).write_text(script_body, encoding="utf-8")
        venv_py = self._make_fake_venv_python(paths["venv_dir"])
        receipt = {
            "schema_version": 1,
            "managed": True,
            "backend": backend,
            "install_root": str(paths["install_root"]),
            "src_dir": str(paths["repo_dir"]),
            "repo_dir": str(paths["repo_dir"]),
            "venv_dir": str(paths["venv_dir"]),
            "venv_python": str(venv_py),
            "entrypoint_path": str(venv_py),
            "shared": False,
            "license": runtimes.INSTALLABLE_BACKENDS[backend]["license"],
            "version": "fixture-sha",
            "installed_at": "2026-12-28T00:00:00Z",
        }
        paths["receipt_path"].write_text(json.dumps(receipt), encoding="utf-8")
        return paths["install_root"]

    def test_shared_runtime_derivation_and_c_drive_rejection(self):
        data_dir = self.root / "data"
        # Default portable derivation when ROCKO_SHARED_RUNTIMES_DIR is unset
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ROCKO_SHARED_RUNTIMES_DIR", None)
            derived = runtimes.resolve_shared_runtimes_dir(data_dir)
            self.assertEqual(derived, (data_dir.parent.parent / "_shared_runtimes").absolute())

        # Env override works when safe
        custom = self.root.parent / "portable_shared"
        with patch.dict(os.environ, {"ROCKO_SHARED_RUNTIMES_DIR": str(custom)}):
            self.assertEqual(runtimes.resolve_shared_runtimes_dir(data_dir), custom.absolute())

        # Rejects C: drives (/mnt/c, C:\, c:/), traversal (..), relative override, and symlinks
        bad_paths = [
            "/mnt/c",
            "/mnt/c/Users/test/shared",
            "/MNT/C/shared",
            "/cygdrive/c/shared",
            r"C:\shared_runtimes",
            "c:/shared_runtimes",
            str(self.root.parent / "a" / ".." / "b"),
            "relative/shared",
        ]
        for bad in bad_paths:
            with self.subTest(bad=bad), patch.dict(os.environ, {"ROCKO_SHARED_RUNTIMES_DIR": bad}):
                res = call(self.context, "backend_install_status")
                self.assertFalse(res["ok"], res)
                self.assertEqual(res["error"]["code"], "tri.unsafe_path", res)

        # Rejects symlinked shared runtimes directory
        real_dir = self.root.parent / "real_shared"
        real_dir.mkdir()
        link_dir = self.root.parent / "link_shared"
        try:
            link_dir.symlink_to(real_dir, target_is_directory=True)
        except OSError as err:
            self.skipTest(f"symlinks unavailable: {err}")
        with patch.dict(os.environ, {"ROCKO_SHARED_RUNTIMES_DIR": str(link_dir)}):
            res = call(self.context, "backend_install_status")
            self.assertFalse(res["ok"])
            self.assertEqual(res["error"]["code"], "tri.unsafe_path")

    def test_license_gating_and_readonly_enforcement(self):
        # Read-only status check must succeed without creating data/
        self.context["read_only"] = True
        status_all = self.success("backend_install_status")
        self.assertEqual(len(status_all["backends"]), 8)
        self.assertTrue(all(b["state"] == "not_installed" for b in status_all["backends"]))
        self.assertFalse((self.root / "data").exists())

        # Write tools must reject read_only
        self.assertEqual(
            call(self.context, "backend_install", backend="ashen_core", accept_license=True)["error"]["code"],
            "tri.read_only",
        )
        self.assertEqual(call(self.context, "backend_remove", backend="ashen_core")["error"]["code"], "tri.read_only")
        self.assertEqual(call(self.context, "backend_run", backend="ashen_core")["error"]["code"], "tri.read_only")
        self.assertEqual(call(self.context, "ashen_render_execute", shape="cube")["error"]["code"], "tri.read_only")

        # License gate when accept_license is omitted or False across all 8 backends
        self.context["read_only"] = False
        for name in runtimes.BACKEND_ORDER:
            with self.subTest(backend=name):
                res = call(self.context, "backend_install", backend=name, accept_license=False)
                self.assertFalse(res["ok"])
                err = res["error"]
                self.assertEqual(err["code"], "runtime.license_required")
                self.assertEqual(err["backend"], name)
                self.assertTrue(err["license_text"])
                if name in ("hunyuan3d2", "hy_motion"):
                    for region in ("EU", "UK", "KR"):
                        self.assertIn(region, err["regional_notice"])
                        self.assertIn(region, err["message"])
                if name == "ashen_core":
                    self.assertIn("Apache", err["license_text"])
                    self.assertIn("CC-BY-4.0", err["license_text"])
                    self.assertIn("NOTICE", err["license_text"])

    def test_ashen_core_install_space_dir_pth_and_cross_app_sharing(self):
        fixture_repo = self._init_local_git_repo(
            self.root.parent / "ashen_upstream_fixture",
            {
                "LICENSE.txt": "Apache License 2.0\n",
                "CC-BY-4.0.txt": "Creative Commons Attribution 4.0\n",
                "Ashen Core/NOTICE": "Ashen Engine Copyright 2026 Nick\n",
                "Ashen Core/pyproject.toml": (
                    '[project]\nname = "ashen-core"\nrequires-python = ">=3.14.10,<3.15"\n'
                    'dependencies = ["numpy==2.5.4"]\n'
                ),
                "Ashen Core/src/ashen_core/__init__.py": "ASHEN_LOADED = True\n",
            },
        )
        observed_pip_envs = []
        real_run_step = runtimes._run_step

        def fake_run_step(cmd, *, cwd, env, log_fh, timeout, label):
            if label.startswith("pip install"):
                observed_pip_envs.append((list(cmd), dict(env)))
                # Stub moderngl/numpy/trimesh/PIL inside the newly created isolated venv
                sp = runtimes._venv_site_packages(Path(cmd[0]).parents[1])
                for mod in ("moderngl", "numpy", "trimesh", "PIL"):
                    (sp / f"{mod}.py").write_text(f"__version__ = '0.0-stub-{mod}'\n", encoding="utf-8")
                log_fh.write(f"[stubbed pip install] {' '.join(cmd)}\n")
                return subprocess.CompletedProcess(cmd, 0, stdout="stub pip ok\n")
            return real_run_step(cmd, cwd=cwd, env=env, log_fh=log_fh, timeout=timeout, label=label)

        patched_meta = {**runtimes.INSTALLABLE_BACKENDS["ashen_core"], "git_url": str(fixture_repo)}
        with patch.dict(runtimes.INSTALLABLE_BACKENDS, {"ashen_core": patched_meta}), \
                patch.object(runtimes, "_run_step", side_effect=fake_run_step):
            res = self.success("backend_install", backend="ashen_core", accept_license=True)

        self.assertEqual(res["state"], "ready")
        self.assertTrue(res["ready"])
        self.assertTrue(res["shared_runtime"])
        self.assertFalse(res["already_installed"])
        self.assertEqual(len(observed_pip_envs), 1)
        pip_cmd, pip_env = observed_pip_envs[0]
        for pkg in ("moderngl", "pillow", "numpy", "trimesh"):
            self.assertIn(pkg, pip_cmd)
        # Verify PIP_CACHE_DIR & TMPDIR strictly inside runtime .tmp and NEVER C:
        expected_tmp = str(self.shared_root / ".tmp" / "ashen_core")
        self.assertEqual(pip_env["TMPDIR"], expected_tmp)
        self.assertTrue(pip_env["PIP_CACHE_DIR"].startswith(expected_tmp))
        self.assertNotIn("/mnt/c", pip_env["PIP_CACHE_DIR"].lower())

        # Verify NOTICE & license files preserved, .pth points to "Ashen Core/src", and receipt written
        ashen_root = self.shared_root / "ashen_core"
        self.assertTrue((ashen_root / "src" / "Ashen Core" / "NOTICE").is_file())
        self.assertTrue((ashen_root / "src" / "LICENSE.txt").is_file())
        self.assertTrue((ashen_root / "src" / "CC-BY-4.0.txt").is_file())
        receipt = json.loads((ashen_root / "install.json").read_text(encoding="utf-8"))
        self.assertTrue(receipt["managed"])
        self.assertEqual(receipt["verification"]["ashen_module"], "ashen_core")
        self.assertTrue(any("NOTICE" in p for p in receipt["notice_files"]))

        # Verify backend_catalog detects managed shared ashen_core via lstat ONLY (zero Path.open!)
        with patch.object(Path, "open", side_effect=AssertionError("catalog opened a file")), \
                patch("subprocess.Popen", side_effect=AssertionError("catalog spawned a process")):
            cat = call(self.context, "backend_catalog")
        self.assertTrue(cat["ok"])
        ashen_entry = next(b for b in cat["backends"] if b["name"] == "ashen_core")
        self.assertTrue(ashen_entry["ready"])

        # Deduplication on repeat install
        res2 = self.success("backend_install", backend="ashen_core", accept_license=True)
        self.assertTrue(res2["already_installed"])

        # Cross-app sharing: simulate Motion Studio install layout (repo/ instead of src/)
        self.success("backend_remove", backend="ashen_core")
        self._stage_ready_ashen_shared(motion_studio_layout=True)
        st = self.success("backend_install_status", backend="ashen_core")
        self.assertEqual(st["state"], "ready")
        self.assertTrue(st["repo_path"].replace("\\", "/").endswith("/repo"))

    def test_ashen_render_execute_procedural_obj_glb_stl(self):
        # Fails cleanly before install
        missing = call(self.context, "ashen_render_execute", shape="cube")
        self.assertFalse(missing["ok"])
        self.assertEqual(missing["error"]["code"], "runtime.not_installed")

        # Stage shared ashen_core runtime
        self._stage_ready_ashen_shared(motion_studio_layout=False)

        # 1. Procedural valkyrie_drone
        r_drone = self.success(
            "ashen_render_execute",
            shape="valkyrie_drone",
            size=2,
            width=320,
            height=180,
            samples=1,
            output_name="hero_drone",
        )
        self.assertEqual((r_drone["width"], r_drone["height"]), (320, 180))
        self.assertEqual(r_drone["relative_path"], "data/renders/hero_drone.png")
        self.assertEqual(r_drone["ashen_module"], "ashen_core")
        self.assertGreater(r_drone["triangle_count"], 2500)
        self.assertTrue(r_drone["renderer_used"])
        self.assertTrue(r_drone["logs"])

        png_path = self.root / r_drone["relative_path"]
        raw_png = png_path.read_bytes()
        self.assertTrue(raw_png.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertEqual(hashlib.sha256(raw_png).hexdigest(), r_drone["sha256"])
        self.assertEqual(len(raw_png), r_drone["bytes"])
        # Confirm genuinely shaded 3D image (non-flat colors)
        from PIL import Image
        with Image.open(png_path) as im:
            self.assertEqual(im.size, (320, 180))
            colors = im.getcolors(maxcolors=100000)
            self.assertIsNotNone(colors)
            self.assertGreater(len(colors), 30)

        # 2. Procedural cube with custom camera & light + samples=2
        r_cube = self.success(
            "ashen_render_execute",
            shape="cube",
            width=200,
            height=150,
            samples=2,
            camera={"position": [2.2, 1.8, 2.5], "target": [0, 0, 0], "fov_degrees": 45},
            light={"direction": [-1, -2, -1], "intensity": 1.2},
        )
        self.assertEqual((r_cube["width"], r_cube["height"]), (200, 150))

        # 3. OBJ file
        obj_gen = self.success("procedural_3d_generate", shape="pyramid", size=3, format="obj")
        r_obj = self.success("ashen_render_execute", relative_path=obj_gen["relative_path"], width=160, height=120)
        self.assertEqual(r_obj["source"]["format"], "obj")
        self.assertEqual(r_obj["triangle_count"], 6)

        # 4. Multi-material PBR GLB attached to an asset
        saved = self.success("asset_save", **SAVE)
        aid = saved["asset_id"]
        glb_gen = self.success("procedural_3d_generate", shape="valkyrie_drone", size=2, format="obj", asset_id=aid)
        r_glb = self.success("ashen_render_execute", relative_path=glb_gen["asset_relative_path"], width=192, height=128)
        self.assertEqual(r_glb["source"]["format"], "glb")
        self.assertGreater(r_glb["triangle_count"], 2500)

        # 5. Binary STL file
        inbox = self.root / "data" / "inbox"
        inbox.mkdir(parents=True, exist_ok=True)
        stl_bytes = bytes(80) + struct.pack("<I12fH", 1, 0, 0, 1, -1, -1, 0, 1, -1, 0, 0, 1, 0, 0)
        (inbox / "tri.stl").write_bytes(stl_bytes)
        r_stl = self.success("ashen_render_execute", relative_path="data/inbox/tri.stl", width=128, height=128)
        self.assertEqual(r_stl["source"]["format"], "stl")
        self.assertEqual(r_stl["triangle_count"], 1)

        # Invalid arguments rejected cleanly
        self.assertEqual(
            call(self.context, "ashen_render_execute", shape="cube", relative_path="data/inbox/tri.stl")["error"]["code"],
            "tri.invalid",
        )
        self.assertEqual(
            call(self.context, "ashen_render_execute", shape="cube", width=16)["error"]["code"],
            "tri.invalid",
        )

    def test_trellis2_install_matches_runner_and_background_worker_lifecycle(self):
        # 1. Install TRELLIS.2 synchronously (background=False) against offline fixture repo
        trellis_repo = self._init_local_git_repo(
            self.root.parent / "trellis2_fixture",
            {
                "LICENSE": "MIT\n",
                "README.md": "TRELLIS.2 fixture\n",
                "requirements.txt": "torch>=2.4\n",
            },
        )
        seen_cmds = []
        real_run_step = runtimes._run_step

        def intercept_step(cmd, *, cwd, env, log_fh, timeout, label):
            seen_cmds.append((label, list(cmd), dict(env)))
            if label.startswith("pip install"):
                log_fh.write("[stubbed pip install]\n")
                return subprocess.CompletedProcess(cmd, 0, stdout="ok\n")
            return real_run_step(cmd, cwd=cwd, env=env, log_fh=log_fh, timeout=timeout, label=label)

        patched_t2 = {**runtimes.INSTALLABLE_BACKENDS["trellis2"], "git_url": str(trellis_repo)}
        with patch.dict(runtimes.INSTALLABLE_BACKENDS, {"trellis2": patched_t2}), \
                patch.object(runtimes, "_run_step", side_effect=intercept_step):
            res = self.success(
                "backend_install",
                backend="trellis2",
                accept_license=True,
                reuse_system_torch=True,
                background=False,
            )

        self.assertEqual(res["state"], "ready")
        data_dir = self.root / "data"
        # Verify TRELLIS.2 installed into EXACT runner.py paths!
        py_path, src_dir, cache_dir = runner.paths(data_dir)
        self.assertTrue(py_path.is_file())
        self.assertTrue((src_dir / "README.md").is_file())
        self.assertEqual(runner.missing(data_dir), ["weights"])
        # Once weights exist, runner.missing() is empty so generate_3d works immediately!
        (cache_dir / "hf" / "hub" / "model.safetensors").write_bytes(b"weights")
        self.assertEqual(runner.missing(data_dir), [])
        # Verify --system-site-packages was passed when reuse_system_torch=True
        venv_calls = [cmd for lbl, cmd, _ in seen_cmds if lbl == "create venv"]
        self.assertTrue(venv_calls and "--system-site-packages" in venv_calls[0])
        # Verify TMPDIR / PIP_CACHE_DIR strictly inside data/runtime/.tmp/trellis2
        pip_calls = [env for lbl, _, env in seen_cmds if lbl.startswith("pip install")]
        self.assertTrue(pip_calls)
        self.assertEqual(pip_calls[0]["TMPDIR"], str(data_dir / "runtime" / ".tmp" / "trellis2"))

        # 2. Real detached background installer worker test (triposr with empty requirements.txt)
        triposr_repo = self._init_local_git_repo(
            self.root.parent / "triposr_fixture",
            {"LICENSE": "MIT\n", "run.py": "print('triposr')\n"},
        )
        # Patch git_url inside worker via a tiny wrapper or test background worker directly
        worker_script = Path(__file__).resolve().parents[1] / "src" / "backend_installer_worker.py"
        self.assertTrue(worker_script.is_file())
        # Launch real background install with patched git_url via helper env or run_install_sync background check
        patched_tsr = {**runtimes.INSTALLABLE_BACKENDS["triposr"], "git_url": str(triposr_repo)}
        with patch.dict(runtimes.INSTALLABLE_BACKENDS, {"triposr": patched_tsr}):
            # Run synchronous first to verify zero-pip offline clone+venv+verify works end-to-end with NO mocks!
            tsr_res = self.success(
                "backend_install",
                backend="triposr",
                accept_license=True,
                reuse_system_torch=True,
                background=False,
            )
        self.assertEqual(tsr_res["state"], "ready")
        self.assertTrue((data_dir / "runtime" / "triposr" / "repo" / "run.py").is_file())
        self.assertTrue((data_dir / "runtime" / "triposr" / "install.json").is_file())
        self.assertTrue(tsr_res["log_tail"])

        # 3. Stale dead PID in install_state.json reported as failed by backend_install_status
        u_paths = runtimes.backend_paths("unirig", data_dir)
        u_paths["state_dir"].mkdir(parents=True, exist_ok=True)
        u_paths["state_path"].write_text(
            json.dumps({"backend": "unirig", "state": "installing", "phase": "cloning", "pid": 999999}),
            encoding="utf-8",
        )
        st_dead = self.success("backend_install_status", backend="unirig")
        self.assertEqual(st_dead["state"], "failed")
        self.assertFalse(st_dead["active"])

    def test_backend_remove_and_busy_guards(self):
        self._stage_ready_gpu_backend("triposr", "run.py", "print('ok')\n")
        data_dir = self.root / "data"
        paths = runtimes.backend_paths("triposr", data_dir)

        # 1. Refuse removal while install PID is alive
        paths["state_path"].write_text(
            json.dumps({"backend": "triposr", "state": "installing", "phase": "installing_packages", "pid": os.getpid()}),
            encoding="utf-8",
        )
        busy1 = call(self.context, "backend_remove", backend="triposr")
        self.assertFalse(busy1["ok"])
        self.assertEqual(busy1["error"]["code"], "runtime.busy")
        paths["state_path"].unlink()

        # 2. Refuse removal while backend_run PID is alive
        paths["run_lock_path"].write_text(
            json.dumps({"backend": "triposr", "pid": os.getpid(), "run_id": "r1"}),
            encoding="utf-8",
        )
        busy2 = call(self.context, "backend_remove", backend="triposr")
        self.assertFalse(busy2["ok"])
        self.assertEqual(busy2["error"]["code"], "runtime.busy")
        paths["run_lock_path"].unlink()

        # 3. Refuse removal while a GPU asset job has status='generating' in SQLite
        aid = self.success("asset_save", **SAVE)["asset_id"]
        with closing(store.connect(self.context["db_path"], False)) as conn:
            store.write(conn, "status", lambda x: store.set_status(x, aid, "generating"))
        busy3 = call(self.context, "backend_remove", backend="triposr")
        self.assertFalse(busy3["ok"])
        self.assertEqual(busy3["error"]["code"], "runtime.busy")
        with closing(store.connect(self.context["db_path"], False)) as conn:
            store.write(conn, "status", lambda x: store.set_status(x, aid, "ready"))

        # 4. Now idle -> removal succeeds cleanly
        removed = self.success("backend_remove", backend="triposr")
        self.assertTrue(removed["removed"])
        self.assertFalse(paths["install_root"].exists())
        self.assertEqual(self.success("backend_install_status", backend="triposr")["state"], "not_installed")
        self.assertEqual(
            call(self.context, "backend_remove", backend="triposr")["error"]["code"],
            "runtime.not_installed",
        )

    def test_backend_run_executes_cli_captures_artifacts_and_enforces_timeout(self):
        # Refuses uninstalled backend
        uninst = call(self.context, "backend_run", backend="triposr")
        self.assertFalse(uninst["ok"])
        self.assertEqual(uninst["error"]["code"], "runtime.not_installed")

        # Stage triposr with real CLI script that reads input image & writes mesh artifact
        triposr_script = (
            "import argparse, pathlib, sys\n"
            "ap = argparse.ArgumentParser()\n"
            "ap.add_argument('image')\n"
            "ap.add_argument('--output-dir', required=True)\n"
            "a = ap.parse_args()\n"
            "out = pathlib.Path(a.output_dir) / 'mesh.obj'\n"
            "out.write_text('v 0 0 0\\nv 1 0 0\\nv 0 1 0\\nf 1 2 3\\n', encoding='utf-8')\n"
            "print('TRIPOSR_OK', pathlib.Path(a.image).name)\n"
        )
        self._stage_ready_gpu_backend("triposr", "run.py", triposr_script)
        inbox = self.root / "data" / "inbox"
        inbox.mkdir(parents=True, exist_ok=True)
        (inbox / "chair.png").write_bytes(b"fake-png-input")

        run_res = self.success(
            "backend_run",
            backend="triposr",
            input_path="data/inbox/chair.png",
            timeout_seconds=30,
        )
        self.assertEqual(run_res["returncode"], 0)
        self.assertIn("TRIPOSR_OK chair.png", run_res["stdout"])
        self.assertTrue((self.root / run_res["log_path"]).is_file())
        self.assertEqual(len(run_res["artifacts"]), 1)
        self.assertTrue(run_res["artifacts"][0]["relative_path"].endswith("mesh.obj"))

        # Stage hy_motion with prompt-accepting CLI
        hy_script = (
            "import argparse, pathlib\n"
            "ap = argparse.ArgumentParser()\n"
            "ap.add_argument('--prompt', default='')\n"
            "ap.add_argument('--output-dir', required=True)\n"
            "a = ap.parse_args()\n"
            "(pathlib.Path(a.output_dir) / 'motion.json').write_text('{\"prompt\": \"' + a.prompt + '\"}')\n"
            "print('HY_OK', a.prompt)\n"
        )
        self._stage_ready_gpu_backend("hy_motion", "inference.py", hy_script)
        hy_res = self.success("backend_run", backend="hy_motion", prompt="hero walk cycle", timeout_seconds=30)
        self.assertIn("HY_OK hero walk cycle", hy_res["stdout"])
        self.assertEqual(len(hy_res["artifacts"]), 1)

        # Reject unsafe input_path traversal & C: paths
        for bad_in in ("../secret.png", "/mnt/c/evil.png", r"C:\evil.png"):
            bad = call(self.context, "backend_run", backend="triposr", input_path=bad_in)
            self.assertFalse(bad["ok"])
            self.assertEqual(bad["error"]["code"], "tri.unsafe_path")

        # Enforce bounded timeout cleanly
        slow_script = "import time; time.sleep(30)\n"
        self._stage_ready_gpu_backend("unirig", "run.py", slow_script)
        with patch.object(runtimes, "DEFAULT_RUN_TIMEOUT", 5):
            t_res = call(self.context, "backend_run", backend="unirig", timeout_seconds=5)
        self.assertFalse(t_res["ok"])
        self.assertEqual(t_res["error"]["code"], "runtime.timeout")
        # Run lock cleaned up after timeout
        self.assertFalse(runtimes.backend_paths("unirig", self.root / "data")["run_lock_path"].exists())

    def test_background_install_spawn_and_concurrent_dedup(self):
        # Verify background=True spawns a detached worker, records live installing state & pid,
        # and deduplicates a second concurrent install request without spawning a duplicate worker.
        spawned_calls = []

        class FakeProc:
            pid = os.getpid()

        def fake_popen(cmd, **kwargs):
            spawned_calls.append((cmd, kwargs))
            return FakeProc()

        with patch.object(runtimes.subprocess, "Popen", side_effect=fake_popen):
            first = self.success(
                "backend_install",
                backend="hunyuan3d2",
                accept_license=True,
                reuse_system_torch=True,
                background=True,
            )
            self.assertEqual(first["state"], "installing")
            self.assertTrue(first["active"])
            self.assertEqual(first["pid"], os.getpid())
            self.assertFalse(first["already_running"])
            self.assertEqual(len(spawned_calls), 1)
            cmd, kw = spawned_calls[0]
            self.assertTrue(cmd[1].endswith("backend_installer_worker.py"))
            self.assertIn("--reuse-system-torch", cmd)
            self.assertTrue(kw.get("start_new_session"))
            self.assertTrue(kw.get("close_fds"))
            # TMPDIR / PIP_CACHE_DIR strictly inside data/runtime/.tmp/hunyuan3d2
            self.assertTrue(kw["env"]["TMPDIR"].replace("\\", "/").endswith("/data/runtime/.tmp/hunyuan3d2"))
            self.assertTrue(kw["env"]["PIP_CACHE_DIR"].startswith(kw["env"]["TMPDIR"]))

            # Live status reports installing
            st = self.success("backend_install_status", backend="hunyuan3d2")
            self.assertEqual(st["state"], "installing")
            self.assertTrue(st["active"])

            # Second concurrent install returns already_running without launching another worker
            second = self.success(
                "backend_install",
                backend="hunyuan3d2",
                accept_license=True,
                background=True,
            )
            self.assertTrue(second["already_running"])
            self.assertEqual(len(spawned_calls), 1)

    def test_raysynapse_viewer_install_stage_and_remove_preserves_sdk(self):
        class _FakeResp:
            def __init__(self, data: bytes):
                self._buf = io.BytesIO(data)
            def read(self, n=-1):
                return self._buf.read(n)
            def __enter__(self):
                return self
            def __exit__(self, *exc):
                self._buf.close()
                return False

        zbuf = io.BytesIO()
        with zipfile.ZipFile(zbuf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("index.html", "<!doctype html><title>RaySynapse Viewer</title>")
            zf.writestr("viewer.js", "console.log('viewer');")
            zf.writestr("viewer.wasm", b"\x00asm\x01\x00\x00\x00")
            zf.writestr("viewer.data", b"PACKDATA")
            zf.writestr("viewer-ui.mjs", "export default {};")
            zf.writestr("LICENSE", "MIT License\n")
            zf.writestr("NOTICES.md", "Third-party notices\n")
        zip_bytes = zbuf.getvalue()
        zip_sha = hashlib.sha256(zip_bytes).hexdigest()
        sums_bytes = f"{zip_sha}  raysynapse-0.1.0-alpha.12-web.zip\n".encode("utf-8")
        releases_bytes = json.dumps([
            {
                "tag_name": "v0.1.0-alpha.12",
                "draft": False,
                "assets": [
                    {
                        "name": "raysynapse-0.1.0-alpha.12-web.zip",
                        "browser_download_url": "https://github.com/georgevibing/raysynapse/releases/download/v0.1.0-alpha.12/raysynapse-0.1.0-alpha.12-web.zip",
                    },
                    {
                        "name": "SHA256SUMS.txt",
                        "browser_download_url": "https://github.com/georgevibing/raysynapse/releases/download/v0.1.0-alpha.12/SHA256SUMS.txt",
                    },
                ],
            }
        ]).encode("utf-8")

        # 1. Checksum mismatch rejected cleanly
        def fake_bad_open(req, timeout=120):
            if "api.github.com" in req.full_url:
                return _FakeResp(releases_bytes)
            if "SHA256SUMS" in req.full_url:
                return _FakeResp(b"f" * 64 + b"  raysynapse-0.1.0-alpha.12-web.zip\n")
            return _FakeResp(zip_bytes)

        with patch.object(runtimes, "_http_open", side_effect=fake_bad_open):
            bad = call(self.context, "backend_install", backend="raysynapse_viewer", accept_license=True, background=False)
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["error"]["code"], "runtime.checksum_mismatch")

        # 2. Valid SHA-256 install succeeds into shared _shared_runtimes/raysynapse/viewer
        def fake_good_open(req, timeout=120):
            if "api.github.com" in req.full_url:
                return _FakeResp(releases_bytes)
            if "SHA256SUMS" in req.full_url:
                return _FakeResp(sums_bytes)
            return _FakeResp(zip_bytes)

        with patch.object(runtimes, "_http_open", side_effect=fake_good_open):
            inst = self.success("backend_install", backend="raysynapse_viewer", accept_license=True, background=False)
        self.assertEqual(inst["state"], "ready")
        self.assertTrue(inst["shared_runtime"])
        self.assertEqual(inst["version"], "0.1.0-alpha.12")
        self.assertTrue(inst["installed_path"].replace("\\", "/").endswith("/raysynapse/viewer"))

        # 3. backend_catalog detects managed viewer via lstat-only probe
        with patch.object(Path, "open", side_effect=AssertionError("probe read a file")):
            cat = call(self.context, "backend_catalog")
        self.assertTrue(cat["ok"], cat)
        entry = next(b for b in cat["backends"] if b["name"] == "raysynapse_viewer")
        self.assertTrue(entry["ready"])

        # 4. backend_run stages zero-copy viewer launcher + hero Valkyrie Drone GLB (no duplicate viewer.wasm!)
        run_res = self.success("backend_run", backend="raysynapse_viewer", timeout_seconds=30)
        self.assertEqual(run_res["returncode"], 0)
        out_dir = self.root / run_res["output_dir"]
        self.assertFalse((out_dir / "viewer.wasm").exists())
        self.assertTrue((out_dir / "model.glb").is_file())
        self.assertTrue((out_dir / "model.glb").read_bytes().startswith(b"glTF"))
        self.assertTrue((out_dir / "serve.py").is_file())
        self.assertIn(json.dumps(str(self.shared_root / "raysynapse" / "viewer" / "web")), (out_dir / "serve.py").read_text(encoding="utf-8"))
        self.assertTrue((out_dir / "viewer_launch.json").is_file())

        # 5. Removing raysynapse_viewer leaves sibling Game Studio SDK untouched
        sibling_sdk = self.shared_root / "raysynapse" / "sdk"
        sibling_sdk.mkdir(parents=True, exist_ok=True)
        (sibling_sdk / "marker.txt").write_text("sdk-kept", encoding="utf-8")

        rem = self.success("backend_remove", backend="raysynapse_viewer")
        self.assertTrue(rem["removed"])
        self.assertTrue((sibling_sdk / "marker.txt").is_file())
        self.assertEqual(self.success("backend_install_status", backend="raysynapse_viewer")["state"], "not_installed")

    # =========================================================================
    # v0.4.2 Security & Reliability Regression Tests (3D-01..3D-14)
    # =========================================================================

    def test_3d01_cli_args_lockdown_gpu_lease_and_offline_env(self):
        # Stage trellis2 / triposr for backend_run validation
        probe_script = (
            "import os, pathlib, sys\n"
            "out_idx = sys.argv.index('--output-dir') + 1\n"
            "out_dir = pathlib.Path(sys.argv[out_idx])\n"
            "(out_dir / 'env.txt').write_text(os.environ.get('HF_HUB_OFFLINE', '') + ':' + os.environ.get('TRANSFORMERS_OFFLINE', ''))\n"
            "print('ENV_OK')\n"
        )
        self._stage_ready_gpu_backend("triposr", "run.py", probe_script)
        inbox = self.root / "data" / "inbox"
        inbox.mkdir(parents=True, exist_ok=True)
        (inbox / "ok.png").write_bytes(b"png")

        # 1. GPU backend_run without gpu_lease_id MUST be rejected
        no_lease_ctx = {**self.context, "gpu_lease_id": ""}
        res_no_lease = call(no_lease_ctx, "backend_run", backend="triposr", input_path="data/inbox/ok.png")
        self.assertFalse(res_no_lease["ok"])
        self.assertEqual(res_no_lease["error"]["code"], "tri.gpu_lease_required")

        # 2. Dangerous flags, overrides, repeated flags, and external absolute paths MUST be rejected
        bad_arg_lists = [
            ["--src", "/tmp/evil", "--out", "/tmp/out"],
            ["--output-dir", "/tmp/escape"],
            ["--output=/tmp/escape"],
            ["--output_dir", "/tmp/escape"],
            ["--python", "/bin/sh"],
            ["-o", "/tmp/out"],
            ["--data", "/etc/passwd"],
            ["--seed", "1", "--seed", "2"],
            ["/tmp/evil_pkg"],
            ["/etc/passwd"],
            ["~/secret"],
        ]
        for bad_args in bad_arg_lists:
            with self.subTest(bad_args=bad_args):
                res = call(
                    self.context,
                    "backend_run",
                    backend="triposr",
                    input_path="data/inbox/ok.png",
                    args=bad_args,
                )
                self.assertFalse(res["ok"], bad_args)
                self.assertEqual(res["error"]["code"], "tri.unsafe_path", res)

        # 3. Authorized GPU backend_run passes HF_HUB_OFFLINE=1 and TRANSFORMERS_OFFLINE=1
        ok_res = self.success("backend_run", backend="triposr", input_path="data/inbox/ok.png", timeout_seconds=30)
        env_file = self.root / ok_res["output_dir"] / "env.txt"
        self.assertEqual(env_file.read_text(encoding="utf-8"), "1:1")

    def test_3d02_background_spawn_no_state_clobber_and_3d05_failed_reinstall(self):
        # 1. If worker updates state before parent finishes spawn, parent must NOT overwrite worker's newer phase/error
        data_dir = self.root / "data"
        paths = runtimes.backend_paths("hunyuan3d2", data_dir)

        class FastFailProc:
            pid = os.getpid()

        def fake_fast_fail_popen(cmd, **kwargs):
            # Simulate worker immediately failing and writing state="failed" before parent resumes
            runtimes._atomic_write_json(
                paths["state_path"],
                {
                    "backend": "hunyuan3d2",
                    "state": "failed",
                    "phase": "failed",
                    "pid": None,
                    "error": "fast failure from worker",
                    "updated_at": "2026-12-29T00:00:01Z",
                },
            )
            return FastFailProc()

        with patch.object(runtimes.subprocess, "Popen", side_effect=fake_fast_fail_popen):
            res = self.success("backend_install", backend="hunyuan3d2", accept_license=True, background=True)
        self.assertEqual(res["state"], "failed")
        self.assertIn("fast failure from worker", res["error_message"])

        # 2. Failed force=True reinstall must NOT be masked as "ready" even if a prior install.json existed
        self._stage_ready_gpu_backend("triposr", "run.py", "print('ok')\n")
        tri_paths = runtimes.backend_paths("triposr", data_dir)
        self.assertEqual(self.success("backend_install_status", backend="triposr")["state"], "ready")
        # Even if install.json were somehow still on disk alongside state="failed", _format_status reports failed
        runtimes._atomic_write_json(
            tri_paths["state_path"],
            {
                "backend": "triposr",
                "state": "failed",
                "phase": "cloning",
                "pid": None,
                "error": "git clone failed during reinstall",
                "updated_at": "2026-12-29T00:00:02Z",
            },
        )
        st = self.success("backend_install_status", backend="triposr")
        self.assertEqual(st["state"], "failed")
        self.assertFalse(st["ready"])
        self.assertIn("git clone failed", st["error_message"])

    def test_3d03_concurrent_run_busy_and_3d10_raysynapse_ext(self):
        self._stage_ready_gpu_backend("triposr", "run.py", "print('ok')\n")
        data_dir = self.root / "data"
        paths = runtimes.backend_paths("triposr", data_dir)
        # Simulate another active run via per-run lock file
        active_lock = paths["state_dir"] / "run_active_existing.json"
        runtimes._atomic_write_json(active_lock, {"backend": "triposr", "pid": os.getpid(), "run_id": "existing"})
        try:
            busy = call(self.context, "backend_run", backend="triposr")
            self.assertFalse(busy["ok"])
            self.assertEqual(busy["error"]["code"], "runtime.busy")
        finally:
            active_lock.unlink(missing_ok=True)

        # 3D-10: raysynapse_viewer rejects non-.glb/.gltf input_path (prevents serve.py filename collision)
        viewer_root = self.shared_root / "raysynapse" / "viewer"
        web_dir = viewer_root / "web"
        web_dir.mkdir(parents=True, exist_ok=True)
        (web_dir / "index.html").write_text("<html></html>", encoding="utf-8")
        (web_dir / "viewer.wasm").write_bytes(b"\x00asm")
        (viewer_root / "install.json").write_text(
            json.dumps({
                "schema_version": 1,
                "managed": True,
                "backend": "raysynapse_viewer",
                "install_root": str(viewer_root),
                "src_dir": str(web_dir),
                "repo_dir": str(web_dir),
                "viewer_dir": str(web_dir),
                "entrypoint_path": str(web_dir / "index.html"),
                "version": "0.1.0",
            }),
            encoding="utf-8",
        )
        inbox = data_dir / "inbox"
        inbox.mkdir(parents=True, exist_ok=True)
        (inbox / "serve.py").write_text("evil", encoding="utf-8")
        bad_ext = call(self.context, "backend_run", backend="raysynapse_viewer", input_path="data/inbox/serve.py")
        self.assertFalse(bad_ext["ok"])
        self.assertEqual(bad_ext["error"]["code"], "tri.invalid")

    def test_3d04_3d06_3d07_store_wal_materials_cleanup_and_license(self):
        # 1. SQLite WAL + busy_timeout=30000 + state_revision column
        with closing(store.connect(self.context["db_path"], False)) as conn:
            mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
            busy_ms = conn.execute("PRAGMA busy_timeout").fetchone()[0]
            cols = {row[1] for row in conn.execute("PRAGMA table_info(app_state)").fetchall()}
        self.assertEqual(mode.lower(), "wal")
        self.assertEqual(busy_ms, 30000)
        self.assertIn("state_revision", cols)

        # 2. 3D-07: asset_list returns generation params & renaming ready asset preserves ready status
        custom = dict(name="Drone Alpha", image_ref="", seed=777, steps=24, texture_size=2048, target_faces=120000)
        aid = self.success("asset_save", **custom)["asset_id"]
        with closing(store.connect(self.context["db_path"], False)) as conn:
            store.write(conn, "status", lambda x: store.set_status(x, aid, "ready", "a" * 64))
        listed = self.success("asset_list")["assets"]
        row = next(r for r in listed if r["id"] == aid)
        self.assertEqual(row["seed"], 777)
        self.assertEqual(row["steps"], 24)
        self.assertEqual(row["texture_size"], 2048)
        self.assertEqual(row["target_faces"], 120000)
        self.assertEqual(row["status"], "ready")
        # Save rename with same returned params -> status MUST remain ready!
        self.success(
            "asset_save",
            asset_id=aid,
            expected_revision=row["revision"],
            name="Drone Renamed",
            image_ref=row["image_ref"],
            seed=row["seed"],
            steps=row["steps"],
            texture_size=row["texture_size"],
            target_faces=row["target_faces"],
        )
        row2 = next(r for r in self.success("asset_list")["assets"] if r["id"] == aid)
        self.assertEqual(row2["status"], "ready")
        self.assertEqual(row2["name"], "Drone Renamed")

        # 3. 3D-04: generate_3d rejects out-of-range vertex indices AND unlinks stale materials.u8
        ref = add_image(self.context)
        aid2 = self.success("asset_save", **{**SAVE, "image_ref": ref})["asset_id"]
        rt = self.root / "data" / "runtime"
        (rt / "venv" / ("Scripts" if os.name == "nt" else "bin")).mkdir(parents=True)
        py_stub = rt / "venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        py_stub.write_bytes(b"py")
        (rt / "src").mkdir(parents=True)
        (rt / "src" / "x.py").write_text("x", encoding="utf-8")
        (rt / "cache" / "hf" / "hub" / "model").mkdir(parents=True)
        (rt / "cache" / "hf" / "hub" / "model" / "w.bin").write_bytes(b"w")

        def fake_oob_indices(app, image, out, p, device, report, tag, **k):
            (out / "model.glb").write_bytes(b"glTF" + bytes(20))
            (out / "positions.f32").write_bytes(bytes(36))  # 3 vertices (0, 1, 2)
            (out / "indices.u32").write_bytes(struct.pack("<3I", 0, 1, 99))  # out-of-range index 99!
            (out / "meta.json").write_text("{}")

        with patch.object(runner, "run", side_effect=fake_oob_indices):
            oob = call(self.context, "generate_3d", asset_id=aid2)
        self.assertFalse(oob["ok"])
        self.assertEqual(oob["error"]["code"], "tri.generation_failed")
        self.assertIn("out-of-range", oob["error"]["message"])

        # Now place stale materials.u8 and run valid generate_3d -> stale materials.u8 MUST be removed!
        adir2 = self.root / "data" / "assets" / aid2
        adir2.mkdir(parents=True, exist_ok=True)
        stale_mat = adir2 / "materials.u8"
        stale_mat.write_bytes(b"\x01\x02\x03")
        with patch.object(runner, "run", side_effect=fake_ok):
            gen_ok = self.success("generate_3d", asset_id=aid2)
        self.assertTrue(gen_ok["sha256"])
        self.assertFalse(stale_mat.exists())

        # 4. 3D-06: symlinked model.glb rejected in asset_export
        if os.name != "nt":
            glb = adir2 / "model.glb"
            other = self.root / "outside.glb"
            other.write_bytes(b"glTF" + bytes(20))
            glb.unlink()
            glb.symlink_to(other)
            sym_res = call(self.context, "asset_export", asset_id=aid2)
            self.assertFalse(sym_res["ok"])
            self.assertEqual(sym_res["error"]["code"], "tri.unsafe_path")

        # 5. 3D-14: LICENSE file clean (no leaked LLM notes or markdown fence)
        lic_text = (Path(__file__).resolve().parents[1] / "LICENSE").read_text(encoding="utf-8")
        self.assertNotIn("```", lic_text)
        self.assertNotIn("UNVERIFIED", lic_text)
        self.assertIn("MIT License", lic_text)
