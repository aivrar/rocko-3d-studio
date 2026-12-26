# 3D Studio 0.3.0 tool guide

## Choose a workflow

- For a static image, call `asset_save` with an inbox image reference, then `preflight` and `runtime_status`. Request a GPU lease before `generate_3d`. Use `asset_list` to recover IDs and revisions, `mesh_preview` to stream positions and indices, and `asset_export` to verify the GLB.
- Call `rig_plan` with that `asset_id`, optional `skeleton` (humanoid, quadruped or generic) and `max_bones` (1–256, default 64). Check the returned SHA and UniRig readiness. Review deformation and the four-weight limit before a Rocko Game Studio handoff. This tool only plans rigging.
- Call `procedural_3d_generate` with `{"shape":"pyramid","size":2,"format":"obj"}`. The default stdlib backend writes a centered cube or pyramid, integer size 1–1000, under `data/procedural/`. Use `gltf` for an embedded glTF 2.0 buffer. Preserve the returned SHA-256 and relative path. These files are independent of the GLB library. Selecting backend `sand3d` or `img2threejs` returns a Python or Three.js plan without writing files.
- Pass the OBJ receipt's `relative_path` or an inbox path such as `data/inbox/part.stl` to `mesh_repair`. ASCII and binary STL are supported. Use meshes up to 8 MiB and 100,000 triangles. Check bounds, non-unit normals, degenerate faces and winding. Watertightness checks edge incidence after fan triangulation, with exact coordinate welding for STL. It cannot rule out self-intersections. Set `target_faces` (1–500000) and `format` (glb, gltf, obj or stl) for a conversion plan. No mesh is rewritten.
- Call `splat_inspect` with `{"relative_path":"data/inbox/scene.ply"}` or a packed 32-byte-per-point .splat. The inspector reads up to 64 KiB of PLY header. It reports declared counts and infers Gaussian attributes without validating the full payload. Review the viewing and training plan before using SuperSplat or gsplat.

## Offline readiness

Call `backend_catalog` with `{}` to check 17 backends. TRELLIS.2 uses its existing
runtime checks. Other probes look for a nonempty `entrypoint` file under
`data/runtime/<backend>/`. TripoSR and UniRig also need a nonempty `weights` file
there. The `model_viewer` probe checks `model-viewer.min.js` instead.

For the six new entries, use a nonempty regular `entrypoint` file as a marker
after opting in and staging the backend yourself. Keep its path free of symlinks
under `data/`. `ready` reports marker presence. The catalog never downloads,
imports, or runs backend code.

| Backend | License and opt-in |
| --- | --- |
| `ashen_core` | Apache-2.0. Use a local Python 3.14 Ashen runtime and preserve the upstream NOTICE (Copyright 2026 Nick). |
| `mcp_for_blender` | External Blender MCP with a CC0 Poly Haven asset bridge. GPL-3.0 from v2.4, MIT through v2.3.4. |
| `meshlab` | GPL-3.0. Use an external, user-installed MeshLab. |
| `hunyuan3d2` | Tencent Community License. Regional GPU opt-in that excludes the EU, UK, and KR. |
| `hy_motion` | Tencent Community License. Regional GPU opt-in that excludes the EU, UK, and KR. |
| `nerfstudio` | Apache-2.0. Use an external, user-installed Nerfstudio for NeRF training. |

## Ashen render plans

Call `ashen_render_plan` with exactly one mesh source. Use `relative_path` for an
existing OBJ, GLB, or STL in `data/inbox/` or `data/procedural/`. For a
TRELLIS.2 GLB, use the `data/assets/<asset_id>/model.glb` path from `asset_export`.
Alternatively, set `shape` to `cube` or `pyramid` and optionally set an integer
`size` from 1 to 1000 (default 1). Symlinked inputs and paths outside the app's
mesh directories are rejected.

```json
{
  "shape": "pyramid",
  "size": 2,
  "width": 800,
  "height": 600,
  "camera": {"position": [3, 2, 3], "fov_degrees": 45},
  "light": {"direction": [-1, -2, -3], "intensity": 0.7}
}
```

- `width` and `height` are integer pixels from 1 to 4096 and default to 512 each.
- `camera.position` and `camera.target` default to `[3, 2, 3]` and
  `[0, 0, 0]`. They must differ. The renderer can place them relative to the
  center and radius of the mesh bounds. `camera.fov_degrees` ranges from 1 to
  179 and defaults to 45.
- `light.direction` defaults to `[-1, -2, -3]` and must be nonzero.
  `light.intensity` ranges from 0 to 10 and defaults to 1. Each vector takes
  three finite coordinates in the range −1,000,000 to 1,000,000.

The same arguments and marker state produce the same plan. The planner checks
file paths and extensions using filesystem metadata. It leaves mesh parsing and
rendering to a separate, user-controlled offline session. For a file source,
the bridge recipe uses trimesh with external resource resolution disabled.
Bake scene transforms, triangulate, and pass vertices and zero-based faces to
`ashen_core.geometry.triangles(vertices, faces)`. A procedural plan supplies
the arrays directly. The plan is available even when the Ashen marker is missing.
