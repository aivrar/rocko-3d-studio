"""Starts the GPU-venv child (argument list, no shell, rebuilt env) and always ends it."""
import os
import signal
import subprocess
import threading
from pathlib import Path

STEPS = [
    "1. Recommended: click Install on TRELLIS.2 in '3D Backends & 1-Click Install' (or call backend_install with backend='trellis2' and accept_license=true) to clone microsoft/TRELLIS.2 into data/runtime/src and build data/runtime/venv.",
    "2. Manual alternative: create the venv inside this app folder (python3 -m venv data/runtime/venv) and place microsoft/TRELLIS.2 at data/runtime/src.",
    "3. Copy or stage model weights into data/runtime/cache/hf/hub (generate_3d runs offline with HF_HUB_OFFLINE=1).",
]


class JobError(Exception):
    pass


def paths(data):
    rt = Path(data) / "runtime"
    if os.name == "nt":
        win_py = rt / "venv" / "Scripts" / "python.exe"
        py = win_py if win_py.is_file() else (rt / "venv" / "bin" / "python")
    else:
        py = rt / "venv" / "bin" / "python"
    return py, rt / "src", rt / "cache"


def missing(data):
    py, src, cache = paths(data)
    hub = cache / "hf" / "hub"
    out = []
    if not py.is_file():
        out.append("venv")
    if not src.is_dir() or not any(src.iterdir()):
        out.append("source")
    if not hub.is_dir() or not any(hub.iterdir()):
        out.append("weights")
    return out


def _kill_process_tree(proc):
    if proc.poll() is not None:
        return
    try:
        if os.name != "nt" and hasattr(os, "killpg"):
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        else:
            proc.kill()
    except OSError:
        try:
            proc.kill()
        except OSError:
            pass


def run(app, image, out, p, device, report, tag, timeout=3500):
    data = Path(app) / "data"
    py, src, cache = paths(data)
    (data / "logs").mkdir(parents=True, exist_ok=True)
    for d in ("home", "tmp", "hf", "torch", "pip"):
        (cache / d).mkdir(parents=True, exist_ok=True)
    env = {"PATH": os.defpath if os.name == "nt" else "/usr/bin:/bin", "HOME": str(cache / "home"),
           "TMPDIR": str(cache / "tmp"), "TEMP": str(cache / "tmp"), "TMP": str(cache / "tmp"),
           "HF_HOME": str(cache / "hf"), "TORCH_HOME": str(cache / "torch"),
           "PIP_CACHE_DIR": str(cache / "pip"), "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1",
           "PYTHONNOUSERSITE": "1", "PYTHONUNBUFFERED": "1"}
    if os.name == "nt":
        for k in ("SYSTEMROOT", "COMSPEC", "WINDIR"):
            if k in os.environ:
                env[k] = os.environ[k]
    if device is not None:
        dev_str = str(device).strip()
        if dev_str.lower().startswith("cuda:"):
            dev_str = dev_str[5:].strip()
        env["CUDA_VISIBLE_DEVICES"] = dev_str
    elif os.environ.get("CUDA_VISIBLE_DEVICES") is not None:
        env["CUDA_VISIBLE_DEVICES"] = os.environ["CUDA_VISIBLE_DEVICES"]
    cmd = [str(py), "-I", str(Path(__file__).resolve().with_name("trellis_job.py")),
           "--src", str(src), "--image", str(image), "--out", str(out), "--seed", str(p["seed"]),
           "--steps", str(p["steps"]), "--texture-size", str(p["texture_size"]),
           "--target-faces", str(p["target_faces"])]
    popen_kwargs = dict(cwd=str(out), env=env, stdin=subprocess.DEVNULL,
                        stdout=subprocess.PIPE, stderr=None, text=True)
    if os.name != "nt":
        popen_kwargs["start_new_session"] = True
    with open(data / "logs" / f"{tag}.log", "ab") as log:
        popen_kwargs["stderr"] = log
        proc = subprocess.Popen(cmd, **popen_kwargs)
        timer = threading.Timer(timeout, _kill_process_tree, args=(proc,))
        timer.start()
        try:
            for line in proc.stdout:
                if line.startswith("PROGRESS "):
                    parts = line.split(None, 2)
                    try:
                        report(max(0, min(99, int(parts[1]))), parts[2].strip() if len(parts) > 2 else "")
                    except (ValueError, IndexError):
                        pass
            rc = proc.wait()
        finally:
            timer.cancel()
            if proc.poll() is None:
                _kill_process_tree(proc)
                proc.wait()
    if rc != 0:
        raise JobError(f"GPU job failed (exit {rc}); see data/logs/{tag}.log")
