<div align="center">
  <a href="https://agentrocko.com/">
    <img src="docs/assets/hero.png" alt="Rocko 3D Studio — Official Agent Rocko App" width="100%" />
  </a>

  <h1>Rocko 3D Studio</h1>

  <p><strong>Local 3D Asset-Production Studio for Agent Rocko with built-in Native MIT 3D Renderer &amp; WebGL2 PBR Viewport, Non-Destructive Mesh Repair/Processing, UV Unwrapping, PBR Texture Baking, Auto-Rigging, Animation Retargeting, Progressive QEM LOD Chains, Verified glTF 2.0 Export, and optional 1-click GPU AI pipelines.</strong></p>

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
    <a href="https://github.com/aivrar/rocko-3d-studio/releases"><strong>Releases (<code>v0.7.0</code>)</strong></a> ·
    <a href="https://agentrocko.com/projects/#rocko-apps"><strong>All 22 Rocko Apps</strong></a>
  </p>
</div>

---

## What It Does

**Rocko 3D Studio** (`v0.7.0`) brings a complete, offline-first 3D asset-production pipeline directly into [Agent Rocko](https://github.com/aivrar/AgentRocko) — with zero required pip packages in the base install (`requirements: []`) and dynamic hardware discovery.

- **Non-Destructive Mesh Pipeline & Real Repair (`mesh_repair`, `mesh_process`):** Welds coincident vertices, removes degenerate and duplicate faces, fixes half-edge winding and outward orientation, fills simple boundary holes, recomputes unit normals and MikkTSpace-style tangents, and normalizes scale/origin — writing verified immutable mesh revisions.
- **Pure-Python UV Unwrapping & PBR Texture Baking (`uv_unwrap`, `texture_bake`):** Deterministic box, normal-chart island, planar, and cylindrical UV unwrapping writing verified `TEXCOORD_0` into GLB/OBJ, paired with UV-space normal, AO, curvature, roughness, and base-color PNG baking embedded directly into glTF 2.0 PBR materials.
- **Auto-Rigging & Animation Retargeting (`rig_execute`, `animation_retarget`):** Generates fitted humanoid, quadruped, and prop skeletons with normalized `JOINTS_0` / `WEIGHTS_0` skinning (weights strictly summing to `1.0`) and retargets built-in presets or Mixamo/HY-Motion keyframe clips into verified glTF 2.0 animations.
- **Progressive QEM LOD Chains & Engine Budgets (`lod_generate`, `mesh_budget_analyze`):** Generates strictly decreasing LOD0 / LOD1 / LOD2 mesh chains with verified GLB/OBJ exports alongside mobile, desktop WebGPU, and hero-prop triangle budget audits.
- **Verified Multi-Asset Scene Export (`scene_export`):** Exports verified glTF 2.0 `.glb` or `.obj` scenes with Artifact Exchange v1 manifests and optional `rmm:` turntable handoffs for **Rocko Game Studio** and **Rocko Video Studio**.
- **Native MIT Renderer & WebGL2 PBR Studio Viewport (`rocko_renderer`, `rocko_viewport`):** Built-in offscreen beauty/clay/wireframe/normal/depth/turntable PNG renderer and offline WebGL2 Cook-Torrance GGX PBR viewport featuring scene hierarchy, transform gizmos, PBR material inspector, 2D UV island viewer, bone-weight visualizer, animation timeline scrubber, and LOD comparison bars.
- **Optional Packs & GPU AI Pipelines (`rocko-packs.json`):** Optional, license-badged packs (`blender-bpy`, `trimesh`, `manifold3d`, `open3d`, `xatlas`, `meshoptimizer`) plus 1-click isolated off-`C:` GPU AI pipelines for [TRELLIS.2](https://github.com/microsoft/TRELLIS.2), TripoSR, UniRig, Hunyuan3D-2, HY-Motion 1.0, and NeRFStudio.

## Install in Agent Rocko

1. Download or launch [**Agent Rocko**](https://github.com/aivrar/AgentRocko/releases/latest) ([agentrocko.com](https://agentrocko.com/)).
2. Open **Apps → Discover**, search `rocko-3d-studio` (or `topic:agent-rocko-app`), and click **Install**.
3. Click **Open in Canvas** to inspect, repair, unwrap, bake, rig, animate, decimate, render, and export verified glTF 2.0 assets immediately.

## Agent Tools (27 Tools)

`asset_list`, `asset_save`, `preflight`, `generate_3d`, `mesh_preview`, `asset_export`, `runtime_status`, `backend_catalog`, `rig_plan`, `procedural_3d_generate`, `mesh_repair`, `mesh_budget_analyze`, `splat_inspect`, `ashen_render_plan`, `rocko_render_execute`, `ashen_render_execute`, `backend_install`, `backend_install_status`, `backend_remove`, `backend_run`, `mesh_process`, `uv_unwrap`, `texture_bake`, `rig_execute`, `animation_retarget`, `lod_generate`, `scene_export`.

See the [tool guide](docs/SKILL.md) for parameters, side-effect contracts, and optional pack license terms.

## Development & Tests

```sh
ruff check --select E4,E7,E9,F src tests
python -m pytest -q
python -W error::ResourceWarning -m unittest discover -s tests
node --test tests/ui.test.mjs
```

---

## Part of the Agent Rocko Ecosystem

This app is built for [**Agent Rocko**](https://github.com/aivrar/AgentRocko) — an open-source, MIT-licensed local-first multi-agent AI desktop workspace for Windows and Linux. Browse all 22 official apps in [**Rocko App Manager**](https://github.com/aivrar/rocko-app-manager) or install directly from **Apps → Discover** (`topic:agent-rocko-app`) and **Work → Role Packs** (`topic:agent-rocko-skill`).

> **Explore more:** [agentrocko.com](https://agentrocko.com/) · [User Manual](https://agentrocko.com/manual/) · [All Projects](https://agentrocko.com/projects/) · [Rocko Apps Guide](https://github.com/aivrar/AgentRocko/wiki/Rocko-Apps) · [Role & Skill Packs Guide](https://github.com/aivrar/AgentRocko/wiki/Role-and-Skill-Packs)

## License

MIT — see [LICENSE](LICENSE).
