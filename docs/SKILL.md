# 3D Studio 0.5.0 tool guide

## Complete Tool Side-Effect Matrix (20 Tools)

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
| `procedural_3d_generate` | `data.read`, `data.write` | No (`stdlib`) / Yes (`sand3d`, `img2threejs`) | For `stdlib`, writes `.obj`/`.gltf` into `data/procedural/`, optionally updates `data/assets/<id>/model.glb` + preview, and increments `app_state.state_revision`. Non-stdlib engines return offline plan only. | Rejects `read_only` for `stdlib`; optional `asset_id` must exist. |
| `mesh_repair` | `data.read` | Yes | None (reads OBJ/STL up to 8 MiB and returns topology diagnostics + repair plan). | Input must live under `data/inbox/` or `data/procedural/`. |
| `mesh_budget_analyze` | `data.read`, `workspace.read` | Yes | None (pure-Python read-only analyzer for ASCII/binary STL, OBJ, GLTF, and GLB headers/geometry). | Provide exactly one of `asset_id`, `relative_path`, or safe off-C: `path`; rejects `C:`, `/mnt/c`, `..`, symlinks. |
| `splat_inspect` | `data.read` | Yes | None (reads PLY header or packed 32-byte `.splat` byte size). | Input must live under `data/inbox/` or `data/procedural/`. |
| `ashen_render_plan` | `data.read` | Yes | None (builds deterministic offline `rocko_renderer` render spec; legacy tool name preserved). | Provide exactly one of `relative_path` or `shape`. |
| `rocko_render_execute` | `data.read`, `data.write` | No | Executes built-in MIT `rocko_renderer`; writes PNG (beauty/clay/wireframe/normal/depth + optional turntable sequence) into `data/renders/` and bumps `app_state.state_revision`. | Zero external install required; provide exactly one of `relative_path` or `shape`. |
| `ashen_render_execute` | `data.read`, `data.write` | No | Backwards-compatible alias delegating directly to built-in MIT `rocko_renderer` (returns `migrated_from: "ashen_core"`). | Zero external install required; never downloads third-party engines. |
| `backend_install` | `data.read`, `data.write`, `network` | No | Returns immediate ready status for built-in MIT engines (`rocko_renderer`, `rocko_viewport`); for optional GPU AI backends, clones repo and creates isolated venv under `data/runtime/<backend>`, bumping `app_state.state_revision`. | GPU backends require explicit `accept_license: true` (and regional eligibility for Tencent backends); serialized via install lock. |
| `backend_install_status` | `data.read` | Yes | None (reads `install.json`, `install_state.json`, and log tail; never creates `data/`). Legacy names (`ashen_core`, `raysynapse_viewer`) route cleanly with `migrated_from`. | Safe at any time. |
| `backend_remove` | `data.read`, `data.write` | No | Removes managed GPU backend runtime directory (or safely cleans up leftover legacy `_shared_runtimes/ashen_core` or `_shared_runtimes/raysynapse` dirs on disk) and bumps `app_state.state_revision`. | Refuses (`runtime.busy`) while install, `backend_run`, or `generate_3d` is active; refuses unmanaged dirs (`runtime.unmanaged`). |
| `backend_run` | `data.read`, `data.write`, `gpu.use` | No | Executes native MIT `rocko_renderer`, stages native MIT `rocko_viewport`, or invokes an installed GPU backend isolated venv CLI under `data/runs/<backend>/<run_id>/`, bumping `app_state.state_revision`. | Native engines run immediately; GPU backends require install + `gpu_lease_id`; rejects dangerous CLI flag overrides and external paths. |

## Built-in Native MIT 3D Engines (`rocko_renderer` & `rocko_viewport`)

Rocko 3D Studio `v0.5.0` ships two 100% MIT native engines ready immediately with zero external downloads:

| Engine | License | Capabilities | Location |
| --- | --- | --- | --- |
| `rocko_renderer` | MIT (Native Built-in) | Headless offscreen 3D renderer supporting `.obj`, `.glb`, `.gltf`, `.stl`, and procedural meshes with **beauty**, **clay**, **wireframe**, **normal**, and **depth** passes plus **turntable** frame sequences (`1..72` frames + optional FFmpeg MP4). Uses ModernGL when available and cleanly falls back to a deterministic perspective Z-buffered software rasterizer (NumPy/Pillow or 100% pure-stdlib zlib PNG). | Built-in (`src/rocko_renderer.py`) |
| `rocko_viewport` | MIT (Native Built-in) | Offline interactive WebGL2 Cook-Torrance GGX PBR + Studio Softbox IBL + Turntable Floor Grid + Contact AO + Wireframe/Normals/Shaded+Rim viewport with Canvas2D fallback. | Built-in (`ui/viewport3d.js`) |

Legacy callers passing `ashen_core`, `raysynapse_viewer`, or `raysynapse` to `backend_install_status`, `backend_install`, or `backend_run` are cleanly routed to `rocko_renderer` / `rocko_viewport` with an explicit `"migrated_from"` field. `backend_remove` remains able to clean up any previously installed legacy `_shared_runtimes/ashen_core` or `_shared_runtimes/raysynapse` directory on disk.

## Optional 1-Click GPU AI 3D Pipelines

All 6 optional AI 3D pipelines stay strictly off `C:` with `TMPDIR`, `PIP_CACHE_DIR`, and `XDG_CACHE_HOME` confined inside `data/runtime/.tmp/<backend>`:

| Backend | Repo | License & Notes | Runtime Location |
| --- | --- | --- | --- |
| `trellis2` | `microsoft/TRELLIS.2` | MIT. Installs into `data/runtime/src` and `data/runtime/venv` so `generate_3d` works once weights are staged in `data/runtime/cache/hf/hub`. | `data/runtime/trellis2` (+ `data/runtime/{src,venv,cache}`) |
| `triposr` | `VAST-AI-Research/TripoSR` | MIT. Low-VRAM single-image 3D reconstruction. | `data/runtime/triposr/{repo,venv}` |
| `unirig` | `VAST-AI-Research/UniRig` | MIT. Automatic skeleton & skinning weights. | `data/runtime/unirig/{repo,venv}` |
| `hunyuan3d2` | `Tencent-Hunyuan/Hunyuan3D-2` | Tencent Community License — **regional opt-in excluding EU, UK, and KR**. | `data/runtime/hunyuan3d2/{repo,venv}` |
| `hy_motion` | `Tencent-Hunyuan/HY-Motion-1.0` | Tencent Community License — **regional opt-in excluding EU, UK, and KR**. | `data/runtime/hy_motion/{repo,venv}` |
| `nerfstudio` | `nerfstudio-project/nerfstudio` | Apache-2.0. NeRF & Gaussian Splatting training studio. | `data/runtime/nerfstudio/{repo,venv}` |

## Live Native Offscreen Rendering (`rocko_render_execute`)

Call `rocko_render_execute` with either `relative_path` (an `.obj`, `.glb`, `.gltf`, or `.stl` under `data/inbox/`, `data/procedural/`, or `data/assets/<id>/model.glb`) OR `shape` (`cube`, `pyramid`, or `valkyrie_drone`):

```json
{
  "shape": "valkyrie_drone",
  "size": 2,
  "width": 1280,
  "height": 720,
  "pass_mode": "beauty",
  "turntable_frames": 1,
  "camera": {"position": [2.4, 1.5, 2.4], "target": [0, 0, 0], "fov_degrees": 42}
}
```

- `pass_mode` accepts `"beauty"`, `"clay"`, `"wireframe"`, `"normal"`, or `"depth"`.
- Set `turntable_frames` (`2..72`) to render an orbiting PNG turntable sequence (and optionally `turntable_video: true` to encode MP4 when `ffmpeg` is available).
- Reports `renderer_used`, `fallback_used`, `pass_mode`, `turntable_frames`, `frame_paths`, `relative_path`, `width`, `height`, `bytes`, `sha256`, and `logs`.

## Mesh LOD & Engine Budget Analyzer (`mesh_budget_analyze`)

Use `mesh_budget_analyze` (read-only, pure Python stdlib) to audit game-engine polygon budgets, AABB dimensions, normal/UV readiness, glTF scene-graph instancing, and topology hints for **ASCII STL**, **binary STL**, **OBJ**, **GLTF**, and **GLB** meshes:

- **Concrete Engine Budget Verdicts:** `mobile_web` (`<= 15,000` triangles), `desktop_webgpu` (`<= 80,000` triangles), `hero_prop` (`<= 200,000` triangles).
- **LOD Chain & Advice:** Returns `recommended_tier`, `lod_targets` (`LOD0`, `LOD1`, `LOD2`), and actionable `lod_advice`.

## Core Asset, Procedural, Rigging & Inspection Workflows

- **Image-to-3D (TRELLIS.2):** Call `asset_save` with an inbox image reference, then `preflight` and `runtime_status`. Request a GPU lease before `generate_3d`. Use `asset_list` to recover IDs and revisions, `mesh_preview` to stream positions/indices/materials, and `asset_export` to verify the GLB.
- **Procedural 3D:** Call `procedural_3d_generate` with `{"shape":"valkyrie_drone","size":2,"format":"obj"}` (or `cube`/`pyramid`, `gltf`, optional `asset_id` to attach a PBR GLB + preview mesh).
- **Mesh Inspection & Repair:** Call `mesh_repair` on OBJ or ASCII/binary STL (up to 8 MiB / 100,000 triangles) to verify watertightness, winding consistency, degenerate faces, bounds, and conversion plan.
- **Rigging Plan:** Call `rig_plan` with `asset_id`, optional `skeleton` (`humanoid`, `quadruped`, `generic`), and `max_bones` (1–256).
- **Gaussian Splats:** Call `splat_inspect` on `.ply` or packed 32-byte `.splat` files.
- **Catalog:** Call `backend_catalog` with `{}` to inspect metadata-only presence for all 18 3D ecosystem backends (never opens files or launches processes).
