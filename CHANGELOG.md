# Changelog

All notable releases of **Rocko 3D Studio** are documented here.

## `v0.5.0`

- **100% Native MIT 3D Engines (`rocko_renderer` & `rocko_viewport`):** Replaces external third-party indie renderer/viewer installs with two built-in MIT engines ready immediately with zero external downloads:
  - `rocko_renderer` (`src/rocko_renderer.py`, with a thin compatibility shim in `src/ashen_renderer.py`): headless offscreen 3D renderer supporting `.obj`, `.glb`, `.gltf`, `.stl`, and procedural meshes with **beauty**, **clay**, **wireframe**, **normal**, and **depth** passes plus **turntable** frame sequences (`1..72` frames + optional FFmpeg MP4), attempting ModernGL when available and cleanly falling back to a deterministic Z-buffered software rasterizer (NumPy/Pillow or 100% pure-stdlib zlib PNG).
  - `rocko_viewport`: native offline WebGL2 Cook-Torrance GGX PBR + Studio Softbox IBL + Turntable Floor Grid + Canvas2D fallback backed directly by `ui/viewport3d.js`.
  - Preserves full backwards compatibility: legacy `ashen_core`, `raysynapse_viewer`, and `raysynapse` requests to `backend_install_status`, `backend_install`, `backend_run`, and `ashen_render_execute` route cleanly to `rocko_renderer` / `rocko_viewport` with an explicit `"migrated_from"` field (never downloading removed third-party repos), while `backend_remove` remains able to safely clean up any leftover legacy `_shared_runtimes/ashen_core` or `_shared_runtimes/raysynapse` directory on disk.
  - Retains all 6 optional 1-click GPU AI 3D pipelines (`trellis2`, `triposr`, `unirig`, `hunyuan3d2`, `hy_motion`, `nerfstudio`) strictly off `C:`.
- **Zero Base Pip Dependencies:** Removes unused `PyYAML==6.0.3` from `rocko-app.json` (`python.requirements = []`).
- **Windows Process Liveness Safety (`_is_pid_alive`):** Uses `ctypes.WinDLL("kernel32", use_last_error=True).OpenProcess(0x1000, ...)` + `GetExitCodeProcess` (`STILL_ACTIVE == 259`) + `ERROR_ACCESS_DENIED (5) -> True` on Windows; strictly keeps `os.kill(pid, 0)` POSIX-only.
- **Live Canvas Auto-Sync & Hardening:** Advances `app_state.state_revision` across all mutating/render/backend tools (`store.bump_state`), reloads updated asset revisions seamlessly in `ui/app.js` without F5 refresh while preserving unsaved inspector edits, adds stale `.tmp` pruning (`> 24h`) and `POSIX_FADV_DONTNEED` page-cache eviction, and adds `tests/ui.test.mjs` Node UI & CSP contract suite.

## `v0.4.5`

- **glTF 2.0 Scene-Graph Instancing & World Transforms (`mesh_budget_analyze`):** Recursively traverses the active glTF scene's `nodes` composing parent→child `matrix` and TRS (`translation`/`rotation`/`scale`) transforms, accumulating instanced triangle counts and transformed world bounding extents per instance while computing manifold/watertight topology per unique mesh (falling back cleanly to raw `meshes` when `scenes`/`nodes` are absent).
- **Strict CSP Meta Policy & Automated GitHub CI:** Adds explicit strict CSP `<meta>` header to `ui/index.html` and Linux Python 3.13 & 3.14 `pytest` CI workflow.

## `v0.4.4`

- **Mesh LOD & Engine Budget Analyzer (`mesh_budget_analyze`, 19 agent tools total):** Pure-Python stdlib read-only analyzer supporting ASCII/binary STL, OBJ, GLTF, and GLB files (from a saved `asset_id`, app/workspace `relative_path`, or safe off-C: `path`), reporting vertex/triangle/normal/UV counts, AABB extents & diagonal, degenerate-face and non-manifold edge hints, concrete game-engine polygon budget verdicts (`mobile_web <= 15k`, `desktop_webgpu <= 80k`, `hero_prop <= 200k`), and actionable LOD0/LOD1/LOD2 decimation guidance.
- **Strict-CSP Mesh Budget UI Readout:** Adds a live **Mesh LOD & Engine Budget** readout with tabular numbers in `ui/` and moves all styling into `ui/shell.css` for zero inline JS/CSS under strict CSP.

## `v0.4.3`

- **Security & Reliability Fixes:** Disables `argparse` prefix abbreviation (`allow_abbrev=False`) in `trellis_job.py` and blocks reserved-flag prefixes and `data/` path overrides in `_validate_cli_args`, fixes `generate_3d` GPU lease `CUDA_VISIBLE_DEVICES` routing priority, removes `--no-deps` from `pyproject.toml`/`setup.py` GPU backend installs so non-torch dependencies install cleanly with `--system-site-packages`, serializes sync `backend_install` and `backend_remove` under `_install_spawn_lock` with managed-marker protection before removing `trellis2` `src`/`venv`, and preserves unsaved inspector edits across UI `onState` refreshes.

## `v0.4.2`

- **Security & Reliability Hardening:** Locks down `backend_run` CLI argument validation against flag overrides (`--src`, `--out`, `--output-dir`, `--python`, repeated flags, and external absolute paths), enforces GPU leases (`gpu_lease_id`) and offline HF execution (`HF_HUB_OFFLINE=1`), eliminates background installer spawn TOCTOU & state clobbering, uses per-run locks & streaming SHA-256 hashing, preserves failed `force=True` reinstall diagnostics, adds symlink guards across file I/O, enables SQLite WAL + `busy_timeout=30000`, hardens viewport mesh index bounds checking, and preserves `ready` asset status on rename.

## `v0.4.1`

- **1-Click RaySynapse WebGPU Model Viewer (`raysynapse_viewer`, MIT):** Downloads the prebuilt ~2.4 MB `raysynapse-*-web.zip` from [`georgevibing/raysynapse`](https://github.com/georgevibing/raysynapse) (SHA-256 verified against upstream `SHA256SUMS.txt`) into shared `_shared_runtimes/raysynapse/viewer/`, right beside Game Studio's `_shared_runtimes/raysynapse/sdk/` with zero overlap or duplication. Click **Stage in RaySynapse Viewer** (or call `backend_run(backend="raysynapse_viewer")`) to stage your GLB asset alongside a zero-Node `serve.py` loopback launcher for real-time WebGPU studio PBR inspection.

## `v0.4.0`

- **Real 1-Click Backend Install & Live Execution (8 Backends):** Adds `backend_install`, `backend_install_status`, `backend_remove`, `backend_run`, and `ashen_render_execute` (18 agent tools total) plus a live **"3D Backends & 1-Click Install"** UI panel with license confirmation, regional notices, live install log streaming, **Render with Ashen Core**, and **Stage in RaySynapse Viewer** buttons.
- **Portable Shared `ashen_core` Runtime:** Installs `nkieswetter/ashen-engine` (`Apache-2.0` code + `CC-BY-4.0` sample art, preserving `Ashen Core/NOTICE` and license files) into `$ROCKO_SHARED_RUNTIMES_DIR/ashen_core` (default `<apps_root>/_shared_runtimes/ashen_core`) so **Rocko 3D Studio** and **Rocko Motion Studio** automatically share one installation.
- **Real Offscreen 3D Shaded Renders (`ashen_render_execute`):** Loads `.obj`/`.glb`/`.stl` or procedural meshes (`cube`, `pyramid`, `valkyrie_drone`), renders a real shaded 3D PNG into `data/renders/` via `ashen_core` + `moderngl` offscreen EGL/headless context (with clean Z-buffered/Pillow shaded fallback only if headless GL fails, reporting exact `renderer_used`, dimensions, SHA-256, and logs).
- **1-Click GPU 3D Backends:** Bounded background installers with `--system-site-packages` PyTorch reuse and isolated `.tmp` caches (never C: or `/mnt/c`) for **TRELLIS.2** (installs directly into `data/runtime/{src,venv}` for immediate `generate_3d` readiness), **TripoSR**, **UniRig**, **Hunyuan3D-2** *(Tencent Community regional opt-in; excludes EU/UK/KR)*, **HY-Motion 1.0** *(Tencent Community regional opt-in; excludes EU/UK/KR)*, and **NeRFStudio**.
