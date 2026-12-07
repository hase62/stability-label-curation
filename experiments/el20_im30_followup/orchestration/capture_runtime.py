"""Capture the existing trainer's environment and pinned wheel records without CUDA use."""
import argparse
import hashlib
from itertools import product
import json
import re
import subprocess
from pathlib import Path
from urllib.parse import unquote, urlsplit

ENV_KEYS = {
    "CUDA_VISIBLE_DEVICES", "CUDA_DEVICE_ORDER", "CUBLAS_WORKSPACE_CONFIG",
    "OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "BLIS_NUM_THREADS",
    "NUMEXPR_NUM_THREADS", "NVIDIA_TF32_OVERRIDE", "TORCH_ALLOW_TF32_CUBLAS_OVERRIDE",
    "PYTHONDONTWRITEBYTECODE", "TORCH_FORCE_WEIGHTS_ONLY_LOAD",
}
WHEEL_HOSTS = {
    "files.pythonhosted.org", "download.pytorch.org", "download-r2.pytorch.org",
    "pypi.nvidia.com",
}

def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()

def read_json(path):
    return json.loads(path.read_text())

def dump(path, value):
    with path.open("x") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, sort_keys=True)
        stream.write("\n")

def wheel_sources(cache, packages):
    specs = []
    for name, details in sorted(packages.items(), key=lambda item: item[0].lower()):
        version, tags = details["version"], set(details["tags"])
        regular = re.sub(r"[-_.]+", "-", name).lower()
        found = set()
        for record in cache.glob(f"**/{regular}/{version}-*.http"):
            raw = record.read_bytes()
            digest = set(re.findall(rb"Sha256[^0-9a-f]{0,8}([0-9a-f]{64})", raw))
            links = re.findall(rb'https://[A-Za-z0-9%._/+~-]+\.whl', raw)
            for link in links:
                url = link.decode("ascii")
                parsed = urlsplit(url)
                file = unquote(Path(parsed.path).name)
                filename_tags = file.removesuffix(".whl").rsplit("-", 3)[-3:]
                expanded = {"-".join(tag) for tag in product(*(x.split(".") for x in filename_tags))}
                if (parsed.netloc in WHEEL_HOSTS and tags == expanded
                        and file.replace("_", "-").lower().startswith(f"{regular}-{version}".lower())
                        and parsed.scheme == "https" and len(digest) == 1):
                    found.add((file, url, next(iter(digest)).decode("ascii")))
        exact = sorted(found)
        specs.append({"name": name, "version": version, "installed_tags": sorted(tags),
                      "sources": [{"filename": file, "url": url, "sha256": h} for file, url, h in exact],
                      "status": "PINNED_FROM_ORIGINAL_UV_WHEEL_RECORD" if exact else "UNRESOLVED"})
    return specs

PROBE = """
import importlib.metadata as md, json, platform, sys, torch
packages = {}
for dist in md.distributions():
    name = dist.metadata['Name']
    tags = [row.split(': ', 1)[1] for row in (dist.read_text('WHEEL') or '').splitlines() if row.startswith('Tag: ')]
    packages[name] = dict(version=dist.version, tags=tags)
print(json.dumps(dict(executable=sys.executable, base_executable=sys._base_executable,
    python=platform.python_version(), python_build=sys.version, arch=platform.machine(),
    torch=str(torch.__version__), cuda=torch.version.cuda, cudnn=torch.backends.cudnn.version(),
    git_revision=torch.version.git_version, packages=packages, gpu_visible=torch.cuda.is_available())))
"""

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("run", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    pid = read_json(args.run / "reports/supervisor_status.json")["worker_pid"]
    if not isinstance(pid, int):
        raise ValueError("No active worker")
    proc = Path("/proc") / str(pid)
    exe = (proc / "exe").resolve(strict=True)
    env_values = {}
    for entry in (proc / "environ").read_bytes().split(b"\0"):
        key, sep, value = entry.partition(b"=")
        if sep and key.decode(errors="replace") in ENV_KEYS:
            env_values[key.decode()] = value.decode(errors="replace")
    argv = [x.decode() for x in (proc / "cmdline").read_bytes().split(b"\0") if x]
    if not any(Path(arg) == args.run / "scripts/train_main.py" for arg in argv):
        raise ValueError("Active child is not the fixed trainer")
    invoked = Path(argv[0])
    if invoked.resolve() != exe:
        raise ValueError("Worker interpreter differs from argv")
    probe = json.loads(subprocess.check_output([str(invoked), "-B", "-c", PROBE],
        env={"PATH": "/usr/bin:/bin", "CUDA_VISIBLE_DEVICES": "", "PYTHONDONTWRITEBYTECODE": "1",
             "OMP_NUM_THREADS": "1", "OPENBLAS_NUM_THREADS": "1", "MKL_NUM_THREADS": "1"}, text=True))
    if probe["gpu_visible"]:
        raise ValueError("Runtime probe unexpectedly saw a GPU")
    probe["python_executable_sha256"] = sha(exe)
    shared = []
    for line in (proc / "maps").read_text().splitlines():
        fields = line.split(maxsplit=5)
        if len(fields) == 6:
            path = Path(fields[5])
            if path.name.startswith(("libcublas", "libcudnn", "libtorch_cuda", "libcuda.so", "libc.so")):
                shared.append(path.name)
    nvidia = subprocess.check_output(["nvidia-smi", "--query-gpu=index,name,uuid,driver_version,memory.total",
                                    "--format=csv,noheader"], text=True).splitlines()
    specs = wheel_sources(Path.home()/".cache/uv/wheels-v7", probe["packages"])
    args.out.mkdir(exist_ok=True)
    dump(args.out/"RUNTIME_LOCK.json", dict(probe, linux_release=Path("/etc/os-release").read_text(),
        glibc=subprocess.check_output(["getconf", "GNU_LIBC_VERSION"], text=True).strip(),
        wsl_kernel=Path("/proc/sys/kernel/osrelease").read_text().strip(), live_worker_pid=pid,
        live_worker_env=env_values, absent_live_env_keys=sorted(ENV_KEYS-env_values.keys()),
        live_worker_libraries=sorted(set(shared)), live_cpu_thread_status=[
            line for line in (proc/"status").read_text().splitlines()
            if line.startswith(("Threads:", "Cpus_allowed_list:"))], gpus=nvidia,
        precision={"dtype": "FP32", "TF32": False, "AMP": False, "deterministic_algorithms": True,
                   "cudnn_benchmark": False, "cudnn_deterministic": True, "torch_threads": 4,
                   "torch_interop_threads": 1, "basis": "verified frozen runner.seed_runtime and train functions"},
        version_probe="same running worker interpreter and environment package tree, CUDA disabled in probe",
        python_acquisition="uv-managed CPython; verify exact binary digest after installing CPython 3.13.5",
        wheel_artifacts_included=0))
    dump(args.out/"WHEEL_SOURCES.json", specs)
    with (args.out/"requirements.lock").open("x") as stream:
        for r in specs:
            pins = " ".join("--hash=sha256:" + h for h in sorted({s["sha256"] for s in r["sources"]}))
            stream.write(f"{r['name']}=={r['version']} {pins}".rstrip()+"\n")

if __name__ == "__main__":
    main()
