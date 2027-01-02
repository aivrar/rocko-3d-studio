"""Optional pack catalog reader (metadata-only; never imports heavyweight dependencies)."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any

from . import safe_fs


def load_packs_catalog(app_root: Path) -> dict[str, Any]:
    """Read rocko-packs.json cleanly without importing optional pack code."""
    try:
        catalog_path = safe_fs.validate_safe_path(app_root / "rocko-packs.json")
    except (ValueError, safe_fs.UnsafePathError):
        return {"schema_version": 1, "suite_id": "rocko-3d-suite", "host_app_id": "rocko-3d-studio", "packs": []}
    if not catalog_path.is_file():
        return {"schema_version": 1, "suite_id": "rocko-3d-suite", "host_app_id": "rocko-3d-studio", "packs": []}
    try:
        doc = json.loads(catalog_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"schema_version": 1, "suite_id": "rocko-3d-suite", "host_app_id": "rocko-3d-studio", "packs": []}
    return doc if isinstance(doc, dict) else {"schema_version": 1, "packs": []}


def probe_optional_pack_available(pack_id: str, data_dir: Path) -> bool:
    """Check whether an optional pack is staged under validated data/runtime/<pack_id> or via find_spec."""
    try:
        safe_data = safe_fs.validate_safe_path(data_dir)
        rt_folder = safe_fs.assert_within_root(safe_data / "runtime" / pack_id, safe_data)
        if rt_folder.is_dir():
            for marker in ("install.json", "entrypoint"):
                mp = safe_fs.assert_within_root(rt_folder / marker, rt_folder)
                if mp.is_file() and mp.stat().st_size > 0:
                    return True
    except (OSError, ValueError, safe_fs.UnsafePathError):
        pass
    module_map = {
        "trimesh": "trimesh",
        "manifold3d": "manifold3d",
        "open3d": "open3d",
        "xatlas": "xatlas",
        "meshoptimizer": "meshoptimizer",
        "blender-bpy": "bpy",
    }
    mod_name = module_map.get(pack_id)
    if mod_name:
        try:
            return importlib.util.find_spec(mod_name) is not None
        except (ImportError, ValueError):
            return False
    return False
