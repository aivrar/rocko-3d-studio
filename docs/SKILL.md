# 3D Studio 0.4.5 tool guide

## Complete Tool Side-Effect Matrix (19 Tools)

Every tool is invoked via `src/main.py:invoke(tool, arguments, context)`. Always verify whether a session is marked `read_only: true` before attempting any state-mutating, filesystem-writing, network, or GPU-leased tool.

| Tool | Permissions | Read-Only | Side Effects / Mutated State | Preconditions & Concurrency |
| --- | --- | --- | --- | --- |
| `asset_list` | `data.read` | Yes | None (SQLite RO query). | Safe at any time; returns `revision` and generation params. |
| `asset_save` | `data.read`, `data.write` | No | Writes `tri_assets` + increments `app_state.state_revision` in SQLite. | Pass `expected_revision` when updating existing `asset_id` (`tri.revision_conflict` on mismatch). |
| `preflight` | `data.read` | Yes | None (checks inbox CAS image SHA-256 and runtime presence). | Requires existing `asset_id`. |
| `generate_3d` | `data.read`, `data.write`, `gpu.use` | No | Runs isolated GPU subprocess; atomically writes `data/assets/<id>/{model.glb,positions.f32,indices.u32,meta.json}` and updates SQLite status. | Requires `gpu_lease_id` in context, verified inbox image, and ready TRELLIS.2 runtime. |
| `mesh_preview` | `data.read` | Yes | None (streams base64 chunks of `positions.f32`, `indices.u32`, `materials.u8`). | Asset must have generated preview buffers. |
| `asset_export` | `data.read` | Yes | None (hashes `data/assets/<id>/model.glb` and verifies against recorded `output_sha`). | Asset must be generated (`tri.integrity` if modified). |
| `runtime_status` | `data.read` | Yes | None (metadata check of `data/runtime/{venv,src,cache}`). | Safe at any time. |
| `backend_catalog` | `data.read` | Yes | None (`lstat`-only presence check for all 18 3D backends; never opens files or launches processes). | Safe at any time. |
| `rig_plan` | `data.read` | Yes | None (verifies asset GLB via `asset_export` and checks UniRig staging). | Asset must have verified generated GLB. |
| `procedural_3d_generate` | `data.read`, `data.write` | No (`stdlib`) / Yes (`sand3d`, `img2threejs`) | For `stdlib`, writes `.obj`/`.gltf` into `data/procedural/` and optionally updates `data/assets/<id>/model.glb` + preview + SQLite status. Non-stdlib engines return offline plan only. | Rejects `read_only` for `stdlib`; optional `asset_id` must exist. |
| `mesh_repair` | `data.read` | Yes | None (reads OBJ/STL up to 8 MiB and returns topology diagnostics + repair plan). | Input must live under `data/inbox/` or `data/procedural/`. |
| `mesh_budget_analyze` | `data.read`, `workspace.read` | Yes | None (pure-Python read-only analyzer for ASCII/binary STL, OBJ, GLTF, and GLB headers/geometry). | Provide exactly one of `asset_id`, `relative_path`, or safe off-C: `path`; rejects `C:`, `/mnt/c`, `..`, symlinks. |
| `splat_inspect` | `data.read` | Yes | None (reads PLY header or packed 32-byte `.splat` byte size). | Input must live under `data/inbox/` or `data/procedural/`. |
| `ashen_render_plan` | `data.read` | Yes | None (builds deterministic offline Ashen Core render spec; never opens mesh files or runs processes). | Provide exactly one of `relative_path` or `shape`. |
| `ashen_render_execute` | `data.read`, `data.write` | No | Executes installed `ashen_core` venv renderer; writes shaded PNG into `data/renders/`. | Requires installed `ashen_core` (`backend_install`); provide exactly one of `relative_path` or `shape`. |
| `backend_install` | `data.read`, `data.write`, `network` | No | Clones/downloads upstream repo or viewer, creates isolated venv/files under shared `_shared_runtimes/` or `data/runtime/<backend>`, writes atomic `install.json` and `install_state.json`. | Requires explicit `accept_license: true` (and regional eligibility for Tencent backends); serialized via install lock. |
| `backend_install_status` | `data.read` | Yes | None (reads `install.json`, `install_state.json`, and log tail; never creates `data/`). | Safe at any time. |
| `backend_remove` | `data.read`, `data.write` | No | Removes managed runtime directory for the selected backend. | Refuses (`runtime.busy`) while install, `backend_run`, or `generate_3d` is active; refuses unmanaged `trellis2` dirs (`runtime.unmanaged`). |
| `backend_run` | `data.read`, `data.write`, `gpu.use` | No | Executes installed backend CLI or stages RaySynapse WebGPU viewer under `data/runs/<backend>/<run_id>/` with bounded logs/artifacts. | Requires installed backend; GPU backends require `gpu_lease_id`; rejects dangerous CLI flag overrides and external paths. |

## Mesh LOD & Engine Budget Analyzer (`mesh_budget_analyze`)

Use `mesh_budget_analyze` (read-only, pure Python stdlib) to audit game-engine polygon budgets, AABB dimensions, normal/UV readiness, and topology hints for **ASCII STL**, **binary STL**, **OBJ**, **GLTF**, and **GLB** meshes:

```json
{
  "asset_id": "0123456789abcdef0123456789abcdef"
}
```

Or pass an app/workspace `relative_path` (e.g. `data/procedural/mesh.obj`, `data/inbox/prop.stl`) or a safe local off-C: `path` (e.g. `E:/assets/hero.glb`).

- **Geometry & Bounds:** Returns `vertex_count`, `triangle_count`, `normal_count`, `uv_count`, `has_normals`, `has_uvs`, `mesh_count`, `material_count`, `bounds_min`, `bounds_max`, `extents`, and `diagonal`.
- **Topology Hints:** Welds coincident vertices to detect `degenerate_faces`, `boundary_edges`, `nonmanifold_edges`, and `watertight` status (runs full scan for STL, OBJ, GLB, and embedded glTF up to 250,000 triangles; safely falls back to header-only mode for external `.bin` glTF files without following arbitrary URIs).
- **Concrete Engine Budget Verdicts:**
  - `mobile_web` (`<= 15,000` triangles)
  - `desktop_webgpu` (`<= 80,000` triangles)
  - `hero_prop` (`<= 200,000` triangles)
- **LOD Chain & Advice:** Returns `recommended_tier`, `lod_targets` (`LOD0`, `LOD1`, `LOD2`), and actionable `lod_advice` with exact decimation percentages and normal/UV/manifold remediation steps.

## 1-Click 3D Backends & Live Execution

Rocko 3D Studio `v0.4.5` supports **1-click installation, live install progress, safe removal, and live execution** for 8 opt-in 3D backends — with all caches, `PIP_CACHE_DIR`, and `TMPDIR` strictly confined inside portable runtime `.tmp` directories (never C: or `/mnt/c`).

| Backend | Repo | License & Notes | Runtime Location |
| --- | --- | --- | --- |
| `ashen_core` | `nkieswetter/ashen-engine` | Apache-2.0 code + CC-BY-4.0 sample art (Copyright 2026 Nick — preserves `Ashen Core/NOTICE`, `LICENSE.txt`, `CC-BY-4.0.txt`). | Portable shared runtime: `$ROCKO_SHARED_RUNTIMES_DIR/ashen_core` or `<apps_root>/_shared_runtimes/ashen_core` (shared with Rocko Motion Studio!) |
| `raysynapse_viewer` | `georgevibing/raysynapse` | MIT (preserves `LICENSE`, `NOTICES.md`, `licenses/`). ~2.4 MB prebuilt WebGPU GLB/glTF model viewer with 4 quality presets & studio lighting (SHA-256 verified against `SHA256SUMS.txt`). | Portable shared runtime: `<apps_root>/_shared_runtimes/raysynapse/viewer` (sits cleanly beside Game Studio's `raysynapse/sdk`) |
| `trellis2` | `microsoft/TRELLIS.2` | MIT. Installs into `data/runtime/src` and `data/runtime/venv` so `generate_3d` works immediately once weights are in `data/runtime/cache/hf/hub`. | `data/runtime/trellis2` (+ `data/runtime/{src,venv,cache}`) |
| `triposr` | `VAST-AI-Research/TripoSR` | MIT. Low-VRAM single-image 3D reconstruction. | `data/runtime/triposr/{repo,venv}` |
| `unirig` | `VAST-AI-Research/UniRig` | MIT. Automatic skeleton & skinning weights. | `data/runtime/unirig/{repo,venv}` |
| `hunyuan3d2` | `Tencent-Hunyuan/Hunyuan3D-2` | Tencent Community License — **regional opt-in excluding EU, UK, and KR**. | `data/runtime/hunyuan3d2/{repo,venv}` |
| `hy_motion` | `Tencent-Hunyuan/HY-Motion-1.0` | Tencent Community License — **regional opt-in excluding EU, UK, and KR**. | `data/runtime/hy_motion/{repo,venv}` |
| `nerfstudio` | `nerfstudio-project/nerfstudio` | Apache-2.0. NeRF & Gaussian Splatting training studio. | `data/runtime/nerfstudio/{repo,venv}` |

### Backend lifecycle tools

- **`backend_install`**: Call with `{"backend": "ashen_core", "accept_license": true}` (or any of the 6 GPU backends, optionally `"reuse_system_torch": true` to create the venv with `--system-site-packages`).
  - Calling with `accept_license: false` (or omitting it) returns `runtime.license_required` with exact license text, URL, and regional eligibility notes (including EU/UK/KR exclusions for `hunyuan3d2` and `hy_motion`).
  - For `ashen_core`, clones into `SHARED_RUNTIMES/ashen_core/src`, installs `moderngl`, `glcontext`, `pillow`, `numpy`, `trimesh`, wires `ashen_core_rocko.pth` pointing to `Ashen Core/src` (working cleanly across Python 3.12–3.14), verifies imports, and writes atomic `install.json` (recognized by both 3D Studio and Motion Studio).
  - For GPU backends, spawns a detached background installer process tracking live phases in `data/runtime/<backend>/install_state.json` and `install.log`, writing atomic `install.json` on completion.
- **`backend_install_status`**: Read-only check returning `state` (`not_installed`, `installing`, `ready`, `failed`), `phase`, `pid`, `installed_path`, and `log_tail` for a single backend or all 8 when `backend` is omitted.
- **`backend_remove`**: Safely removes a managed runtime directory. Refuses (`runtime.busy`) if an install process, `backend_run` process, or `generate_3d` GPU job is active.
- **`backend_run`**: Invokes an installed backend's isolated venv CLI/entrypoint cleanly with bounded `timeout_seconds`, optional `input_path`, `prompt`, and `args`, capturing stdout, stderr, `data/runs/<backend>/<run_id>/run.log`, and output artifact receipts. For `raysynapse_viewer`, stages the WebGPU viewer + your `.glb` asset (or procedural hero drone GLB) + zero-Node `serve.py` loopback launcher.

## Live Ashen Core Offscreen Rendering (`ashen_render_execute`)

After installing `ashen_core`, call `ashen_render_execute` with either `relative_path` (an `.obj`, `.glb`, or `.stl` under `data/inbox/`, `data/procedural/`, or `data/assets/<id>/model.glb`) OR `shape` (`cube`, `pyramid`, or `valkyrie_drone`):

```json
{
  "shape": "valkyrie_drone",
  "size": 2,
  "width": 1280,
  "height": 720,
  "samples": 1,
  "camera": {"position": [2.4, 1.5, 2.4], "target": [0, 0, 0], "fov_degrees": 42}
}
```

- Renders a real shaded 3D PNG into `data/renders/` using `ashen_core` + `moderngl` offscreen EGL/headless context (with automatic clean Z-buffered/Pillow shaded fallback ONLY if headless GL driver fails, clearly reporting `renderer_used`, `fallback_used`, exact PNG path, dimensions, byte size, SHA-256, and logs).
- `ashen_render_plan` remains available as a read-only offline planner without executing the renderer.

## Core Asset, Procedural, Rigging & Inspection Workflows

- **Image-to-3D (TRELLIS.2):** Call `asset_save` with an inbox image reference, then `preflight` and `runtime_status`. Request a GPU lease before `generate_3d`. Use `asset_list` to recover IDs and revisions, `mesh_preview` to stream positions/indices/materials, and `asset_export` to verify the GLB.
- **Procedural 3D:** Call `procedural_3d_generate` with `{"shape":"valkyrie_drone","size":2,"format":"obj"}` (or `cube`/`pyramid`, `gltf`, optional `asset_id` to attach a PBR GLB + preview mesh). Selecting `sand3d` or `img2threejs` returns an offline plan.
- **Mesh Inspection, Budget & Repair:** Call `mesh_budget_analyze` on STL/OBJ/GLTF/GLB or a saved `asset_id` for game-engine triangle budgets and LOD targets; call `mesh_repair` on OBJ or ASCII/binary STL (up to 8 MiB / 100,000 triangles) to verify watertightness, winding consistency, degenerate faces, bounds, and conversion plan.
- **Rigging Plan:** Call `rig_plan` with `asset_id`, optional `skeleton` (`humanoid`, `quadruped`, `generic`), and `max_bones` (1–256).
- **Gaussian Splats:** Call `splat_inspect` on `.ply` or packed 32-byte `.splat` files.
- **Catalog:** Call `backend_catalog` with `{}` to inspect metadata-only presence for all 18 3D ecosystem backends (never opens files or launches processes).
