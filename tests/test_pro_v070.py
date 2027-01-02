"""Pro v0.7.0 acceptance suite and mandatory fleet-wide release gate tests for Rocko 3D Studio."""
from __future__ import annotations

from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import gltf_io  # noqa: E402
import main  # noqa: E402
from rocko_core import artifacts, budget, durable_io, processes, safe_fs  # noqa: E402


def _make_host_db(db_path: Path, *, journal_mode: str = "DELETE", state_json: str = '{"host_owner":"agent-rocko","pinned":true}') -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(f"PRAGMA journal_mode = {journal_mode}")
        conn.execute(
            "CREATE TABLE app_state("
            "id INTEGER PRIMARY KEY,"
            "state_json TEXT NOT NULL,"
            "state_revision INTEGER NOT NULL,"
            "updated_at_ns INTEGER NOT NULL,"
            "host_actor TEXT NOT NULL DEFAULT 'system',"
            "host_custom_meta TEXT NOT NULL DEFAULT 'preserve-exact')"
        )
        conn.execute(
            "INSERT INTO app_state(id,state_json,state_revision,updated_at_ns,host_actor,host_custom_meta) "
            "VALUES(1, ?, 7, 1000, 'host-controller', 'do-not-touch')",
            (state_json,),
        )
        conn.commit()
    finally:
        conn.close()


def _make_ctx(app_root: Path, *, journal_mode: str = "DELETE") -> dict:
    db = app_root / "state" / "app.db"
    _make_host_db(db, journal_mode=journal_mode)
    return {
        "app_id": "rocko-3d-studio",
        "db_path": str(db),
        "read_only": False,
        "job_id": "pro-v070-test",
        "gpu_device": 0,
        "gpu_lease_id": "lease-v070",
        "report_progress": lambda p, m: None,
    }


def _disconnected_broken_cube_obj() -> str:
    """Build a broken cube OBJ: disconnected unshared triangle vertices, 1 degenerate face, 1 duplicate face, inverted faces."""
    corners = [
        (-1.0, -1.0, -1.0), (1.0, -1.0, -1.0), (1.0, -1.0, 1.0), (-1.0, -1.0, 1.0),
        (-1.0, 1.0, -1.0), (1.0, 1.0, -1.0), (1.0, 1.0, 1.0), (-1.0, 1.0, 1.0),
    ]
    tris = [
        (0, 1, 2), (0, 2, 3),  # bottom
        (4, 6, 5), (4, 7, 6),  # top
        (0, 4, 5), (0, 5, 1),  # back
        (1, 5, 6), (1, 6, 2),  # right
        (2, 6, 7), (2, 7, 3),  # front
        (3, 7, 4), (3, 4, 0),  # left
    ]
    lines = ["# Disconnected, inverted, duplicate, degenerate test cube"]
    vid = 1
    for idx, (a, b, c) in enumerate(tris):
        # Intentionally invert half the triangles so winding is inconsistent!
        tri = (a, c, b) if idx % 2 == 1 else (a, b, c)
        for ci in tri:
            x, y, z = corners[ci]
            lines.append(f"v {x} {y} {z}")
        lines.append(f"f {vid} {vid + 1} {vid + 2}")
        vid += 3
    # Add duplicate triangle (same coordinates as tris[0])
    for ci in tris[0]:
        x, y, z = corners[ci]
        lines.append(f"v {x} {y} {z}")
    lines.append(f"f {vid} {vid + 1} {vid + 2}")
    vid += 3
    # Add degenerate zero-area triangle (collinear points)
    lines.append("v 0 0 0\nv 1 0 0\nv 2 0 0")
    lines.append(f"f {vid} {vid + 1} {vid + 2}")
    return "\n".join(lines) + "\n"


class ProV070AndReleaseGateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp_root = Path(tmp.name)
        self.app_root = self.tmp_root / "rocko-3d-studio"
        self.app_root.mkdir(parents=True)
        self.shared_root = self.tmp_root / "_shared_runtimes"
        self.enterContext(patch.dict(os.environ, {"ROCKO_SHARED_RUNTIMES_DIR": str(self.shared_root)}))
        self.ctx = _make_ctx(self.app_root)
        self.manifest = json.loads((ROOT / "rocko-app.json").read_text(encoding="utf-8"))

    def _assert_schema(self, tool_name: str, payload: dict) -> None:
        self.assertTrue(payload["ok"], payload)
        a_b, u_b = budget.measure_dual_json_bytes(payload)
        self.assertLessEqual(max(a_b, u_b), 35_000)
        tool = next(t for t in self.manifest["tools"] if t["name"] == tool_name)

        def check(val, sch):
            if isinstance(val, dict):
                props = sch["properties"]
                self.assertFalse(set(val) - set(props), f"{tool_name}: unexpected keys {set(val) - set(props)}")
                self.assertFalse(set(sch.get("required", ())) - set(val))
                for k, v in val.items():
                    check(v, props[k])
            elif isinstance(val, list):
                for item in val:
                    check(item, sch["items"])

        check(payload, tool["output_schema"])

    # ------------------------------------------------------------------
    # Gate 1: test_manifest_budget & host contracts validation
    # ------------------------------------------------------------------
    def test_manifest_budget(self):
        raw = (ROOT / "rocko-app.json").read_text(encoding="utf-8")
        self.assertLessEqual(len(raw.encode("utf-8")), 60_000)
        manifest = json.loads(raw)
        self.assertEqual(manifest["version"], "0.7.0")
        self.assertEqual(manifest["python"]["requirements"], [])
        self.assertFalse(manifest["resources"]["gpu"])
        self.assertEqual(len(manifest["tools"]), 27)
        self.assertCountEqual([t["name"] for t in manifest["tools"]], main.TOOLS.keys())

        # Compact 1 tool per line
        tool_lines = [ln for ln in raw.splitlines() if ln.startswith('{"name":')]
        self.assertEqual(len(tool_lines), len(manifest["tools"]))

        # Validate against AgentRocko contracts if available in workspace
        contracts_dir = Path(r"E:\AgentRocko\src")
        if (contracts_dir / "agent_rocko" / "rocko_apps_contracts.py").is_file():
            sys.path.insert(0, str(contracts_dir))
            from agent_rocko import rocko_apps_contracts as contracts

            spec = contracts.validate_manifest_dict(manifest, expected_app_id="rocko-3d-studio")
            self.assertEqual(spec.version, "0.7.0")
            if hasattr(contracts, "load_manifest_file"):
                spec2 = contracts.load_manifest_file(ROOT / "rocko-app.json", expected_app_id="rocko-3d-studio")
                self.assertEqual(len(spec2.tools), 27)

    # ------------------------------------------------------------------
    # Gate 2: test_host_revision_preservation (state_json, custom cols, DELETE & WAL)
    # ------------------------------------------------------------------
    def test_host_revision_preservation(self):
        for jmode in ("DELETE", "WAL"):
            with self.subTest(journal_mode=jmode):
                app_dir = self.tmp_root / f"host_{jmode.lower()}"
                app_dir.mkdir(parents=True)
                orig_state = '{"host_owner":"agent-rocko","nested":{"keep":123}}'
                db_path = app_dir / "state" / "app.db"
                _make_host_db(db_path, journal_mode=jmode, state_json=orig_state)
                c = {
                    "app_id": "rocko-3d-studio",
                    "db_path": str(db_path),
                    "read_only": False,
                    "gpu_device": 0,
                    "gpu_lease_id": "lease",
                }
                res = main.invoke(
                    "asset_save",
                    {"name": "Hero", "image_ref": "", "seed": 1, "steps": 12, "texture_size": 1024, "target_faces": 10000},
                    c,
                )
                self.assertTrue(res["ok"], res)
                res2 = main.invoke("procedural_3d_generate", {"shape": "cube", "size": 2, "format": "obj"}, c)
                self.assertTrue(res2["ok"], res2)

                with closing(sqlite3.connect(db_path)) as conn:
                    actual_mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
                    row = conn.execute(
                        "SELECT state_json, state_revision, updated_at_ns, host_actor, host_custom_meta "
                        "FROM app_state WHERE id=1"
                    ).fetchone()
                    meta = conn.execute("SELECT value_json FROM tri_app_meta WHERE key='last_event'").fetchone()

                self.assertEqual(actual_mode.lower(), jmode.lower())
                # Host state_json and custom host columns MUST remain byte-for-byte intact!
                self.assertEqual(row[0], orig_state)
                self.assertEqual(row[1], 9)  # started at 7 -> +1 save -> +1 procedural
                self.assertGreater(row[2], 1000)
                self.assertEqual(row[3], "host-controller")
                self.assertEqual(row[4], "do-not-touch")
                # App metadata lives in app-owned tri_app_meta table
                self.assertIsNotNone(meta)
                self.assertEqual(json.loads(meta[0])["last"], "procedural")

    # ------------------------------------------------------------------
    # Gate 3: test_stdout_dual_encoding (ASCII + UTF-8 emoji/CJK + ANSI strip + NaN/Inf reject)
    # ------------------------------------------------------------------
    def test_stdout_dual_encoding(self):
        # 1. Non-finite float rejected cleanly
        with self.assertRaises(ValueError):
            budget.enforce_response_budget({"ok": True, "val": float("nan")})
        with self.assertRaises(ValueError):
            budget.enforce_response_budget({"ok": True, "val": float("inf")})

        # 2. ANSI + control characters stripped and oversized emoji/CJK trimmed <= 35,000 B in BOTH encodings
        noisy = {"ok": True, "logs": "\x1b[31mERR\x1b[0m\x00\x07 " + ("🚀✨龍テスト" * 2000)}
        enforced = budget.enforce_response_budget(noisy, max_bytes=35_000)
        self.assertTrue(enforced["ok"])
        self.assertNotIn("\x1b", enforced["logs"])
        self.assertNotIn("\x00", enforced["logs"])
        self.assertNotIn("\x07", enforced["logs"])
        a_len, u_len = budget.measure_dual_json_bytes(enforced)
        self.assertLessEqual(a_len, 35_000)
        self.assertLessEqual(u_len, 35_000)

        # 3. Error envelopes also strictly capped under 36,000 B
        huge_err = {"ok": False, "error": {"code": "tri.invalid", "message": "🔥龍" * 5000}}
        enforced_err = budget.enforce_response_budget(huge_err, max_bytes=35_000)
        ea, eu = budget.measure_dual_json_bytes(enforced_err)
        self.assertLessEqual(max(ea, eu), 35_000)

    # ------------------------------------------------------------------
    # Gate 4: test_read_only_dispatch
    # ------------------------------------------------------------------
    def test_read_only_dispatch(self):
        # Create a valid input mesh while writable
        inbox = self.app_root / "data" / "inbox"
        inbox.mkdir(parents=True, exist_ok=True)
        (inbox / "broken.obj").write_text(_disconnected_broken_cube_obj(), encoding="utf-8")

        ro_ctx = {**self.ctx, "read_only": True}
        # Inspection mode MUST succeed in read_only!
        insp = main.invoke("mesh_repair", {"relative_path": "data/inbox/broken.obj", "mode": "inspect"}, ro_ctx)
        self.assertTrue(insp["ok"], insp)

        # Every mutating / Pro write tool MUST return tri.read_only
        mutating_calls = [
            ("mesh_repair", {"relative_path": "data/inbox/broken.obj", "mode": "execute"}),
            ("mesh_process", {"relative_path": "data/inbox/broken.obj"}),
            ("uv_unwrap", {"relative_path": "data/inbox/broken.obj"}),
            ("texture_bake", {"relative_path": "data/inbox/broken.obj"}),
            ("rig_execute", {"relative_path": "data/inbox/broken.obj"}),
            ("animation_retarget", {"relative_path": "data/inbox/broken.obj", "auto_rig": True}),
            ("lod_generate", {"relative_path": "data/inbox/broken.obj"}),
            ("scene_export", {"relative_path": "data/inbox/broken.obj"}),
            ("rocko_render_execute", {"shape": "cube", "width": 64, "height": 64}),
            ("ashen_render_execute", {"shape": "cube", "width": 64, "height": 64}),
            ("procedural_3d_generate", {"shape": "cube", "backend": "stdlib"}),
            ("backend_install", {"backend": "triposr", "accept_license": True}),
            ("backend_remove", {"backend": "triposr"}),
            ("backend_run", {"backend": "rocko_renderer"}),
        ]
        for tool_name, args in mutating_calls:
            with self.subTest(tool=tool_name):
                res = main.invoke(tool_name, args, ro_ctx)
                self.assertFalse(res["ok"], f"{tool_name} must fail under read_only")
                self.assertEqual(res["error"]["code"], "tri.read_only", res)

        self.assertFalse((self.app_root / "data" / "revisions").exists())
        self.assertFalse((self.app_root / "data" / "exports").exists())
        self.assertFalse((self.app_root / "data" / "lods").exists())

    # ------------------------------------------------------------------
    # Gate 5: test_large_write_durability (4 MiB - 1, 4 MiB, 4 MiB + 1 & 5 MiB atomic failure cleanup)
    # ------------------------------------------------------------------
    def test_large_write_durability(self):
        out_dir = self.app_root / "data" / "exports"
        out_dir.mkdir(parents=True, exist_ok=True)
        four_mib = 4 * 1024 * 1024

        # 1. Verify exact ordering fsync -> posix_fadvise at 4 MiB - 1, 4 MiB, 4 MiB + 1
        for label, size, expect_large in (
            ("4MiB-1", four_mib - 1, False),
            ("4MiB", four_mib, True),
            ("4MiB+1", four_mib + 1, True),
        ):
            events: list[str] = []
            dest = out_dir / f"file_{label}.bin"
            orig_fsync = durable_io.os.fsync

            def spy_fsync(fd):
                events.append("fsync")
                return orig_fsync(fd)

            def spy_evict(fd_or_path, *, min_bytes=durable_io.LARGE_FILE_THRESHOLD_BYTES):
                events.append("fadvise")
                return True

            with (
                self.subTest(label=label),
                patch.object(durable_io.os, "fsync", side_effect=spy_fsync),
                patch.object(durable_io, "evict_page_cache", side_effect=spy_evict),
            ):
                written = durable_io.atomic_write_bytes(dest, b"X" * size)
                self.assertEqual(written, size)
                self.assertEqual(dest.stat().st_size, size)
                if expect_large:
                    if os.name == "nt":
                        self.assertEqual(events, ["fsync", "fadvise"])
                    else:
                        # File fsync -> POSIX_FADV_DONTNEED -> atomic replace -> POSIX parent dir fsync
                        self.assertEqual(events[:2], ["fsync", "fadvise"])
                        self.assertIn(len(events), (2, 3))
                else:
                    self.assertEqual(events, [])

        # 2. Simulated failure mid-5 MiB export MUST preserve existing destination and leave zero .tmp files
        five_mib = 5 * 1024 * 1024
        dest_5m = out_dir / "scene_5mib.glb"
        dest_5m.write_bytes(b"ORIGINAL_GOOD")

        def failing_stream(fh):
            fh.write(b"Z" * (five_mib // 2))
            raise OSError("Simulated disk full mid-5MiB write")

        with self.assertRaises(OSError):
            durable_io.atomic_write_stream(dest_5m, failing_stream, suffix=".glb.tmp")

        self.assertEqual(dest_5m.read_bytes(), b"ORIGINAL_GOOD")
        leftover_tmps = [p.name for p in out_dir.iterdir() if p.name.startswith(".tmp_")]
        self.assertEqual(leftover_tmps, [])

    # ------------------------------------------------------------------
    # Gate 6: test_portable_paths (C:, /mnt/c, symlinks, reparse, SQLite sidecars)
    # ------------------------------------------------------------------
    def test_portable_paths(self):
        for bad in (r"C:\evil\x.glb", "c:/evil/x.glb", "/mnt/c/evil.glb", "/cygdrive/c/evil.glb", "../escape.glb", r"\\server\share\x.glb"):
            with self.subTest(bad=bad):
                with self.assertRaises(safe_fs.UnsafePathError):
                    safe_fs.validate_safe_path(bad)

        # SQLite sidecar symlink / reparse rejection
        db_p = self.app_root / "state" / "sidecar_test.db"
        db_p.write_bytes(b"")
        wal_sidecar = Path(str(db_p) + "-wal")
        with patch.object(safe_fs, "is_symlink_or_reparse", side_effect=lambda p: p == wal_sidecar):
            with self.assertRaises(safe_fs.UnsafePathError):
                safe_fs.validate_sqlite_path_and_sidecars(db_p)

    # ------------------------------------------------------------------
    # Gate 7: test_windows_process_identity (no os.kill on nt + PID reuse detection)
    # ------------------------------------------------------------------
    def test_windows_process_identity(self):
        import ctypes

        class _FakeK32:
            def __init__(self, exit_code):
                self.exit_code = exit_code
                self.closed = 0

            def OpenProcess(self, access, inherit, pid):
                return 77

            def GetExitCodeProcess(self, handle, out_ptr):
                out_ptr._obj.value = self.exit_code
                return 1

            def CloseHandle(self, handle):
                self.closed += 1
                return 1

        k32 = _FakeK32(259)
        with (
            patch.object(processes.os, "name", "nt"),
            patch.object(processes.os, "kill", side_effect=AssertionError("os.kill forbidden on win32")),
            patch.object(ctypes, "WinDLL", return_value=k32, create=True),
            patch.object(processes, "get_process_creation_time", return_value=999999),
        ):
            # Same creation time -> alive
            self.assertTrue(processes.is_pid_alive(4321, expected_create_time=999999))
            # Different creation time (PID reused by OS!) -> False!
            self.assertFalse(processes.is_pid_alive(4321, expected_create_time=111111))
            self.assertEqual(k32.closed, 2)

    # ------------------------------------------------------------------
    # Acceptance Test A: Repair disconnected/degenerate/inverted mesh -> reimport GLB ->
    #                    UV unwrap -> texture bake -> rig execute -> animation retarget!
    # ------------------------------------------------------------------
    def test_full_pro_asset_production_pipeline_offline(self):
        inbox = self.app_root / "data" / "inbox"
        inbox.mkdir(parents=True, exist_ok=True)
        (inbox / "broken_cube.obj").write_text(_disconnected_broken_cube_obj(), encoding="utf-8")

        # 1. Inspect confirms broken mesh (disconnected -> boundary edges, degenerate face, duplicate face)
        insp = main.invoke("mesh_repair", {"relative_path": "data/inbox/broken_cube.obj", "mode": "inspect"}, self.ctx)
        self._assert_schema("mesh_repair", insp)
        self.assertEqual(insp["mode"], "inspect")
        self.assertFalse(insp["watertight"])
        self.assertGreater(insp["degenerate_faces"], 0)
        self.assertGreater(insp["boundary_edges"], 0)

        # 2. Execute real mesh_repair -> welds vertices, strips degenerate & duplicate faces, fixes winding!
        rep = main.invoke(
            "mesh_repair",
            {"relative_path": "data/inbox/broken_cube.obj", "mode": "execute", "format": "glb"},
            self.ctx,
        )
        self._assert_schema("mesh_repair", rep)
        self.assertEqual(rep["mode"], "execute")
        self.assertTrue(rep["repaired"])
        self.assertTrue(rep["verified"])
        self.assertEqual(rep["vertex_count"], 8)
        self.assertEqual(rep["triangle_count"], 12)
        self.assertEqual(rep["degenerate_faces"], 0)
        self.assertEqual(rep["boundary_edges"], 0)
        self.assertEqual(rep["nonmanifold_edges"], 0)
        self.assertTrue(rep["watertight"])
        self.assertTrue(rep["winding_consistent"])
        self.assertGreater(rep["operations_applied"]["welded_vertices"], 0)
        self.assertGreaterEqual(rep["operations_applied"]["removed_degenerate_faces"], 1)
        self.assertGreaterEqual(rep["operations_applied"]["removed_duplicate_faces"], 1)

        repaired_glb = self.app_root / rep["output_relative_path"]
        ver_rep = gltf_io.verify_glb(repaired_glb)
        self.assertTrue(ver_rep["valid"], ver_rep["errors"])
        self.assertTrue(ver_rep["stats"]["has_normals"])

        # 3. Non-destructive mesh_process (center + normalize scale + ground_y)
        proc = main.invoke(
            "mesh_process",
            {"relative_path": rep["output_relative_path"], "center": True, "normalize_scale": True, "target_extent": 2.0, "ground_y": True},
            self.ctx,
        )
        self._assert_schema("mesh_process", proc)
        self.assertTrue(proc["verified"])
        self.assertAlmostEqual(proc["after"]["bounds_min"][1], 0.0, places=4)
        self.assertAlmostEqual(proc["after"]["bounds_max"][1], 2.0, places=4)

        # 4. UV Unwrap (box + chart + cylindrical) writes verified TEXCOORD_0 into GLB
        for uv_method in ("box", "chart", "cylindrical", "planar"):
            with self.subTest(uv_method=uv_method):
                uv_res = main.invoke(
                    "uv_unwrap",
                    {"relative_path": proc["relative_path"], "method": uv_method, "format": "glb"},
                    self.ctx,
                )
                self._assert_schema("uv_unwrap", uv_res)
                self.assertTrue(uv_res["verified"])
                self.assertGreaterEqual(uv_res["island_count"], 1)
                self.assertGreater(uv_res["coverage_pct"], 0.0)
                ver_uv = gltf_io.verify_glb(self.app_root / uv_res["relative_path"])
                self.assertTrue(ver_uv["valid"], ver_uv["errors"])
                self.assertTrue(ver_uv["stats"]["has_uvs"])
                if uv_method == "box":
                    box_uv_rel = uv_res["relative_path"]

        # 5. PBR Texture Bake (normal, ao, curvature, roughness) -> valid PNGs + valid glTF PBR bindings!
        bake = main.invoke(
            "texture_bake",
            {
                "relative_path": box_uv_rel,
                "maps": ["normal", "ao", "curvature", "roughness", "base_color"],
                "resolution": 64,
            },
            self.ctx,
        )
        self._assert_schema("texture_bake", bake)
        self.assertTrue(bake["verified"])
        self.assertEqual(len(bake["textures"]), 5)
        for tex in bake["textures"]:
            raw_png = (self.app_root / tex["relative_path"]).read_bytes()
            self.assertTrue(raw_png.startswith(b"\x89PNG\r\n\x1a\n"))
            self.assertEqual(hashlib.sha256(raw_png).hexdigest(), tex["sha256"])
        ver_bake = gltf_io.verify_glb(self.app_root / bake["relative_path"])
        self.assertTrue(ver_bake["valid"], ver_bake["errors"])
        self.assertGreaterEqual(ver_bake["stats"]["texture_count"], 4)
        self.assertEqual(ver_bake["stats"]["material_count"], 1)

        # 6. Rig Execute (humanoid, quadruped, prop) -> JOINTS_0 + WEIGHTS_0 summing to 1.0!
        for skel in ("humanoid", "quadruped", "prop"):
            with self.subTest(skeleton=skel):
                rig = main.invoke(
                    "rig_execute",
                    {"relative_path": bake["relative_path"], "skeleton": skel, "max_bones": 64},
                    self.ctx,
                )
                self._assert_schema("rig_execute", rig)
                self.assertTrue(rig["verified"])
                self.assertGreater(rig["joint_count"], 0)
                self.assertAlmostEqual(rig["min_weight_sum"], 1.0, places=3)
                self.assertAlmostEqual(rig["max_weight_sum"], 1.0, places=3)
                ver_rig = gltf_io.verify_glb(self.app_root / rig["relative_path"])
                self.assertTrue(ver_rig["valid"], ver_rig["errors"])
                self.assertTrue(ver_rig["stats"]["has_skin"])
                self.assertAlmostEqual(ver_rig["stats"]["min_weight_sum"], 1.0, places=3)
                self.assertAlmostEqual(ver_rig["stats"]["max_weight_sum"], 1.0, places=3)
                if skel == "humanoid":
                    rigged_rel = rig["relative_path"]

        # 7. Animation Retarget (preset + custom Mixamo-style JSON clip) -> valid glTF animations!
        anim_preset = main.invoke(
            "animation_retarget",
            {"relative_path": rigged_rel, "preset": "walk", "duration_seconds": 1.5, "fps": 12},
            self.ctx,
        )
        self._assert_schema("animation_retarget", anim_preset)
        self.assertTrue(anim_preset["verified"])
        self.assertGreater(anim_preset["channel_count"], 0)
        self.assertIn("Hips", anim_preset["mapped_bones"])
        ver_anim = gltf_io.verify_glb(self.app_root / anim_preset["relative_path"])
        self.assertTrue(ver_anim["valid"], ver_anim["errors"])
        self.assertGreaterEqual(ver_anim["stats"]["animation_count"], 1)

        # Custom Mixamo-aliased JSON clip
        mixamo_clip = {
            "name": "mixamo_wave",
            "source_hip_height": 1.0,
            "keyframes": [
                {"time": 0.0, "bones": {"mixamorig:Hips": {"translation": [0, 0, 0], "rotation": [0, 0, 0]}, "mixamorig:RightArm": {"rotation": [0, 0, 60]}}},
                {"time": 0.5, "bones": {"mixamorig:Hips": {"translation": [0, 0.05, 0], "rotation": [0, 10, 0]}, "mixamorig:RightArm": {"rotation": [0, 0, 95]}}},
                {"time": 1.0, "bones": {"mixamorig:Hips": {"translation": [0, 0, 0], "rotation": [0, 0, 0]}, "mixamorig:RightArm": {"rotation": [0, 0, 60]}}},
            ],
        }
        clip_file = inbox / "mixamo_wave.json"
        clip_file.write_text(json.dumps(mixamo_clip), encoding="utf-8")
        anim_custom = main.invoke(
            "animation_retarget",
            {"relative_path": rigged_rel, "clip_path": "data/inbox/mixamo_wave.json"},
            self.ctx,
        )
        self._assert_schema("animation_retarget", anim_custom)
        self.assertTrue(anim_custom["verified"])
        self.assertIn("Hips", anim_custom["mapped_bones"])
        self.assertIn("RightUpperArm", anim_custom["mapped_bones"])

        # Verify GLB roundtrip preserves embedded PBR textures, skin, AND animations!
        reimported = gltf_io.read_mesh(self.app_root / anim_custom["relative_path"])
        self.assertIsNotNone(reimported.skin)
        self.assertGreaterEqual(len(reimported.animations), 1)
        self.assertTrue(
            any(
                m.normal_image is not None or m.occlusion_image is not None or m.metallic_roughness_image is not None
                for m in reimported.materials
            ),
            "GLB reimport must preserve embedded PBR texture images",
        )

        # Unmappable custom clip MUST fail cleanly instead of fabricating fake animation
        bad_clip = inbox / "unmapped_clip.json"
        bad_clip.write_text(
            json.dumps({"name": "alien", "times": [0.0, 1.0], "tracks": {"Tentacle99": {"rotation": [[0, 0, 0, 1], [0, 0, 0, 1]]}}}),
            encoding="utf-8",
        )
        bad_anim = main.invoke(
            "animation_retarget",
            {"relative_path": rigged_rel, "clip_path": "data/inbox/unmapped_clip.json"},
            self.ctx,
        )
        self.assertFalse(bad_anim["ok"])
        self.assertEqual(bad_anim["error"]["code"], "tri.invalid")

    # ------------------------------------------------------------------
    # Acceptance Test B: Progressive LOD0 > LOD1 > LOD2 strictly decreasing triangle counts
    # ------------------------------------------------------------------
    def test_lod_generate_strictly_decreasing_triangle_counts(self):
        # Test on both hero valkyrie_drone (~5600 tris) and simple cube (12 tris)
        saved = main.invoke(
            "asset_save",
            {"name": "Valkyrie Hero", "image_ref": "", "seed": 42, "steps": 12, "texture_size": 1024, "target_faces": 50000},
            self.ctx,
        )
        aid = saved["asset_id"]
        gen = main.invoke(
            "procedural_3d_generate",
            {"shape": "valkyrie_drone", "size": 2, "format": "obj", "asset_id": aid},
            self.ctx,
        )
        self.assertTrue(gen["ok"], gen)

        lod_res = main.invoke("lod_generate", {"asset_id": aid, "ratios": [1.0, 0.5, 0.25], "format": "glb"}, self.ctx)
        self._assert_schema("lod_generate", lod_res)
        self.assertTrue(lod_res["strictly_decreasing"])
        self.assertEqual(len(lod_res["lods"]), 3)
        t0, t1, t2 = [item["triangle_count"] for item in lod_res["lods"]]
        self.assertGreater(t0, t1)
        self.assertGreater(t1, t2)
        self.assertGreater(t2, 0)
        for item in lod_res["lods"]:
            ver = gltf_io.verify_glb(self.app_root / item["relative_path"])
            self.assertTrue(ver["valid"], ver["errors"])
            self.assertEqual(ver["stats"]["triangle_count"], item["triangle_count"])

        # Also verify OBJ LOD chain on small cube
        cube = main.invoke("procedural_3d_generate", {"shape": "cube", "size": 2, "format": "obj"}, self.ctx)
        lod_cube = main.invoke("lod_generate", {"relative_path": cube["relative_path"], "ratios": [1.0, 0.5, 0.25], "format": "obj"}, self.ctx)
        self._assert_schema("lod_generate", lod_cube)
        self.assertTrue(lod_cube["strictly_decreasing"])
        c0, c1, c2 = [item["triangle_count"] for item in lod_cube["lods"]]
        self.assertGreater(c0, c1)
        self.assertGreater(c1, c2)

    # ------------------------------------------------------------------
    # Acceptance Test C: Verified multi-asset scene_export + Artifact Exchange v1 + rmm: turntable
    # ------------------------------------------------------------------
    def test_scene_export_and_artifact_roundtrip(self):
        c1 = main.invoke("procedural_3d_generate", {"shape": "cube", "size": 2, "format": "obj"}, self.ctx)
        c2 = main.invoke("procedural_3d_generate", {"shape": "pyramid", "size": 2, "format": "obj"}, self.ctx)

        exp = main.invoke(
            "scene_export",
            {
                "items": [
                    {"relative_path": c1["relative_path"], "translation": [0.0, 0.0, 0.0]},
                    {"relative_path": c2["relative_path"], "translation": [3.0, 0.0, 0.0], "scale": [1.5, 1.5, 1.5]},
                ],
                "format": "glb",
                "export_name": "duo_scene",
                "target_consumer": "rocko-game-studio",
                "include_turntable": True,
            },
            self.ctx,
        )
        self._assert_schema("scene_export", exp)
        self.assertTrue(exp["verified"])
        self.assertEqual(exp["mesh_count"], 2)
        self.assertTrue(exp["media_bus_ref"].startswith("rmm:rocko-3d-studio:"))
        self.assertTrue((self.app_root / exp["turntable_path"]).read_bytes().startswith(b"\x89PNG\r\n\x1a\n"))

        # Verify GLB structure
        ver = gltf_io.verify_glb(self.app_root / exp["relative_path"])
        self.assertTrue(ver["valid"], ver["errors"])
        self.assertEqual(ver["stats"]["mesh_count"], 2)
        self.assertEqual(ver["stats"]["triangle_count"], 18)  # 12 cube + 6 pyramid

        # Verify Artifact Exchange v1 receipt passes intact and FAILS when modified!
        ok_rec, msg_ok = artifacts.verify_artifact_receipt(exp["artifact"], app_root=self.app_root)
        self.assertTrue(ok_rec, msg_ok)

        # Tamper with exported GLB -> verification MUST reject!
        out_glb = self.app_root / exp["relative_path"]
        raw = bytearray(out_glb.read_bytes())
        raw[-1] ^= 0xFF
        out_glb.write_bytes(bytes(raw))
        bad_rec, msg_bad = artifacts.verify_artifact_receipt(exp["artifact"], app_root=self.app_root)
        self.assertFalse(bad_rec)
        self.assertIn("SHA-256", msg_bad)

    # ------------------------------------------------------------------
    # Acceptance Test D: rocko-packs.json catalog & dynamic hardware discovery
    # ------------------------------------------------------------------
    def test_rocko_packs_catalog_valid(self):
        packs_doc = json.loads((ROOT / "rocko-packs.json").read_text(encoding="utf-8"))
        self.assertEqual(packs_doc["schema_version"], 1)
        self.assertEqual(packs_doc["host_app_id"], "rocko-3d-studio")
        ids = {p["pack_id"] for p in packs_doc["packs"]}
        required_packs = {
            "blender-bpy",
            "trimesh",
            "manifold3d",
            "open3d",
            "xatlas",
            "meshoptimizer",
            "trellis2",
            "triposr",
            "unirig",
            "hunyuan3d2",
            "hy_motion",
            "nerfstudio",
        }
        self.assertTrue(required_packs.issubset(ids), f"Missing packs: {required_packs - ids}")
        for p in packs_doc["packs"]:
            self.assertIn("license_badge", p)
            self.assertIn("vram_tier", p)
            self.assertNotIn("dual-gpu", json.dumps(p).lower())
            self.assertNotIn("5090", json.dumps(p).lower())
            self.assertNotIn("4090", json.dumps(p).lower())


if __name__ == "__main__":
    unittest.main()
