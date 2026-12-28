"""Detached background installer worker spawned by backend_install.

Updates install_state.json atomically across clone -> venv -> pip -> verify ->
install.json phases and writes bounded logs to install.log.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import runtimes  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Rocko 3D Studio backend installer worker")
    parser.add_argument("--backend", required=True)
    parser.add_argument("--data-dir", required=True)
    parser.add_argument("--timeout", type=int, default=1800)
    parser.add_argument("--reuse-system-torch", action="store_true")
    args = parser.parse_args()

    try:
        runtimes.run_install_sync(
            args.backend,
            Path(args.data_dir),
            reuse_system_torch=bool(args.reuse_system_torch),
            timeout_seconds=int(args.timeout),
            pid=os.getpid(),
        )
        return 0
    except Exception as exc:
        sys.stderr.write(f"Installer failed: {exc}\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
