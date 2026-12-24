# Rocko 3D Studio

[![Agent Rocko App](https://img.shields.io/badge/Agent%20Rocko-App%20v1.5-3159ff?style=flat-square)](https://github.com/aivrar/AgentRocko)
[![License: MIT](https://img.shields.io/badge/license-MIT-22c55e?style=flat-square)](LICENSE)

Image-to-3D GLB & PBR asset studio for [**Agent Rocko**](https://github.com/aivrar/AgentRocko) ([agentrocko.com](https://agentrocko.com)), wrapping [`microsoft/TRELLIS.2`](https://github.com/microsoft/TRELLIS) inside an isolated GPU runtime with an interactive Canvas 3D orbit preview.

## Features

- **Image to Textured 3D (`GLB` + PBR):** Turn reference images into textured 3D meshes with SHA-256 verified artifact handoff.
- **Interactive 3D Canvas Preview:** Inspect and drag-to-orbit generated meshes (or the built-in preview mesh) directly inside Agent Rocko's Canvas pane.
- **Zero-Bloat Base Install:** Core app installs instantly with minimal dependencies; heavy CUDA/PyTorch and `TRELLIS.2` weights stay strictly in an opt-in app-local runtime (`data/runtime/`) under GPU lease governance.

## Install in Agent Rocko

1. Open [**Agent Rocko**](https://github.com/aivrar/AgentRocko) → **Apps → Discover**.
2. Search `rocko-3d-studio` (or `topic:agent-rocko-app`) and click **Install**.
3. Click **Open in Canvas** to preview 3D meshes or run **TRELLIS.2 Setup** when you want GPU generation enabled.

## How Agent Handoff Works

- Input images are verified by `sha256` inside `data/inbox/` before generation.
- `generate_3d` runs as a GPU-leased background job and writes `model.glb`, lightweight preview geometry (`positions.f32`, `indices.u32`), and `meta.json` under `data/assets/<asset_id>/`.
- `asset_export` returns verified path, SHA-256, and byte size for Agent Rocko's content store.

Learn more at [agentrocko.com](https://agentrocko.com) · [Agent Rocko](https://github.com/aivrar/AgentRocko).
