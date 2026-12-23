# Rocko 3D Studio

Image to textured 3D asset (GLB with PBR materials), a wrapper around microsoft/TRELLIS.2. Backend only; the UI lives in `ui/`.

## Handoff
- Rocko copies the chosen image to `data/inbox/<64 hex>.<ext>`. `image_ref` is `sha256:<64 hex>`; the hash is re-verified before every run.
- Outputs go to `data/assets/<asset_id>/`: `model.glb`, `positions.f32`, `indices.u32` (preview, at most 8000 triangles, little-endian), `meta.json`. `asset_export` returns the relative path, SHA-256 and size of the GLB for Rocko's content store.
- `generate_3d` is the only GPU tool. Start it as a job; it needs a GPU lease.

## GPU runtime (not installed by this app)
The pip step is too short for CUDA wheels, so the manifest only lists PyYAML. Prepare this layout inside the app folder after your approval:
- `data/runtime/venv` (Python venv), `data/runtime/src` (upstream TRELLIS.2 source), `data/runtime/cache/hf/hub` (weights).
`runtime_status` lists what is missing and the manual steps. Without the runtime, `generate_3d` returns `runtime.missing`. Weights are never downloaded (`HF_HUB_OFFLINE=1`).

## Data and removal
All state, venvs, caches, logs and outputs are in this app's folder. **Removing the app deletes `data/`**, including generated assets. Export what you need first.

## Notes
The upstream API call is isolated in `generate_upstream` in `src/trellis_job.py` and is UNVERIFIED. Run tests with `pytest tests/`.
