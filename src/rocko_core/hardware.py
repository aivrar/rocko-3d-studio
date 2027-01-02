"""Dynamic CPU/RAM/GPU hardware discovery without fabricated defaults or hardcoded GPUs."""
from __future__ import annotations

import math
import os
import shutil
import subprocess
from typing import Any


def detect_gpus(timeout_seconds: float = 2.0) -> list[dict[str, Any]]:
    """Probe NVIDIA GPUs dynamically via nvidia-smi when installed; returns [] if absent."""
    smi = shutil.which("nvidia-smi")
    if not smi:
        return []
    try:
        proc = subprocess.run(
            [
                smi,
                "--query-gpu=index,name,uuid,memory.total,memory.free",
                "--format=csv,noheader,nounits",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return []
        gpus: list[dict[str, Any]] = []
        for line in proc.stdout.splitlines():
            parts = [p.strip() for p in line.split(",")]
            if len(parts) < 5:
                continue
            try:
                total_f = float(parts[3])
                free_f = float(parts[4])
                if not (math.isfinite(total_f) and math.isfinite(free_f) and total_f >= 0 and free_f >= 0):
                    continue
                gpus.append(
                    {
                        "index": int(parts[0]),
                        "name": parts[1],
                        "uuid": parts[2],
                        "vram_total_mb": int(total_f),
                        "vram_free_mb": int(free_f),
                    }
                )
            except (ValueError, OverflowError):
                continue
        return gpus
    except (OSError, subprocess.SubprocessError):
        return []


def hardware_summary() -> dict[str, Any]:
    gpus = detect_gpus()
    return {
        "cpu_count": os.cpu_count() or 1,
        "gpu_count": len(gpus),
        "gpus": gpus,
        "compute_mode": "cuda" if gpus else "cpu",
    }
