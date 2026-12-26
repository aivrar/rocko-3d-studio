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
    <a href="https://github.com/aivrar/rocko-3d-studio/releases"><strong>Releases (<code>v0.3.0</code>)</strong></a> ·
    <a href="https://agentrocko.com/projects/#rocko-apps"><strong>All 11 Rocko Apps</strong></a>
  </p>
</div>

---

## What's New in `v0.3.0`

- **Offline Ashen render planning** adds `ashen_render_plan` as the 13th agent tool. Plan an offscreen frame for a local OBJ, GLB, or STL, or for a procedural cube or pyramid. The plan includes camera and light settings and a trimesh-to-Ashen triangle recipe.
- **17 backends in `backend_catalog`** include Ashen, Blender MCP, MeshLab, Hunyuan3D-2, HY-Motion, and Nerfstudio. Each new entry checks for a user-staged local marker and reports its license and opt-in notice.

## What It Does

**Rocko 3D Studio** (`v0.3.0`) brings local image-to-3D mesh generation into Agent Rocko through an isolated TRELLIS.2 GPU runtime. [Agent Rocko](https://github.com/aivrar/AgentRocko) · [TRELLIS.2](https://github.com/microsoft/TRELLIS)

- **Image to Textured 3D (`GLB` + PBR):** Turn reference images into textured 3D meshes with SHA-256 verified artifact handoff.
- **Interactive 3D Canvas Preview:** Inspect and drag-to-orbit generated meshes directly inside Agent Rocko's Canvas pane.
- **Opt-in GPU Runtime:** CUDA, PyTorch, and TRELLIS.2 weights are staged in `data/runtime/`. Generation requires a GPU lease.

## Install in Agent Rocko

1. Download or launch [**Agent Rocko**](https://github.com/aivrar/AgentRocko/releases/latest) ([agentrocko.com](https://agentrocko.com/)).
2. Open **Apps → Discover**, search `rocko-3d-studio` (or `topic:agent-rocko-app`), and click **Install**.
3. Click **Open in Canvas** to preview 3D meshes or run **TRELLIS.2 Setup** when you want GPU generation enabled.

## Agent Tools & Handoff

`asset_list`, `asset_save`, `preflight`, `generate_3d`, `mesh_preview`, `asset_export`, `runtime_status`.

- Input images are verified by `sha256` inside `data/inbox/` before generation.
- `generate_3d` runs as a GPU-leased background job writing `model.glb`, preview geometry (`positions.f32`, `indices.u32`), and `meta.json` under `data/assets/<asset_id>/`.
- `asset_export` returns verified path, SHA-256, and byte size for Agent Rocko's content store.
- `procedural_3d_generate` creates a cube or pyramid as OBJ or self-contained glTF. `rig_plan` plans UniRig skinning for a generated GLB. `mesh_repair` inspects OBJ and STL topology, and `splat_inspect` reads PLY and SPLAT metadata.

### Plan an Ashen render

Call `ashen_render_plan` with `{"shape":"pyramid","size":2}` or an existing mesh such as
`{"relative_path":"data/inbox/chair.glb","width":800,"height":600}`. The read-only
tool checks the mesh path and returns a render plan without opening the mesh or
starting a renderer. The plan shows how to pass vertices and zero-based faces to
`ashen_core.geometry.triangles(vertices, faces)` in a user-installed Ashen runtime.
See the [tool guide](docs/SKILL.md) for camera and lighting options.

To record one of the six new backends after staging it, create a nonempty regular
`entrypoint` file in `data/runtime/<backend>/`. The catalog reports marker presence only.
The new backends are external to the MIT app. Preserve Ashen's upstream NOTICE
and check the license of the installed Blender MCP release. The Tencent
Community license for Hunyuan3D-2 and HY-Motion excludes the EU, UK, and KR.

Run the backend tests from the repository root.

```sh
python -m unittest discover -s rocko-3d-studio/tests -v
```

---

## Part of the Agent Rocko Ecosystem

This app is built for [**Agent Rocko**](https://github.com/aivrar/AgentRocko) — an open-source, MIT-licensed local-first multi-agent AI desktop workspace for Windows and Linux. Install any official app directly from **Apps → Discover** inside Agent Rocko or browse [`topic:agent-rocko-app`](https://github.com/topics/agent-rocko-app).

### Official MIT Rocko Apps (11 Apps)

| Project | Version | What It Does | Links |
| --- | --- | --- | --- |
| [**Agent Rocko**](https://github.com/aivrar/AgentRocko) | **Core Hub** | Local-first multi-agent AI desktop workspace (Windows & Linux), Canvas apps, Role/Skill Packs & GPU creative studios | [Website](https://agentrocko.com/) · [Wiki](https://github.com/aivrar/AgentRocko/wiki) · [Windows `.exe`](https://github.com/aivrar/AgentRocko/releases/latest) |
| [**Rocko App Manager**](https://github.com/aivrar/rocko-app-manager) | `v1.2.0` | Starter hub & visual App Builder — pin apps, wrap GitHub repos, design `rocko-app.json` blueprints | [Wiki](https://github.com/aivrar/rocko-app-manager/wiki) · [Releases](https://github.com/aivrar/rocko-app-manager/releases) |
| [**Rocko DAW**](https://github.com/aivrar/rocko-daw) | `v0.3.0` | AI-native multi-track DAW — Web Audio synth, piano roll, per-track FX rack, deterministic 44.1 kHz game SFX WAVs, MIDI, FluidSynth & ACE-Step 1.5 | [Wiki](https://github.com/aivrar/rocko-daw/wiki) · [Releases](https://github.com/aivrar/rocko-daw/releases) |
| **Rocko 3D Studio** *(this app)* | `v0.3.0` | 3D Asset Factory — 17 backends (TRELLIS.2, Ashen Core, MCP for Blender, MeshLab, Hunyuan3D-2, HY-Motion, Nerfstudio), CPU procedural OBJ/glTF, UniRig planning & Canvas 3D preview | [Wiki](https://github.com/aivrar/rocko-3d-studio/wiki) · [Releases](https://github.com/aivrar/rocko-3d-studio/releases) |
| [**Rocko Game Studio**](https://github.com/aivrar/rocko-game-studio) | `v0.2.0` | Co-driven 2D & 3D playable game workbench (Phaser/Three.js/PlayCanvas/Gelatin 3D/Rapier/Rigby2D/PixelFX/jsfxr), live Canvas playtest, HTML5 export & Godot/Unity/Unreal/Raea bridges | [Wiki](https://github.com/aivrar/rocko-game-studio/wiki) · [Releases](https://github.com/aivrar/rocko-game-studio/releases) |
| [**Rocko CAD Studio**](https://github.com/aivrar/rocko-cad-studio) | `v0.2.0` | Code-first parametric mechanical CAD & 3D printing workbench in millimeters — 3D Canvas preview, printability checks, CadQuery scripts, opt-in OpenSCAD CLI bridge & binary STL/OBJ export | [Wiki](https://github.com/aivrar/rocko-cad-studio/wiki) · [Releases](https://github.com/aivrar/rocko-cad-studio/releases) |
| [**Rocko Motion Studio**](https://github.com/aivrar/rocko-motion-studio) | `v0.2.0` | Code-first 60 FPS motion graphics, explainers & launch video workbench — 7 shot recipes incl. Ashen Core 3D cinematic shot, beat-synced timeline, Brand Kits, `brag_from_repo`, external renderer handoffs & VME export | [Wiki](https://github.com/aivrar/rocko-motion-studio/wiki) · [Releases](https://github.com/aivrar/rocko-motion-studio/releases) |
| [**Rocko Code IDE**](https://github.com/aivrar/rocko-code-ide) | `v0.1.0` | VS Code-inspired co-driven codebase workbench — live diffs, SHA-256 locking, local Git, diagnostics, bounded runner & Stage 2 OpenVSCode status | [Wiki](https://github.com/aivrar/rocko-code-ide/wiki) · [Releases](https://github.com/aivrar/rocko-code-ide/releases) |
| [**Rocko LoRA Studio**](https://github.com/aivrar/rocko-lora-studio) | `v0.1.0` | Flux, Wan 2.1, and SDXL LoRA training studio wrapping `ostris/ai-toolkit` with captioning | [Wiki](https://github.com/aivrar/rocko-lora-studio/wiki) · [Releases](https://github.com/aivrar/rocko-lora-studio/releases) |
| [**Rocko Talking Studio**](https://github.com/aivrar/rocko-talking-studio) | `v0.2.0` | Audio-driven lip-sync & portrait expression studio — MuseTalk lip-sync + LivePortrait expression/gaze/head-pose animation & combined pipeline | [Wiki](https://github.com/aivrar/rocko-talking-studio/wiki) · [Releases](https://github.com/aivrar/rocko-talking-studio/releases) |
| [**Rocko Torrent**](https://github.com/aivrar/rocko-torrent) | `v0.1.2` | BitTorrent & open-weight AI model downloader — PirateFace, NostrFace, magnets, optional seeding & static GGUF safety scanning | [Wiki](https://github.com/aivrar/rocko-torrent/wiki) · [Releases](https://github.com/aivrar/rocko-torrent/releases) |
| [**Rocko Train Studio**](https://github.com/aivrar/rocko-train-studio) | `v0.2.0` | Full-spectrum local trainer — LLM QLoRA/GRPO, VLM, ACE-Step 1.5, TTS, Whisper, diffusion + AnyFlow preset & pre-training GGUF safety checks | [Wiki](https://github.com/aivrar/rocko-train-studio/wiki) · [Releases](https://github.com/aivrar/rocko-train-studio/releases) |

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
