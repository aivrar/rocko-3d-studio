# 3D Studio 0.7.0 Tool Guide

## Complete Tool Side-Effect Matrix (27 Tools)

Every tool is invoked via `src/main.py:invoke(tool, arguments, context)`. Responses are sanitized (ANSI/control stripped, NaN/Inf rejected) and bounded to `<= 35,000 B` in both ASCII-escaped and UTF-8 JSON encodings. Mutating tools strictly reject `read_only: true`, write durably via atomic sibling temps (`os.fsync` + `POSIX_FADV_DONTNEED` for `>= 4 MiB`), and advance `app_state.state_revision` without modifying host `state_json`, custom columns, or SQLite `journal_mode`.

| Tool | Permissions | Read-Only | Side Effects / Mutated State |
| --- | --- | --- | --- |
| `asset_list` | `data.read` | Yes | None (SQLite RO query, dual-byte-budget paginated). |
| `asset_save` | `data.read`, `data.write` | No | Writes `tri_assets` + increments `app_state.state_revision`. |
| `preflight` | `data.read` | Yes | None (verifies inbox SHA-256, runtime staging, and dynamic hardware probe). |
| `generate_3d` | `data.read`, `data.write`, `gpu.use` | No | Runs isolated GPU subprocess; durably publishes `model.glb` + preview buffers. |
| `mesh_preview` | `data.read` | Yes | None (streams base64 preview chunks). |
| `asset_export` | `data.read` | Yes | None (verifies `model.glb` SHA-256 integrity). |
| `runtime_status` | `data.read` | Yes | None (metadata check of `data/runtime/{venv,src,cache}`). |
| `backend_catalog` | `data.read` | Yes | None (`lstat`-only presence check for 18 3D backends). |
| `rig_plan` | `data.read` | Yes | None (verifies asset GLB and checks UniRig staging). |
| `procedural_3d_generate` | `data.read`, `data.write` | No (`stdlib`) / Yes (plan) | Durably writes `.obj`/`.gltf` and optional asset GLB + preview buffers. |
| `mesh_repair` | `data.read`, `data.write` | Yes (`inspect`) / No (`execute`) | `inspect`: read-only topology report. `execute`: welds, cleans, fixes winding/holes, writes verified revision. |
| `mesh_process` | `data.read`, `data.write` | No | Non-destructive mesh processing revision (weld, clean, winding, holes, normals/tangents, center/scale). |
| `uv_unwrap` | `data.read`, `data.write` | No | Deterministic box/chart/planar/cylindrical UV unwrap writing verified `TEXCOORD_0` into GLB/OBJ. |
| `texture_bake` | `data.read`, `data.write` | No | Pure-Python UV-space normal/AO/curvature/roughness/base_color PNG baker + glTF PBR binding. |
| `rig_execute` | `data.read`, `data.write` | No | Generates humanoid/quadruped/prop skeleton + normalized `JOINTS_0`/`WEIGHTS_0` GLB revision. |
| `animation_retarget` | `data.read`, `data.write` | No | Retargets preset or Mixamo/HY-Motion JSON clip onto rigged GLB and embeds glTF animations. |
| `lod_generate` | `data.read`, `data.write` | No | Generates strictly decreasing QEM LOD0/LOD1/LOD2 chain + verified GLB/OBJ exports + manifest. |
| `scene_export` | `data.read`, `data.write` | No | Exports multi-asset verified GLB/OBJ + Artifact Exchange v1 receipt + optional `rmm:` turntable. |
| `mesh_budget_analyze` | `data.read`, `workspace.read` | Yes | Pure-Python STL/OBJ/GLTF/GLB polygon budget and scene-graph instancing analyzer. |
| `splat_inspect` | `data.read` | Yes | Inspects PLY headers or packed 32-byte `.splat` metadata. |
| `ashen_render_plan` | `data.read` | Yes | Builds offline `rocko_renderer` render spec (legacy tool name preserved). |
| `rocko_render_execute` | `data.read`, `data.write` | No | Renders beauty/clay/wireframe/normal/depth PNGs and turntables via native MIT `rocko_renderer`. |
| `ashen_render_execute` | `data.read`, `data.write` | No | Backwards-compatible alias delegating to native MIT `rocko_renderer`. |
| `backend_install` | `data.read`, `data.write`, `network` | No | Immediate ready for native MIT engines; clones/builds isolated venv for optional GPU backends after license opt-in. |
| `backend_install_status` | `data.read` | Yes | Reads runtime status and sanitized bounded logs. |
| `backend_remove` | `data.read`, `data.write` | No | Safely removes idle managed GPU runtimes or leftover legacy shared dirs. |
| `backend_run` | `data.read`, `data.write`, `gpu.use` | No | Executes native MIT engines or installed GPU backends with bounded timeout & artifact capture. |

## Optional Pack Catalog (`rocko-packs.json`)

Base `rocko-3d-studio` runs 100% offline on CPU with zero required pip dependencies. Optional packs are cataloged in `rocko-packs.json` with explicit license badges, separate code/weight terms, regional notices, and dynamic VRAM tiers:

- **Pipeline & Geometry Packs:** `blender-bpy` (GPL-3.0), `trimesh` (MIT), `manifold3d` (Apache-2.0), `open3d` (MIT), `xatlas` (MIT), `meshoptimizer` (MIT).
- **GPU AI Pipelines:** `trellis2` (MIT), `triposr` (MIT), `unirig` (MIT), `hunyuan3d2` (Tencent Community; excludes EU/UK/KR), `hy_motion` (Tencent Community; excludes EU/UK/KR), `nerfstudio` (Apache-2.0).
