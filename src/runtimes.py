"""Portable shared & app-local 3D backend runtime manager for Rocko 3D Studio.

Manages 1-click installation, live status tracking, safe removal, and bounded
isolated execution for 7 opt-in 3D backends:
  - ashen_core  (shared portable runtime across 3D Studio & Motion Studio)
  - trellis2    (installs into data/runtime/{src,venv,cache} for runner.py)
  - triposr     (data/runtime/triposr/{repo,venv})
  - unirig      (data/runtime/unirig/{repo,venv})
  - hunyuan3d2  (data/runtime/hunyuan3d2/{repo,venv}, Tencent regional opt-in)
  - hy_motion   (data/runtime/hy_motion/{repo,venv}, Tencent regional opt-in)
  - nerfstudio  (data/runtime/nerfstudio/{repo,venv})

All caches, pip downloads, and temporary files stay strictly inside the
portable runtime `.tmp` directory (never C: or `/mnt/c`).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import closing
from pathlib import Path
from typing import Any

import runner
import store
from store import Fail

RECEIPT_FILENAME = "install.json"
STATE_FILENAME = "install_state.json"
LOG_FILENAME = "install.log"
RUN_LOCK_FILENAME = "run_active.json"
RECEIPT_SCHEMA_VERSION = 1

MAX_LOG_TAIL_CHARS = 4000
MAX_RUN_STDOUT_CHARS = 4000
DEFAULT_ASHEN_TIMEOUT = 300
DEFAULT_GPU_INSTALL_TIMEOUT = 1800
DEFAULT_RUN_TIMEOUT = 300
MAX_TIMEOUT = 3600

TENCENT_REGIONAL_NOTICE = (
    "Tencent Hunyuan Community License: Regional opt-in required. "
    "This license EXCLUDES the European Union (EU), United Kingdom (UK), and South Korea (KR). "
    "Confirm regional eligibility and review the upstream LICENSE before installing or running."
)

ASHEN_LICENSE_TEXT = (
    "Ashen Engine (nkieswetter/ashen-engine, Copyright 2026 Nick): "
    "Apache License 2.0 for engine code; CC-BY-4.0 for upstream sample art. "
    "Upstream NOTICE (Ashen Core/NOTICE), LICENSE.txt, and CC-BY-4.0.txt are preserved."
)

INSTALLABLE_BACKENDS: dict[str, dict[str, Any]] = {
    "ashen_core": {
        "display_name": "Ashen Engine",
        "repo": "nkieswetter/ashen-engine",
        "upstream_url": "https://github.com/nkieswetter/ashen-engine",
        "git_url": "https://github.com/nkieswetter/ashen-engine.git",
        "license": "Apache-2.0 (+ CC-BY-4.0 sample art)",
        "license_id": "Apache-2.0",
        "sample_art_license": "CC-BY-4.0",
        "license_url": "https://github.com/nkieswetter/ashen-engine/blob/main/LICENSE.txt",
        "license_text": ASHEN_LICENSE_TEXT,
        "regional_notice": "",
        "copyright": "Copyright 2026 Nick",
        "attribution": "Copyright 2026 Nick (nkieswetter/ashen-engine, Apache-2.0; sample art CC-BY-4.0)",
        "role": "Lightweight Python 3.14 ModernGL offscreen 3D renderer with trimesh mesh bridge",
        "shared": True,
        "shared_apps": ["rocko-3d-studio", "rocko-motion-studio"],
        "gpu": False,
        "default_background": False,
        "default_timeout": DEFAULT_ASHEN_TIMEOUT,
        "pip_packages": ("moderngl", "glcontext", "pillow", "numpy", "trimesh"),
    },
    "trellis2": {
        "display_name": "TRELLIS.2",
        "repo": "microsoft/TRELLIS.2",
        "upstream_url": "https://github.com/microsoft/TRELLIS.2",
        "git_url": "https://github.com/microsoft/TRELLIS.2.git",
        "license": "MIT",
        "license_id": "MIT",
        "license_url": "https://github.com/microsoft/TRELLIS.2/blob/main/LICENSE",
        "license_text": (
            "MIT License (Microsoft Research, microsoft/TRELLIS.2). "
            "Installs into data/runtime/src and data/runtime/venv so generate_3d works immediately "
            "once model weights are staged in data/runtime/cache/hf/hub."
        ),
        "regional_notice": "",
        "attribution": "Microsoft Research (microsoft/TRELLIS.2, MIT)",
        "role": "Image to textured PBR GLB (4B O-Voxel GPU pipeline)",
        "shared": False,
        "shared_apps": ["rocko-3d-studio"],
        "gpu": True,
        "default_background": True,
        "default_timeout": DEFAULT_GPU_INSTALL_TIMEOUT,
        "pip_packages": ("pillow", "numpy", "trimesh"),
    },
    "triposr": {
        "display_name": "TripoSR",
        "repo": "VAST-AI-Research/TripoSR",
        "upstream_url": "https://github.com/VAST-AI-Research/TripoSR",
        "git_url": "https://github.com/VAST-AI-Research/TripoSR.git",
        "license": "MIT",
        "license_id": "MIT",
        "license_url": "https://github.com/VAST-AI-Research/TripoSR/blob/main/LICENSE",
        "license_text": (
            "MIT License (Tripo AI & Stability AI, VAST-AI-Research/TripoSR). "
            "Fast feed-forward single-image 3D reconstruction for lower-VRAM GPUs."
        ),
        "regional_notice": "",
        "attribution": "VAST-AI-Research/TripoSR (MIT)",
        "role": "Low-VRAM single-image 3D reconstruction",
        "shared": False,
        "shared_apps": ["rocko-3d-studio"],
        "gpu": True,
        "default_background": True,
        "default_timeout": DEFAULT_GPU_INSTALL_TIMEOUT,
        "pip_packages": (),
    },
    "unirig": {
        "display_name": "UniRig",
        "repo": "VAST-AI-Research/UniRig",
        "upstream_url": "https://github.com/VAST-AI-Research/UniRig",
        "git_url": "https://github.com/VAST-AI-Research/UniRig.git",
        "license": "MIT",
        "license_id": "MIT",
        "license_url": "https://github.com/VAST-AI-Research/UniRig/blob/main/LICENSE",
        "license_text": (
            "MIT License (VAST-AI-Research/UniRig). "
            "Automatic skeleton hierarchy prediction and skinning weights for 3D meshes."
        ),
        "regional_notice": "",
        "attribution": "VAST-AI-Research/UniRig (MIT)",
        "role": "Automatic skeleton and skinning weight generation",
        "shared": False,
        "shared_apps": ["rocko-3d-studio"],
        "gpu": True,
        "default_background": True,
        "default_timeout": DEFAULT_GPU_INSTALL_TIMEOUT,
        "pip_packages": (),
    },
    "hunyuan3d2": {
        "display_name": "Hunyuan3D-2",
        "repo": "Tencent-Hunyuan/Hunyuan3D-2",
        "upstream_url": "https://github.com/Tencent-Hunyuan/Hunyuan3D-2",
        "git_url": "https://github.com/Tencent-Hunyuan/Hunyuan3D-2.git",
        "license": "Tencent Community (regional opt-in; excludes EU/UK/KR)",
        "license_id": "Tencent Community",
        "license_url": "https://github.com/Tencent-Hunyuan/Hunyuan3D-2/blob/main/LICENSE",
        "license_text": (
            "Tencent Hunyuan Community License (Tencent-Hunyuan/Hunyuan3D-2). "
            "Opt-in high-resolution image/text-to-3D GPU backend. "
            "Regional restriction: EXCLUDES the European Union (EU), United Kingdom (UK), and South Korea (KR)."
        ),
        "regional_notice": TENCENT_REGIONAL_NOTICE,
        "attribution": "Tencent-Hunyuan/Hunyuan3D-2 (Tencent Community License; excludes EU/UK/KR)",
        "role": "High-resolution image/text-to-3D GPU backend",
        "shared": False,
        "shared_apps": ["rocko-3d-studio"],
        "gpu": True,
        "default_background": True,
        "default_timeout": DEFAULT_GPU_INSTALL_TIMEOUT,
        "pip_packages": (),
    },
    "hy_motion": {
        "display_name": "HY-Motion 1.0",
        "repo": "Tencent-Hunyuan/HY-Motion-1.0",
        "upstream_url": "https://github.com/Tencent-Hunyuan/HY-Motion-1.0",
        "git_url": "https://github.com/Tencent-Hunyuan/HY-Motion-1.0.git",
        "license": "Tencent Community (regional opt-in; excludes EU/UK/KR)",
        "license_id": "Tencent Community",
        "license_url": "https://github.com/Tencent-Hunyuan/HY-Motion-1.0/blob/main/LICENSE",
        "license_text": (
            "Tencent Hunyuan Community License (Tencent-Hunyuan/HY-Motion-1.0). "
            "Opt-in text-to-3D character animation GPU backend. "
            "Regional restriction: EXCLUDES the European Union (EU), United Kingdom (UK), and South Korea (KR)."
        ),
        "regional_notice": TENCENT_REGIONAL_NOTICE,
        "attribution": "Tencent-Hunyuan/HY-Motion-1.0 (Tencent Community License; excludes EU/UK/KR)",
        "role": "Text-to-3D character motion & animation GPU backend",
        "shared": False,
        "shared_apps": ["rocko-3d-studio"],
        "gpu": True,
        "default_background": True,
        "default_timeout": DEFAULT_GPU_INSTALL_TIMEOUT,
        "pip_packages": (),
    },
    "nerfstudio": {
        "display_name": "NeRFStudio",
        "repo": "nerfstudio-project/nerfstudio",
        "upstream_url": "https://github.com/nerfstudio-project/nerfstudio",
        "git_url": "https://github.com/nerfstudio-project/nerfstudio.git",
        "license": "Apache-2.0",
        "license_id": "Apache-2.0",
        "license_url": "https://github.com/nerfstudio-project/nerfstudio/blob/main/LICENSE",
        "license_text": (
            "Apache License 2.0 (nerfstudio-project/nerfstudio). "
            "Modular local NeRF & Gaussian Splatting training framework."
        ),
        "regional_notice": "",
        "attribution": "nerfstudio-project/nerfstudio (Apache-2.0)",
        "role": "Local NeRF & Gaussian Splatting training studio",
        "shared": False,
        "shared_apps": ["rocko-3d-studio"],
        "gpu": True,
        "default_background": True,
        "default_timeout": DEFAULT_GPU_INSTALL_TIMEOUT,
        "pip_packages": (),
    },
}

BACKEND_ORDER = (
    "ashen_core",
    "trellis2",
    "triposr",
    "unirig",
    "hunyuan3d2",
    "hy_motion",
    "nerfstudio",
)

_WINDOWS_C_RE = re.compile(r"^[cC]:")
_MNT_C_RE = re.compile(r"^/(?:mnt|cygdrive)/c(?:/|$)", re.IGNORECASE)
_SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,119}$")
_TORCH_REQ_RE = re.compile(r"^\s*(?:torch|torchvision|torchaudio)(?:[\s\[<>=!~;@]|$)", re.IGNORECASE)


def _is_c_drive_string(raw: str) -> bool:
    norm = raw.strip().replace("\\", "/")
    if _WINDOWS_C_RE.match(norm):
        return True
    if _MNT_C_RE.match(norm):
        return True
    return False


def _is_c_drive_path(p: Path) -> bool:
    if _is_c_drive_string(os.fspath(p)):
        return True
    if getattr(p, "drive", "").lower() == "c:":
        return True
    parts = p.parts
    if (
        len(parts) >= 3
        and parts[0] in ("/", "\\")
        and parts[1].lower() in ("mnt", "cygdrive")
        and parts[2].lower() == "c"
    ):
        return True
    return False


def _is_symlink_or_junction(path: Path) -> bool:
    junction_tag = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", None)
    try:
        info = path.lstat()
    except OSError:
        return False
    if stat.S_ISLNK(info.st_mode):
        return True
    if junction_tag and getattr(info, "st_reparse_tag", 0) == junction_tag:
        return True
    return False


def validate_safe_path(path: str | os.PathLike[str], *, require_absolute: bool = False) -> Path:
    """Strictly reject C: drive paths (/mnt/c, C:\\), '..' traversal, NUL/controls, and symlinks."""
    if isinstance(path, bool) or not isinstance(path, (str, os.PathLike)):
        raise Fail("tri.invalid", "Invalid path value")
    raw = os.fspath(path)
    if not isinstance(raw, str) or not raw.strip():
        raise Fail("tri.invalid", "Path must not be empty")
    if "\x00" in raw or any(ord(ch) < 32 for ch in raw):
        raise Fail("tri.invalid", "Path contains disallowed control characters")
    if _is_c_drive_string(raw):
        raise Fail("tri.unsafe_path", "C: drive paths (/mnt/c, C:\\) are prohibited")
    # Reject '..' traversal in any segment regardless of separator
    segments = re.split(r"[/\\]+", raw)
    if any(seg == ".." for seg in segments):
        raise Fail("tri.unsafe_path", "Path traversal ('..') is prohibited")
    if os.name != "nt" and "\\" in raw:
        raise Fail("tri.unsafe_path", "Backslash paths are not permitted")
    p = Path(raw)
    if require_absolute and not p.is_absolute():
        raise Fail("tri.unsafe_path", "Path must be absolute")
    if _is_c_drive_path(p):
        raise Fail("tri.unsafe_path", "C: drive paths (/mnt/c, C:\\) are prohibited")
    abs_p = p.absolute()
    if _is_c_drive_path(abs_p):
        raise Fail("tri.unsafe_path", "C: drive paths (/mnt/c, C:\\) are prohibited")

    seen: set[Path] = set()
    for candidate in (p, *p.parents, abs_p, *abs_p.parents):
        if candidate in seen:
            continue
        seen.add(candidate)
        if _is_symlink_or_junction(candidate):
            raise Fail("tri.unsafe_path", f"Symlinks are prohibited in runtime path: {candidate}")
    return abs_p


def resolve_shared_runtimes_dir(data_dir: Path) -> Path:
    """Derive portable shared runtime directory, rejecting C:, symlinks, and '..' traversal."""
    safe_data = validate_safe_path(data_dir)
    env_override = os.environ.get("ROCKO_SHARED_RUNTIMES_DIR")
    if env_override is not None and env_override.strip() != "":
        return validate_safe_path(env_override.strip(), require_absolute=True)
    derived = safe_data.parent.parent / "_shared_runtimes"
    return validate_safe_path(derived)


def get_backend_meta(backend: Any) -> dict[str, Any]:
    if not isinstance(backend, str) or backend not in INSTALLABLE_BACKENDS:
        raise Fail(
            "tri.invalid",
            f"Unsupported backend {backend!r}. Expected one of: {', '.join(BACKEND_ORDER)}",
        )
    return INSTALLABLE_BACKENDS[backend]


def backend_paths(backend: str, data_dir: Path) -> dict[str, Path]:
    """Return canonical validated paths for a backend without creating directories."""
    meta = get_backend_meta(backend)
    safe_data = validate_safe_path(data_dir)
    if meta["shared"]:
        base_root = resolve_shared_runtimes_dir(safe_data)
        install_root = validate_safe_path(base_root / backend)
        tmp_dir = validate_safe_path(base_root / ".tmp" / backend)
        src_dir = validate_safe_path(install_root / "src")
        venv_dir = validate_safe_path(install_root / "venv")
        state_dir = install_root
        cache_dir = tmp_dir
    elif backend == "trellis2":
        rt = validate_safe_path(safe_data / "runtime")
        install_root = validate_safe_path(rt / "trellis2")
        tmp_dir = validate_safe_path(rt / ".tmp" / "trellis2")
        # Exact paths expected by src/runner.py so generate_3d works immediately!
        src_dir = validate_safe_path(rt / "src")
        venv_dir = validate_safe_path(rt / "venv")
        state_dir = install_root
        cache_dir = validate_safe_path(rt / "cache")
    else:
        rt = validate_safe_path(safe_data / "runtime")
        install_root = validate_safe_path(rt / backend)
        tmp_dir = validate_safe_path(rt / ".tmp" / backend)
        src_dir = validate_safe_path(install_root / "repo")
        venv_dir = validate_safe_path(install_root / "venv")
        state_dir = install_root
        cache_dir = tmp_dir

    venv_bin = "Scripts" if os.name == "nt" else "bin"
    py_name = "python.exe" if os.name == "nt" else "python"
    return {
        "base_root": install_root.parent,
        "install_root": install_root,
        "state_dir": state_dir,
        "repo_dir": src_dir,
        "venv_dir": venv_dir,
        "venv_python": venv_dir / venv_bin / py_name,
        "tmp_dir": tmp_dir,
        "cache_dir": cache_dir,
        "receipt_path": state_dir / RECEIPT_FILENAME,
        "state_path": state_dir / STATE_FILENAME,
        "log_path": state_dir / LOG_FILENAME,
        "run_lock_path": state_dir / RUN_LOCK_FILENAME,
    }


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    safe_dest = validate_safe_path(path)
    safe_dest.parent.mkdir(parents=True, exist_ok=True)
    raw = (json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(dir=str(safe_dest.parent), prefix=".tmp_", suffix=".json")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, safe_dest)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _read_json_if_valid(path: Path) -> dict[str, Any] | None:
    try:
        safe_p = validate_safe_path(path)
    except Fail:
        return None
    if not safe_p.is_file():
        return None
    try:
        data = json.loads(safe_p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _is_pid_alive(pid: Any) -> bool:
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return False
    # Check Linux /proc/<pid>/stat first to avoid mistaking zombie processes for live ones
    proc_stat = Path(f"/proc/{pid}/stat")
    if proc_stat.is_file():
        try:
            text = proc_stat.read_text(encoding="utf-8", errors="replace")
            rparen = text.rfind(")")
            if rparen != -1:
                fields = text[rparen + 2 :].split()
                if fields and fields[0] == "Z":
                    return False
        except OSError:
            pass
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _read_log_tail(log_path: Path, max_lines: int = 40, max_chars: int = MAX_LOG_TAIL_CHARS) -> str:
    try:
        safe_p = validate_safe_path(log_path)
    except Fail:
        return ""
    if not safe_p.is_file():
        return ""
    try:
        size = safe_p.stat().st_size
        with safe_p.open("rb") as fh:
            if size > 65536:
                fh.seek(size - 65536)
            raw = fh.read().decode("utf-8", errors="replace")
    except OSError:
        return ""
    lines = raw.splitlines()
    tail = "\n".join(lines[-max(1, max_lines) :])
    if len(tail) > max_chars:
        tail = "...[truncated]\n" + tail[-(max_chars - 15) :]
    return tail


def _verify_venv_python(py_path: Path, expected_venv: Path) -> bool:
    try:
        validate_safe_path(expected_venv)
        validate_safe_path(py_path.parent)
    except Fail:
        return False
    if not py_path.parent.is_relative_to(expected_venv):
        return False
    try:
        resolved = py_path.resolve(strict=True)
    except OSError:
        return False
    if _is_c_drive_path(resolved):
        return False
    return resolved.is_file()


def read_verified_receipt(backend: str, data_dir: Path) -> tuple[dict[str, Any] | None, Path | None]:
    """Read and validate install.json for a backend (supports cross-app Motion Studio receipts for ashen_core)."""
    meta = get_backend_meta(backend)
    paths = backend_paths(backend, data_dir)
    candidates: list[Path] = [paths["install_root"]]
    if meta["shared"]:
        # Also allow an app-local install fallback if present
        local_root = validate_safe_path(validate_safe_path(data_dir) / "runtime" / backend)
        if local_root != paths["install_root"]:
            candidates.append(local_root)

    for root in candidates:
        receipt_path = root / RECEIPT_FILENAME
        data = _read_json_if_valid(receipt_path)
        if not data:
            continue
        if data.get("managed") is not True or data.get("backend") != backend:
            continue
        recorded_root = data.get("install_root")
        if not isinstance(recorded_root, str):
            continue
        try:
            if validate_safe_path(recorded_root) != root:
                continue
        except Fail:
            continue
        venv_py_raw = data.get("venv_python") or data.get("entrypoint_path")
        venv_dir_raw = data.get("venv_dir")
        if not isinstance(venv_py_raw, str):
            continue
        py_path = Path(venv_py_raw)
        if isinstance(venv_dir_raw, str):
            venv_dir = Path(venv_dir_raw)
        else:
            venv_dir = paths["venv_dir"] if root == paths["install_root"] else (root / "venv")
        if not _verify_venv_python(py_path, venv_dir):
            continue
        return data, root
    return None, None


def probe_managed_ready_lstat_only(backend: str, data_dir: Path) -> bool:
    """Metadata-only (lstat, zero Path.open) check used by backend_catalog to detect managed installs."""
    if backend not in INSTALLABLE_BACKENDS:
        return False
    try:
        paths = backend_paths(backend, data_dir)
    except Fail:
        return False
    receipt = paths["receipt_path"]
    venv_py = paths["venv_python"]
    try:
        r_stat = receipt.lstat()
        if not stat.S_ISREG(r_stat.st_mode) or r_stat.st_size <= 0:
            return False
        if _is_symlink_or_junction(paths["install_root"]) or _is_symlink_or_junction(paths["venv_dir"]):
            return False
        p_stat = venv_py.lstat()
        if stat.S_ISREG(p_stat.st_mode) and p_stat.st_size > 0:
            return True
        if stat.S_ISLNK(p_stat.st_mode):
            # Allow standard venv python symlink only if target is regular and off C:
            target = venv_py.resolve(strict=True)
            return target.is_file() and not _is_c_drive_path(target)
    except OSError:
        return False
    return False


def _has_active_gpu_db_job(ctx: dict[str, Any]) -> bool:
    db_path = ctx.get("db_path")
    if not db_path or not Path(db_path).is_file():
        return False
    try:
        with closing(store.connect(db_path, True)) as conn:
            row = conn.execute("SELECT 1 FROM tri_assets WHERE status='generating' LIMIT 1").fetchone()
            return row is not None
    except (sqlite3.OperationalError, OSError):
        return False


def _active_run_pid(paths: dict[str, Path]) -> int | None:
    lock_data = _read_json_if_valid(paths["run_lock_path"])
    if not lock_data:
        return None
    pid = lock_data.get("pid")
    if _is_pid_alive(pid):
        return int(pid)
    return None


def _active_install_pid(paths: dict[str, Path]) -> int | None:
    state_data = _read_json_if_valid(paths["state_path"])
    if not state_data:
        return None
    if state_data.get("state") != "installing":
        return None
    pid = state_data.get("pid")
    if _is_pid_alive(pid):
        return int(pid)
    return None


def _resolve_host_python() -> str:
    resolved = Path(sys.executable).resolve()
    if _is_c_drive_path(resolved) or not resolved.is_file():
        raise Fail("runtime.python_unavailable", "Host Python interpreter path is invalid or on C:")
    return str(resolved)


def _find_git() -> str:
    raw = shutil.which("git")
    if not raw:
        raise Fail("runtime.git_unavailable", "git is required to install 3D backends")
    resolved = Path(raw).resolve()
    if _is_c_drive_path(resolved) or not resolved.is_file():
        raise Fail("runtime.git_unavailable", "git binary path is unsafe or on C:")
    return str(resolved)


def _scan_license_and_notice_files(repo_dir: Path) -> tuple[list[str], list[str]]:
    """Scan repo root and immediate subdirectories (e.g. 'Ashen Core/') for LICENSE and NOTICE files."""
    licenses: list[str] = []
    notices: list[str] = []
    if not repo_dir.is_dir():
        return licenses, notices

    def inspect_dir(folder: Path) -> None:
        try:
            entries = sorted(folder.iterdir())
        except OSError:
            return
        for item in entries:
            if item.is_symlink() or not item.is_file():
                continue
            upper = item.name.upper()
            if upper.startswith("LICENSE") or upper.startswith("COPYING") or upper.startswith("CC-BY"):
                licenses.append(str(item))
            elif upper.startswith("NOTICE") or upper.startswith("ATTRIBUTION"):
                notices.append(str(item))

    inspect_dir(repo_dir)
    try:
        for child in sorted(repo_dir.iterdir()):
            if child.is_dir() and not child.is_symlink() and not child.name.startswith("."):
                inspect_dir(child)
    except OSError:
        pass
    return licenses, notices


def _check_tree_no_symlinks(root: Path) -> None:
    safe_root = validate_safe_path(root)
    for current, dirnames, filenames in os.walk(safe_root, followlinks=False):
        cur = Path(current)
        for name in (*dirnames, *filenames):
            entry = cur / name
            if _is_symlink_or_junction(entry):
                raise Fail(
                    "runtime.unsafe_repo",
                    f"Cloned repository contains prohibited symlink: {entry.relative_to(safe_root)}",
                )


def _venv_site_packages(venv_dir: Path) -> Path:
    if os.name == "nt":
        sp = venv_dir / "Lib" / "site-packages"
        if sp.is_dir():
            return sp
    lib_dir = venv_dir / "lib"
    if lib_dir.is_dir():
        for child in sorted(lib_dir.iterdir()):
            sp = child / "site-packages"
            if sp.is_dir():
                return sp
    raise Fail("runtime.venv_invalid", f"Could not locate site-packages inside {venv_dir}")


def _write_pth(venv_dir: Path, pth_name: str, dirs: list[Path]) -> Path:
    sp = _venv_site_packages(venv_dir)
    lines: list[str] = []
    seen: set[str] = set()
    for d in dirs:
        if d.is_dir():
            s = str(validate_safe_path(d))
            if s not in seen:
                seen.add(s)
                lines.append(s)
    pth_path = validate_safe_path(sp / pth_name)
    pth_path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    return pth_path


def _discover_ashen_python_roots(repo_dir: Path) -> list[Path]:
    """Discover Ashen Core import roots including '<repo>/Ashen Core/src' (space in folder name)."""
    candidates = [
        repo_dir / "Ashen Core" / "src",
        repo_dir / "src",
        repo_dir,
    ]
    roots = [c for c in candidates if c.is_dir()]
    return roots or [repo_dir]


def _build_isolated_env(tmp_dir: Path, cache_dir: Path, *, extra_pythonpath: list[Path] | None = None) -> dict[str, str]:
    safe_tmp = validate_safe_path(tmp_dir)
    safe_cache = validate_safe_path(cache_dir)
    safe_tmp.mkdir(parents=True, exist_ok=True)
    safe_cache.mkdir(parents=True, exist_ok=True)
    pip_cache = safe_tmp / "pip_cache"
    home_dir = safe_tmp / "home"
    xdg_cache = safe_tmp / "xdg_cache"
    for d in (pip_cache, home_dir, xdg_cache):
        d.mkdir(parents=True, exist_ok=True)
    env = {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "HOME": str(home_dir),
        "TMPDIR": str(safe_tmp),
        "TEMP": str(safe_tmp),
        "TMP": str(safe_tmp),
        "PIP_CACHE_DIR": str(pip_cache),
        "XDG_CACHE_HOME": str(xdg_cache),
        "HF_HOME": str(safe_cache / "hf"),
        "TORCH_HOME": str(safe_cache / "torch"),
        "PIP_DISABLE_PIP_VERSION_CHECK": "1",
        "PYTHONUNBUFFERED": "1",
        "LANG": "C.UTF-8",
    }
    if extra_pythonpath:
        env["PYTHONPATH"] = os.pathsep.join(str(p) for p in extra_pythonpath)
    return env


def _run_step(
    cmd: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    log_fh,
    timeout: int,
    label: str,
) -> subprocess.CompletedProcess[str]:
    log_fh.write(f"\n[{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}] >>> {label}: {' '.join(cmd)}\n")
    log_fh.flush()
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(cwd),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout if isinstance(exc.stdout, str) else (exc.stdout.decode("utf-8", "replace") if exc.stdout else "")
        if out:
            log_fh.write(out + "\n")
        log_fh.write(f"[ERROR] {label} timed out after {timeout}s\n")
        log_fh.flush()
        raise Fail("runtime.install_timeout", f"{label} timed out after {timeout}s")
    except OSError as exc:
        log_fh.write(f"[ERROR] {label} failed to launch: {exc}\n")
        log_fh.flush()
        raise Fail("runtime.install_failed", f"{label} failed to launch: {exc}")

    if proc.stdout:
        log_fh.write(proc.stdout)
        if not proc.stdout.endswith("\n"):
            log_fh.write("\n")
        log_fh.flush()
    if proc.returncode != 0:
        tail = "\n".join((proc.stdout or "").splitlines()[-12:])[:600]
        raise Fail("runtime.install_failed", f"{label} failed (exit {proc.returncode}): {tail}")
    return proc


def _check_system_torch_in_venv(venv_python: Path, cwd: Path, env: dict[str, str]) -> bool:
    try:
        proc = subprocess.run(
            [str(venv_python), "-c", "import torch; print(torch.__version__)"],
            cwd=str(cwd),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=20,
            check=False,
        )
        return proc.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _filter_torch_requirements(req_path: Path, dest_path: Path) -> Path:
    lines = req_path.read_text(encoding="utf-8", errors="replace").splitlines()
    kept = [ln for ln in lines if not _TORCH_REQ_RE.match(ln)]
    dest_path.write_text("\n".join(kept) + "\n", encoding="utf-8")
    return dest_path


def run_install_sync(
    backend: str,
    data_dir: Path,
    *,
    reuse_system_torch: bool = True,
    timeout_seconds: int | None = None,
    pid: int | None = None,
) -> dict[str, Any]:
    """Execute the complete clone -> venv -> pip -> verify -> atomic install.json workflow."""
    meta = get_backend_meta(backend)
    paths = backend_paths(backend, data_dir)
    timeout = timeout_seconds or int(meta["default_timeout"])
    effective_pid = pid if pid is not None else os.getpid()

    paths["state_dir"].mkdir(parents=True, exist_ok=True)
    paths["tmp_dir"].mkdir(parents=True, exist_ok=True)
    if backend == "trellis2":
        for sub in ("home", "tmp", "hf/hub", "torch", "pip"):
            (paths["cache_dir"] / sub).mkdir(parents=True, exist_ok=True)

    started_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    def write_state(state: str, phase: str, *, error: str = "", finished: bool = False) -> None:
        payload: dict[str, Any] = {
            "backend": backend,
            "state": state,
            "phase": phase,
            "pid": None if finished else effective_pid,
            "started_at": started_at,
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "install_path": str(paths["install_root"]),
            "repo_path": str(paths["repo_dir"]),
            "venv_dir": str(paths["venv_dir"]),
            "shared_runtime": bool(meta["shared"]),
            "reuse_system_torch": bool(reuse_system_torch) if meta["gpu"] else False,
            "error": error,
        }
        if finished:
            payload["finished_at"] = payload["updated_at"]
        _atomic_write_json(paths["state_path"], payload)

    write_state("installing", "initializing")
    env = _build_isolated_env(paths["tmp_dir"], paths["cache_dir"])

    staging_clone = validate_safe_path(paths["tmp_dir"] / f"clone_{uuid.uuid4().hex[:8]}")
    backup_repo: Path | None = None

    with paths["log_path"].open("w", encoding="utf-8") as log_fh:
        log_fh.write(
            f"=== Rocko 3D Studio v0.4.0 Installer: {meta['display_name']} ({backend}) ===\n"
            f"Repo: {meta['git_url']}\n"
            f"Install root: {paths['install_root']}\n"
            f"Repo path: {paths['repo_dir']}\n"
            f"Venv path: {paths['venv_dir']}\n"
            f"TMPDIR / PIP_CACHE_DIR: {env['TMPDIR']} / {env['PIP_CACHE_DIR']}\n"
        )
        log_fh.flush()
        try:
            git_bin = _find_git()
            host_py = _resolve_host_python()

            # 1. Shallow clone official GitHub repository
            write_state("installing", "cloning")
            _run_step(
                [git_bin, "clone", "--depth", "1", meta["git_url"], str(staging_clone)],
                cwd=paths["tmp_dir"],
                env=env,
                log_fh=log_fh,
                timeout=min(timeout, 600),
                label="git clone",
            )
            commit_sha = ""
            git_dir = staging_clone / ".git"
            if git_dir.exists():
                rev = subprocess.run(
                    [git_bin, "-C", str(staging_clone), "rev-parse", "HEAD"],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    timeout=15,
                    check=False,
                )
                if rev.returncode == 0:
                    commit_sha = rev.stdout.strip()[:40]
                shutil.rmtree(git_dir, ignore_errors=True)

            _check_tree_no_symlinks(staging_clone)

            # Atomically move cloned tree into final repo/src location
            paths["repo_dir"].parent.mkdir(parents=True, exist_ok=True)
            if paths["repo_dir"].exists():
                backup_repo = validate_safe_path(paths["tmp_dir"] / f"repo_backup_{uuid.uuid4().hex[:8]}")
                os.replace(paths["repo_dir"], backup_repo)
            try:
                os.replace(staging_clone, paths["repo_dir"])
            except Exception:
                if backup_repo is not None and backup_repo.exists() and not paths["repo_dir"].exists():
                    os.replace(backup_repo, paths["repo_dir"])
                raise
            finally:
                if backup_repo is not None and backup_repo.exists():
                    shutil.rmtree(backup_repo, ignore_errors=True)

            license_files, notice_files = _scan_license_and_notice_files(paths["repo_dir"])
            log_fh.write(f"Preserved license files: {license_files}\nPreserved notice files: {notice_files}\n")
            log_fh.flush()

            # 2. Create isolated virtualenv
            write_state("installing", "creating_venv")
            if paths["venv_dir"].exists():
                shutil.rmtree(paths["venv_dir"])
            venv_cmd = [host_py, "-m", "venv", "--copies"]
            use_sys_site = bool(meta["gpu"] and reuse_system_torch)
            if use_sys_site:
                venv_cmd.append("--system-site-packages")
            venv_cmd.append(str(paths["venv_dir"]))
            _run_step(
                venv_cmd,
                cwd=paths["state_dir"],
                env=env,
                log_fh=log_fh,
                timeout=min(timeout, 240),
                label="create venv",
            )
            venv_python = paths["venv_python"]
            if not venv_python.is_file():
                raise Fail("runtime.venv_invalid", f"Missing venv Python at {venv_python}")

            # 3. Install dependencies into isolated venv (TMPDIR / PIP_CACHE_DIR strictly inside .tmp!)
            write_state("installing", "installing_packages")
            pip_base = [str(venv_python), "-m", "pip", "install", "--no-input", "--cache-dir", env["PIP_CACHE_DIR"]]

            if backend == "ashen_core":
                # Install core ModernGL + Pillow + NumPy + Trimesh deps cleanly (avoid upstream >=3.14.10 pin)
                pkgs = list(meta["pip_packages"])
                _run_step(
                    [*pip_base, *pkgs],
                    cwd=paths["install_root"],
                    env=env,
                    log_fh=log_fh,
                    timeout=timeout,
                    label="pip install ashen_core deps",
                )
                ashen_roots = _discover_ashen_python_roots(paths["repo_dir"])
                pth_file = _write_pth(paths["venv_dir"], "ashen_core_rocko.pth", ashen_roots)
                log_fh.write(f"Wrote Ashen Core .pth file: {pth_file} -> {[str(r) for r in ashen_roots]}\n")
                log_fh.flush()
            else:
                has_system_torch = use_sys_site and _check_system_torch_in_venv(venv_python, paths["state_dir"], env)
                if meta["pip_packages"]:
                    _run_step(
                        [*pip_base, *meta["pip_packages"]],
                        cwd=paths["state_dir"],
                        env=env,
                        log_fh=log_fh,
                        timeout=timeout,
                        label=f"pip install {backend} base deps",
                    )
                req_file = paths["repo_dir"] / "requirements.txt"
                if req_file.is_file():
                    effective_req = req_file
                    if has_system_torch:
                        effective_req = _filter_torch_requirements(
                            req_file, paths["tmp_dir"] / "filtered_requirements.txt"
                        )
                        log_fh.write("Reusing system PyTorch (--system-site-packages); filtered torch pins.\n")
                        log_fh.flush()
                    if effective_req.read_text(encoding="utf-8", errors="replace").strip():
                        _run_step(
                            [*pip_base, "-r", str(effective_req)],
                            cwd=paths["repo_dir"],
                            env=env,
                            log_fh=log_fh,
                            timeout=timeout,
                            label=f"pip install {backend} requirements.txt",
                        )
                elif (paths["repo_dir"] / "pyproject.toml").is_file() or (paths["repo_dir"] / "setup.py").is_file():
                    editable_cmd = [*pip_base]
                    if has_system_torch:
                        editable_cmd.append("--no-deps")
                    editable_cmd.extend(["-e", str(paths["repo_dir"])])
                    _run_step(
                        editable_cmd,
                        cwd=paths["repo_dir"],
                        env=env,
                        log_fh=log_fh,
                        timeout=timeout,
                        label=f"pip install -e {backend}",
                    )
                _write_pth(paths["venv_dir"], f"{backend}_rocko.pth", [paths["repo_dir"]])

            # 4. Verify installed environment
            write_state("installing", "verifying")
            if backend == "ashen_core":
                verify_code = (
                    "import importlib, json\n"
                    "info = {'modules': {}, 'ashen_module': ''}\n"
                    "for mod in ('moderngl', 'PIL', 'numpy', 'trimesh'):\n"
                    "    m = importlib.import_module(mod)\n"
                    "    info['modules'][mod] = getattr(m, '__version__', 'ok')\n"
                    "for cand in ('ashen_core', 'ashen'):\n"
                    "    try:\n"
                    "        m = importlib.import_module(cand)\n"
                    "        info['ashen_module'] = cand\n"
                    "        info['ashen_file'] = getattr(m, '__file__', '')\n"
                    "        break\n"
                    "    except ImportError:\n"
                    "        pass\n"
                    "print(json.dumps(info))\n"
                )
            else:
                verify_code = (
                    "import json, sys\n"
                    "info = {'python': sys.version.split()[0]}\n"
                    "try:\n"
                    "    import torch\n"
                    "    info['torch'] = getattr(torch, '__version__', 'ok')\n"
                    "    info['cuda_available'] = bool(torch.cuda.is_available())\n"
                    "except Exception:\n"
                    "    info['torch'] = None\n"
                    "    info['cuda_available'] = False\n"
                    "print(json.dumps(info))\n"
                )
            verify_env = _build_isolated_env(
                paths["tmp_dir"],
                paths["cache_dir"],
                extra_pythonpath=_discover_ashen_python_roots(paths["repo_dir"])
                if backend == "ashen_core"
                else [paths["repo_dir"]],
            )
            verify_res = _run_step(
                [str(venv_python), "-c", verify_code],
                cwd=paths["state_dir"],
                env=verify_env,
                log_fh=log_fh,
                timeout=min(timeout, 90),
                label=f"verify {backend}",
            )
            verification: dict[str, Any] = {}
            for line in reversed((verify_res.stdout or "").splitlines()):
                line = line.strip()
                if line.startswith("{") and line.endswith("}"):
                    try:
                        verification = json.loads(line)
                        break
                    except ValueError:
                        pass

            # 5. Write atomic install.json receipt (Motion Studio & 3D Studio compatible!)
            write_state("installing", "finalizing")
            installed_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            receipt: dict[str, Any] = {
                "schema_version": RECEIPT_SCHEMA_VERSION,
                "managed": True,
                "backend": backend,
                "display_name": meta["display_name"],
                "repo": meta["repo"],
                "upstream_url": meta["upstream_url"],
                "license": meta["license"],
                "license_url": meta["license_url"],
                "attribution": meta["attribution"],
                "license_accepted": True,
                "installed_at": installed_at,
                "shared": bool(meta["shared"]),
                "shared_apps": list(meta["shared_apps"]),
                "install_root": str(paths["install_root"]),
                "src_dir": str(paths["repo_dir"]),
                "repo_dir": str(paths["repo_dir"]),
                "venv_dir": str(paths["venv_dir"]),
                "venv_python": str(venv_python),
                "entrypoint_path": str(venv_python),
                "commit_sha": commit_sha,
                "version": commit_sha or "git-main",
                "reuse_system_torch": bool(use_sys_site),
                "license_files": license_files,
                "notice_files": notice_files,
                "verification": verification,
                "smoke_check": {"passed": True, "output": json.dumps(verification)[:400]},
            }
            if "sample_art_license" in meta:
                receipt["sample_art_license"] = meta["sample_art_license"]

            _atomic_write_json(paths["receipt_path"], receipt)

            # Write non-empty managed entrypoint marker for legacy catalog probes (non-trellis2)
            if not meta["shared"] and backend != "trellis2":
                ep_file = validate_safe_path(paths["state_dir"] / "entrypoint")
                ep_file.write_text(f"# Managed by Rocko 3D Studio v0.4.0\nvenv_python={venv_python}\n", encoding="utf-8")

            log_fh.write(f"=== Install complete: {backend} ({receipt['version']}) ===\n")
            log_fh.flush()
            write_state("ready", "complete", finished=True)
            return receipt
        except Exception as exc:
            err_msg = exc.message if isinstance(exc, Fail) else f"{type(exc).__name__}: {exc}"
            log_fh.write(f"[FAILED] {err_msg}\n")
            log_fh.flush()
            write_state("failed", "failed", error=err_msg[:500], finished=True)
            raise
        finally:
            if staging_clone.exists():
                shutil.rmtree(staging_clone, ignore_errors=True)


def _format_status(backend: str, data_dir: Path, *, log_lines: int = 40) -> dict[str, Any]:
    meta = get_backend_meta(backend)
    paths = backend_paths(backend, data_dir)
    receipt, found_root = read_verified_receipt(backend, data_dir)
    state_data = _read_json_if_valid(paths["state_path"])
    log_tail = _read_log_tail(paths["log_path"], max_lines=log_lines)

    state = "not_installed"
    phase = "idle"
    pid: int | None = None
    active = False
    error_message = ""

    if state_data:
        raw_state = str(state_data.get("state") or "not_installed")
        phase = str(state_data.get("phase") or "idle")
        raw_pid = state_data.get("pid")
        error_message = str(state_data.get("error") or "")
        if raw_state == "installing":
            if _is_pid_alive(raw_pid):
                state = "installing"
                pid = int(raw_pid)
                active = True
            else:
                state = "failed"
                phase = "interrupted"
                error_message = error_message or "Background installer process exited unexpectedly"
        elif raw_state == "failed":
            state = "failed"
        elif raw_state == "ready" and receipt is not None:
            state = "ready"
            phase = "complete"

    if state != "installing" and receipt is not None:
        state = "ready"
        phase = "complete"
        error_message = ""

    # Additional note for TRELLIS.2 weights readiness
    notes = ""
    if backend == "trellis2" and state == "ready":
        miss = runner.missing(data_dir)
        if "weights" in miss:
            notes = "Runtime & source ready; stage TRELLIS.2-4B weights in data/runtime/cache/hf/hub for generate_3d."
        else:
            notes = "TRELLIS.2 runtime, source, and weights are ready for generate_3d."

    effective_install_root = found_root or paths["install_root"]
    repo_path = (
        str(receipt.get("src_dir") or receipt.get("repo_dir"))
        if receipt
        else str(paths["repo_dir"])
    )
    venv_python = (
        str(receipt.get("venv_python") or receipt.get("entrypoint_path"))
        if receipt
        else str(paths["venv_python"])
    )

    return {
        "backend": backend,
        "display_name": meta["display_name"],
        "repo": meta["repo"],
        "upstream_url": meta["upstream_url"],
        "role": meta["role"],
        "license": meta["license"],
        "license_url": meta["license_url"],
        "license_text": meta["license_text"],
        "regional_notice": meta["regional_notice"],
        "shared_runtime": bool(meta["shared"]),
        "gpu": bool(meta["gpu"]),
        "state": state,
        "phase": phase,
        "ready": state == "ready",
        "active": active,
        "pid": pid or 0,
        "installed_path": str(effective_install_root) if state == "ready" else "",
        "install_path": str(effective_install_root),
        "repo_path": repo_path,
        "venv_python": venv_python if state == "ready" else "",
        "version": str(receipt.get("version") or "") if receipt else "",
        "installed_at": str(receipt.get("installed_at") or "") if receipt else "",
        "notice_files": list(receipt.get("notice_files") or []) if receipt else [],
        "log_tail": log_tail,
        "error_message": error_message,
        "notes": notes,
    }


def backend_install_status(a: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    data_dir = validate_safe_path(Path(ctx["db_path"]).parent.parent / "data")
    shared_dir = resolve_shared_runtimes_dir(data_dir)
    log_lines = a.get("log_lines", 40)
    if isinstance(log_lines, bool) or not isinstance(log_lines, int) or not 1 <= log_lines <= 200:
        raise Fail("tri.invalid", "log_lines must be an integer in 1..200")

    backend = a.get("backend")
    if backend is not None:
        status = _format_status(backend, data_dir, log_lines=log_lines)
        status["shared_runtimes_dir"] = str(shared_dir)
        return status

    items = [_format_status(name, data_dir, log_lines=min(log_lines, 30)) for name in BACKEND_ORDER]
    return {
        "shared_runtimes_dir": str(shared_dir),
        "backends": items,
    }


def backend_install(a: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    if ctx.get("read_only"):
        raise Fail("tri.read_only", "App is in read-only mode")
    backend = a.get("backend")
    meta = get_backend_meta(backend)

    accept_license = a.get("accept_license", False)
    if accept_license is not True:
        msg = (
            f"Explicit accept_license=true is required to install {meta['display_name']} ({meta['license']}). "
            f"{meta['license_text']}"
        )
        if meta["regional_notice"]:
            msg += f" {meta['regional_notice']}"
        raise Fail(
            "runtime.license_required",
            msg,
            backend=backend,
            license=meta["license"],
            license_url=meta["license_url"],
            license_text=meta["license_text"],
            regional_notice=meta["regional_notice"],
            upstream_repo=meta["repo"],
        )

    reuse_system_torch = a.get("reuse_system_torch", True)
    if not isinstance(reuse_system_torch, bool):
        raise Fail("tri.invalid", "reuse_system_torch must be a boolean")
    force = a.get("force", False)
    if not isinstance(force, bool):
        raise Fail("tri.invalid", "force must be a boolean")
    background = a.get("background", meta["default_background"])
    if not isinstance(background, bool):
        raise Fail("tri.invalid", "background must be a boolean")
    timeout_seconds = a.get("timeout_seconds", meta["default_timeout"])
    if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, int) or not 30 <= timeout_seconds <= MAX_TIMEOUT:
        raise Fail("tri.invalid", f"timeout_seconds must be an integer in 30..{MAX_TIMEOUT}")

    data_dir = validate_safe_path(Path(ctx["db_path"]).parent.parent / "data")
    paths = backend_paths(backend, data_dir)

    # Guard against concurrent install
    active_pid = _active_install_pid(paths)
    if active_pid is not None:
        status = _format_status(backend, data_dir)
        status["already_running"] = True
        status["already_installed"] = False
        return status

    # Guard against active run when force=True
    if force and _active_run_pid(paths) is not None:
        raise Fail("runtime.busy", f"Cannot reinstall {backend} while a run job is active")

    # Deduplicate if already installed & verified
    existing_receipt, _ = read_verified_receipt(backend, data_dir)
    if existing_receipt is not None and not force:
        status = _format_status(backend, data_dir)
        status["already_running"] = False
        status["already_installed"] = True
        return status

    if background:
        paths["state_dir"].mkdir(parents=True, exist_ok=True)
        paths["tmp_dir"].mkdir(parents=True, exist_ok=True)
        worker_script = Path(__file__).resolve().with_name("backend_installer_worker.py")
        if not worker_script.is_file():
            raise Fail("tri.internal", "Missing backend_installer_worker.py")
        host_py = _resolve_host_python()
        started_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        _atomic_write_json(
            paths["state_path"],
            {
                "backend": backend,
                "state": "installing",
                "phase": "starting",
                "pid": 0,
                "started_at": started_at,
                "updated_at": started_at,
                "install_path": str(paths["install_root"]),
                "repo_path": str(paths["repo_dir"]),
                "venv_dir": str(paths["venv_dir"]),
                "shared_runtime": bool(meta["shared"]),
                "reuse_system_torch": bool(reuse_system_torch) if meta["gpu"] else False,
                "error": "",
            },
        )
        worker_env = _build_isolated_env(paths["tmp_dir"], paths["cache_dir"])
        if os.environ.get("ROCKO_SHARED_RUNTIMES_DIR"):
            worker_env["ROCKO_SHARED_RUNTIMES_DIR"] = os.environ["ROCKO_SHARED_RUNTIMES_DIR"]
        cmd = [
            host_py,
            str(worker_script),
            "--backend",
            backend,
            "--data-dir",
            str(data_dir),
            "--timeout",
            str(timeout_seconds),
        ]
        if reuse_system_torch:
            cmd.append("--reuse-system-torch")
        with paths["log_path"].open("wb") as log_out:
            proc = subprocess.Popen(
                cmd,
                cwd=str(paths["state_dir"]),
                env=worker_env,
                stdin=subprocess.DEVNULL,
                stdout=log_out,
                stderr=subprocess.STDOUT,
                close_fds=True,
                start_new_session=True,
            )
        _atomic_write_json(
            paths["state_path"],
            {
                "backend": backend,
                "state": "installing",
                "phase": "starting",
                "pid": proc.pid,
                "started_at": started_at,
                "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "install_path": str(paths["install_root"]),
                "repo_path": str(paths["repo_dir"]),
                "venv_dir": str(paths["venv_dir"]),
                "shared_runtime": bool(meta["shared"]),
                "reuse_system_torch": bool(reuse_system_torch) if meta["gpu"] else False,
                "error": "",
            },
        )
        status = _format_status(backend, data_dir)
        status["already_running"] = False
        status["already_installed"] = False
        return status

    run_install_sync(
        backend,
        data_dir,
        reuse_system_torch=reuse_system_torch,
        timeout_seconds=timeout_seconds,
    )
    status = _format_status(backend, data_dir)
    status["already_running"] = False
    status["already_installed"] = False
    return status


def backend_remove(a: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    if ctx.get("read_only"):
        raise Fail("tri.read_only", "App is in read-only mode")
    backend = a.get("backend")
    meta = get_backend_meta(backend)
    data_dir = validate_safe_path(Path(ctx["db_path"]).parent.parent / "data")
    paths = backend_paths(backend, data_dir)

    active_install = _active_install_pid(paths)
    if active_install is not None:
        raise Fail(
            "runtime.busy",
            f"Cannot remove {backend} while an installation is active (pid {active_install})",
        )
    active_run = _active_run_pid(paths)
    if active_run is not None:
        raise Fail(
            "runtime.busy",
            f"Cannot remove {backend} while a backend execution job is active (pid {active_run})",
        )
    if meta["gpu"] and _has_active_gpu_db_job(ctx):
        raise Fail(
            "runtime.busy",
            f"Cannot remove {backend} while a GPU generation job is active",
        )

    removed_paths: list[str] = []
    if backend == "trellis2":
        targets = [paths["install_root"], paths["repo_dir"], paths["venv_dir"]]
        existing = [t for t in targets if t.exists()]
        if not existing:
            raise Fail("runtime.not_installed", f"Backend '{backend}' is not installed")
        rt_dir = validate_safe_path(data_dir / "runtime")
        for target in existing:
            safe_t = validate_safe_path(target)
            if safe_t.parent != rt_dir:
                raise Fail("tri.unsafe_path", "Refusing to remove unexpected runtime directory")
            shutil.rmtree(safe_t)
            removed_paths.append(str(safe_t))
    else:
        target = paths["install_root"]
        if not target.exists():
            raise Fail("runtime.not_installed", f"Backend '{backend}' is not installed")
        safe_t = validate_safe_path(target)
        expected_parent = validate_safe_path(paths["base_root"])
        if safe_t.parent != expected_parent or safe_t.name != backend:
            raise Fail("tri.unsafe_path", "Refusing to remove unexpected runtime directory")
        # Require at least one managed marker before deleting a shared/local directory
        managed_markers = (
            safe_t / RECEIPT_FILENAME,
            safe_t / STATE_FILENAME,
            safe_t / LOG_FILENAME,
            safe_t / "entrypoint",
        )
        if not any(m.is_file() for m in managed_markers):
            raise Fail(
                "runtime.unmanaged",
                f"Refusing to remove '{safe_t}' because it lacks a managed install receipt or state file",
            )
        shutil.rmtree(safe_t)
        removed_paths.append(str(safe_t))

    warning = ""
    if meta["shared"]:
        others = [x for x in meta["shared_apps"] if x != "rocko-3d-studio"]
        if others:
            warning = f"Removed shared runtime '{backend}'; sibling apps also affected: {', '.join(others)}."

    return {
        "backend": backend,
        "removed": True,
        "removed_paths": removed_paths,
        "shared_runtime": bool(meta["shared"]),
        "warning": warning,
    }


def _validate_run_input_path(rel: str, data_dir: Path) -> Path:
    if not isinstance(rel, str) or not rel.strip():
        raise Fail("tri.invalid", "input_path must be a non-empty app-relative path")
    if "\\" in rel or ":" in rel or ".." in rel.split("/") or rel.startswith("/"):
        raise Fail("tri.unsafe_path", "input_path must be a safe app-relative path under data/")
    if not re.fullmatch(
        r"data/(inbox|procedural|renders)/[A-Za-z0-9_-][A-Za-z0-9_.-]{0,127}|data/assets/[0-9a-f]{32}/[A-Za-z0-9_.-]{1,64}",
        rel,
    ):
        raise Fail("tri.invalid", "input_path must point inside data/inbox, data/procedural, data/renders, or data/assets/<id>/")
    app_dir = validate_safe_path(data_dir.parent)
    target = validate_safe_path(app_dir / rel)
    if not target.is_relative_to(validate_safe_path(data_dir)):
        raise Fail("tri.unsafe_path", "input_path escapes data directory")
    if not target.is_file():
        raise Fail("tri.not_found", f"input_path not found: {rel}")
    return target


def _validate_cli_args(args: Any) -> list[str]:
    if args is None:
        return []
    if not isinstance(args, list) or len(args) > 24:
        raise Fail("tri.invalid", "args must be an array of up to 24 strings")
    cleaned: list[str] = []
    for item in args:
        if not isinstance(item, str) or not item or len(item) > 200:
            raise Fail("tri.invalid", "Each args entry must be a non-empty string up to 200 chars")
        if "\x00" in item or _is_c_drive_string(item) or ".." in re.split(r"[/\\]+", item):
            raise Fail("tri.unsafe_path", f"Unsafe CLI argument rejected: {item!r}")
        cleaned.append(item)
    return cleaned


def _discover_run_command(
    backend: str,
    receipt: dict[str, Any],
    paths: dict[str, Path],
    *,
    input_abs: Path | None,
    prompt: str,
    out_dir: Path,
    extra_args: list[str],
) -> list[str]:
    venv_py = str(receipt.get("venv_python") or paths["venv_python"])
    repo_dir = validate_safe_path(receipt.get("src_dir") or receipt.get("repo_dir") or paths["repo_dir"])

    # Honor explicit verified run_entrypoint in receipt if present
    custom_ep = receipt.get("run_entrypoint")
    if isinstance(custom_ep, str) and custom_ep.strip():
        ep_path = validate_safe_path(custom_ep)
        if not (ep_path.is_relative_to(repo_dir) or ep_path.is_relative_to(paths["install_root"])):
            raise Fail("tri.unsafe_path", "run_entrypoint escapes backend runtime directory")
        cmd = [venv_py, str(ep_path), "--output-dir", str(out_dir)]
        if input_abs is not None:
            cmd.extend(["--input", str(input_abs)])
        if prompt:
            cmd.extend(["--prompt", prompt])
        cmd.extend(extra_args)
        return cmd

    if backend == "ashen_core":
        renderer_script = Path(__file__).resolve().with_name("ashen_renderer.py")
        if input_abs is not None and input_abs.suffix.lower() in (".obj", ".glb", ".stl"):
            out_png = out_dir / "render.png"
            spec_path = out_dir / "render_spec.json"
            spec_path.write_text(
                json.dumps(
                    {
                        "mesh_path": str(input_abs),
                        "output_path": str(out_png),
                        "width": 1280,
                        "height": 720,
                        "samples": 1,
                        "ashen_roots": [str(r) for r in _discover_ashen_python_roots(repo_dir)],
                    }
                ),
                encoding="utf-8",
            )
            return [venv_py, str(renderer_script), str(spec_path)]
        # Otherwise run direct ashen_core / entrypoint script or module smoke check
        for cand in ("entrypoint.py", "run.py"):
            p = repo_dir / cand
            if p.is_file() and not _is_symlink_or_junction(p):
                cmd = [venv_py, str(p), "--output-dir", str(out_dir)]
                if prompt:
                    cmd.extend(["--prompt", prompt])
                cmd.extend(extra_args)
                return cmd
        return [
            venv_py,
            "-c",
            "import json, moderngl, trimesh; "
            "mod = None\n"
            "for c in ('ashen_core', 'ashen'):\n"
            "  try:\n"
            "    __import__(c); mod = c; break\n"
            "  except ImportError:\n"
            "    pass\n"
            "print(json.dumps({'ashen_module': mod, 'moderngl': getattr(moderngl, '__version__', 'ok')}))",
        ]

    if backend == "trellis2":
        if input_abs is not None:
            job_script = Path(__file__).resolve().with_name("trellis_job.py")
            return [
                venv_py,
                str(job_script),
                "--src",
                str(repo_dir),
                "--image",
                str(input_abs),
                "--out",
                str(out_dir),
                "--seed",
                "42",
                "--steps",
                "12",
                "--texture-size",
                "1024",
                "--target-faces",
                "50000",
                *extra_args,
            ]
        for cand in ("run.py", "example.py", "entrypoint.py"):
            p = repo_dir / cand
            if p.is_file() and not _is_symlink_or_junction(p):
                return [venv_py, str(p), *extra_args]
        raise Fail("tri.invalid", "TRELLIS.2 requires input_path (source image) or an installed repo entrypoint")

    if backend == "triposr":
        for cand in ("run.py", "entrypoint.py"):
            p = repo_dir / cand
            if p.is_file() and not _is_symlink_or_junction(p):
                cmd = [venv_py, str(p)]
                if input_abs is not None:
                    cmd.append(str(input_abs))
                cmd.extend(["--output-dir", str(out_dir), *extra_args])
                return cmd
        raise Fail("runtime.entrypoint_missing", f"TripoSR run.py not found in {repo_dir}")

    if backend == "unirig":
        for cand in ("run.py", "entrypoint.py"):
            p = repo_dir / cand
            if p.is_file() and not _is_symlink_or_junction(p):
                cmd = [venv_py, str(p)]
                if input_abs is not None:
                    cmd.extend(["--input", str(input_abs)])
                cmd.extend(["--output_dir", str(out_dir), *extra_args])
                return cmd
        raise Fail("runtime.entrypoint_missing", f"UniRig run.py not found in {repo_dir}")

    if backend == "hunyuan3d2":
        for cand in ("inference.py", "minimal_demo.py", "run.py", "entrypoint.py"):
            p = repo_dir / cand
            if p.is_file() and not _is_symlink_or_junction(p):
                cmd = [venv_py, str(p)]
                if input_abs is not None:
                    cmd.extend(["--image", str(input_abs)])
                if prompt:
                    cmd.extend(["--prompt", prompt])
                cmd.extend(["--output-dir", str(out_dir), *extra_args])
                return cmd
        raise Fail("runtime.entrypoint_missing", f"Hunyuan3D-2 entrypoint script not found in {repo_dir}")

    if backend == "hy_motion":
        for cand in ("inference.py", "generate.py", "run.py", "demo.py", "entrypoint.py"):
            p = repo_dir / cand
            if p.is_file() and not _is_symlink_or_junction(p):
                cmd = [venv_py, str(p)]
                if prompt:
                    cmd.extend(["--prompt", prompt])
                if input_abs is not None:
                    cmd.extend(["--input", str(input_abs)])
                cmd.extend(["--output-dir", str(out_dir), *extra_args])
                return cmd
        raise Fail("runtime.entrypoint_missing", f"HY-Motion entrypoint script not found in {repo_dir}")

    if backend == "nerfstudio":
        venv_bin = Path(venv_py).parent
        ns_train = venv_bin / ("ns-train.exe" if os.name == "nt" else "ns-train")
        if ns_train.is_file() and not _is_symlink_or_junction(ns_train):
            cmd = [str(ns_train)]
            if extra_args:
                cmd.extend(extra_args)
            else:
                cmd.append("splatfacto")
            if input_abs is not None:
                cmd.extend(["--data", str(input_abs)])
            cmd.extend(["--output-dir", str(out_dir)])
            return cmd
        for cand in ("run.py", "entrypoint.py"):
            p = repo_dir / cand
            if p.is_file() and not _is_symlink_or_junction(p):
                cmd = [venv_py, str(p), "--output-dir", str(out_dir)]
                if input_abs is not None:
                    cmd.extend(["--data", str(input_abs)])
                cmd.extend(extra_args)
                return cmd
        return [venv_py, "-m", "nerfstudio.scripts.train", "--output-dir", str(out_dir), *extra_args]

    raise Fail("tri.invalid", f"Unsupported backend: {backend}")


def _terminate_process_group(proc: subprocess.Popen[str]) -> None:
    try:
        if hasattr(os, "killpg"):
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        else:
            proc.kill()
    except OSError:
        try:
            proc.kill()
        except OSError:
            pass
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass


def backend_run(a: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    if ctx.get("read_only"):
        raise Fail("tri.read_only", "App is in read-only mode")
    backend = a.get("backend")
    meta = get_backend_meta(backend)
    data_dir = validate_safe_path(Path(ctx["db_path"]).parent.parent / "data")
    paths = backend_paths(backend, data_dir)

    receipt, _ = read_verified_receipt(backend, data_dir)
    if receipt is None:
        raise Fail(
            "runtime.not_installed",
            f"Backend '{backend}' is not installed. Run backend_install(backend='{backend}', accept_license=True) first.",
        )
    if _active_install_pid(paths) is not None:
        raise Fail("runtime.busy", f"Backend '{backend}' is currently installing; wait until ready")

    input_rel = a.get("input_path")
    input_abs = _validate_run_input_path(input_rel, data_dir) if input_rel else None
    prompt = a.get("prompt", "")
    if not isinstance(prompt, str) or len(prompt) > 2000:
        raise Fail("tri.invalid", "prompt must be a string up to 2000 characters")
    extra_args = _validate_cli_args(a.get("args"))
    timeout_seconds = a.get("timeout_seconds", DEFAULT_RUN_TIMEOUT)
    if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, int) or not 5 <= timeout_seconds <= MAX_TIMEOUT:
        raise Fail("tri.invalid", f"timeout_seconds must be an integer in 5..{MAX_TIMEOUT}")

    output_name = a.get("output_name")
    if output_name is not None:
        if not isinstance(output_name, str) or not _SAFE_NAME_RE.fullmatch(output_name.strip()):
            raise Fail("tri.invalid", "output_name contains invalid characters")
        run_id = f"{output_name.strip()}_{uuid.uuid4().hex[:8]}"
    else:
        run_id = f"run_{uuid.uuid4().hex[:12]}"

    out_dir = validate_safe_path(data_dir / "runs" / backend / run_id)
    out_dir.mkdir(parents=True, exist_ok=True)
    log_path = out_dir / "run.log"
    repo_dir = validate_safe_path(receipt.get("src_dir") or receipt.get("repo_dir") or paths["repo_dir"])

    cmd = _discover_run_command(
        backend,
        receipt,
        paths,
        input_abs=input_abs,
        prompt=prompt,
        out_dir=out_dir,
        extra_args=extra_args,
    )

    py_roots = _discover_ashen_python_roots(repo_dir) if backend == "ashen_core" else [repo_dir]
    env = _build_isolated_env(paths["tmp_dir"], paths["cache_dir"], extra_pythonpath=py_roots)
    env["PYTHONNOUSERSITE"] = "1"
    if ctx.get("gpu_device") is not None:
        env["CUDA_VISIBLE_DEVICES"] = str(ctx["gpu_device"]).removeprefix("cuda:")
    elif os.environ.get("CUDA_VISIBLE_DEVICES") is not None:
        env["CUDA_VISIBLE_DEVICES"] = os.environ["CUDA_VISIBLE_DEVICES"]

    started = time.monotonic()
    paths["state_dir"].mkdir(parents=True, exist_ok=True)
    proc = subprocess.Popen(
        cmd,
        cwd=str(out_dir),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    _atomic_write_json(
        paths["run_lock_path"],
        {
            "backend": backend,
            "pid": proc.pid,
            "run_id": run_id,
            "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        },
    )
    try:
        try:
            stdout, stderr = proc.communicate(timeout=timeout_seconds)
        except subprocess.TimeoutExpired:
            _terminate_process_group(proc)
            elapsed = round(time.monotonic() - started, 3)
            log_path.write_text(f"[TIMEOUT] Exceeded {timeout_seconds}s\n", encoding="utf-8")
            raise Fail(
                "runtime.timeout",
                f"{meta['display_name']} timed out after {timeout_seconds}s",
                backend=backend,
                elapsed_seconds=elapsed,
                log_path=f"data/runs/{backend}/{run_id}/run.log",
            )
    finally:
        for stream in (proc.stdout, proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass
        paths["run_lock_path"].unlink(missing_ok=True)

    elapsed = round(time.monotonic() - started, 3)
    combined_log = f"$ {' '.join(cmd)}\n\n--- STDOUT ---\n{stdout or ''}\n\n--- STDERR ---\n{stderr or ''}\n"
    log_path.write_text(combined_log, encoding="utf-8")

    out_trunc = (stdout or "")[:MAX_RUN_STDOUT_CHARS]
    err_trunc = (stderr or "")[:MAX_RUN_STDOUT_CHARS]
    rel_log = f"data/runs/{backend}/{run_id}/run.log"
    rel_out_dir = f"data/runs/{backend}/{run_id}"

    if proc.returncode != 0:
        raise Fail(
            "runtime.run_failed",
            f"{meta['display_name']} exited with code {proc.returncode}: {(err_trunc or out_trunc)[:400]}",
            backend=backend,
            returncode=proc.returncode,
            log_path=rel_log,
        )

    artifacts: list[dict[str, Any]] = []
    app_dir = data_dir.parent
    for fpath in sorted(out_dir.rglob("*")):
        if fpath == log_path or fpath.name == "render_spec.json":
            continue
        if fpath.is_file() and not _is_symlink_or_junction(fpath):
            raw_bytes = fpath.read_bytes()
            artifacts.append(
                {
                    "relative_path": fpath.relative_to(app_dir).as_posix(),
                    "bytes": len(raw_bytes),
                    "sha256": hashlib.sha256(raw_bytes).hexdigest(),
                }
            )
            if len(artifacts) >= 20:
                break

    return {
        "backend": backend,
        "run_id": run_id,
        "returncode": 0,
        "output_dir": rel_out_dir,
        "log_path": rel_log,
        "artifacts": artifacts,
        "stdout": out_trunc,
        "stderr": err_trunc,
        "elapsed_seconds": elapsed,
        "command": cmd,
    }
