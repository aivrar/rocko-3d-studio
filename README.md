<div align="center">
  <a href="https://agentrocko.com/">
    <img src="docs/assets/hero.png" alt="Rocko 3D Studio — Official Agent Rocko App" width="100%" />
  </a>

  <h1>Rocko 3D Studio</h1>

  <p><strong>Local Image-to-3D GLB & PBR mesh studio for Agent Rocko wrapping microsoft/TRELLIS.2 with interactive Canvas 3D orbit preview.</strong></p>

  <p>
    <a href="https://github.com/aivrar/rocko-3d-studio/releases/latest"><img src="https://img.shields.io/github/v/release/aivrar/rocko-3d-studio?style=flat-square&color=3159ff" alt="Latest Release" /></a>
    <a href="https://github.com/aivrar/AgentRocko"><img src="https://img.shields.io/badge/Agent%20Rocko-App%20v1.5-3159ff?style=flat-square" alt="Agent Rocko App" /></a>
    <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-22c55e?style=flat-square" alt="MIT License" /></a>
    <a href="https://github.com/aivrar/rocko-3d-studio/wiki"><img src="https://img.shields.io/badge/docs-Wiki-0ea5e9?style=flat-square" alt="App Wiki" /></a>
  </p>

  <p>
    <a href="https://github.com/aivrar/AgentRocko"><strong>Agent Rocko Hub</strong></a> ·
    <a href="https://agentrocko.com/"><strong>Website</strong></a> ·
    <a href="https://agentrocko.com/manual/"><strong>User Manual</strong></a> ·
    <a href="https://github.com/aivrar/rocko-3d-studio/wiki"><strong>App Wiki</strong></a> ·
    <a href="https://github.com/aivrar/rocko-3d-studio/releases"><strong>Releases (<code>v0.4.5</code>)</strong></a> ·
    <a href="https://agentrocko.com/projects/#rocko-apps"><strong>All 12 Rocko Apps</strong></a>
  </p>
</div>

---

## What's New in `v0.4.5`

- **glTF 2.0 Scene-Graph Instancing & World Transforms (`mesh_budget_analyze`):** Recursively traverses the active glTF scene's `nodes` composing parent→child `matrix` and TRS (`translation`/`rotation`/`scale`) transforms, accumulating instanced triangle counts and transformed world bounding extents per instance while computing manifold/watertight topology per unique mesh (falling back cleanly to raw `meshes` when `scenes`/`nodes` are absent).
- **Strict CSP Meta Policy & Automated GitHub CI:** Adds explicit strict CSP `<meta>` header to `ui/index.html` and Linux Python 3.13 & 3.14 `pytest` CI workflow.

## What's New in `v0.4.4`

- **Mesh LOD & Engine Budget Analyzer (`mesh_budget_analyze`, 19 agent tools total):** Pure-Python stdlib read-only analyzer supporting ASCII/binary STL, OBJ, GLTF, and GLB files (from a saved `asset_id`, app/workspace `relative_path`, or safe off-C: `path`), reporting vertex/triangle/normal/UV counts, AABB extents & diagonal, degenerate-face and non-manifold edge hints, concrete game-engine polygon budget verdicts (`mobile_web <= 15k`, `desktop_webgpu <= 80k`, `hero_prop <= 200k`), and actionable LOD0/LOD1/LOD2 decimation guidance.
- **Strict-CSP Mesh Budget UI Readout:** Adds a live **Mesh LOD & Engine Budget** readout with tabular numbers in `ui/` and moves all styling into `ui/shell.css` for zero inline JS/CSS under strict CSP.

## What's New in `v0.4.3`

- **Security & Reliability Fixes:** Disables `argparse` prefix abbreviation (`allow_abbrev=False`) in `trellis_job.py` and blocks reserved-flag prefixes and `data/` path overrides in `_validate_cli_args`, fixes `generate_3d` GPU lease `CUDA_VISIBLE_DEVICES` routing priority, removes `--no-deps` from `pyproject.toml`/`setup.py` GPU backend installs so non-torch dependencies install cleanly with `--system-site-packages`, serializes sync `backend_install` and `backend_remove` under `_install_spawn_lock` with managed-marker protection before removing `trellis2` `src`/`venv`, and preserves unsaved inspector edits across UI `onState` refreshes.

## What's New in `v0.4.2`

- **Security & Reliability Hardening:** Locks down `backend_run` CLI argument validation against flag overrides (`--src`, `--out`, `--output-dir`, `--python`, repeated flags, and external absolute paths), enforces GPU leases (`gpu_lease_id`) and offline HF execution (`HF_HUB_OFFLINE=1`), eliminates background installer spawn TOCTOU & state clobbering, uses per-run locks & streaming SHA-256 hashing, preserves failed `force=True` reinstall diagnostics, adds symlink guards across file I/O, enables SQLite WAL + `busy_timeout=30000`, hardens viewport mesh index bounds checking, and preserves `ready` asset status on rename.

## What's New in `v0.4.1`

- **1-Click RaySynapse WebGPU Model Viewer (`raysynapse_viewer`, MIT):** Downloads the prebuilt ~2.4 MB `raysynapse-*-web.zip` from [`georgevibing/raysynapse`](https://github.com/georgevibing/raysynapse) (SHA-256 verified against upstream `SHA256SUMS.txt`) into shared `_shared_runtimes/raysynapse/viewer/`, right beside Game Studio's `_shared_runtimes/raysynapse/sdk/` with zero overlap or duplication. Click **Stage in RaySynapse Viewer** (or call `backend_run(backend="raysynapse_viewer")`) to stage your GLB asset alongside a zero-Node `serve.py` loopback launcher for real-time WebGPU studio PBR inspection.

## What's New in `v0.4.0`

- **Real 1-Click Backend Install & Live Execution (8 Backends in `v0.4.1`):** Adds `backend_install`, `backend_install_status`, `backend_remove`, `backend_run`, and `ashen_render_execute` (18 agent tools total) plus a live **"3D Backends & 1-Click Install"** UI panel with license confirmation, regional notices, live install log streaming, **Render with Ashen Core**, and **Stage in RaySynapse Viewer** buttons.
- **Portable Shared `ashen_core` Runtime:** Installs `nkieswetter/ashen-engine` (`Apache-2.0` code + `CC-BY-4.0` sample art, preserving `Ashen Core/NOTICE` and license files) into `$ROCKO_SHARED_RUNTIMES_DIR/ashen_core` (default `<apps_root>/_shared_runtimes/ashen_core`) so **Rocko 3D Studio** and **Rocko Motion Studio** automatically share one installation!
- **Real Offscreen 3D Shaded Renders (`ashen_render_execute`):** Loads `.obj`/`.glb`/`.stl` or procedural meshes (`cube`, `pyramid`, `valkyrie_drone`), renders a real shaded 3D PNG into `data/renders/` via `ashen_core` + `moderngl` offscreen EGL/headless context (with clean Z-buffered/Pillow shaded fallback only if headless GL fails, reporting exact `renderer_used`, dimensions, SHA-256, and logs).
- **1-Click GPU 3D Backends:** Bounded background installers with `--system-site-packages` PyTorch reuse and isolated `.tmp` caches (never C: or `/mnt/c`) for **TRELLIS.2** (installs directly into `data/runtime/{src,venv}` for immediate `generate_3d` readiness), **TripoSR**, **UniRig**, **Hunyuan3D-2** *(Tencent Community regional opt-in; excludes EU/UK/KR)*, **HY-Motion 1.0** *(Tencent Community regional opt-in; excludes EU/UK/KR)*, and **NeRFStudio**.

## What It Does

**Rocko 3D Studio** (`v0.4.5`) brings local 3D generation, procedural PBR modeling, offscreen Ashen Core rendering, RaySynapse WebGPU model inspection, Mesh LOD & Engine Budget analysis, and 1-click isolated GPU 3D backends into Agent Rocko. [Agent Rocko](https://github.com/aivrar/AgentRocko) · [TRELLIS.2](https://github.com/microsoft/TRELLIS.2) · [Ashen Engine](https://github.com/nkieswetter/ashen-engine)

- **Image to Textured 3D (`GLB` + PBR):** Turn reference images into textured 3D meshes with SHA-256 verified artifact handoff.
- **Interactive 3D Canvas Preview:** Inspect and drag-to-orbit generated meshes directly inside Agent Rocko's Canvas pane.
- **Opt-in GPU Runtime:** CUDA, PyTorch, and TRELLIS.2 weights are staged in `data/runtime/`. Generation requires a GPU lease.

## Install in Agent Rocko

1. Download or launch [**Agent Rocko**](https://github.com/aivrar/AgentRocko/releases/latest) ([agentrocko.com](https://agentrocko.com/)).
2. Open **Apps → Discover**, search `rocko-3d-studio` (or `topic:agent-rocko-app`), and click **Install**.
3. Click **Open in Canvas** to preview 3D meshes, open **3D Backends & Install** for 1-click runtime setup, or click **Render with Ashen Core** for offscreen shaded PNG renders.

## Agent Tools & Handoff

`asset_list`, `asset_save`, `preflight`, `generate_3d`, `mesh_preview`, `asset_export`, `runtime_status`, `backend_catalog`, `rig_plan`, `procedural_3d_generate`, `mesh_repair`, `mesh_budget_analyze`, `splat_inspect`, `ashen_render_plan`, `ashen_render_execute`, `backend_install`, `backend_install_status`, `backend_remove`, `backend_run`.

- Input images are verified by `sha256` inside `data/inbox/` before generation.
- `generate_3d` runs as a GPU-leased background job writing `model.glb`, preview geometry (`positions.f32`, `indices.u32`), and `meta.json` under `data/assets/<asset_id>/`.
- `asset_export` returns verified path, SHA-256, and byte size for Agent Rocko's content store.
- `procedural_3d_generate` creates a cube, pyramid, or hero `valkyrie_drone` PBR mesh as OBJ/glTF (and optionally attaches GLB + preview buffers to an asset). `rig_plan` plans UniRig skinning, `mesh_repair` inspects OBJ/STL topology, and `splat_inspect` reads PLY/SPLAT metadata.
- `backend_install` / `backend_install_status` / `backend_remove` / `backend_run` manage 1-click installation, live log streaming, safe removal, and bounded execution across Ashen Engine (shared runtime) and all 6 GPU 3D backends.

### Render with Ashen Core

Install Ashen Engine once (shared across 3D Studio and Motion Studio) with `backend_install(backend="ashen_core", accept_license=true)`, then call `ashen_render_execute` with `{"shape":"valkyrie_drone","size":2,"width":1280,"height":720}` or an existing mesh such as `{"relative_path":"data/inbox/chair.glb"}` to save a real shaded PNG in `data/renders/`.
`ashen_render_plan` remains available for read-only offline planning. See the [tool guide](docs/SKILL.md) for all options and license/regional notes.

Run the backend tests from the repository root.

```sh
python -m unittest discover -s rocko-3d-studio/tests -v
```

---

## Part of the Agent Rocko Ecosystem

This app is built for [**Agent Rocko**](https://github.com/aivrar/AgentRocko) — an open-source, MIT-licensed local-first multi-agent AI desktop workspace for Windows and Linux. Install any official app directly from **Apps → Discover** (`topic:agent-rocko-app`) or any official skill pack from **Work → Role Packs** (`topic:agent-rocko-skill`).

### Official MIT Rocko Apps (12 Apps)

| Project | Version | What It Does | Links |
| --- | --- | --- | --- |
| [**Agent Rocko**](https://github.com/aivrar/AgentRocko) | **Core Hub** | Local-first multi-agent AI desktop workspace (Windows & Linux), Canvas apps, Role/Skill Packs & GPU creative studios | [Website](https://agentrocko.com/) · [Wiki](https://github.com/aivrar/AgentRocko/wiki) · [Windows `.exe`](https://github.com/aivrar/AgentRocko/releases/latest) |
| [**Rocko App Manager**](https://github.com/aivrar/rocko-app-manager) | `v1.2.3` | Starter hub & visual App Builder — pin apps, wrap GitHub repos, design `rocko-app.json` blueprints | [Wiki](https://github.com/aivrar/rocko-app-manager/wiki) · [Releases](https://github.com/aivrar/rocko-app-manager/releases) |
| [**Rocko DAW**](https://github.com/aivrar/rocko-daw) | `v0.4.2` | AI-native multi-track DAW — tactile piano roll, live stereo oscilloscope & FFT, per-track FX rack, FluidSynth WAV synthesis, Overtone 48 kHz mastering & ACE-Step 1.5 | [Wiki](https://github.com/aivrar/rocko-daw/wiki) · [Releases](https://github.com/aivrar/rocko-daw/releases) |
| **Rocko 3D Studio** *(this app)* | `v0.4.5` | 3D Asset Factory — WebGL2 Cook-Torrance PBR viewport, Mesh LOD budget analyzer, shared `ashen_core` rendering, opt-in installers (`TRELLIS.2`, `TripoSR`, `UniRig`, `Hunyuan3D-2`, `HY-Motion-1.0`, `nerfstudio`) & procedural meshes | [Wiki](https://github.com/aivrar/rocko-3d-studio/wiki) · [Releases](https://github.com/aivrar/rocko-3d-studio/releases) |
| [**Rocko Game Studio**](https://github.com/aivrar/rocko-game-studio) | `v0.3.4` | Co-driven 2D & 3D playable game workbench — JS engine packs (Three.js/PlayCanvas/Phaser/Rapier/Gelatin/Rigby2D), Godot 4, shared Raea MP4 render & portable HTML5 export | [Wiki](https://github.com/aivrar/rocko-game-studio/wiki) · [Releases](https://github.com/aivrar/rocko-game-studio/releases) |
| [**Rocko CAD Studio**](https://github.com/aivrar/rocko-cad-studio) | `v0.3.3` | Code-first parametric mechanical CAD & 3D printing workbench in millimeters — CNC 3D viewport, printability checks, CadQuery/OpenSCAD/FreeCAD installers & binary STL/OBJ export | [Wiki](https://github.com/aivrar/rocko-cad-studio/wiki) · [Releases](https://github.com/aivrar/rocko-cad-studio/releases) |
| [**Rocko Motion Studio**](https://github.com/aivrar/rocko-motion-studio) | `v0.3.5` | Code-first 60 FPS motion graphics, explainers & launch video workbench — shared `raea` & `ashen_core`, `openmontage`, `bloodshot`, beat-synced timeline, Brand Kits & VME handoff | [Wiki](https://github.com/aivrar/rocko-motion-studio/wiki) · [Releases](https://github.com/aivrar/rocko-motion-studio/releases) |
| [**Rocko Code IDE**](https://github.com/aivrar/rocko-code-ide) | `v0.1.4` | VS Code-inspired co-driven codebase workbench — live diffs, SHA-256 locking, local Git, diagnostics, bounded runner & Stage 2 OpenVSCode status | [Wiki](https://github.com/aivrar/rocko-code-ide/wiki) · [Releases](https://github.com/aivrar/rocko-code-ide/releases) |
| [**Rocko LoRA Studio**](https://github.com/aivrar/rocko-lora-studio) | `v0.2.3` | FLUX.2, Wan 2.2, Qwen-Image, LTX-Video, HunyuanVideo, Z-Image Turbo, Flux, Wan 2.1 & SDXL LoRA training studio wrapping `ostris/ai-toolkit` | [Wiki](https://github.com/aivrar/rocko-lora-studio/wiki) · [Releases](https://github.com/aivrar/rocko-lora-studio/releases) |
| [**Rocko Model Arena**](https://github.com/aivrar/rocko-model-arena) | `v0.1.1` | Zero-dependency blind side-by-side AI evaluation lab — shuffled cards, unique-word diff highlights, local Elo leaderboard (base 1500, K=32) & Markdown/JSON scorecards | [Wiki](https://github.com/aivrar/rocko-model-arena/wiki) · [Releases](https://github.com/aivrar/rocko-model-arena/releases) |
| [**Rocko Talking Studio**](https://github.com/aivrar/rocko-talking-studio) | `v0.3.2` | Audio-driven lip-sync & portrait expression studio — 1-click isolated `MuseTalk` & `LivePortrait` runtime installers, TTS integration & VME handoff | [Wiki](https://github.com/aivrar/rocko-talking-studio/wiki) · [Releases](https://github.com/aivrar/rocko-talking-studio/releases) |
| [**Rocko Torrent**](https://github.com/aivrar/rocko-torrent) | `v0.1.5` | BitTorrent & open-weight AI model downloader — PirateFace, NostrFace, AcademicTorrents, Internet Archive, Torznab, magnets, optional seeding & static GGUF safety scanning | [Wiki](https://github.com/aivrar/rocko-torrent/wiki) · [Releases](https://github.com/aivrar/rocko-torrent/releases) |
| [**Rocko Train Studio**](https://github.com/aivrar/rocko-train-studio) | `v0.2.4` | Full-spectrum local model & adapter trainer (LLM QLoRA, VLM, `FLUX.2`, `Wan 2.2`, `LTX-Video`, `Kokoro-82M`, `ACE-Step 1.5`, `Whisper`, embeddings & `AnyFlow`) + static GGUF safety checks | [Wiki](https://github.com/aivrar/rocko-train-studio/wiki) · [Releases](https://github.com/aivrar/rocko-train-studio/releases) |

### Official Curated MIT Skill Packs (6 Packs · `v2.0.0` · `74` Deep Skills, `140` Lessons · [`topic:agent-rocko-skill`](https://github.com/topics/agent-rocko-skill))

Install directly inside Agent Rocko via **Work → Role Packs → Discover & Import → Search GitHub (Skill Packs)**:

| Skill Pack | Version | Included Craft | Links |
| --- | --- | --- | --- |
| [**Rocko GameDev Skills**](https://github.com/aivrar/rocko-gamedev-skills) | `v2.0.0` | 24 deep skills, 40 lessons — photoreal Three.js/WebGPU, every visual style, GPU/CPU speed & compression, all engines, combat feel, procedural worlds, adaptive audio & rollback netcode | [Wiki](https://github.com/aivrar/rocko-gamedev-skills/wiki) · [Release](https://github.com/aivrar/rocko-gamedev-skills/releases/latest) |
| [**Rocko 3D Blender Skills**](https://github.com/aivrar/rocko-3d-blender-skills) | `v2.0.0` | 12 deep skills, 24 lessons — metric GLB, UV/PBR cage baking, rigging/blendshapes, watertight LODs, bpy automation, Geometry Nodes, CAD decimation & Blender MCP/Ashen handoff | [Wiki](https://github.com/aivrar/rocko-3d-blender-skills/wiki) · [Release](https://github.com/aivrar/rocko-3d-blender-skills/releases/latest) |
| [**Rocko Motion Video Skills**](https://github.com/aivrar/rocko-motion-video-skills) | `v2.0.0` | 10 deep skills, 20 lessons — damped beat-reactor envelopes, spring/easing choreography, 3D/Ashen shots, VME/FFmpeg bt709 rendering, -14 LUFS audio ducking & shortform cuts | [Wiki](https://github.com/aivrar/rocko-motion-video-skills/wiki) · [Release](https://github.com/aivrar/rocko-motion-video-skills/releases/latest) |
| [**Rocko UI Craft Skills**](https://github.com/aivrar/rocko-ui-craft-skills) | `v2.0.0` | 10 deep skills, 20 lessons — OKLCH/WCAG/APCA color systems, fluid typography, concentric surfaces/shadows/icons, purposeful motion, UX copy/tokens & zero-jank Canvas UI | [Wiki](https://github.com/aivrar/rocko-ui-craft-skills/wiki) · [Release](https://github.com/aivrar/rocko-ui-craft-skills/releases/latest) |
| [**Rocko Gemini Dev Skills**](https://github.com/aivrar/rocko-gemini-dev-skills) | `v2.0.0` | 10 deep skills, 20 lessons — context caching, multimodal verification, structured tool loops, thinking budgets, streaming retries, eval harnesses & Search/Code grounding | [Wiki](https://github.com/aivrar/rocko-gemini-dev-skills/wiki) · [Release](https://github.com/aivrar/rocko-gemini-dev-skills/releases/latest) |
| [**Rocko Game Modding Skills**](https://github.com/aivrar/rocko-game-modding-skills) | `v2.0.0` | 8 deep skills, 16 lessons — sandbox isolation, Unreal/Unity/Godot/Bethesda loaders, DDS/BC7 normals, skeleton retargeting, audio banks, digest rollback & VME showcases | [Wiki](https://github.com/aivrar/rocko-game-modding-skills/wiki) · [Release](https://github.com/aivrar/rocko-game-modding-skills/releases/latest) |

> **Explore more:** [agentrocko.com](https://agentrocko.com/) · [User Manual](https://agentrocko.com/manual/) · [All Projects](https://agentrocko.com/projects/) · [Rocko Apps Guide](https://github.com/aivrar/AgentRocko/wiki/Rocko-Apps) · [Role & Skill Packs Guide](https://github.com/aivrar/AgentRocko/wiki/Role-and-Skill-Packs)

## License

MIT — see [LICENSE](LICENSE).
