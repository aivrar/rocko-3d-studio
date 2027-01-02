"""Guarded cross-platform process identity and liveness helpers.

Never calls os.kill(pid, 0) on Windows (os.name == 'nt'). Uses typed Win32
kernel32 handles with creation-time verification to detect PID reuse, and
POSIX /proc/<pid>/stat zombie detection on Linux.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
STILL_ACTIVE = 259
ERROR_ACCESS_DENIED = 5
MAX_PID = 0x7FFFFFFF


def _configure_kernel32_types(kernel32: Any) -> None:
    """Attach explicit ctypes argtypes/restype on real WinDLL functions without breaking test mocks."""
    try:
        import ctypes
        from ctypes import wintypes

        if hasattr(kernel32.OpenProcess, "argtypes"):
            kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            kernel32.OpenProcess.restype = wintypes.HANDLE
        if hasattr(kernel32.GetExitCodeProcess, "argtypes"):
            kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
            kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        if hasattr(kernel32.CloseHandle, "argtypes"):
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL
        if hasattr(kernel32, "GetProcessTimes") and hasattr(kernel32.GetProcessTimes, "argtypes"):
            kernel32.GetProcessTimes.argtypes = [
                wintypes.HANDLE,
                ctypes.POINTER(wintypes.FILETIME),
                ctypes.POINTER(wintypes.FILETIME),
                ctypes.POINTER(wintypes.FILETIME),
                ctypes.POINTER(wintypes.FILETIME),
            ]
            kernel32.GetProcessTimes.restype = wintypes.BOOL
    except Exception:
        pass


def _valid_pid(pid: Any) -> bool:
    return not isinstance(pid, bool) and isinstance(pid, int) and 0 < pid <= MAX_PID


def get_process_creation_time(pid: Any) -> int | None:
    """Return an OS-specific process creation timestamp for PID reuse defense."""
    if not _valid_pid(pid):
        return None
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            _configure_kernel32_types(kernel32)
            handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
            if not handle:
                return None
            try:
                created = wintypes.FILETIME()
                exited = wintypes.FILETIME()
                kernel_t = wintypes.FILETIME()
                user_t = wintypes.FILETIME()
                ok = kernel32.GetProcessTimes(
                    handle,
                    ctypes.byref(created),
                    ctypes.byref(exited),
                    ctypes.byref(kernel_t),
                    ctypes.byref(user_t),
                )
                if not ok:
                    return None
                return (int(created.dwHighDateTime) << 32) | int(created.dwLowDateTime)
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return None

    proc_stat = Path(f"/proc/{pid}/stat")
    if proc_stat.is_file():
        try:
            text = proc_stat.read_text(encoding="utf-8", errors="replace")
            rparen = text.rfind(")")
            if rparen != -1:
                fields = text[rparen + 2 :].split()
                if len(fields) > 19:
                    return int(fields[19])
        except (OSError, ValueError):
            pass
    return None


def is_pid_alive(pid: Any, *, expected_create_time: int | None = None) -> bool:
    """Check whether a process is alive safely on both Windows and POSIX.

    Never calls os.kill(pid, 0) on Windows. If expected_create_time is provided
    and does not match the running process, returns False (PID reuse guard).
    """
    if not _valid_pid(pid):
        return False

    if os.name == "nt":
        try:
            import ctypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            _configure_kernel32_types(kernel32)
            handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
            if not handle:
                return ctypes.get_last_error() == ERROR_ACCESS_DENIED
            try:
                exit_code = ctypes.c_ulong()
                ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
                if not (ok and exit_code.value == STILL_ACTIVE):
                    return False
                if expected_create_time is not None:
                    actual_ct = get_process_creation_time(pid)
                    if actual_ct is not None and actual_ct != expected_create_time:
                        return False
                return True
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return False

    proc_stat = Path(f"/proc/{pid}/stat")
    if proc_stat.is_file():
        try:
            text = proc_stat.read_text(encoding="utf-8", errors="replace")
            rparen = text.rfind(")")
            if rparen != -1:
                fields = text[rparen + 2 :].split()
                if fields and fields[0] == "Z":
                    return False
                if expected_create_time is not None and len(fields) > 19:
                    try:
                        if int(fields[19]) != expected_create_time:
                            return False
                    except ValueError:
                        pass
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
