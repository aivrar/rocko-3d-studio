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

    def test_version_bumped_to_0_4_4(self):
        manifest = json.loads((ROOT / "rocko-app.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["version"], "0.4.4")
        self.assertEqual(runtimes.VIEWER_USER_AGENT, "Rocko3DStudio/0.4.4")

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
        self.assertIn("onState: () => refresh({ preserveDirty: true })", app_js)
        self.assertIn("if (inspectorDirty && !force) return;", app_js)
        self.assertIn("if (!(preserveDirty && inspectorDirty))", app_js)


if __name__ == "__main__":
    unittest.main()
