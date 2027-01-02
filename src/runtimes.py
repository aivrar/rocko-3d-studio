"""Native MIT 3D engine & optional GPU backend runtime manager for Rocko 3D Studio.

Manages built-in 100% Native MIT engines plus 1-click installation, live status
tracking, safe removal, and bounded isolated execution for 6 optional GPU 3D AI
pipelines:
  - rocko_renderer  (Built-in MIT offscreen PBR/ModernGL + Z-buffered software renderer)
  - rocko_viewport  (Built-in MIT offline WebGL2 Cook-Torrance GGX PBR + Studio IBL viewport)
  - trellis2        (data/runtime/{src,venv,cache} for runner.py)
  - triposr         (data/runtime/triposr/{repo,venv})
  - unirig          (data/runtime/unirig/{repo,venv})
  - hunyuan3d2      (data/runtime/hunyuan3d2/{repo,venv}, Tencent regional opt-in)
  - hy_motion       (data/runtime/hy_motion/{repo,venv}, Tencent regional opt-in)
  - nerfstudio      (data/runtime/nerfstudio/{repo,venv})

All caches, pip downloads, and temporary files stay strictly inside the
portable runtime `.tmp` directory (never C: or `/mnt/c`).
"""

from __future__ import annotations

from contextlib import closing, contextmanager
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
from pathlib import Path
from typing import Any

import runner
import showcase_mesh
import store
from store import Fail

APP_VERSION = "0.5.0"
RECEIPT_FILENAME = "install.json"
STATE_FILENAME = "install_state.json"
LOG_FILENAME = "install.log"
RUN_LOCK_FILENAME = "run_active.json"
RECEIPT_SCHEMA_VERSION = 1

MAX_LOG_TAIL_CHARS = 4000
MAX_LOG_TAIL_SINGLE_BYTES = 3500
MAX_LOG_TAIL_ALL_BYTES = 1400
MAX_ERROR_MSG_BYTES = 400
MAX_RUN_STDOUT_CHARS = 4000
DEFAULT_NATIVE_TIMEOUT = 300
DEFAULT_GPU_INSTALL_TIMEOUT = 1800
DEFAULT_RUN_TIMEOUT = 300
MAX_TIMEOUT = 3600
STALE_TMP_MAX_AGE_SECONDS = 86400

VIEWER_USER_AGENT = f"Rocko3DStudio/{APP_VERSION}"

TENCENT_REGIONAL_NOTICE = (
    "Tencent Hunyuan Community License: Regional opt-in required. "
    "This license EXCLUDES the European Union (EU), United Kingdom (UK), and South Korea (KR). "
    "Confirm regional eligibility and review the upstream LICENSE before installing or running."
)

LEGACY_BACKEND_ALIASES: dict[str, str] = {
    "ashen_core": "rocko_renderer",
    "raysynapse_viewer": "rocko_viewport",
    "raysynapse": "rocko_viewport",
}

INSTALLABLE_BACKENDS: dict[str, dict[str, Any]] = {
    "rocko_renderer": {
        "display_name": "Rocko Native 3D Renderer",
        "repo": "rocko-3d-studio/native",
        "upstream_url": "https://github.com/aivrar/rocko-3d-studio",
        "git_url": "",
        "license": "MIT",
        "license_id": "MIT",
        "license_url": "https://github.com/aivrar/rocko-3d-studio/blob/main/LICENSE",
        "license_text": (
            "MIT License (Built-in Native Rocko 3D Studio Engine). "
            "Offscreen PBR/ModernGL (when available) + deterministic perspective Z-buffered "
            "software rasterizer supporting beauty, clay, wireframe, normal, depth, and turntable "
            "renders with zero external downloads."
        ),
        "regional_notice": "",
        "attribution": "Rocko 3D Studio (MIT — built-in native engine)",
        "role": "Native MIT offscreen PBR/ModernGL + Z-buffered software 3D renderer (beauty, clay, wireframe, normal, depth, turntable)",
        "native": True,
        "shared": False,
        "shared_apps": ["rocko-3d-studio"],
        "gpu": False,
        "default_background": False,
        "default_timeout": DEFAULT_NATIVE_TIMEOUT,
        "pip_packages": (),
    },
    "rocko_viewport": {
        "display_name": "Rocko Native 3D Viewport",
        "repo": "rocko-3d-studio/native",
        "upstream_url": "https://github.com/aivrar/rocko-3d-studio",
        "git_url": "",
        "license": "MIT",
        "license_id": "MIT",
        "license_url": "https://github.com/aivrar/rocko-3d-studio/blob/main/LICENSE",
        "license_text": (
            "MIT License (Built-in Native Rocko 3D Studio Engine). "
            "Offline WebGL2 Cook-Torrance GGX PBR + Studio Softbox IBL + Turntable Floor Grid + "
            "Canvas2D fallback backed directly by ui/viewport3d.js with zero external downloads."
        ),
        "regional_notice": "",
        "attribution": "Rocko 3D Studio (MIT — built-in native engine)",
        "role": "Native MIT offline WebGL2 Cook-Torrance GGX PBR + Studio IBL 3D viewport with Canvas2D fallback",
        "native": True,
        "shared": False,
        "shared_apps": ["rocko-3d-studio"],
        "gpu": False,
        "default_background": False,
        "default_timeout": 180,
        "pip_packages": (),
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
        "native": False,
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
        "native": False,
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
        "native": False,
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
        "native": False,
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
        "native": False,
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
        "native": False,
        "shared": False,
        "shared_apps": ["rocko-3d-studio"],
        "gpu": True,
        "default_background": True,
        "default_timeout": DEFAULT_GPU_INSTALL_TIMEOUT,
        "pip_packages": (),
    },
}

BACKEND_ORDER = (
    "rocko_renderer",
    "rocko_viewport",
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


def resolve_backend_name(backend: Any) -> tuple[str, str | None]:
    """Resolve canonical backend name and return (canonical, migrated_from_or_none)."""
    if not isinstance(backend, str):
        raise Fail(
            "tri.invalid",
            f"Unsupported backend {backend!r}. Expected one of: {', '.join(BACKEND_ORDER)}",
        )
    if backend in LEGACY_BACKEND_ALIASES:
        return LEGACY_BACKEND_ALIASES[backend], backend
    if backend in INSTALLABLE_BACKENDS:
        return backend, None
    raise Fail(
        "tri.invalid",
        f"Unsupported backend {backend!r}. Expected one of: {', '.join(BACKEND_ORDER)}",
    )


def get_backend_meta(backend: Any) -> dict[str, Any]:
    canonical, _ = resolve_backend_name(backend)
    return INSTALLABLE_BACKENDS[canonical]


def backend_paths(backend: str, data_dir: Path) -> dict[str, Path]:
    """Return canonical validated paths for a backend without creating directories."""
    canonical, _ = resolve_backend_name(backend)
    safe_data = validate_safe_path(data_dir)
    app_root = Path(__file__).resolve().parents[1]

    if canonical == "rocko_renderer":
        rt = validate_safe_path(safe_data / "runtime")
        src_script = Path(__file__).resolve().with_name("rocko_renderer.py")
        tmp_dir = validate_safe_path(rt / ".tmp" / "rocko_renderer")
        return {
            "base_root": app_root / "src",
            "install_root": src_script.parent,
            "state_dir": rt / "rocko_renderer",
            "repo_dir": src_script.parent,
            "venv_dir": src_script.parent,
            "venv_python": src_script,
            "tmp_dir": tmp_dir,
            "cache_dir": tmp_dir,
            "receipt_path": rt / "rocko_renderer" / RECEIPT_FILENAME,
            "state_path": rt / "rocko_renderer" / STATE_FILENAME,
            "log_path": rt / "rocko_renderer" / LOG_FILENAME,
            "run_lock_path": rt / "rocko_renderer" / RUN_LOCK_FILENAME,
        }

    if canonical == "rocko_viewport":
        rt = validate_safe_path(safe_data / "runtime")
        ui_dir = app_root / "ui"
        tmp_dir = validate_safe_path(rt / ".tmp" / "rocko_viewport")
        return {
            "base_root": app_root,
            "install_root": ui_dir,
            "state_dir": rt / "rocko_viewport",
            "repo_dir": ui_dir,
            "venv_dir": ui_dir,
            "venv_python": ui_dir / "viewport3d.js",
            "tmp_dir": tmp_dir,
            "cache_dir": tmp_dir,
            "receipt_path": rt / "rocko_viewport" / RECEIPT_FILENAME,
            "state_path": rt / "rocko_viewport" / STATE_FILENAME,
            "log_path": rt / "rocko_viewport" / LOG_FILENAME,
            "run_lock_path": rt / "rocko_viewport" / RUN_LOCK_FILENAME,
        }

    if canonical == "trellis2":
        rt = validate_safe_path(safe_data / "runtime")
        install_root = validate_safe_path(rt / "trellis2")
        tmp_dir = validate_safe_path(rt / ".tmp" / "trellis2")
        src_dir = validate_safe_path(rt / "src")
        venv_dir = validate_safe_path(rt / "venv")
        state_dir = install_root
        cache_dir = validate_safe_path(rt / "cache")
    else:
        rt = validate_safe_path(safe_data / "runtime")
        install_root = validate_safe_path(rt / canonical)
        tmp_dir = validate_safe_path(rt / ".tmp" / canonical)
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
    """Windows-safe process liveness check. Never calls os.kill(pid, 0) on os.name == 'nt'."""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            handle = kernel32.OpenProcess(0x1000, False, int(pid))
            if not handle:
                return ctypes.get_last_error() == 5  # ERROR_ACCESS_DENIED -> alive
            try:
                exit_code = ctypes.c_ulong()
                ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
                return bool(ok and exit_code.value == 259)  # STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return False
    # POSIX only: check /proc/<pid>/stat for Linux zombie state before os.kill(pid, 0)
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


_ANSI_CSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_ANSI_OSC_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_ANSI_SINGLE_RE = re.compile(r"\x1b[@-Z\\-_]")
_DISALLOWED_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")


def _sanitize_log_text(text: str) -> str:
    """Strip ANSI escape sequences and non-printable control chars (preserving \\n and \\t)."""
    if not text:
        return ""
    cleaned = _ANSI_OSC_RE.sub("", text)
    cleaned = _ANSI_CSI_RE.sub("", cleaned)
    cleaned = _ANSI_SINGLE_RE.sub("", cleaned)
    cleaned = cleaned.replace("\r\n", "\n").replace("\r", "\n")
    return _DISALLOWED_CTRL_RE.sub("", cleaned)


def _json_str_bytes(s: str) -> int:
    a_len = len(json.dumps(s, ensure_ascii=True).encode("utf-8"))
    u_len = len(json.dumps(s, ensure_ascii=False).encode("utf-8"))
    return max(a_len, u_len)


def _truncate_tail_bytes(text: str, max_bytes: int) -> str:
    if max_bytes <= 0 or not text:
        return ""
    if _json_str_bytes(text) <= max_bytes:
        return text
    prefix = "...[truncated]\n"
    if _json_str_bytes(prefix) >= max_bytes:
        return ""
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        cand = prefix + text[-mid:] if mid > 0 else prefix
        if _json_str_bytes(cand) <= max_bytes:
            lo = mid
        else:
            hi = mid - 1
    return prefix + text[-lo:] if lo > 0 else prefix


def _truncate_head_bytes(text: str, max_bytes: int) -> str:
    if max_bytes <= 0 or not text:
        return ""
    if _json_str_bytes(text) <= max_bytes:
        return text
    suffix = "..."
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        cand = text[:mid] + suffix
        if _json_str_bytes(cand) <= max_bytes:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo] + suffix if lo > 0 else ""


def _read_log_tail(log_path: Path, max_lines: int = 40, max_bytes: int = MAX_LOG_TAIL_SINGLE_BYTES) -> str:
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
    cleaned = _sanitize_log_text(raw)
    lines = cleaned.splitlines()
    tail = "\n".join(lines[-max(1, max_lines) :])
    return _truncate_tail_bytes(tail, max_bytes)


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
    """Read and validate install.json for a GPU backend, or return synthetic native receipt."""
    canonical, _ = resolve_backend_name(backend)
    meta = INSTALLABLE_BACKENDS[canonical]
    paths = backend_paths(canonical, data_dir)

    if meta.get("native"):
        return {
            "schema_version": RECEIPT_SCHEMA_VERSION,
            "managed": True,
            "native": True,
            "backend": canonical,
            "display_name": meta["display_name"],
            "license": meta["license"],
            "install_root": str(paths["install_root"]),
            "src_dir": str(paths["repo_dir"]),
            "repo_dir": str(paths["repo_dir"]),
            "entrypoint_path": str(paths["venv_python"]),
            "version": APP_VERSION,
            "installed_at": "native-builtin",
        }, paths["install_root"]

    root = paths["install_root"]
    receipt_path = root / RECEIPT_FILENAME
    data = _read_json_if_valid(receipt_path)
    if not data:
        return None, None
    if data.get("managed") is not True or data.get("backend") != canonical:
        return None, None
    recorded_root = data.get("install_root")
    if not isinstance(recorded_root, str):
        return None, None
    try:
        if validate_safe_path(recorded_root) != root:
            return None, None
    except Fail:
        return None, None
    venv_py_raw = data.get("venv_python") or data.get("entrypoint_path")
    venv_dir_raw = data.get("venv_dir")
    if not isinstance(venv_py_raw, str):
        return None, None
    py_path = Path(venv_py_raw)
    venv_dir = Path(venv_dir_raw) if isinstance(venv_dir_raw, str) else paths["venv_dir"]
    if not _verify_venv_python(py_path, venv_dir):
        return None, None
    return data, root


def probe_managed_ready_lstat_only(backend: str, data_dir: Path) -> bool:
    """Metadata-only (lstat, zero Path.open) check used by backend_catalog to detect ready backends."""
    try:
        canonical, _ = resolve_backend_name(backend)
    except Fail:
        return False
    meta = INSTALLABLE_BACKENDS[canonical]
    if meta.get("native"):
        return True
    try:
        paths = backend_paths(canonical, data_dir)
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
    lock_candidates: list[Path] = [paths["run_lock_path"]]
    state_dir = paths["state_dir"]
    if state_dir.is_dir():
        lock_candidates.extend(sorted(state_dir.glob("run_active_*.json")))
    for lock_path in lock_candidates:
        lock_data = _read_json_if_valid(lock_path)
        if not lock_data:
            continue
        pid = lock_data.get("pid")
        if _is_pid_alive(pid):
            return int(pid)
        if lock_path != paths["run_lock_path"]:
            try:
                lock_path.unlink(missing_ok=True)
            except OSError:
                pass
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


@contextmanager
def _install_spawn_lock(paths: dict[str, Path]):
    """Advisory + atomic lockfile preventing concurrent install/remove TOCTOU races."""
    lock_dir = validate_safe_path(paths["tmp_dir"])
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_path = validate_safe_path(lock_dir / "install_spawn.lock")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    acquired = False
    deadline = time.monotonic() + 5.0
    while True:
        try:
            fd = os.open(lock_path, flags, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(json.dumps({"pid": os.getpid(), "ts": time.time()}))
            acquired = True
            break
        except FileExistsError:
            stale = _read_json_if_valid(lock_path)
            stale_pid = stale.get("pid") if stale else None
            if stale_pid and not _is_pid_alive(stale_pid):
                try:
                    lock_path.unlink(missing_ok=True)
                    continue
                except OSError:
                    pass
            if time.monotonic() >= deadline:
                raise Fail("runtime.busy", "Another install spawn is already in progress; retry shortly")
            time.sleep(0.05)
    try:
        yield lock_path
    finally:
        if acquired:
            try:
                lock_path.unlink(missing_ok=True)
            except OSError:
                pass


def _rmtree_safe(path: Path) -> None:
    def _handle_ro(func, target_path, _exc):
        try:
            os.chmod(target_path, stat.S_IWRITE | stat.S_IREAD)
        except OSError:
            pass
        func(target_path)

    shutil.rmtree(path, onexc=_handle_ro) if sys.version_info >= (3, 12) else shutil.rmtree(path, onerror=_handle_ro)


def prune_stale_tmp(tmp_dir: Path, *, max_age_seconds: int = STALE_TMP_MAX_AGE_SECONDS) -> int:
    """Safely prune stale staging/spec temp entries older than max_age_seconds (never follows symlinks)."""
    try:
        safe_dir = validate_safe_path(tmp_dir)
    except Fail:
        return 0
    if not safe_dir.is_dir():
        return 0
    cutoff = time.time() - max_age_seconds
    removed = 0
    prefixes = ("rocko_spec_", "ashen_spec_", "stage_", "clone_", "repo_backup_", ".tmp_")
    try:
        with os.scandir(safe_dir) as it:
            for entry in it:
                name = entry.name
                if not name.startswith(prefixes):
                    continue
                try:
                    if entry.is_symlink():
                        continue
                    st = entry.stat(follow_symlinks=False)
                    if st.st_mtime >= cutoff:
                        continue
                    p = Path(entry.path)
                    if entry.is_dir(follow_symlinks=False):
                        _rmtree_safe(p)
                    else:
                        p.unlink(missing_ok=True)
                    removed += 1
                except OSError:
                    continue
    except OSError:
        return removed
    return removed


_CACHE_RELEASE_MIN_BYTES = 4 << 20


def evict_page_cache(fd_or_path: Any, *, min_bytes: int = _CACHE_RELEASE_MIN_BYTES) -> None:
    """Evict Linux/WSL2 page cache for large files via POSIX_FADV_DONTNEED when available."""
    if not (hasattr(os, "posix_fadvise") and hasattr(os, "POSIX_FADV_DONTNEED")):
        return
    try:
        if isinstance(fd_or_path, (str, os.PathLike)):
            p = Path(fd_or_path)
            if p.is_symlink() or not p.is_file():
                return
            if p.stat().st_size < min_bytes:
                return
            fd = os.open(p, os.O_RDONLY)
            try:
                os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
            finally:
                os.close(fd)
            return
        fd = fd_or_path if isinstance(fd_or_path, int) else fd_or_path.fileno()
        if os.fstat(fd).st_size >= min_bytes:
            os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
    except (OSError, ValueError, AttributeError):
        pass


def _release_file_cache(handle) -> None:
    evict_page_cache(handle)


def _stream_file_sha256(path: Path) -> tuple[int, str]:
    h = hashlib.sha256()
    total = 0
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            total += len(chunk)
            h.update(chunk)
        evict_page_cache(fh)
    return total, h.hexdigest()


def _resolve_host_python() -> str:
    resolved = Path(sys.executable).resolve()
    if not resolved.is_file() or (os.name != "nt" and _is_c_drive_path(resolved)):
        raise Fail("runtime.python_unavailable", "Host Python interpreter path is invalid or on C:")
    return str(resolved)


def _find_git() -> str:
    raw = shutil.which("git")
    if not raw:
        raise Fail("runtime.git_unavailable", "git is required to install GPU 3D backends")
    resolved = Path(raw).resolve()
    if not resolved.is_file() or (os.name != "nt" and _is_c_drive_path(resolved)):
        raise Fail("runtime.git_unavailable", "git binary path is unsafe or on C:")
    return str(resolved)


def _scan_license_and_notice_files(repo_dir: Path) -> tuple[list[str], list[str]]:
    """Scan repo root and immediate subdirectories for LICENSE and NOTICE files."""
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
    if os.name == "nt":
        for win_key in ("SYSTEMROOT", "COMSPEC", "WINDIR", "PATHEXT"):
            if win_key in os.environ:
                env[win_key] = os.environ[win_key]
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
    """Execute the complete clone -> venv -> pip -> verify -> atomic install.json workflow for GPU backends."""
    canonical, _ = resolve_backend_name(backend)
    meta = INSTALLABLE_BACKENDS[canonical]
    if meta.get("native"):
        receipt, _ = read_verified_receipt(canonical, data_dir)
        return receipt or {"backend": canonical, "native": True, "version": APP_VERSION}

    paths = backend_paths(canonical, data_dir)
    timeout = timeout_seconds or int(meta["default_timeout"])
    effective_pid = pid if pid is not None else os.getpid()

    paths["state_dir"].mkdir(parents=True, exist_ok=True)
    paths["tmp_dir"].mkdir(parents=True, exist_ok=True)
    prune_stale_tmp(paths["tmp_dir"])
    if canonical == "trellis2":
        for sub in ("home", "tmp", "hf/hub", "torch", "pip"):
            (paths["cache_dir"] / sub).mkdir(parents=True, exist_ok=True)

    started_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    def write_state(state: str, phase: str, *, error: str = "", finished: bool = False) -> None:
        payload: dict[str, Any] = {
            "backend": canonical,
            "state": state,
            "phase": phase,
            "pid": None if finished else effective_pid,
            "started_at": started_at,
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "install_path": str(paths["install_root"]),
            "repo_path": str(paths["repo_dir"]),
            "venv_dir": str(paths["venv_dir"]),
            "shared_runtime": False,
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
            f"=== Rocko 3D Studio v{APP_VERSION} Installer: {meta['display_name']} ({canonical}) ===\n"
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
                try:
                    _rmtree_safe(git_dir)
                except OSError:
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
            has_system_torch = use_sys_site and _check_system_torch_in_venv(venv_python, paths["state_dir"], env)
            if meta["pip_packages"]:
                _run_step(
                    [*pip_base, *meta["pip_packages"]],
                    cwd=paths["state_dir"],
                    env=env,
                    log_fh=log_fh,
                    timeout=timeout,
                    label=f"pip install {canonical} base deps",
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
                        label=f"pip install {canonical} requirements.txt",
                    )
            elif (paths["repo_dir"] / "pyproject.toml").is_file() or (paths["repo_dir"] / "setup.py").is_file():
                editable_cmd = [*pip_base, "--upgrade-strategy", "only-if-needed"]
                if has_system_torch:
                    log_fh.write(
                        "Reusing system PyTorch via --system-site-packages; installing non-torch dependencies.\n"
                    )
                    log_fh.flush()
                editable_cmd.extend(["-e", str(paths["repo_dir"])])
                _run_step(
                    editable_cmd,
                    cwd=paths["repo_dir"],
                    env=env,
                    log_fh=log_fh,
                    timeout=timeout,
                    label=f"pip install -e {canonical}",
                )
            _write_pth(paths["venv_dir"], f"{canonical}_rocko.pth", [paths["repo_dir"]])

            # 4. Verify installed environment
            write_state("installing", "verifying")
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
                extra_pythonpath=[paths["repo_dir"]],
            )
            verify_res = _run_step(
                [str(venv_python), "-c", verify_code],
                cwd=paths["state_dir"],
                env=verify_env,
                log_fh=log_fh,
                timeout=min(timeout, 90),
                label=f"verify {canonical}",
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

            # 5. Write atomic install.json receipt
            write_state("installing", "finalizing")
            installed_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            receipt: dict[str, Any] = {
                "schema_version": RECEIPT_SCHEMA_VERSION,
                "managed": True,
                "backend": canonical,
                "display_name": meta["display_name"],
                "repo": meta["repo"],
                "upstream_url": meta["upstream_url"],
                "license": meta["license"],
                "license_url": meta["license_url"],
                "attribution": meta["attribution"],
                "license_accepted": True,
                "installed_at": installed_at,
                "shared": False,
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
            _atomic_write_json(paths["receipt_path"], receipt)

            if canonical != "trellis2":
                ep_file = validate_safe_path(paths["state_dir"] / "entrypoint")
                ep_file.write_text(f"# Managed by Rocko 3D Studio v{APP_VERSION}\nvenv_python={venv_python}\n", encoding="utf-8")

            log_fh.write(f"=== Install complete: {canonical} ({receipt['version']}) ===\n")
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


def _format_status(
    backend: str,
    data_dir: Path,
    *,
    log_lines: int = 40,
    max_log_bytes: int = MAX_LOG_TAIL_SINGLE_BYTES,
    migrated_from: str | None = None,
) -> dict[str, Any]:
    canonical, alias_from = resolve_backend_name(backend)
    eff_migrated = migrated_from or alias_from
    meta = INSTALLABLE_BACKENDS[canonical]
    paths = backend_paths(canonical, data_dir)

    if meta.get("native"):
        entry: dict[str, Any] = {
            "backend": canonical,
            "display_name": meta["display_name"],
            "repo": meta["repo"],
            "upstream_url": meta["upstream_url"],
            "role": meta["role"],
            "license": meta["license"],
            "license_url": meta["license_url"],
            "license_text": meta["license_text"],
            "regional_notice": "",
            "shared_runtime": False,
            "native": True,
            "gpu": False,
            "state": "ready",
            "phase": "native_builtin",
            "ready": True,
            "active": False,
            "pid": 0,
            "installed_path": str(paths["install_root"]),
            "install_path": str(paths["install_root"]),
            "repo_path": str(paths["repo_dir"]),
            "venv_python": str(paths["venv_python"]),
            "version": APP_VERSION,
            "installed_at": "native-builtin",
            "notice_files": [],
            "log_tail": "",
            "error_message": "",
            "notes": "Built-in 100% MIT native Rocko engine — ready immediately with zero external download.",
        }
        if eff_migrated:
            entry["migrated_from"] = eff_migrated
        return entry

    receipt, found_root = read_verified_receipt(canonical, data_dir)
    state_data = _read_json_if_valid(paths["state_path"])
    log_tail = _read_log_tail(paths["log_path"], max_lines=log_lines, max_bytes=max_log_bytes)

    state = "not_installed"
    phase = "idle"
    pid: int | None = None
    active = False
    error_message = ""

    if state_data:
        raw_state = str(state_data.get("state") or "not_installed")
        phase = str(state_data.get("phase") or "idle")
        raw_pid = state_data.get("pid")
        error_message = _truncate_head_bytes(_sanitize_log_text(str(state_data.get("error") or "")), MAX_ERROR_MSG_BYTES)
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

    if state not in ("installing", "failed") and receipt is not None:
        state = "ready"
        phase = "complete"
        error_message = ""

    notes = ""
    if canonical == "trellis2" and state == "ready":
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

    out = {
        "backend": canonical,
        "display_name": meta["display_name"],
        "repo": meta["repo"],
        "upstream_url": meta["upstream_url"],
        "role": meta["role"],
        "license": meta["license"],
        "license_url": meta["license_url"],
        "license_text": meta["license_text"],
        "regional_notice": meta["regional_notice"],
        "shared_runtime": False,
        "native": False,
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
    if eff_migrated:
        out["migrated_from"] = eff_migrated
    return out


def backend_install_status(a: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    data_dir = validate_safe_path(Path(ctx["db_path"]).parent.parent / "data")
    shared_dir = resolve_shared_runtimes_dir(data_dir)
    log_lines = a.get("log_lines", 40)
    if isinstance(log_lines, bool) or not isinstance(log_lines, int) or not 1 <= log_lines <= 200:
        raise Fail("tri.invalid", "log_lines must be an integer in 1..200")

    backend = a.get("backend")
    if backend is not None:
        canonical, migrated_from = resolve_backend_name(backend)
        status = _format_status(
            canonical,
            data_dir,
            log_lines=log_lines,
            max_log_bytes=MAX_LOG_TAIL_SINGLE_BYTES,
            migrated_from=migrated_from,
        )
        status["shared_runtimes_dir"] = str(shared_dir)
        return status

    items = [
        _format_status(name, data_dir, log_lines=min(log_lines, 30), max_log_bytes=MAX_LOG_TAIL_ALL_BYTES)
        for name in BACKEND_ORDER
    ]
    return {
        "shared_runtimes_dir": str(shared_dir),
        "backends": items,
    }


def backend_install(a: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    if ctx.get("read_only"):
        raise Fail("tri.read_only", "App is in read-only mode")
    raw_backend = a.get("backend")
    canonical, migrated_from = resolve_backend_name(raw_backend)
    meta = INSTALLABLE_BACKENDS[canonical]

    # Native MIT engines require zero downloads and are ready immediately
    if meta.get("native"):
        data_dir = validate_safe_path(Path(ctx["db_path"]).parent.parent / "data")
        status = _format_status(canonical, data_dir, migrated_from=migrated_from)
        status["already_running"] = False
        status["already_installed"] = True
        return status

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
            backend=canonical,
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
    paths = backend_paths(canonical, data_dir)

    if background:
        with _install_spawn_lock(paths):
            active_pid = _active_install_pid(paths)
            if active_pid is not None:
                status = _format_status(canonical, data_dir)
                status["already_running"] = True
                status["already_installed"] = False
                return status

            if force and _active_run_pid(paths) is not None:
                raise Fail("runtime.busy", f"Cannot reinstall {canonical} while a run job is active")

            existing_receipt, _ = read_verified_receipt(canonical, data_dir)
            if existing_receipt is not None and not force:
                status = _format_status(canonical, data_dir)
                status["already_running"] = False
                status["already_installed"] = True
                return status

            if force:
                paths["receipt_path"].unlink(missing_ok=True)

            paths["state_dir"].mkdir(parents=True, exist_ok=True)
            paths["tmp_dir"].mkdir(parents=True, exist_ok=True)
            prune_stale_tmp(paths["tmp_dir"])
            worker_script = Path(__file__).resolve().with_name("backend_installer_worker.py")
            if not worker_script.is_file():
                raise Fail("tri.internal", "Missing backend_installer_worker.py")
            host_py = _resolve_host_python()
            started_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            _atomic_write_json(
                paths["state_path"],
                {
                    "backend": canonical,
                    "state": "installing",
                    "phase": "starting",
                    "pid": 0,
                    "started_at": started_at,
                    "updated_at": started_at,
                    "install_path": str(paths["install_root"]),
                    "repo_path": str(paths["repo_dir"]),
                    "venv_dir": str(paths["venv_dir"]),
                    "shared_runtime": False,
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
                canonical,
                "--data-dir",
                str(data_dir),
                "--timeout",
                str(timeout_seconds),
            ]
            if reuse_system_torch:
                cmd.append("--reuse-system-torch")
            popen_kwargs: dict[str, Any] = {
                "cwd": str(paths["state_dir"]),
                "env": worker_env,
                "stdin": subprocess.DEVNULL,
                "stdout": subprocess.DEVNULL,
                "stderr": subprocess.DEVNULL,
                "close_fds": True,
                "start_new_session": True,
            }
            proc = subprocess.Popen(cmd, **popen_kwargs)
            current_state = _read_json_if_valid(paths["state_path"])
            if (
                current_state is None
                or (
                    current_state.get("state") == "installing"
                    and current_state.get("phase") == "starting"
                    and current_state.get("pid") in (0, None)
                )
            ):
                _atomic_write_json(
                    paths["state_path"],
                    {
                        "backend": canonical,
                        "state": "installing",
                        "phase": "starting",
                        "pid": proc.pid,
                        "started_at": started_at,
                        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                        "install_path": str(paths["install_root"]),
                        "repo_path": str(paths["repo_dir"]),
                        "venv_dir": str(paths["venv_dir"]),
                        "shared_runtime": False,
                        "reuse_system_torch": bool(reuse_system_torch) if meta["gpu"] else False,
                        "error": "",
                    },
                )
        store.bump_state(ctx.get("db_path"), "backend_install", canonical)
        status = _format_status(canonical, data_dir)
        status["already_running"] = False
        status["already_installed"] = False
        return status

    # Synchronous install path
    with _install_spawn_lock(paths):
        active_pid = _active_install_pid(paths)
        if active_pid is not None:
            status = _format_status(canonical, data_dir)
            status["already_running"] = True
            status["already_installed"] = False
            return status

        if force and _active_run_pid(paths) is not None:
            raise Fail("runtime.busy", f"Cannot reinstall {canonical} while a run job is active")

        existing_receipt, _ = read_verified_receipt(canonical, data_dir)
        if existing_receipt is not None and not force:
            status = _format_status(canonical, data_dir)
            status["already_running"] = False
            status["already_installed"] = True
            return status

        if force:
            paths["receipt_path"].unlink(missing_ok=True)

        run_install_sync(
            canonical,
            data_dir,
            reuse_system_torch=reuse_system_torch,
            timeout_seconds=timeout_seconds,
        )
    store.bump_state(ctx.get("db_path"), "backend_install", canonical)
    status = _format_status(canonical, data_dir)
    status["already_running"] = False
    status["already_installed"] = False
    return status


def _assert_legacy_dir_idle(target: Path, label: str) -> None:
    """Refuse removing a legacy runtime directory if an install or run lock PID is still alive."""
    legacy_state = _read_json_if_valid(target / STATE_FILENAME)
    if legacy_state and legacy_state.get("state") == "installing" and _is_pid_alive(legacy_state.get("pid")):
        raise Fail(
            "runtime.busy",
            f"Cannot remove legacy {label} while an installation is active (pid {legacy_state.get('pid')})",
        )
    lock_candidates: list[Path] = [target / RUN_LOCK_FILENAME]
    if target.is_dir():
        lock_candidates.extend(sorted(target.glob("run_active_*.json")))
    for lock_path in lock_candidates:
        lock_data = _read_json_if_valid(lock_path)
        if lock_data and _is_pid_alive(lock_data.get("pid")):
            raise Fail(
                "runtime.busy",
                f"Cannot remove legacy {label} while a run job is active (pid {lock_data.get('pid')})",
            )


def _remove_legacy_shared_dir(raw_backend: str, data_dir: Path, ctx: dict[str, Any]) -> dict[str, Any]:
    """Safely clean up leftover legacy _shared_runtimes/ashen_core or _shared_runtimes/raysynapse dirs."""
    shared_root = resolve_shared_runtimes_dir(data_dir)
    removed_paths: list[str] = []
    lock_key = "ashen_core" if raw_backend == "ashen_core" else "raysynapse_viewer"
    legacy_lock_paths = {"tmp_dir": validate_safe_path(shared_root / ".tmp" / lock_key)}

    with _install_spawn_lock(legacy_lock_paths):
        if raw_backend == "ashen_core":
            candidates = [
                validate_safe_path(shared_root / "ashen_core"),
                validate_safe_path(data_dir / "runtime" / "ashen_core"),
            ]
            for target in candidates:
                if not target.exists():
                    continue
                safe_t = validate_safe_path(target)
                if safe_t.name != "ashen_core":
                    raise Fail("tri.unsafe_path", "Refusing to remove unexpected legacy directory")
                _assert_legacy_dir_idle(safe_t, "ashen_core")
                managed_markers = (
                    safe_t / RECEIPT_FILENAME,
                    safe_t / STATE_FILENAME,
                    safe_t / LOG_FILENAME,
                    safe_t / "entrypoint",
                )
                if not any(m.is_file() and not _is_symlink_or_junction(m) for m in managed_markers):
                    raise Fail(
                        "runtime.unmanaged",
                        f"Refusing to remove '{safe_t}' because it lacks a managed install receipt or state file",
                    )
                _rmtree_safe(safe_t)
                removed_paths.append(str(safe_t))
            if not removed_paths:
                raise Fail(
                    "runtime.not_installed",
                    "No legacy ashen_core directory found on disk; native MIT rocko_renderer is built in.",
                )
            store.bump_state(ctx.get("db_path"), "backend_remove", raw_backend)
            return {
                "backend": raw_backend,
                "migrated_from": raw_backend,
                "removed": True,
                "removed_paths": removed_paths,
                "shared_runtime": True,
                "warning": "Cleaned up legacy ashen_core directory. Rocko 3D Studio now uses built-in MIT rocko_renderer.",
            }

        # raw_backend in ("raysynapse_viewer", "raysynapse")
        ray_parent = validate_safe_path(shared_root / "raysynapse")
        viewer_dir = validate_safe_path(ray_parent / "viewer")
        if viewer_dir.exists():
            _assert_legacy_dir_idle(viewer_dir, raw_backend)
            managed_markers = (
                viewer_dir / RECEIPT_FILENAME,
                viewer_dir / STATE_FILENAME,
                viewer_dir / LOG_FILENAME,
                viewer_dir / "entrypoint",
            )
            if not any(m.is_file() and not _is_symlink_or_junction(m) for m in managed_markers):
                raise Fail(
                    "runtime.unmanaged",
                    f"Refusing to remove '{viewer_dir}' because it lacks a managed install receipt or state file",
                )
            _rmtree_safe(viewer_dir)
            removed_paths.append(str(viewer_dir))
            # Remove empty parent raysynapse/ ONLY if no sibling directories (e.g. sdk/) remain
            try:
                if ray_parent.is_dir() and not any(ray_parent.iterdir()):
                    ray_parent.rmdir()
            except OSError:
                pass
        elif raw_backend == "raysynapse" and ray_parent.exists():
            _assert_legacy_dir_idle(ray_parent, raw_backend)
            managed_markers = (
                ray_parent / RECEIPT_FILENAME,
                ray_parent / STATE_FILENAME,
                ray_parent / LOG_FILENAME,
            )
            if not any(m.is_file() and not _is_symlink_or_junction(m) for m in managed_markers):
                raise Fail(
                    "runtime.unmanaged",
                    f"Refusing to remove '{ray_parent}' because it lacks a managed install receipt or state file",
                )
            _rmtree_safe(ray_parent)
            removed_paths.append(str(ray_parent))

    if not removed_paths:
        raise Fail(
            "runtime.not_installed",
            f"No legacy {raw_backend} directory found on disk; native MIT rocko_viewport is built in.",
        )
    store.bump_state(ctx.get("db_path"), "backend_remove", raw_backend)
    return {
        "backend": raw_backend,
        "migrated_from": raw_backend,
        "removed": True,
        "removed_paths": removed_paths,
        "shared_runtime": True,
        "warning": f"Cleaned up legacy {raw_backend} directory. Rocko 3D Studio now uses built-in MIT rocko_viewport.",
    }


def backend_remove(a: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    if ctx.get("read_only"):
        raise Fail("tri.read_only", "App is in read-only mode")
    raw_backend = a.get("backend")
    canonical, migrated_from = resolve_backend_name(raw_backend)
    data_dir = validate_safe_path(Path(ctx["db_path"]).parent.parent / "data")

    # Allow safely cleaning up leftover legacy shared runtime directories on disk
    if migrated_from is not None:
        return _remove_legacy_shared_dir(migrated_from, data_dir, ctx)

    meta = INSTALLABLE_BACKENDS[canonical]
    if meta.get("native"):
        raise Fail(
            "runtime.native_builtin",
            f"Native MIT engine '{canonical}' is built into Rocko 3D Studio and cannot be removed.",
        )

    paths = backend_paths(canonical, data_dir)
    removed_paths: list[str] = []
    with _install_spawn_lock(paths):
        active_install = _active_install_pid(paths)
        if active_install is not None:
            raise Fail(
                "runtime.busy",
                f"Cannot remove {canonical} while an installation is active (pid {active_install})",
            )
        active_run = _active_run_pid(paths)
        if active_run is not None:
            raise Fail(
                "runtime.busy",
                f"Cannot remove {canonical} while a backend execution job is active (pid {active_run})",
            )
        if meta["gpu"] and _has_active_gpu_db_job(ctx):
            raise Fail(
                "runtime.busy",
                f"Cannot remove {canonical} while a GPU generation job is active",
            )

        if canonical == "trellis2":
            targets = [paths["repo_dir"], paths["venv_dir"], paths["install_root"]]
            existing = [t for t in targets if t.exists()]
            if not existing:
                raise Fail("runtime.not_installed", f"Backend '{canonical}' is not installed")
            has_managed_marker = any(
                m.is_file() and not _is_symlink_or_junction(m)
                for m in (paths["receipt_path"], paths["state_path"])
            )
            if not has_managed_marker:
                raise Fail(
                    "runtime.unmanaged",
                    f"Refusing to remove TRELLIS.2 runtime directories because '{paths['install_root']}' lacks a managed install receipt or state file",
                )
            rt_dir = validate_safe_path(data_dir / "runtime")
            for target in existing:
                safe_t = validate_safe_path(target)
                if safe_t.parent != rt_dir:
                    raise Fail("tri.unsafe_path", "Refusing to remove unexpected runtime directory")
                _rmtree_safe(safe_t)
                removed_paths.append(str(safe_t))
        else:
            target = paths["install_root"]
            if not target.exists():
                raise Fail("runtime.not_installed", f"Backend '{canonical}' is not installed")
            safe_t = validate_safe_path(target)
            expected_parent = validate_safe_path(paths["base_root"])
            if safe_t.parent != expected_parent or safe_t.name != canonical:
                raise Fail("tri.unsafe_path", "Refusing to remove unexpected runtime directory")
            managed_markers = (
                safe_t / RECEIPT_FILENAME,
                safe_t / STATE_FILENAME,
                safe_t / LOG_FILENAME,
                safe_t / "entrypoint",
            )
            if not any(m.is_file() and not _is_symlink_or_junction(m) for m in managed_markers):
                raise Fail(
                    "runtime.unmanaged",
                    f"Refusing to remove '{safe_t}' because it lacks a managed install receipt or state file",
                )
            _rmtree_safe(safe_t)
            removed_paths.append(str(safe_t))

    store.bump_state(ctx.get("db_path"), "backend_remove", canonical)
    return {
        "backend": canonical,
        "removed": True,
        "removed_paths": removed_paths,
        "shared_runtime": False,
        "warning": "",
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


_RESERVED_CLI_FLAGS = frozenset({
    "--src", "--out", "--output", "--output-dir", "--output_dir",
    "--image", "--input", "--input-path", "--input_path", "--data",
    "--python", "--venv", "--cache", "--cache-dir", "--cache_dir",
    "--model-dir", "--model_dir", "--config", "--log", "--log-dir", "--log_dir",
    "-o", "-i", "-c", "-m",
})
_RESERVED_LONG_NORM = frozenset(
    f.replace("_", "-") for f in _RESERVED_CLI_FLAGS if f.startswith("--")
)
_RESERVED_SHORT_FLAGS = frozenset(
    f for f in _RESERVED_CLI_FLAGS if f.startswith("-") and not f.startswith("--")
)
_TRELLIS_JOB_ALLOWED_FLAGS = frozenset({
    "--seed", "--steps", "--texture-size", "--target-faces",
})


def _is_reserved_cli_flag(flag_norm: str) -> bool:
    if flag_norm in _RESERVED_CLI_FLAGS or flag_norm == "--":
        return True
    if flag_norm.startswith("--"):
        canon = flag_norm.replace("_", "-")
        if any(r.startswith(flag_norm) or r.startswith(canon) for r in _RESERVED_LONG_NORM):
            return True
    elif flag_norm.startswith("-") and len(flag_norm) >= 2:
        if flag_norm[:2] in _RESERVED_SHORT_FLAGS:
            return True
    return False


def _looks_like_external_path(value: str) -> bool:
    if not value:
        return False
    if value.startswith(("/", "\\", "~")):
        return True
    if re.match(r"^[A-Za-z]:", value):
        return True
    if ".." in re.split(r"[/\\]+", value):
        return True
    return False


def _looks_like_disallowed_path(value: str, data_resolved: Path | None = None) -> bool:
    if _looks_like_external_path(value):
        return True
    norm = value.strip().replace("\\", "/")
    if not norm:
        return False
    if norm.startswith("./"):
        return True
    stripped = re.sub(r"^(?:\./)+", "", norm)
    low = stripped.lower()
    if low == "data" or low.startswith("data/"):
        return True
    if data_resolved is not None and ("/" in norm or "\\" in value):
        try:
            if (data_resolved / stripped).exists() or (data_resolved.parent / stripped).exists():
                return True
        except OSError:
            pass
    return False


def _validate_cli_args(args: Any, *, data_dir: Path | None = None) -> list[str]:
    if args is None:
        return []
    if not isinstance(args, list) or len(args) > 24:
        raise Fail("tri.invalid", "args must be an array of up to 24 strings")
    cleaned: list[str] = []
    seen_flags: set[str] = set()
    data_resolved = data_dir.resolve() if data_dir is not None else None
    for item in args:
        if not isinstance(item, str) or not item or len(item) > 200:
            raise Fail("tri.invalid", "Each args entry must be a non-empty string up to 200 chars")
        if any(ord(ch) < 32 for ch in item) or "\x00" in item or _is_c_drive_string(item):
            raise Fail("tri.unsafe_path", f"Unsafe CLI argument rejected: {item!r}")
        if ".." in re.split(r"[/\\]+", item):
            raise Fail("tri.unsafe_path", f"Unsafe CLI argument rejected: {item!r}")
        if item.startswith("-"):
            flag_part, sep, val_part = item.partition("=")
            flag_norm = flag_part.lower()
            if _is_reserved_cli_flag(flag_norm):
                raise Fail("tri.unsafe_path", f"Reserved CLI flag rejected: {flag_part!r}")
            if flag_norm in seen_flags:
                raise Fail("tri.unsafe_path", f"Repeated CLI flag rejected: {flag_part!r}")
            seen_flags.add(flag_norm)
            if sep and _looks_like_disallowed_path(val_part, data_resolved):
                raise Fail("tri.unsafe_path", f"Unsafe path in CLI flag rejected: {item!r}")
        else:
            if _looks_like_disallowed_path(item, data_resolved):
                raise Fail("tri.unsafe_path", f"Disallowed path in args rejected: {item!r}")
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

    if backend == "trellis2":
        if input_abs is not None:
            for item in extra_args:
                if item.startswith("-"):
                    flag_part = item.partition("=")[0].lower()
                    if flag_part not in _TRELLIS_JOB_ALLOWED_FLAGS:
                        raise Fail("tri.unsafe_path", f"Disallowed trellis2 CLI flag rejected: {flag_part!r}")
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
        if os.name != "nt" and hasattr(os, "killpg"):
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


def _run_native_rocko_renderer(
    *,
    data_dir: Path,
    paths: dict[str, Path],
    run_id: str,
    out_dir: Path,
    log_path: Path,
    input_abs: Path | None,
    extra_args: list[str],
    timeout_seconds: int,
    migrated_from: str | None,
    ctx: dict[str, Any],
) -> dict[str, Any]:
    started = time.monotonic()
    pass_mode = "beauty"
    turntable_frames = 1
    for item in extra_args:
        if item.startswith("--pass-mode="):
            pass_mode = item.split("=", 1)[1].strip().lower()
        elif item.startswith("--turntable-frames="):
            try:
                turntable_frames = max(1, min(72, int(item.split("=", 1)[1])))
            except ValueError:
                raise Fail("tri.invalid", "Invalid --turntable-frames integer")

    out_png = out_dir / "render.png"
    spec: dict[str, Any] = {
        "output_path": str(out_png),
        "width": 1280,
        "height": 720,
        "samples": 1,
        "pass_mode": pass_mode,
        "turntable_frames": turntable_frames,
    }
    if input_abs is not None:
        if input_abs.suffix.lower() not in (".obj", ".glb", ".gltf", ".stl"):
            raise Fail("tri.invalid", "rocko_renderer input_path must be .obj, .glb, .gltf, or .stl")
        spec["mesh_path"] = str(input_abs)
    else:
        pts, faces, face_mats = showcase_mesh.build_valkyrie_drone(2)
        spec["vertices"] = [list(p) for p in pts]
        spec["faces"] = [list(f) for f in faces]
        spec["face_materials"] = list(face_mats)

    spec_path = out_dir / "render_spec.json"
    spec_path.write_text(json.dumps(spec), encoding="utf-8")

    host_py = _resolve_host_python()
    renderer_script = Path(__file__).resolve().with_name("rocko_renderer.py")
    env = _build_isolated_env(paths["tmp_dir"], paths["cache_dir"])
    env["PYTHONNOUSERSITE"] = "1"
    cmd = [host_py, str(renderer_script), str(spec_path)]

    try:
        proc = subprocess.run(
            cmd,
            cwd=str(out_dir),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
    except subprocess.TimeoutExpired:
        elapsed = round(time.monotonic() - started, 3)
        log_path.write_text(f"[TIMEOUT] Exceeded {timeout_seconds}s\n", encoding="utf-8")
        raise Fail(
            "runtime.timeout",
            f"Rocko Native 3D Renderer timed out after {timeout_seconds}s",
            backend="rocko_renderer",
            elapsed_seconds=elapsed,
            log_path=f"data/runs/rocko_renderer/{run_id}/run.log",
        )

    elapsed = round(time.monotonic() - started, 3)
    log_path.write_text(
        f"$ {' '.join(cmd)}\n\n--- STDOUT ---\n{proc.stdout or ''}\n\n--- STDERR ---\n{proc.stderr or ''}\n",
        encoding="utf-8",
    )
    if proc.returncode != 0:
        raise Fail(
            "runtime.run_failed",
            f"Rocko Native 3D Renderer failed (exit {proc.returncode}): {(proc.stderr or proc.stdout or '')[:400]}",
            backend="rocko_renderer",
            returncode=proc.returncode,
            log_path=f"data/runs/rocko_renderer/{run_id}/run.log",
        )

    app_dir = data_dir.parent
    artifacts: list[dict[str, Any]] = []
    for fpath in sorted(out_dir.rglob("*")):
        if fpath in (log_path, spec_path):
            continue
        if fpath.is_file() and not _is_symlink_or_junction(fpath):
            fsize, fsha = _stream_file_sha256(fpath)
            artifacts.append(
                {
                    "relative_path": fpath.relative_to(app_dir).as_posix(),
                    "bytes": fsize,
                    "sha256": fsha,
                }
            )
            if len(artifacts) >= 20:
                break

    store.bump_state(ctx.get("db_path"), "backend_run", f"rocko_renderer:{run_id}")
    result: dict[str, Any] = {
        "backend": "rocko_renderer",
        "run_id": run_id,
        "returncode": 0,
        "output_dir": f"data/runs/rocko_renderer/{run_id}",
        "log_path": f"data/runs/rocko_renderer/{run_id}/run.log",
        "artifacts": artifacts,
        "stdout": (proc.stdout or "")[:MAX_RUN_STDOUT_CHARS],
        "stderr": (proc.stderr or "")[:MAX_RUN_STDOUT_CHARS],
        "elapsed_seconds": elapsed,
        "command": cmd,
    }
    if migrated_from:
        result["migrated_from"] = migrated_from
    return result


def _run_native_rocko_viewport(
    *,
    data_dir: Path,
    paths: dict[str, Path],
    run_id: str,
    out_dir: Path,
    log_path: Path,
    input_abs: Path | None,
    timeout_seconds: int,
    migrated_from: str | None,
    ctx: dict[str, Any],
) -> dict[str, Any]:
    started = time.monotonic()
    staged_model_name = "model.glb"
    if input_abs is not None:
        if input_abs.suffix.lower() not in (".glb", ".gltf"):
            raise Fail("tri.invalid", "rocko_viewport input_path must be a .glb or .gltf file")
        staged_model_name = input_abs.name
        shutil.copy2(input_abs, out_dir / staged_model_name)
    else:
        import factory as _factory  # local import avoids circular startup import

        pts, faces, face_mats = showcase_mesh.build_valkyrie_drone(2)
        (out_dir / staged_model_name).write_bytes(_factory.encode_glb(pts, faces, face_materials=face_mats))

    model_path = out_dir / staged_model_name
    model_size, model_sha = _stream_file_sha256(model_path)
    ui_dir = paths["repo_dir"]

    serve_py = (
        "#!/usr/bin/env python3\n"
        '"""Zero-dependency loopback HTTP server mounting the native MIT Rocko 3D Viewport (ui/viewport3d.js)."""\n'
        "import http.server, mimetypes, os, sys, urllib.parse\n"
        "from pathlib import Path\n\n"
        "mimetypes.add_type('text/javascript; charset=utf-8', '.mjs')\n"
        "mimetypes.add_type('text/javascript; charset=utf-8', '.js')\n"
        "mimetypes.add_type('model/gltf-binary', '.glb')\n"
        "mimetypes.add_type('model/gltf+json', '.gltf')\n\n"
        "RUN_DIR = Path(__file__).resolve().parent\n"
        f"UI_DIR = Path(os.environ.get('ROCKO_VIEWPORT_UI_DIR') or {json.dumps(str(ui_dir))}).resolve()\n\n"
        "class Handler(http.server.SimpleHTTPRequestHandler):\n"
        "    def end_headers(self):\n"
        "        self.send_header('Cache-Control', 'no-store')\n"
        "        self.send_header('Cross-Origin-Resource-Policy', 'same-origin')\n"
        "        self.send_header('Referrer-Policy', 'no-referrer')\n"
        "        self.send_header('X-Content-Type-Options', 'nosniff')\n"
        "        super().end_headers()\n\n"
        "    def do_GET(self):\n"
        "        if urllib.parse.urlsplit(self.path).path == '/favicon.ico':\n"
        "            self.send_response(204)\n"
        "            self.end_headers()\n"
        "            return\n"
        "        super().do_GET()\n\n"
        "    def translate_path(self, path):\n"
        "        clean = urllib.parse.unquote(urllib.parse.urlsplit(path).path).lstrip('/')\n"
        "        if clean and clean.startswith('model/'):\n"
        "            cand = (RUN_DIR / clean[len('model/'):]).resolve()\n"
        "            if cand == RUN_DIR or cand.is_relative_to(RUN_DIR):\n"
        "                return str(cand)\n"
        "            return str(RUN_DIR / '__blocked__')\n"
        "        target = 'index.html' if not clean else clean\n"
        "        cand = (UI_DIR / target).resolve()\n"
        "        if cand == UI_DIR or cand.is_relative_to(UI_DIR):\n"
        "            return str(cand)\n"
        "        return str(UI_DIR / '__blocked__')\n\n"
        "if __name__ == '__main__':\n"
        "    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8080\n"
        "    handler = lambda *a, **kw: Handler(*a, directory=str(UI_DIR), **kw)\n"
        "    with http.server.ThreadingHTTPServer(('127.0.0.1', port), handler) as httpd:\n"
        "        print(f'Serving Rocko Native 3D Viewport at http://127.0.0.1:{httpd.server_address[1]}/ (ui: {UI_DIR})')\n"
        "        httpd.serve_forever()\n"
    )
    serve_path = out_dir / "serve.py"
    serve_path.write_text(serve_py, encoding="utf-8")

    launch_meta = {
        "backend": "rocko_viewport",
        "native": True,
        "license": "MIT",
        "version": APP_VERSION,
        "viewport_ui_dir": str(ui_dir),
        "viewport_engine": "ui/viewport3d.js (WebGL2 Cook-Torrance GGX PBR + Studio IBL + Canvas2D fallback)",
        "staged_model": f"data/runs/rocko_viewport/{run_id}/{staged_model_name}",
        "staged_model_bytes": model_size,
        "staged_model_sha256": model_sha,
        "zero_copy_viewer": True,
        "serve_command": f"python3 {serve_path} 8080",
        "instructions": (
            "Rocko Native 3D Viewport renders directly inside the Agent Rocko Canvas pane via ui/viewport3d.js. "
            f"For standalone loopback serving, run: python3 {serve_path} 8080."
        ),
    }
    if migrated_from:
        launch_meta["migrated_from"] = migrated_from
    launch_path = out_dir / "viewer_launch.json"
    launch_path.write_text(json.dumps(launch_meta, indent=2) + "\n", encoding="utf-8")

    host_py = _resolve_host_python()
    env = _build_isolated_env(paths["tmp_dir"], paths["cache_dir"])
    proc = subprocess.run(
        [host_py, "-m", "py_compile", str(serve_path)],
        cwd=str(out_dir),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=min(timeout_seconds, 30),
        check=False,
    )
    elapsed = round(time.monotonic() - started, 3)
    stdout_text = (
        f"Staged Rocko Native 3D Viewport v{APP_VERSION} (zero-copy ui: {ui_dir}) + "
        f"{staged_model_name} ({model_size} bytes) at data/runs/rocko_viewport/{run_id}\n"
        f"Serve: python3 {serve_path} 8080"
    )
    stderr_text = (proc.stderr or "")[:MAX_RUN_STDOUT_CHARS]
    log_path.write_text(f"$ python3 -m py_compile {serve_path}\n{stdout_text}\n{stderr_text}\n", encoding="utf-8")
    if proc.returncode != 0:
        raise Fail(
            "runtime.run_failed",
            f"Rocko Native 3D Viewport launcher validation failed: {stderr_text[:400]}",
            backend="rocko_viewport",
            returncode=proc.returncode,
            log_path=f"data/runs/rocko_viewport/{run_id}/run.log",
        )
    app_dir = data_dir.parent
    artifacts: list[dict[str, Any]] = []
    for fpath in (launch_path, serve_path, model_path):
        if fpath.is_file() and not _is_symlink_or_junction(fpath):
            fsize, fsha = _stream_file_sha256(fpath)
            artifacts.append(
                {
                    "relative_path": fpath.relative_to(app_dir).as_posix(),
                    "bytes": fsize,
                    "sha256": fsha,
                }
            )
    store.bump_state(ctx.get("db_path"), "backend_run", f"rocko_viewport:{run_id}")
    result: dict[str, Any] = {
        "backend": "rocko_viewport",
        "run_id": run_id,
        "returncode": 0,
        "output_dir": f"data/runs/rocko_viewport/{run_id}",
        "log_path": f"data/runs/rocko_viewport/{run_id}/run.log",
        "artifacts": artifacts,
        "stdout": stdout_text[:MAX_RUN_STDOUT_CHARS],
        "stderr": stderr_text,
        "elapsed_seconds": elapsed,
        "command": ["python3", str(serve_path), "8080"],
    }
    if migrated_from:
        result["migrated_from"] = migrated_from
    return result


def backend_run(a: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    if ctx.get("read_only"):
        raise Fail("tri.read_only", "App is in read-only mode")
    raw_backend = a.get("backend")
    canonical, migrated_from = resolve_backend_name(raw_backend)
    meta = INSTALLABLE_BACKENDS[canonical]
    data_dir = validate_safe_path(Path(ctx["db_path"]).parent.parent / "data")
    paths = backend_paths(canonical, data_dir)

    input_rel = a.get("input_path")
    input_abs = _validate_run_input_path(input_rel, data_dir) if input_rel else None
    prompt = a.get("prompt", "")
    if not isinstance(prompt, str) or len(prompt) > 2000:
        raise Fail("tri.invalid", "prompt must be a string up to 2000 characters")
    extra_args = _validate_cli_args(a.get("args"), data_dir=data_dir)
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

    if meta.get("native"):
        out_dir = validate_safe_path(data_dir / "runs" / canonical / run_id)
        out_dir.mkdir(parents=True, exist_ok=True)
        log_path = out_dir / "run.log"
        prune_stale_tmp(paths["tmp_dir"])
        if canonical == "rocko_renderer":
            return _run_native_rocko_renderer(
                data_dir=data_dir,
                paths=paths,
                run_id=run_id,
                out_dir=out_dir,
                log_path=log_path,
                input_abs=input_abs,
                extra_args=extra_args,
                timeout_seconds=timeout_seconds,
                migrated_from=migrated_from,
                ctx=ctx,
            )
        return _run_native_rocko_viewport(
            data_dir=data_dir,
            paths=paths,
            run_id=run_id,
            out_dir=out_dir,
            log_path=log_path,
            input_abs=input_abs,
            timeout_seconds=timeout_seconds,
            migrated_from=migrated_from,
            ctx=ctx,
        )

    receipt, _ = read_verified_receipt(canonical, data_dir)
    if receipt is None:
        raise Fail(
            "runtime.not_installed",
            f"Backend '{canonical}' is not installed. Run backend_install(backend='{canonical}', accept_license=True) first.",
        )
    if _active_install_pid(paths) is not None:
        raise Fail("runtime.busy", f"Backend '{canonical}' is currently installing; wait until ready")
    active_run = _active_run_pid(paths)
    if active_run is not None:
        raise Fail("runtime.busy", f"Backend '{canonical}' already has an active run job (pid {active_run})")
    if meta["gpu"] and not ctx.get("gpu_lease_id"):
        raise Fail(
            "tri.gpu_lease_required",
            f"Running GPU backend '{canonical}' requires an active gpu_lease_id",
            backend=canonical,
        )

    out_dir = validate_safe_path(data_dir / "runs" / canonical / run_id)
    out_dir.mkdir(parents=True, exist_ok=True)
    log_path = out_dir / "run.log"
    repo_dir = validate_safe_path(receipt.get("src_dir") or receipt.get("repo_dir") or paths["repo_dir"])

    cmd = _discover_run_command(
        canonical,
        receipt,
        paths,
        input_abs=input_abs,
        prompt=prompt,
        out_dir=out_dir,
        extra_args=extra_args,
    )

    env = _build_isolated_env(paths["tmp_dir"], paths["cache_dir"], extra_pythonpath=[repo_dir])
    env["PYTHONNOUSERSITE"] = "1"
    env["HF_HUB_OFFLINE"] = "1"
    env["TRANSFORMERS_OFFLINE"] = "1"
    if ctx.get("gpu_device") is not None:
        dev_str = str(ctx["gpu_device"]).strip()
        if dev_str.lower().startswith("cuda:"):
            dev_str = dev_str[5:].strip()
        env["CUDA_VISIBLE_DEVICES"] = dev_str
    elif os.environ.get("CUDA_VISIBLE_DEVICES") is not None:
        env["CUDA_VISIBLE_DEVICES"] = os.environ["CUDA_VISIBLE_DEVICES"]

    started = time.monotonic()
    paths["state_dir"].mkdir(parents=True, exist_ok=True)
    run_lock_file = validate_safe_path(paths["state_dir"] / f"run_active_{run_id}.json")
    popen_kwargs = dict(
        cwd=str(out_dir),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    if os.name != "nt":
        popen_kwargs["start_new_session"] = True
    proc = subprocess.Popen(cmd, **popen_kwargs)
    _atomic_write_json(
        run_lock_file,
        {
            "backend": canonical,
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
                backend=canonical,
                elapsed_seconds=elapsed,
                log_path=f"data/runs/{canonical}/{run_id}/run.log",
            )
    finally:
        for stream in (proc.stdout, proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass
        run_lock_file.unlink(missing_ok=True)

    elapsed = round(time.monotonic() - started, 3)
    combined_log = f"$ {' '.join(cmd)}\n\n--- STDOUT ---\n{stdout or ''}\n\n--- STDERR ---\n{stderr or ''}\n"
    log_path.write_text(combined_log, encoding="utf-8")

    out_trunc = (stdout or "")[:MAX_RUN_STDOUT_CHARS]
    err_trunc = (stderr or "")[:MAX_RUN_STDOUT_CHARS]
    rel_log = f"data/runs/{canonical}/{run_id}/run.log"
    rel_out_dir = f"data/runs/{canonical}/{run_id}"

    if proc.returncode != 0:
        raise Fail(
            "runtime.run_failed",
            f"{meta['display_name']} exited with code {proc.returncode}: {(err_trunc or out_trunc)[:400]}",
            backend=canonical,
            returncode=proc.returncode,
            log_path=rel_log,
        )

    artifacts: list[dict[str, Any]] = []
    app_dir = data_dir.parent
    for fpath in sorted(out_dir.rglob("*")):
        if fpath == log_path or fpath.name == "render_spec.json":
            continue
        if fpath.is_file() and not _is_symlink_or_junction(fpath):
            fsize, fsha = _stream_file_sha256(fpath)
            artifacts.append(
                {
                    "relative_path": fpath.relative_to(app_dir).as_posix(),
                    "bytes": fsize,
                    "sha256": fsha,
                }
            )
            if len(artifacts) >= 20:
                break

    store.bump_state(ctx.get("db_path"), "backend_run", f"{canonical}:{run_id}")
    return {
        "backend": canonical,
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
