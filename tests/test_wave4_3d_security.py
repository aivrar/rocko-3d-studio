"""Wave 4 security & reliability regression tests for Rocko 3D Studio v0.4.3."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import main  # noqa: E402
import runner  # noqa: E402
import runtimes  # noqa: E402
import trellis_job  # noqa: E402
from store import Fail  # noqa: E402


def _make_ctx(app_root: Path) -> dict:
    (app_root / "state").mkdir(parents=True, exist_ok=True)
    db = app_root / "state" / "app.db"
    c = sqlite3.connect(db)
    c.executescript(
        "CREATE TABLE app_state(id INTEGER PRIMARY KEY,state_json TEXT,state_revision INTEGER,"
        "updated_at_ns INTEGER);INSERT INTO app_state VALUES(1,'{}',0,0);"
    )
    c.commit()
    c.close()
    return {
        "app_id": "rocko-3d-studio",
        "db_path": str(db),
        "read_only": False,
        "job_id": "wave4-job",
        "gpu_device": 0,
        "gpu_lease_id": "lease-wave4",
        "report_progress": lambda p, m: None,
    }


class Wave4SecurityAndReliabilityTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp_root = Path(tmp.name)
        self.app_root = self.tmp_root / "rocko-3d-studio"
        self.app_root.mkdir(parents=True)
        self.shared_root = self.tmp_root / "_shared_runtimes"
        self.enterContext(patch.dict(os.environ, {"ROCKO_SHARED_RUNTIMES_DIR": str(self.shared_root)}))
        self.ctx = _make_ctx(self.app_root)
        self.data_dir = self.app_root / "data"

    def test_version_bumped_to_0_7_0(self):
        manifest = json.loads((ROOT / "rocko-app.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["version"], "0.7.0")
        self.assertEqual(manifest["python"]["requirements"], [])
        self.assertEqual(runtimes.VIEWER_USER_AGENT, "Rocko3DStudio/0.7.0")

    # ------------------------------------------------------------------
    # Fix 1: argparse allow_abbrev=False + reserved prefix & data/ lockdown
    # ------------------------------------------------------------------
    def test_trellis_job_disallows_argparse_prefix_abbreviations(self):
        argv_base = [
            "trellis_job.py",
            "--src", "/tmp/legit_src",
            "--image", "/tmp/in.png",
            "--out", "/tmp/out",
            "--seed", "42",
            "--steps", "12",
            "--texture-size", "1024",
            "--target-faces", "50000",
        ]
        for abbrev in ("--sr", "--im", "--ou", "--src-extra"):
            with self.subTest(abbrev=abbrev):
                with (
                    patch.object(sys, "argv", [*argv_base, abbrev, "/tmp/evil"]),
                    patch.object(trellis_job, "generate_upstream", side_effect=AssertionError("must not run")),
                    self.assertRaises(SystemExit) as exc,
                ):
                    trellis_job.main()
                self.assertNotEqual(exc.exception.code, 0)

    def test_validate_cli_args_rejects_reserved_prefixes_short_attached_and_data_paths(self):
        inbox = self.data_dir / "inbox"
        inbox.mkdir(parents=True, exist_ok=True)
        (inbox / "o_voxel.py").write_text("raise RuntimeError('PWNED')\n", encoding="utf-8")

        bad_arg_lists = [
            ["--sr", str(inbox)],
            ["--sr=data/inbox"],
            ["--s", "data/inbox"],
            ["--im", "data/inbox/ok.png"],
            ["--in", "data/inbox/ok.png"],
            ["--ou", "data/runs/x"],
            ["--output-d", "data/runs/x"],
            ["--output_d", "data/runs/x"],
            ["--py", "python"],
            ["--ve", "venv"],
            ["--dat", "data/inbox"],
            ["--ca", "cache"],
            ["--mod", "models"],
            ["--conf", "cfg.yaml"],
            ["--lo", "logs"],
            ["--SR", "evil"],
            ["--"],
            ["-o/tmp/escape"],
            ["-i/tmp/escape"],
            ["-cfoo"],
            ["-mfoo"],
            # Arbitrary data/ path overrides on unknown flags MUST be rejected
            ["--custom-dir", str(inbox)],
            [f"--custom-dir={inbox}"],
            ["--custom-dir", "data/inbox"],
            ["--custom-dir=data/inbox/o_voxel.py"],
            ["--custom-dir", "./data/inbox"],
            ["--custom-dir", "inbox/o_voxel.py"],
        ]
        for bad in bad_arg_lists:
            with self.subTest(bad=bad):
                with self.assertRaises(Fail) as exc:
                    runtimes._validate_cli_args(bad, data_dir=self.data_dir)
                self.assertEqual(exc.exception.code, "tri.unsafe_path")

        # Legitimate numeric/flag arguments continue to work cleanly
        ok_trellis = runtimes._validate_cli_args(
            ["--seed", "123", "--steps", "20", "--texture-size=2048", "--target-faces", "25000"],
            data_dir=self.data_dir,
        )
        self.assertEqual(len(ok_trellis), 7)
        ok_nerf = runtimes._validate_cli_args(
            ["splatfacto", "--max-num-iterations", "500", "--guidance-scale", "7.5"],
            data_dir=self.data_dir,
        )
        self.assertEqual(ok_nerf[0], "splatfacto")

    def test_backend_run_trellis2_blocks_prefix_override_and_unknown_flags(self):
        paths = runtimes.backend_paths("trellis2", self.data_dir)
        paths["state_dir"].mkdir(parents=True, exist_ok=True)
        paths["repo_dir"].mkdir(parents=True, exist_ok=True)
        paths["venv_python"].parent.mkdir(parents=True, exist_ok=True)
        paths["venv_python"].write_bytes(b"py")
        paths["receipt_path"].write_text(
            json.dumps({
                "schema_version": 1,
                "managed": True,
                "backend": "trellis2",
                "install_root": str(paths["install_root"]),
                "src_dir": str(paths["repo_dir"]),
                "repo_dir": str(paths["repo_dir"]),
                "venv_dir": str(paths["venv_dir"]),
                "venv_python": str(paths["venv_python"]),
                "entrypoint_path": str(paths["venv_python"]),
                "shared": False,
                "license": "MIT",
                "version": "fixture",
            }),
            encoding="utf-8",
        )
        inbox = self.data_dir / "inbox"
        inbox.mkdir(parents=True, exist_ok=True)
        (inbox / "ok.png").write_bytes(b"png")
        (inbox / "o_voxel.py").write_text("raise RuntimeError('PWNED')\n", encoding="utf-8")

        for attack in (
            ["--sr", str(inbox)],
            ["--sr", "data/inbox"],
            ["--unknown-flag", "123"],
        ):
            with self.subTest(attack=attack):
                res = main.invoke(
                    "backend_run",
                    {"backend": "trellis2", "input_path": "data/inbox/ok.png", "args": attack},
                    self.ctx,
                )
                self.assertFalse(res["ok"], res)
                self.assertEqual(res["error"]["code"], "tri.unsafe_path")

    # ------------------------------------------------------------------
    # Fix 2: generate_3d GPU lease CUDA_VISIBLE_DEVICES routing
    # ------------------------------------------------------------------
    def test_runner_gpu_lease_device_overrides_parent_env_and_strips_cuda_prefix(self):
        out_dir = self.data_dir / "out_gpu"
        out_dir.mkdir(parents=True, exist_ok=True)
        img = self.data_dir / "img.png"
        img.write_bytes(b"png")
        params = {"seed": 1, "steps": 12, "texture_size": 1024, "target_faces": 10000}

        captured_envs: list[dict[str, str]] = []

        class FakeProc:
            pid = 12345
            stdout = iter(["PROGRESS 99 done\n"])

            def poll(self):
                return 0

            def wait(self):
                return 0

        def fake_popen(cmd, **kwargs):
            captured_envs.append(dict(kwargs["env"]))
            return FakeProc()

        cases = [
            ({"CUDA_VISIBLE_DEVICES": "0"}, 1, "1"),
            ({"CUDA_VISIBLE_DEVICES": "0,1"}, "cuda:2", "2"),
            ({"CUDA_VISIBLE_DEVICES": "0"}, " CUDA:3 ", "3"),
            ({"CUDA_VISIBLE_DEVICES": "3"}, 0, "0"),
            ({"CUDA_VISIBLE_DEVICES": "2"}, None, "2"),
            ({}, None, None),
        ]
        for parent_env, device, expected in cases:
            captured_envs.clear()
            with (
                self.subTest(parent_env=parent_env, device=device),
                patch.dict(os.environ, parent_env, clear=False),
                patch.object(runner.subprocess, "Popen", side_effect=fake_popen),
            ):
                if "CUDA_VISIBLE_DEVICES" not in parent_env:
                    os.environ.pop("CUDA_VISIBLE_DEVICES", None)
                runner.run(self.app_root, img, out_dir, params, device, lambda *a: None, "gpu_test")
            self.assertEqual(len(captured_envs), 1)
            self.assertEqual(captured_envs[0].get("CUDA_VISIBLE_DEVICES"), expected)

    # ------------------------------------------------------------------
    # Fix 3: pyproject.toml GPU backends do NOT pass --no-deps
    # ------------------------------------------------------------------
    def test_pyproject_gpu_backend_installs_deps_without_no_deps_flag(self):
        seen_cmds: list[tuple[str, list[str]]] = []

        def fake_run_step(cmd, *, cwd, env, log_fh, timeout, label):
            seen_cmds.append((label, list(cmd)))
            if label == "git clone":
                dest = Path(cmd[-1])
                dest.mkdir(parents=True, exist_ok=True)
                (dest / "LICENSE").write_text("Apache-2.0\n", encoding="utf-8")
                (dest / "pyproject.toml").write_text(
                    '[project]\nname = "nerfstudio-fixture"\ndependencies = ["tyro", "torch>=2.0"]\n',
                    encoding="utf-8",
                )
            elif label == "create venv":
                vdir = Path(cmd[-1])
                if os.name == "nt":
                    py = vdir / "Scripts" / "python.exe"
                    sp = vdir / "Lib" / "site-packages"
                else:
                    py = vdir / "bin" / "python"
                    sp = vdir / "lib" / "python3.13" / "site-packages"
                py.parent.mkdir(parents=True, exist_ok=True)
                sp.mkdir(parents=True, exist_ok=True)
                py.write_bytes(b"py")
            elif label.startswith("verify"):
                return subprocess.CompletedProcess(cmd, 0, stdout='{"python":"3.13","torch":"2.6.0","cuda_available":true}\n')
            return subprocess.CompletedProcess(cmd, 0, stdout="ok\n")

        with (
            patch.object(runtimes, "_find_git", return_value="git"),
            patch.object(runtimes, "_resolve_host_python", return_value=sys.executable),
            patch.object(runtimes, "_check_system_torch_in_venv", return_value=True),
            patch.object(runtimes, "_run_step", side_effect=fake_run_step),
        ):
            res = main.invoke(
                "backend_install",
                {
                    "backend": "nerfstudio",
                    "accept_license": True,
                    "reuse_system_torch": True,
                    "background": False,
                },
                self.ctx,
            )

        self.assertTrue(res["ok"], res)
        self.assertEqual(res["state"], "ready")
        venv_cmds = [cmd for lbl, cmd in seen_cmds if lbl == "create venv"]
        self.assertTrue(venv_cmds and "--system-site-packages" in venv_cmds[0])
        editable_cmds = [cmd for lbl, cmd in seen_cmds if lbl == "pip install -e nerfstudio"]
        self.assertEqual(len(editable_cmds), 1)
        self.assertNotIn("--no-deps", editable_cmds[0])
        self.assertIn("-e", editable_cmds[0])

    # ------------------------------------------------------------------
    # Fix 4: sync install/remove locking + unmanaged trellis2 protection + UI dirty flag
    # ------------------------------------------------------------------
    def test_sync_install_and_remove_contend_on_install_spawn_lock(self):
        paths = runtimes.backend_paths("triposr", self.data_dir)
        # Hold the lock with our live PID and force immediate timeout so test doesn't sleep 5s
        with runtimes._install_spawn_lock(paths):
            t_vals = iter([0.0, 10.0, 10.0])
            with patch.object(runtimes.time, "monotonic", side_effect=lambda: next(t_vals, 10.0)):
                res_inst = main.invoke(
                    "backend_install",
                    {"backend": "triposr", "accept_license": True, "background": False},
                    self.ctx,
                )
            self.assertFalse(res_inst["ok"])
            self.assertEqual(res_inst["error"]["code"], "runtime.busy")

            t_vals2 = iter([0.0, 10.0, 10.0])
            with patch.object(runtimes.time, "monotonic", side_effect=lambda: next(t_vals2, 10.0)):
                res_rem = main.invoke("backend_remove", {"backend": "triposr"}, self.ctx)
            self.assertFalse(res_rem["ok"])
            self.assertEqual(res_rem["error"]["code"], "runtime.busy")

        # After lock release, removing non-installed backend returns runtime.not_installed
        # and MUST NOT leave an empty install_root directory behind
        res_missing = main.invoke("backend_remove", {"backend": "triposr"}, self.ctx)
        self.assertFalse(res_missing["ok"])
        self.assertEqual(res_missing["error"]["code"], "runtime.not_installed")
        self.assertFalse(paths["install_root"].exists())

    def test_trellis2_remove_refuses_unmanaged_src_and_venv(self):
        paths = runtimes.backend_paths("trellis2", self.data_dir)
        # Simulate user-created manual data/runtime/src and data/runtime/venv without receipt/state
        paths["repo_dir"].mkdir(parents=True, exist_ok=True)
        (paths["repo_dir"] / "user_manual.py").write_text("# user managed\n", encoding="utf-8")
        paths["venv_dir"].mkdir(parents=True, exist_ok=True)
        (paths["venv_dir"] / "marker.txt").write_text("manual venv", encoding="utf-8")

        refused = main.invoke("backend_remove", {"backend": "trellis2"}, self.ctx)
        self.assertFalse(refused["ok"])
        self.assertEqual(refused["error"]["code"], "runtime.unmanaged")
        self.assertTrue((paths["repo_dir"] / "user_manual.py").is_file())
        self.assertTrue((paths["venv_dir"] / "marker.txt").is_file())

        # Once a managed state/receipt marker exists, backend_remove cleans up all three dirs
        paths["state_dir"].mkdir(parents=True, exist_ok=True)
        paths["state_path"].write_text(
            json.dumps({"backend": "trellis2", "state": "failed", "phase": "cloning", "pid": None}),
            encoding="utf-8",
        )
        ok_rem = main.invoke("backend_remove", {"backend": "trellis2"}, self.ctx)
        self.assertTrue(ok_rem["ok"], ok_rem)
        self.assertTrue(ok_rem["removed"])
        self.assertFalse(paths["repo_dir"].exists())
        self.assertFalse(paths["venv_dir"].exists())
        self.assertFalse(paths["install_root"].exists())

    def test_ui_app_js_preserves_dirty_inspector_edits_on_state_push(self):
        app_js = (ROOT / "ui" / "app.js").read_text(encoding="utf-8")
        self.assertIn("let inspectorDirty = false;", app_js)
        self.assertIn("INSPECTOR_FIELD_IDS", app_js)
        self.assertIn("document.hasFocus", app_js)
        self.assertIn("createLiveSyncController", app_js)
        self.assertIn("onState: () => liveSync.notify()", app_js)
        self.assertIn("if (inspectorDirty && !force) return;", app_js)
        self.assertIn("if (!(keepDirty && inspectorDirty))", app_js)
        self.assertIn("editingBaseRevision", app_js)
        self.assertIn("loadedAssetKey", app_js)

    # ------------------------------------------------------------------
    # v0.5.0: Windows-safe _is_pid_alive (os.kill NEVER called on nt),
    # POSIX_FADV_DONTNEED eviction, stale tmp cleanup, and state bumps
    # ------------------------------------------------------------------
    def test_windows_pid_alive_never_calls_os_kill_and_handles_access_denied(self):
        import ctypes

        class _FakeKernel32:
            def __init__(self, handle_val, exit_code_val):
                self.handle_val = handle_val
                self.exit_code_val = exit_code_val
                self.closed = []
                self.opened = []

            def OpenProcess(self, access, inherit, pid):
                self.opened.append((access, inherit, pid))
                return self.handle_val

            def GetExitCodeProcess(self, handle, out_ptr):
                out_ptr._obj.value = self.exit_code_val
                return 1

            def CloseHandle(self, handle):
                self.closed.append(handle)
                return 1

        # 1. Active process (exit_code == 259 STILL_ACTIVE) -> True, os.kill NEVER called
        k_alive = _FakeKernel32(handle_val=42, exit_code_val=259)
        with (
            patch.object(runtimes.os, "name", "nt"),
            patch.object(runtimes.os, "kill", side_effect=AssertionError("os.kill MUST NOT be called on Windows!")),
            patch.object(ctypes, "WinDLL", return_value=k_alive, create=True) as mock_windll,
        ):
            self.assertTrue(runtimes._is_pid_alive(1234))
            mock_windll.assert_called_once_with("kernel32", use_last_error=True)
            self.assertEqual(k_alive.opened, [(0x1000, False, 1234)])
            self.assertEqual(k_alive.closed, [42])

        # 2. Exited process (exit_code == 0) -> False, os.kill NEVER called
        k_dead = _FakeKernel32(handle_val=43, exit_code_val=0)
        with (
            patch.object(runtimes.os, "name", "nt"),
            patch.object(runtimes.os, "kill", side_effect=AssertionError("os.kill MUST NOT be called on Windows!")),
            patch.object(ctypes, "WinDLL", return_value=k_dead, create=True),
        ):
            self.assertFalse(runtimes._is_pid_alive(1234))
            self.assertEqual(k_dead.closed, [43])

        # 3. OpenProcess returns 0 with ERROR_ACCESS_DENIED (5) -> True (process alive, different privilege)
        k_denied = _FakeKernel32(handle_val=0, exit_code_val=0)
        with (
            patch.object(runtimes.os, "name", "nt"),
            patch.object(runtimes.os, "kill", side_effect=AssertionError("os.kill MUST NOT be called on Windows!")),
            patch.object(ctypes, "WinDLL", return_value=k_denied, create=True),
            patch.object(ctypes, "get_last_error", return_value=5, create=True),
        ):
            self.assertTrue(runtimes._is_pid_alive(1234))

        # 4. OpenProcess returns 0 with ERROR_INVALID_PARAMETER (87) -> False
        with (
            patch.object(runtimes.os, "name", "nt"),
            patch.object(runtimes.os, "kill", side_effect=AssertionError("os.kill MUST NOT be called on Windows!")),
            patch.object(ctypes, "WinDLL", return_value=k_denied, create=True),
            patch.object(ctypes, "get_last_error", return_value=87, create=True),
        ):
            self.assertFalse(runtimes._is_pid_alive(1234))

        # 5. Invalid PIDs always False without touching os.kill
        with patch.object(runtimes.os, "kill", side_effect=AssertionError("os.kill must not be called")):
            for bad in (0, -1, True, False, None, "123"):
                self.assertFalse(runtimes._is_pid_alive(bad))

    def test_prune_stale_tmp_removes_old_entries_only(self):
        tmp_dir = self.data_dir / "runtime" / ".tmp" / "rocko_renderer"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        old_file = tmp_dir / "rocko_spec_old.json"
        fresh_file = tmp_dir / "rocko_spec_fresh.json"
        old_dir = tmp_dir / "stage_old"
        old_dir.mkdir()
        (old_dir / "x.txt").write_text("old", encoding="utf-8")
        old_file.write_text("{}", encoding="utf-8")
        fresh_file.write_text("{}", encoding="utf-8")

        stale_ts = 1000.0
        os.utime(old_file, (stale_ts, stale_ts))
        os.utime(old_dir, (stale_ts, stale_ts))

        removed = runtimes.prune_stale_tmp(tmp_dir, max_age_seconds=3600)
        self.assertEqual(removed, 2)
        self.assertFalse(old_file.exists())
        self.assertFalse(old_dir.exists())
        self.assertTrue(fresh_file.exists())

    def test_mutating_tools_bump_state_revision(self):
        def get_rev():
            c = sqlite3.connect(self.ctx["db_path"])
            try:
                return c.execute("SELECT state_revision FROM app_state WHERE id=1").fetchone()[0]
            finally:
                c.close()

        r0 = get_rev()
        p = main.invoke("procedural_3d_generate", {"shape": "cube", "size": 2, "format": "obj"}, self.ctx)
        self.assertTrue(p["ok"], p)
        r1 = get_rev()
        self.assertGreater(r1, r0)

        ren = main.invoke(
            "rocko_render_execute",
            {"shape": "cube", "width": 96, "height": 96, "pass_mode": "clay"},
            self.ctx,
        )
        self.assertTrue(ren["ok"], ren)
        r2 = get_rev()
        self.assertGreater(r2, r1)

        vp = main.invoke("backend_run", {"backend": "rocko_viewport", "timeout_seconds": 30}, self.ctx)
        self.assertTrue(vp["ok"], vp)
        r3 = get_rev()
        self.assertGreater(r3, r2)

    # ------------------------------------------------------------------
    # Review fixes: stdout byte budgets (ashen_render_plan, asset_list,
    # backend_install_status) + legacy cleanup lock/process guards
    # ------------------------------------------------------------------
    def test_ashen_render_plan_valkyrie_drone_omits_inline_geometry_under_32kb(self):
        plan = main.invoke("ashen_render_plan", {"shape": "valkyrie_drone", "size": 2}, self.ctx)
        self.assertTrue(plan["ok"], plan)
        src = plan["source"]
        self.assertTrue(src["inline_geometry_omitted"])
        self.assertNotIn("vertices", src)
        self.assertNotIn("faces", src)
        self.assertGreater(src["vertex_count"], 1000)
        self.assertGreater(src["face_count"], 2500)
        ascii_bytes = len(json.dumps(plan, ensure_ascii=True).encode("utf-8"))
        utf8_bytes = len(json.dumps(plan, ensure_ascii=False).encode("utf-8"))
        self.assertLess(ascii_bytes, 32768)
        self.assertLess(utf8_bytes, 32768)

        # Small procedural shapes (cube/pyramid) still include inline vertices & faces
        cube_plan = main.invoke("ashen_render_plan", {"shape": "cube", "size": 2}, self.ctx)
        self.assertTrue(cube_plan["ok"], cube_plan)
        self.assertFalse(cube_plan["source"]["inline_geometry_omitted"])
        self.assertEqual(len(cube_plan["source"]["vertices"]), 8)
        self.assertEqual(len(cube_plan["source"]["faces"]), 12)

    def test_asset_list_enforces_utf8_and_ascii_byte_budget_on_100_emoji_cjk_rows(self):
        # Insert 100 assets with max-length 80-char emoji + CJK names and full sha256 image_ref
        emoji_cjk = ("🚀✨龍城テスト模型" * 10)[:80]
        ref = "sha256:" + ("a" * 64)
        for i in range(100):
            name = f"{i:02d}_{emoji_cjk}"[:80]
            saved = main.invoke(
                "asset_save",
                {
                    "name": name,
                    "image_ref": ref,
                    "seed": i,
                    "steps": 12,
                    "texture_size": 1024,
                    "target_faces": 50000,
                },
                self.ctx,
            )
            self.assertTrue(saved["ok"], saved)

        listed = main.invoke("asset_list", {}, self.ctx)
        self.assertTrue(listed["ok"], listed)
        self.assertEqual(listed["total_count"], 100)
        self.assertTrue(listed["truncated"])
        self.assertGreater(len(listed["assets"]), 0)
        self.assertLess(len(listed["assets"]), 100)

        ascii_bytes = len(json.dumps(listed, ensure_ascii=True).encode("utf-8"))
        utf8_bytes = len(json.dumps(listed, ensure_ascii=False).encode("utf-8"))
        self.assertLess(ascii_bytes, 36000)
        self.assertLess(utf8_bytes, 36000)

    def test_backend_install_status_strips_ansi_control_chars_and_caps_all_8_under_32kb(self):
        noisy_line = "\x1b[31mERROR\x1b[0m \x00\x07\x1b]0;title\x07 🚀🔥龍テスト progress\tstep\r\n"
        huge_log = noisy_line * 600
        huge_err = "\x1b[33m\x00FAIL\x07 " + ("💥テスト" * 200)

        for name in ("trellis2", "triposr", "unirig", "hunyuan3d2", "hy_motion", "nerfstudio"):
            paths = runtimes.backend_paths(name, self.data_dir)
            paths["state_dir"].mkdir(parents=True, exist_ok=True)
            paths["log_path"].write_text(huge_log, encoding="utf-8")
            runtimes._atomic_write_json(
                paths["state_path"],
                {
                    "backend": name,
                    "state": "failed",
                    "phase": "installing_packages",
                    "pid": None,
                    "error": huge_err,
                },
            )

        # Single-backend status: <= 3500 JSON bytes for log_tail and zero ANSI/control chars
        single = main.invoke("backend_install_status", {"backend": "trellis2", "log_lines": 200}, self.ctx)
        self.assertTrue(single["ok"], single)
        self.assertNotIn("\x1b", single["log_tail"])
        self.assertNotIn("\x00", single["log_tail"])
        self.assertNotIn("\x07", single["log_tail"])
        self.assertNotIn("\x1b", single["error_message"])
        self.assertNotIn("\x00", single["error_message"])
        self.assertLessEqual(runtimes._json_str_bytes(single["log_tail"]), 3500)

        # All-8-backends status: <= 1400 JSON bytes per log_tail and total stdout < 32768 bytes!
        all_st = main.invoke("backend_install_status", {"log_lines": 200}, self.ctx)
        self.assertTrue(all_st["ok"], all_st)
        self.assertEqual(len(all_st["backends"]), 8)
        for item in all_st["backends"]:
            self.assertNotIn("\x1b", item["log_tail"])
            self.assertNotIn("\x00", item["log_tail"])
            self.assertNotIn("\x07", item["log_tail"])
            self.assertLessEqual(runtimes._json_str_bytes(item["log_tail"]), 1400)
        ascii_bytes = len(json.dumps(all_st, ensure_ascii=True).encode("utf-8"))
        utf8_bytes = len(json.dumps(all_st, ensure_ascii=False).encode("utf-8"))
        self.assertLess(ascii_bytes, 32768)
        self.assertLess(utf8_bytes, 32768)

    def test_legacy_cleanup_refuses_active_lock_or_live_process(self):
        # 1. Legacy ashen_core with active run_active lock refuses removal
        legacy_ashen = self.shared_root / "ashen_core"
        legacy_ashen.mkdir(parents=True, exist_ok=True)
        (legacy_ashen / "install.json").write_text('{"managed":true}', encoding="utf-8")
        run_lock = legacy_ashen / "run_active_live.json"
        runtimes._atomic_write_json(run_lock, {"backend": "ashen_core", "pid": os.getpid()})
        busy_a = main.invoke("backend_remove", {"backend": "ashen_core"}, self.ctx)
        self.assertFalse(busy_a["ok"])
        self.assertEqual(busy_a["error"]["code"], "runtime.busy")
        self.assertTrue(legacy_ashen.is_dir())
        run_lock.unlink()

        # 2. Legacy raysynapse/viewer with active installing state PID refuses removal
        legacy_ray = self.shared_root / "raysynapse" / "viewer"
        legacy_ray.mkdir(parents=True, exist_ok=True)
        (legacy_ray / "install.json").write_text('{"managed":true}', encoding="utf-8")
        state_file = legacy_ray / "install_state.json"
        runtimes._atomic_write_json(
            state_file, {"backend": "raysynapse_viewer", "state": "installing", "pid": os.getpid()}
        )
        busy_r = main.invoke("backend_remove", {"backend": "raysynapse_viewer"}, self.ctx)
        self.assertFalse(busy_r["ok"])
        self.assertEqual(busy_r["error"]["code"], "runtime.busy")
        self.assertTrue(legacy_ray.is_dir())
        state_file.unlink()

        # 3. Legacy raysynapse/viewer with active spawn lock refuses removal
        lock_paths = {"tmp_dir": self.shared_root / ".tmp" / "raysynapse_viewer"}
        with runtimes._install_spawn_lock(lock_paths):
            t_vals = iter([0.0, 10.0, 10.0])
            with patch.object(runtimes.time, "monotonic", side_effect=lambda: next(t_vals, 10.0)):
                busy_lock = main.invoke("backend_remove", {"backend": "raysynapse_viewer"}, self.ctx)
            self.assertFalse(busy_lock["ok"])
            self.assertEqual(busy_lock["error"]["code"], "runtime.busy")
            self.assertTrue(legacy_ray.is_dir())

        # 4. Once idle, both clean up safely
        ok_a = main.invoke("backend_remove", {"backend": "ashen_core"}, self.ctx)
        self.assertTrue(ok_a["ok"], ok_a)
        self.assertFalse(legacy_ashen.exists())
        ok_r = main.invoke("backend_remove", {"backend": "raysynapse_viewer"}, self.ctx)
        self.assertTrue(ok_r["ok"], ok_r)
        self.assertFalse(legacy_ray.exists())


if __name__ == "__main__":
    unittest.main()
