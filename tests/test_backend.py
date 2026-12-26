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
        self.assertFalse(result.keys() - schema["output_schema"]["properties"].keys())
        return result

    def test_catalog_and_plans(self):
        self.context["read_only"] = True
        packs = self.success("backend_catalog")["backends"]
        self.assertEqual({p["name"] for p in packs}, set(
            "trellis2 triposr unirig sand3d img2threejs trimesh manifold3d open3d gsplat supersplat model_viewer".split()))
        for engine in ("sand3d", "img2threejs"):
            self.assertTrue(self.success("procedural_3d_generate", backend=engine)["plan"])
        self.assertFalse(call(self.context, "procedural_3d_generate")["ok"])
        self.assertFalse((self.root / "data").exists())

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
