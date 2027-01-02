"""Dual-encoding stdout budgeting, ANSI/control/bidi stripping, and non-finite float rejection."""
from __future__ import annotations

import json
import math
import re
from typing import Any

DEFAULT_MAX_STDOUT_BYTES = 35_000
HARD_MAX_STDOUT_BYTES = 36_000
TARGET_STDOUT_BYTES = 34_000

_ANSI_OSC_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_ANSI_CSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_ANSI_SINGLE_RE = re.compile(r"\x1b[@-Z\\-_]")
_DISALLOWED_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u200e\u200f\u202a-\u202e\u2066-\u2069]")


def strip_control_text(text: str) -> str:
    """Strip ANSI escape codes, disallowed control chars, and Unicode bidi overrides."""
    if not text:
        return ""
    cleaned = _ANSI_OSC_RE.sub("", text)
    cleaned = _ANSI_CSI_RE.sub("", cleaned)
    cleaned = _ANSI_SINGLE_RE.sub("", cleaned)
    cleaned = cleaned.replace("\r\n", "\n").replace("\r", "\n")
    return _DISALLOWED_CTRL_RE.sub("", cleaned)


def sanitize_payload(value: Any, *, reject_nonfinite: bool = True) -> Any:
    """Recursively strip ANSI/control chars from strings and reject NaN/Inf floats."""
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            if reject_nonfinite:
                raise ValueError(f"Non-finite float value not allowed in JSON output: {value!r}")
            return 0.0
        return value
    if isinstance(value, str):
        return strip_control_text(value)
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            sk = strip_control_text(str(k))
            out[sk] = sanitize_payload(v, reject_nonfinite=reject_nonfinite)
        return out
    if isinstance(value, (list, tuple)):
        return [sanitize_payload(item, reject_nonfinite=reject_nonfinite) for item in value]
    return strip_control_text(str(value))


def measure_dual_json_bytes(obj: Any, *, include_newline: bool = True) -> tuple[int, int]:
    """Return (ascii_bytes, utf8_bytes) for worst-case JSON serialization (including CRLF margin)."""
    extra = 2 if include_newline else 0
    a_raw = json.dumps(obj, ensure_ascii=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    u_raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return len(a_raw) + extra, len(u_raw) + extra


def worst_case_json_bytes(obj: Any, *, include_newline: bool = True) -> int:
    a_len, u_len = measure_dual_json_bytes(obj, include_newline=include_newline)
    return max(a_len, u_len)


def truncate_string_dual_bytes(text: str, max_bytes: int, *, from_tail: bool = False) -> str:
    """Truncate a string so both ASCII-escaped and UTF-8 JSON encodings fit within max_bytes."""
    clean = strip_control_text(text)
    if max_bytes <= 0 or not clean:
        return ""
    if worst_case_json_bytes(clean, include_newline=False) <= max_bytes:
        return clean
    marker = "...[truncated]\n" if from_tail else "..."
    if worst_case_json_bytes(marker, include_newline=False) >= max_bytes:
        return ""
    lo, hi = 0, len(clean)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        cand = (marker + clean[-mid:]) if from_tail else (clean[:mid] + marker)
        if worst_case_json_bytes(cand, include_newline=False) <= max_bytes:
            lo = mid
        else:
            hi = mid - 1
    if lo == 0:
        return marker if from_tail else ""
    return (marker + clean[-lo:]) if from_tail else (clean[:lo] + marker)


def paginate_records(
    records: list[Any],
    *,
    max_bytes: int = TARGET_STDOUT_BYTES,
    overhead_bytes: int = 512,
) -> tuple[list[Any], bool]:
    """Return complete records that fit within max_bytes in both JSON encodings (checks first record too)."""
    budget_bytes = max(256, max_bytes - overhead_bytes)
    used = 0
    kept: list[Any] = []
    for item in records:
        item_bytes = worst_case_json_bytes(item, include_newline=False) + 1
        if used + item_bytes > budget_bytes:
            return kept, True
        kept.append(item)
        used += item_bytes
    return kept, False


def enforce_response_budget(
    payload: dict[str, Any],
    *,
    max_bytes: int = DEFAULT_MAX_STDOUT_BYTES,
) -> dict[str, Any]:
    """Sanitize payload, reject NaN/Inf, and ensure dual-encoding size <= max_bytes without silent data corruption."""
    clean = sanitize_payload(payload, reject_nonfinite=True)
    if worst_case_json_bytes(clean) <= max_bytes:
        return clean

    # Trim diagnostic text fields first (never corrupting structured geometry/bone/LOD arrays)
    for field_name, cap in (
        ("logs", 1200),
        ("stdout", 1200),
        ("stderr", 1200),
        ("log_tail", 1000),
    ):
        if isinstance(clean.get(field_name), str):
            clean[field_name] = truncate_string_dual_bytes(clean[field_name], cap, from_tail=True)
            if worst_case_json_bytes(clean) <= max_bytes:
                return clean

    if isinstance(clean.get("backends"), list):
        for b in clean["backends"]:
            if isinstance(b, dict):
                if isinstance(b.get("log_tail"), str):
                    b["log_tail"] = truncate_string_dual_bytes(b["log_tail"], 600, from_tail=True)
                if isinstance(b.get("error_message"), str):
                    b["error_message"] = truncate_string_dual_bytes(b["error_message"], 200)
        if worst_case_json_bytes(clean) <= max_bytes:
            return clean

    if isinstance(clean.get("error"), dict) and isinstance(clean["error"].get("message"), str):
        clean["error"]["message"] = truncate_string_dual_bytes(clean["error"]["message"], 2000)
        if worst_case_json_bytes(clean) <= max_bytes:
            return clean

    # Paginate asset_list cleanly while updating truncated=True
    if isinstance(clean.get("assets"), list) and len(clean["assets"]) > 0:
        kept, _ = paginate_records(clean["assets"], max_bytes=max_bytes, overhead_bytes=512)
        clean["assets"] = kept
        clean["truncated"] = True
        if worst_case_json_bytes(clean) <= max_bytes:
            return clean

    return {
        "ok": False,
        "error": {
            "code": "tri.response_too_large",
            "message": "Tool response exceeded safe stdout byte budget after sanitization.",
        },
    }
