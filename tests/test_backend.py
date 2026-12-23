import base64
import hashlib
import sqlite3
import struct
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import main  # noqa: E402
import runner  # noqa: E402

SAVE = dict(name="Chair", image_ref="", seed=1, steps=12, texture_size=1024, target_faces=50000)


@pytest.fixture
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
    c = sqlite3.connect(ctx["db_path"])
    return c.execute("SELECT state_revision FROM app_state WHERE id=1").fetchone()[0]


def test_save_list_and_watermark(ctx):
    r = call(ctx, "asset_save", **SAVE)
    assert r["ok"] and r["revision"] == 1 and revision(ctx) == 1
    r2 = call(ctx, "asset_save", asset_id=r["asset_id"], expected_revision=1, **{**SAVE, "name": "Chair 2"})
    assert r2["revision"] == 2 and revision(ctx) == 2
    assert [x["name"] for x in call(ctx, "asset_list")["assets"]] == ["Chair 2"]


def test_conflict_readonly_invalid(ctx):
    aid = call(ctx, "asset_save", **SAVE)["asset_id"]
    r = call(ctx, "asset_save", asset_id=aid, expected_revision=0, **SAVE)
    assert r["error"]["code"] == "tri.revision_conflict" and r["error"]["current_revision"] == 1
    assert call(ctx, "asset_save", **{**SAVE, "texture_size": 777})["error"]["code"] == "tri.invalid"
    assert call(ctx, "preflight", asset_id="../x")["error"]["code"] == "tri.invalid"
    ctx["read_only"] = True
    assert call(ctx, "asset_save", **SAVE)["error"]["code"] == "tri.read_only"


def test_preflight_and_runtime_missing(ctx):
    aid = call(ctx, "asset_save", **SAVE)["asset_id"]
    assert call(ctx, "preflight", asset_id=aid)["ready"] is False
    aid = call(ctx, "asset_save", **{**SAVE, "image_ref": add_image(ctx)})["asset_id"]
    msgs = [i["message"] for i in call(ctx, "preflight", asset_id=aid)["issues"]]
    assert any("Runtime missing" in m for m in msgs) and not any("Image" in m for m in msgs)
    assert call(ctx, "generate_3d", asset_id=aid)["error"]["code"] == "runtime.missing"
    assert call(ctx, "runtime_status")["ready"] is False
    ctx["gpu_lease_id"] = None
    assert call(ctx, "generate_3d", asset_id=aid)["error"]["code"] == "tri.gpu_lease_required"


def fake_ok(app, image, out, p, device, report, tag, **k):
    (out / "model.glb").write_bytes(b"glTF" + bytes(20))
    (out / "positions.f32").write_bytes(bytes(36000))
    (out / "indices.u32").write_bytes(struct.pack("<3I", 0, 1, 2))
    (out / "meta.json").write_text("{}")


def test_generate_preview_export(ctx, monkeypatch):
    aid = call(ctx, "asset_save", **{**SAVE, "image_ref": add_image(ctx)})["asset_id"]
    monkeypatch.setattr(runner, "missing", lambda d: [])
    monkeypatch.setattr(runner, "run", fake_ok)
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


def test_generate_failure_marks_failed(ctx, monkeypatch):
    aid = call(ctx, "asset_save", **{**SAVE, "image_ref": add_image(ctx)})["asset_id"]
    monkeypatch.setattr(runner, "missing", lambda d: [])

    def boom(*a, **k):
        raise runner.JobError("exit 1")
    monkeypatch.setattr(runner, "run", boom)
    assert call(ctx, "generate_3d", asset_id=aid)["error"]["code"] == "tri.generation_failed"
    assert call(ctx, "asset_list")["assets"][0]["status"] == "failed"
    assert call(ctx, "asset_export", asset_id=aid)["error"]["code"] == "tri.not_generated"
