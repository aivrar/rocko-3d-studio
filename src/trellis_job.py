"""Runs inside the GPU venv only. Offline. Writes model.glb, positions.f32, indices.u32, meta.json."""
import argparse
import json
import sys
from pathlib import Path


def progress(pct, msg):
    sys.stdout.write(f"PROGRESS {pct} {msg}\n")
    sys.stdout.flush()


def generate_upstream(src, image, seed, steps, texture_size, target_faces):
    """The ONLY place that touches the upstream TRELLIS.2 API (UNVERIFIED; adapt to the pinned commit)."""
    sys.path.insert(0, src)
    import o_voxel
    from PIL import Image
    from trellis2.pipelines import Trellis2ImageTo3DPipeline
    pipe = Trellis2ImageTo3DPipeline.from_pretrained("microsoft/TRELLIS.2-4B")
    pipe.cuda()
    progress(30, "sampling")
    mesh = pipe.run(Image.open(image).convert("RGBA"), seed=seed,
                    sparse_structure_sampler_params={"steps": steps})[0]
    progress(70, "baking PBR textures")
    return o_voxel.postprocess.to_glb(
        vertices=mesh.vertices, faces=mesh.faces, attr_volume=mesh.attrs, coords=mesh.coords,
        attr_layout=pipe.pbr_attr_layout, voxel_size=mesh.voxel_size, aabb=[[-0.5] * 3, [0.5] * 3],
        decimation_target=target_faces, texture_size=texture_size, remesh=True, verbose=False)


def write_preview(out, limit=8000):
    import numpy as np
    import trimesh
    m = trimesh.load(str(out / "model.glb"), force="mesh")
    v, f = np.asarray(m.vertices), np.asarray(m.faces, dtype=np.int64)
    if len(f) > limit:
        try:
            d = m.simplify_quadric_decimation(face_count=limit)
            v, f = np.asarray(d.vertices), np.asarray(d.faces, dtype=np.int64)
        except Exception:
            pass
    if len(f) > limit:  # fallback: uniform face subsample
        f = f[np.linspace(0, len(f) - 1, limit).astype(np.int64)]
        used, inv = np.unique(f, return_inverse=True)
        v, f = v[used], inv.reshape(-1, 3)
    (out / "positions.f32").write_bytes(v.astype("<f4").tobytes())
    (out / "indices.u32").write_bytes(f.astype("<u4").tobytes())
    (out / "meta.json").write_text(json.dumps({"vertex_count": int(len(v)), "triangle_count": int(len(f))}))


def main():
    ap = argparse.ArgumentParser(allow_abbrev=False)
    for k in ("src", "image", "out"):
        ap.add_argument("--" + k, required=True)
    for k in ("seed", "steps", "texture-size", "target-faces"):
        ap.add_argument("--" + k, type=int, required=True)
    a = ap.parse_args()
    out = Path(a.out)
    progress(5, "loading model")
    glb = generate_upstream(a.src, a.image, a.seed, a.steps, a.texture_size, a.target_faces)
    progress(85, "exporting glb")
    glb.export(str(out / "model.glb"), extension_webp=True)
    progress(92, "building preview")
    write_preview(out)
    progress(99, "done")


if __name__ == "__main__":
    main()
