# 3D Studio 0.2.0 tool guide

## Choose a workflow

- For a static image, call `asset_save` with an inbox image reference, then `preflight` and `runtime_status`. Request a GPU lease before `generate_3d`. Use `asset_list` to recover IDs and revisions, `mesh_preview` to stream positions and indices, and `asset_export` to verify the GLB.
- Call `rig_plan` with that `asset_id`, optional `skeleton` (humanoid, quadruped or generic) and `max_bones` (1–256, default 64). Check the returned SHA and UniRig readiness. Review deformation and the four-weight limit before a Rocko Game Studio handoff. This tool only plans rigging.
- Call `procedural_3d_generate` with `{"shape":"pyramid","size":2,"format":"obj"}`. The default stdlib backend writes a centered cube or pyramid, integer size 1–1000, under `data/procedural/`. Use `gltf` for an embedded glTF 2.0 buffer. Preserve the returned SHA-256 and relative path. These files are independent of the GLB library. Selecting backend `sand3d` or `img2threejs` returns a Python or Three.js plan without writing files.
- Pass the OBJ receipt's `relative_path` or an inbox path such as `data/inbox/part.stl` to `mesh_repair`. ASCII and binary STL are supported. Use meshes up to 8 MiB and 100,000 triangles. Check bounds, non-unit normals, degenerate faces and winding. Watertightness checks edge incidence after fan triangulation, with exact coordinate welding for STL. It cannot rule out self-intersections. Set `target_faces` (1–500000) and `format` (glb, gltf, obj or stl) for a conversion plan. No mesh is rewritten.
- Call `splat_inspect` with `{"relative_path":"data/inbox/scene.ply"}` or a packed 32-byte-per-point .splat. The inspector reads up to 64 KiB of PLY header. It reports declared counts and infers Gaussian attributes without validating the full payload. Review the viewing and training plan before using SuperSplat or gsplat.

## Offline readiness

Call `backend_catalog` with `{}`. TRELLIS.2 uses its existing runtime checks. Other probes look for a nonempty local file named `entrypoint` under `data/runtime/<backend>/` for triposr (low VRAM), unirig, sand3d, img2threejs, trimesh, manifold3d, open3d, gsplat and supersplat. TripoSR and UniRig also need a nonempty `weights` file there. For model_viewer the probe checks `model-viewer.min.js` instead. These are app-local staging conventions. Readiness indicates file presence only. The factory never downloads, imports or runs these packs.
