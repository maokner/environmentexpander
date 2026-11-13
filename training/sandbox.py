"""Build a restricted container command. Never launches or pulls an image."""

import re


def worker_command(image, name):
    """Use a locally prepared image containing trusted tools and the JSON worker.

    The parent must enforce a wall deadline, bound pipes, kill/remove on failure,
    and send validated public input over stdin. No host mounts or secrets.
    """
    if not re.fullmatch(r"[a-z0-9./:_-]+@sha256:[a-f0-9]{64}", image):
        raise ValueError("image must be pinned by digest")
    if not re.fullmatch(r"ee-rollout-[a-z0-9-]{1,48}", name):
        raise ValueError("invalid unique rollout name")
    return [
        "docker",
        "run",
        "--rm",
        "--pull=never",
        "--name",
        name,
        "--network=none",
        "--read-only",
        "--user=65534:65534",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges:true",
        "--pids-limit=32",
        "--cpus=1",
        "--memory=512m",
        "--memory-swap=512m",
        "--ulimit",
        "nofile=64:64",
        "--ulimit",
        "core=0:0",
        "--tmpfs",
        "/tmp:rw,noexec,nosuid,nodev,size=64m,mode=1777",
        "--env",
        "CUDA_VISIBLE_DEVICES=",
        "--env",
        "PYTHONHASHSEED=0",
        "--interactive",
        "--entrypoint",
        "python",
        image,
        "-I",
        "-m",
        "episode_worker",
    ]
