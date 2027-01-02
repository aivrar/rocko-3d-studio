"""Rocko 3D Studio backend. Entry: invoke(tool, arguments, context). Never prints."""
import base64
from contextlib import closing
import hashlib
import os
from pathlib import Path
import re
import shutil
import struct
import sys
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
import factory  # noqa: E402
import mesh_budget  # noqa: E402
import mesh_pipeline  # noqa: E402
from rocko_core import budget, durable_io, hardware, safe_fs  # noqa: E402
import runner  # noqa: E402
import runtimes  # noqa: E402
import store  # noqa: E402
from store import Fail  # noqa: E402

REF_RE = re.compile(r"(sha256:[0-9a-f]{64})?")
OUT_FILES = ("model.glb", "positions.f32", "indices.u32", "meta.json")
CHUNK = 18000  # 24000 base64 characters, multiple of 12
ASSET_LIST_MAX_BYTES = 30000  # Keeps serialized asset_list well under 35 KiB stdout limit


def _int(a, k, lo, hi):
    v = a.get(k)
    if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
        raise Fail("tri.invalid", f"{k} must be an integer in {lo}..{hi}")
    return v


def _aid(a):
    v = a.get("asset_id")
    if not isinstance(v, str) or not store.ID_RE.fullmatch(v):
        raise Fail("tri.invalid", "asset_id must be 32 lowercase hex characters")
    return v


def _data(ctx):
    app = safe_fs.validate_safe_path(Path(ctx["db_path"]).parent.parent)
    data = safe_fs.validate_safe_path(app / "data")
    return app, data


def _assert_no_symlinks_under(base, *parts):
    cur = base
    if safe_fs.is_symlink_or_reparse(cur):
        raise Fail("tri.unsafe_path", f"Symlink prohibited: {cur.name}")
    for part in parts:
        cur = cur / part
        if safe_fs.is_symlink_or_reparse(cur):
            raise Fail("tri.unsafe_path", f"Symlink prohibited: {part}")
    return cur


def _writable(ctx):
    if ctx.get("read_only"):
        raise Fail("tri.read_only", "App is in read-only mode")


def _sha(path):
    p = Path(path)
    if safe_fs.is_symlink_or_reparse(p):
        raise Fail("tri.unsafe_path", f"Symlink prohibited: {p.name}")
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
        durable_io.evict_page_cache(f)
    return h.hexdigest()


def _row(ctx, aid):
    with closing(store.connect(ctx["db_path"], True)) as c:
        row = store.get(c, aid)
    if row is None:
        raise Fail("tri.not_found", "Asset not found")
    return row


def _check(row, data):
    issues, img, ref = [], None, row["image_ref"]

    def add(lv, m):
        issues.append({"level": lv, "message": m})

    if not ref:
        add("error", "No source image attached")
    else:
        inbox = _assert_no_symlinks_under(data, "inbox")
        hits = (
            [p for p in inbox.glob(ref[7:] + ".*") if p.is_file() and not safe_fs.is_symlink_or_reparse(p)]
            if inbox.is_dir()
            else []
        )
        if not hits:
            add("error", "Image not found in data/inbox")
        elif _sha(hits[0]) != ref[7:]:
            add("error", "Image hash does not match image_ref")
        else:
            img = hits[0]
    miss = runner.missing(data)
    if miss:
        add("error", "Runtime missing: " + ", ".join(miss))
    if row["texture_size"] >= 4096:
        add("warning", "4096 px textures require substantially more GPU memory")
    hw = hardware.hardware_summary()
    if hw["gpu_count"] > 0:
        gpu_desc = ", ".join(f"{g['name']} ({g['vram_free_mb']} MB free / {g['vram_total_mb']} MB)" for g in hw["gpus"][:4])
        add("info", f"Detected GPU(s): {gpu_desc}")
    else:
        add("info", "No CUDA GPU detected locally; optional GPU AI pipelines require a CUDA-capable GPU")
    return issues, img, miss


def _json_worst_case_bytes(obj):
    return budget.worst_case_json_bytes(obj, include_newline=False)


def asset_list(a, ctx):
    with closing(store.connect(ctx["db_path"], True)) as c:
        rows = store.all_assets(c)
        total_count = store.count_assets(c)
    cols = ("id", "name", "image_ref", "status", "revision", "seed", "steps", "texture_size", "target_faces")
    records = [{k: r[k] for k in cols} for r in rows]
    items, truncated = budget.paginate_records(records, max_bytes=ASSET_LIST_MAX_BYTES, overhead_bytes=256)
    truncated = truncated or (len(items) < total_count)
    return {"assets": items, "truncated": truncated, "total_count": total_count}


def asset_save(a, ctx):
    _writable(ctx)
    name, ref = a.get("name"), a.get("image_ref")
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80:
        raise Fail("tri.invalid", "name must be 1..80 characters")
    if not isinstance(ref, str) or not REF_RE.fullmatch(ref):
        raise Fail("tri.invalid", "image_ref must be '' or sha256:<64 hex>")
    v = {
        "name": name.strip(),
        "image_ref": ref,
        "seed": _int(a, "seed", 0, 2**31 - 1),
        "steps": _int(a, "steps", 1, 50),
        "texture_size": _int(a, "texture_size", 512, 4096),
        "target_faces": _int(a, "target_faces", 1000, 500000),
    }
    if v["texture_size"] not in (512, 1024, 2048, 4096):
        raise Fail("tri.invalid", "texture_size must be 512, 1024, 2048 or 4096")
    aid = _aid(a) if a.get("asset_id") is not None else None
    exp = _int(a, "expected_revision", 0, 2**31 - 1) if a.get("expected_revision") is not None else None
    with closing(store.connect(ctx["db_path"], False)) as c:
        return store.write(c, "save", lambda x: store.save_asset(x, aid, v, exp))


def preflight(a, ctx):
    issues, _, _ = _check(_row(ctx, _aid(a)), _data(ctx)[1])
    return {"ready": not any(i["level"] == "error" for i in issues), "issues": issues}


def generate_3d(a, ctx):
    _writable(ctx)
    aid = _aid(a)
    if not ctx.get("gpu_lease_id"):
        raise Fail("tri.gpu_lease_required", "Run generate_3d as a GPU job with a lease")
    app, data = _data(ctx)
    row = _row(ctx, aid)
    issues, img, miss = _check(row, data)
    if miss:
        raise Fail("runtime.missing", "Runtime missing: " + ", ".join(miss) + ". See runtime_status.")
    errs = [i["message"] for i in issues if i["level"] == "error"]
    if errs:
        raise Fail("tri.preflight_failed", errs[0])
    prog = ctx.get("report_progress") or (lambda p, m: None)
    adir = _assert_no_symlinks_under(data, "assets", aid)
    work = adir / (".work-" + uuid.uuid4().hex[:8])

    def status(st, sha=None):
        with closing(store.connect(ctx["db_path"], False)) as c:
            store.write(c, "status", lambda x: store.set_status(x, aid, st, sha))

    status("generating")
    try:
        work.mkdir(parents=True)
        prog(1, "starting GPU job")
        runner.run(app, img, work, dict(row), ctx.get("gpu_device"), prog, aid)
        for f in OUT_FILES:
            out_f = work / f
            if safe_fs.is_symlink_or_reparse(out_f) or not out_f.is_file():
                raise runner.JobError("GPU job did not produce " + f)
        if (work / "model.glb").read_bytes()[:4] != b"glTF":
            raise runner.JobError("model.glb is not a GLB file")
        pos, idx = (work / "positions.f32").stat().st_size, (work / "indices.u32").stat().st_size
        if pos % 12 or idx % 12 or idx // 12 > 8000:
            raise runner.JobError("Preview mesh is malformed")
        v_count = pos // 12
        idx_bytes = (work / "indices.u32").read_bytes()
        if idx_bytes:
            indices = struct.unpack(f"<{len(idx_bytes) // 4}I", idx_bytes)
            if v_count == 0 or max(indices) >= v_count:
                raise runner.JobError("Preview mesh has out-of-range vertex indices")
        for f in OUT_FILES:
            src_f = work / f
            dst_f = _assert_no_symlinks_under(adir, f)
            # Ensure durable fsync + page-cache eviction on large files before atomic publish
            if src_f.stat().st_size >= durable_io.LARGE_FILE_THRESHOLD_BYTES:
                with open(src_f, "r+b") as fh:
                    os.fsync(fh.fileno())
                    durable_io.evict_page_cache(fh.fileno())
            os.replace(src_f, dst_f)
        stale_mat = adir / "materials.u8"
        if safe_fs.is_symlink_or_reparse(stale_mat) or stale_mat.exists():
            try:
                stale_mat.unlink()
            except FileNotFoundError:
                pass
        sha = _sha(adir / "model.glb")
    except Exception as e:
        status("failed")
        raise Fail("tri.generation_failed", f"{type(e).__name__}: {str(e)[:300]}")
    finally:
        shutil.rmtree(work, ignore_errors=True)
    status("ready", sha)
    prog(100, "done")
    return {"asset_id": aid, "relative_path": f"data/assets/{aid}/model.glb", "sha256": sha}


def mesh_preview(a, ctx):
    aid, part, off = _aid(a), a.get("part"), _int(a, "offset", 0, 2**40)
    names = {"positions": "positions.f32", "indices": "indices.u32", "materials": "materials.u8"}
    if not isinstance(part, str) or part not in names:
        raise Fail("tri.invalid", "part must be positions, indices, or materials")
    d = _assert_no_symlinks_under(_data(ctx)[1], "assets", aid)
    ps = _assert_no_symlinks_under(d, names["positions"])
    ix = _assert_no_symlinks_under(d, names["indices"])
    if not ps.is_file() or not ix.is_file():
        raise Fail("tri.no_preview", "No preview mesh; generate the asset first")
    v_count, t_count = ps.stat().st_size // 12, ix.stat().st_size // 12
    p = _assert_no_symlinks_under(d, names[part])
    if part == "materials" and not p.is_file():
        if off > 0:
            raise Fail("tri.invalid", "offset is past the end of the file")
        return {
            "base64": "",
            "next_offset": 0,
            "done": True,
            "vertex_count": v_count,
            "triangle_count": t_count,
        }
    size = p.stat().st_size
    if off > size:
        raise Fail("tri.invalid", "offset is past the end of the file")
    with open(p, "rb") as f:
        f.seek(off)
        chunk = f.read(CHUNK)
    nxt = off + len(chunk)
    return {
        "base64": base64.b64encode(chunk).decode("ascii"),
        "next_offset": nxt,
        "done": nxt >= size,
        "vertex_count": v_count,
        "triangle_count": t_count,
    }


def asset_export(a, ctx):
    aid = _aid(a)
    row = _row(ctx, aid)
    p = _assert_no_symlinks_under(_data(ctx)[1], "assets", aid, "model.glb")
    if not row["output_sha"] or not p.is_file():
        raise Fail("tri.not_generated", "No generated model for this asset")
    sha = _sha(p)
    if sha != row["output_sha"]:
        raise Fail("tri.integrity", "model.glb does not match the recorded hash")
    return {
        "relative_path": f"data/assets/{aid}/model.glb",
        "sha256": sha,
        "bytes": p.stat().st_size,
        "format": "glb",
    }


def runtime_status(a, ctx):
    miss = runner.missing(_data(ctx)[1])
    return {"ready": not miss, "missing": miss, "steps": runner.STEPS}


def rig_plan(a, ctx):
    return factory.rig_job(a, ctx, asset_export(a, ctx))


TOOLS = {
    f.__name__: f
    for f in (
        asset_list,
        asset_save,
        preflight,
        generate_3d,
        mesh_preview,
        asset_export,
        runtime_status,
        rig_plan,
        factory.backend_catalog,
        factory.procedural_3d_generate,
        factory.mesh_repair,
        factory.splat_inspect,
        factory.ashen_render_plan,
        factory.rocko_render_execute,
        factory.ashen_render_execute,
        mesh_budget.mesh_budget_analyze,
        runtimes.backend_install,
        runtimes.backend_install_status,
        runtimes.backend_remove,
        runtimes.backend_run,
        # v0.7.0 Pro 3D Asset-Production Pipeline tools
        mesh_pipeline.mesh_process,
        mesh_pipeline.uv_unwrap,
        mesh_pipeline.texture_bake,
        mesh_pipeline.rig_execute,
        mesh_pipeline.animation_retarget,
        mesh_pipeline.lod_generate,
        mesh_pipeline.scene_export,
    )
}


def _safe_error_response(code: str, message: str, extra: dict | None = None) -> dict:
    payload = {"ok": False, "error": {"code": code, "message": message, **(extra or {})}}
    try:
        return budget.enforce_response_budget(payload, max_bytes=budget.DEFAULT_MAX_STDOUT_BYTES)
    except Exception:
        return {"ok": False, "error": {"code": "tri.internal", "message": "Internal serialization error"}}


def invoke(tool, arguments, context):
    try:
        fn = TOOLS.get(tool)
        if fn is None:
            raise Fail("tri.unknown_tool", "Unknown tool")
        if not isinstance(arguments, dict):
            raise Fail("tri.invalid", "arguments must be an object")
        out = fn(arguments, context)
        out["ok"] = True
        return budget.enforce_response_budget(out, max_bytes=budget.DEFAULT_MAX_STDOUT_BYTES)
    except Fail as e:
        return _safe_error_response(e.code, e.message, e.extra)
    except safe_fs.UnsafePathError as e:
        return _safe_error_response("tri.unsafe_path", str(e)[:300])
    except ValueError as e:
        return _safe_error_response("tri.invalid", str(e)[:300])
    except Exception as e:
        return _safe_error_response("tri.internal", f"{type(e).__name__}: {str(e)[:200]}")
