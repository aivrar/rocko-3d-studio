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
    <a href="CHANGELOG.md"><strong>Changelog</strong></a> ·
    <a href="https://github.com/aivrar/rocko-3d-studio/releases"><strong>Releases (<code>v0.4.5</code>)</strong></a> ·
    <a href="https://agentrocko.com/projects/#rocko-apps"><strong>All 22 Rocko Apps</strong></a>
  </p>
</div>

---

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

This app is built for [**Agent Rocko**](https://github.com/aivrar/AgentRocko) — an open-source, MIT-licensed local-first multi-agent AI desktop workspace for Windows and Linux. Browse all 22 official apps in [**Rocko App Manager**](https://github.com/aivrar/rocko-app-manager) or install directly from **Apps → Discover** (`topic:agent-rocko-app`) and **Work → Role Packs** (`topic:agent-rocko-skill`).

> **Explore more:** [agentrocko.com](https://agentrocko.com/) · [User Manual](https://agentrocko.com/manual/) · [All Projects](https://agentrocko.com/projects/) · [Rocko Apps Guide](https://github.com/aivrar/AgentRocko/wiki/Rocko-Apps) · [Role & Skill Packs Guide](https://github.com/aivrar/AgentRocko/wiki/Role-and-Skill-Packs)

## License

MIT — see [LICENSE](LICENSE).
