<div align="center">
  <a href="https://agentrocko.com/">
    <img src="docs/assets/hero.png" alt="Rocko 3D Studio — Official Agent Rocko App" width="100%" />
  </a>

  <h1>Rocko 3D Studio</h1>

  <p><strong>Local 3D Asset Factory for Agent Rocko with built-in Native MIT 3D Renderer &amp; WebGL2 PBR Viewport, Mesh LOD Budget Analyzer, and optional 1-click AI 3D pipelines.</strong></p>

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
    <a href="CHANGELOG.md"><strong>Changelog</strong></a> ·
    <a href="https://github.com/aivrar/rocko-3d-studio/releases"><strong>Releases (<code>v0.5.0</code>)</strong></a> ·
    <a href="https://agentrocko.com/projects/#rocko-apps"><strong>All 22 Rocko Apps</strong></a>
  </p>
</div>

---

## What It Does

**Rocko 3D Studio** (`v0.5.0`) brings native MIT offline 3D rendering, interactive WebGL2 PBR studio inspection, procedural modeling, Mesh LOD & Engine Budget analysis, and optional 1-click isolated AI 3D pipelines directly into [Agent Rocko](https://github.com/aivrar/AgentRocko) — with zero required pip packages in the base install.

- **Native MIT Offscreen 3D Renderer (`rocko_renderer`):** Renders `.obj`, `.glb`, `.gltf`, `.stl`, and procedural meshes directly to PNG in `beauty`, `clay`, `wireframe`, `normal`, and `depth` passes plus multi-frame turntables. Uses ModernGL when available and cleanly falls back to a deterministic Z-buffered software rasterizer (NumPy/Pillow or 100% pure-stdlib PNG).
- **Native MIT WebGL2 PBR Viewport (`rocko_viewport`):** Offline Cook-Torrance GGX PBR + Studio Softbox IBL + Turntable Floor Grid + Contact AO + Wireframe/Normals modes with automatic Canvas2D fallback directly inside Agent Rocko's Canvas pane.
- **Mesh LOD & Engine Budget Analyzer:** Pure-Python analyzer for STL, OBJ, GLTF, and GLB (including glTF 2.0 scene-graph instancing and transforms) with concrete polygon budgets and LOD targets.
- **Optional 1-Click AI 3D Pipelines:** Isolated, off-`C:` installers with explicit license confirmation for [TRELLIS.2](https://github.com/microsoft/TRELLIS.2), TripoSR, UniRig, Hunyuan3D-2, HY-Motion 1.0, and NeRFStudio.

## Install in Agent Rocko

1. Download or launch [**Agent Rocko**](https://github.com/aivrar/AgentRocko/releases/latest) ([agentrocko.com](https://agentrocko.com/)).
2. Open **Apps → Discover**, search `rocko-3d-studio` (or `topic:agent-rocko-app`), and click **Install**.
3. Click **Open in Canvas** to inspect 3D meshes in the native WebGL2 PBR viewport, click **Render 3D PNG** for instant offscreen renders, or open **3D Engines & Install** to set up optional GPU AI pipelines.

## Agent Tools & Handoff

`asset_list`, `asset_save`, `preflight`, `generate_3d`, `mesh_preview`, `asset_export`, `runtime_status`, `backend_catalog`, `rig_plan`, `procedural_3d_generate`, `mesh_repair`, `mesh_budget_analyze`, `splat_inspect`, `ashen_render_plan`, `rocko_render_execute`, `ashen_render_execute`, `backend_install`, `backend_install_status`, `backend_remove`, `backend_run`.

- Input images are verified by `sha256` inside `data/inbox/` before GPU generation.
- `generate_3d` runs as a GPU-leased background job writing `model.glb`, preview geometry (`positions.f32`, `indices.u32`), and `meta.json` under `data/assets/<asset_id>/`.
- `rocko_render_execute` renders shaded beauty/clay/wireframe/normal/depth PNGs and turntable sequences into `data/renders/` immediately with zero external installs.
- `procedural_3d_generate` creates a cube, pyramid, or hero `valkyrie_drone` PBR mesh as OBJ/glTF (and optionally attaches GLB + preview buffers to an asset).
- `backend_install` / `backend_install_status` / `backend_remove` / `backend_run` manage native MIT engines and all 6 optional GPU AI 3D pipelines. See the [tool guide](docs/SKILL.md) for all parameters and license/regional notes.

## Development & Tests

```sh
ruff check src tests
python -m pytest -q
node --test tests/ui.test.mjs
```

---

## Part of the Agent Rocko Ecosystem

This app is built for [**Agent Rocko**](https://github.com/aivrar/AgentRocko) — an open-source, MIT-licensed local-first multi-agent AI desktop workspace for Windows and Linux. Browse all 22 official apps in [**Rocko App Manager**](https://github.com/aivrar/rocko-app-manager) or install directly from **Apps → Discover** (`topic:agent-rocko-app`) and **Work → Role Packs** (`topic:agent-rocko-skill`).

> **Explore more:** [agentrocko.com](https://agentrocko.com/) · [User Manual](https://agentrocko.com/manual/) · [All Projects](https://agentrocko.com/projects/) · [Rocko Apps Guide](https://github.com/aivrar/AgentRocko/wiki/Rocko-Apps) · [Role & Skill Packs Guide](https://github.com/aivrar/AgentRocko/wiki/Role-and-Skill-Packs)

## License

MIT — see [LICENSE](LICENSE).
