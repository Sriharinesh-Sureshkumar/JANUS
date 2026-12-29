"""Runs one untrusted command in a locked, throwaway container.

The container lives in its own WSL system (see sandbox/setup.py), under rootless Docker.
Its output is untrusted too: a program can print anything and choose its own exit code.
"""

import json
import math
import os
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass

DISTRO = "janus-sandbox"
# python:3.12-slim on 2026-12-29
IMAGE = "python@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76"

GVISOR = "runsc"  # the default, see D-008
PLAIN = "runc"  # only for projects that do not work with gVisor
START_SECONDS = 20  # to start a box, before the command's own time begins

_WSL = ["wsl.exe", "-d", DISTRO, "-u", "sandbox", "--cd", "/", "--exec"]
_DOCKER = [*_WSL, "env", "DOCKER_HOST=unix:///run/user/1000/docker.sock", "docker"]
_REQUIRED = {
    "CgroupDriver": "systemd",
    "CgroupVersion": "2",
    "MemoryLimit": True,
    "SwapLimit": True,
    "PidsLimit": True,
    "CpuCfsQuota": True,
}


class SandboxError(RuntimeError):
    """The sandbox itself failed, so nothing is known about the command."""


@dataclass(frozen=True)
class Limits:
    seconds: float = 60
    memory_mb: int = 1024
    cpus: float = 2
    processes: int = 128  # approximate under gVisor, which also does not count threads
    # A quarter is /dev/shm, the rest /tmp. Held in memory, so it counts there too.
    disk_mb: int = 256
    output_bytes: int = 1_000_000

    def __post_init__(self) -> None:
        # Docker reads 0 or less as "no limit".
        for name, value in vars(self).items():
            if not (math.isfinite(value) and value > 0):
                raise ValueError(f"{name} must be a positive number, not {value}")
        if self.disk_mb < 2 or self.cpus < 0.01:  # smaller values round to no limit
            raise ValueError("disk_mb must be at least 2, and cpus at least 0.01")


@dataclass(frozen=True)
class Result:
    exit_code: int | None  # None when the command was stopped, so it proves nothing
    stdout: bytes
    stderr: bytes
    runtime: str  # results are comparable only when this is the same
    stopped_for: str | None = None  # "time", "output", "memory" or "crash"


def _env() -> dict[str, str]:
    # WSLENV would copy Windows variables into Linux.
    return {k: v for k, v in os.environ.items() if k != "WSLENV"} | {"WSL_UTF8": "1"}


def _docker(*args: str, timeout: float = 30) -> subprocess.CompletedProcess[bytes]:
    try:
        return subprocess.run(
            [*_DOCKER, *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            env=_env(),
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise SandboxError(f"Docker did not answer: {error}") from error


def _json(text: bytes) -> dict:
    try:
        return json.loads(text)
    except ValueError as error:
        raise SandboxError(f"Unreadable answer: {text[:200]!r}") from error


def check_info(info: dict) -> None:
    """Rootless Docker silently ignores limits it cannot apply. Refuse to run then."""
    wrong = {k: info.get(k) for k, v in _REQUIRED.items() if info.get(k) != v}
    if wrong:
        raise SandboxError(f"Docker cannot enforce the limits: {wrong}")
    options = info.get("SecurityOptions") or []
    if "name=rootless" not in options:
        raise SandboxError("Docker is not rootless")
    if not any(o.startswith("name=seccomp") and "unconfined" not in o for o in options):
        raise SandboxError("Docker has no system call filter")


def _docker_start_id() -> str:
    """Changes whenever Docker or Linux restarts. Also checks the clean-up timer."""
    command = ["env", "XDG_RUNTIME_DIR=/run/user/1000", "systemctl", "--user", "show"]
    names = ["docker.service", "janus-sweep.timer"]
    try:
        reply = subprocess.run(
            [*_WSL, *command, "--property=ActiveState,InvocationID", *names],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            env=_env(),
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise SandboxError(f"Linux did not answer: {error}") from error
    text = reply.stdout.decode("utf-8", "replace")
    ids = [x.split("=")[1] for x in text.split() if x.startswith("InvocationID=")]
    if text.split().count("ActiveState=active") != 2 or len(ids) != 2 or not ids[0]:
        raise SandboxError(f"Docker or the clean-up timer is not running: {text}")
    return ids[0]


def wait_until_ready(seconds: float = 60) -> str:
    """Start the WSL system if needed, check its limits, and return its start ID."""
    deadline = time.monotonic() + seconds
    problem = "no answer"
    while time.monotonic() < deadline:
        try:
            start_id = _docker_start_id()
            reply = _docker("info", "--format", "{{json .}}")
        except SandboxError as error:
            problem = str(error)
        else:
            if reply.returncode == 0:
                info = _json(reply.stdout)
                if not info.get("ServerErrors"):
                    check_info(info)
                    return start_id
            problem = (reply.stderr or reply.stdout).decode("utf-8", "replace")[-500:]
        time.sleep(1)
    raise SandboxError(f"The sandbox did not start: {problem}")


def run_args(name: str, limits: Limits, runtime: str = GVISOR) -> list[str]:
    """The docker options that make up the walls."""
    memory = f"{limits.memory_mb}m"
    shared = max(1, limits.disk_mb // 4)
    tmpfs = f"rw,nosuid,nodev,size={limits.disk_mb - shared}m,mode=1777"
    # After this many seconds, sandbox/sweep.sh removes the box even if JANUS has died.
    lifetime = math.ceil(START_SECONDS + limits.seconds + 10)
    return [
        "run", "--interactive", "--init", "--pull=never",
        f"--name={name}", "--hostname=box", "--log-driver=none",
        f"--label=janus.seconds={lifetime}", f"--shm-size={shared}m",
        f"--runtime={runtime}",
        "--network=none",
        "--read-only", f"--tmpfs=/tmp:{tmpfs}", "--workdir=/tmp",
        "--user=65534:65534", "--cap-drop=ALL", "--security-opt=no-new-privileges",
        f"--memory={memory}", f"--memory-swap={memory}",
        f"--cpus={limits.cpus}", f"--pids-limit={limits.processes}",
        "--ulimit=core=0", "--ulimit=nofile=1024:1024",
        "--env=HOME=/tmp",
    ]  # fmt: skip


def _remove(name: str) -> None:
    for _ in range(10):  # Docker may be restarting
        reply = _docker("rm", "--force", name)
        if not reply.returncode or b"No such container" in reply.stderr:
            return
        time.sleep(1)
    raise SandboxError(f"Container {name} could not be removed")


def _final_state(name: str) -> dict:
    """What Docker recorded. The connection to a box can break while it lives on."""
    reply = _docker("inspect", "--format", "{{json .State}}", name)
    if reply.returncode:
        raise SandboxError(f"Container {name} is gone, so its result is unknown")
    state = _json(reply.stdout)
    if state.get("Status") != "exited" or state.get("Error"):
        raise SandboxError(f"The box did not end properly: {state}")
    return state


def run(
    command: list[str],
    stdin: bytes = b"",
    limits: Limits | None = None,
    runtime: str = GVISOR,
) -> Result:
    """Run command in a new container. SandboxError means the sandbox itself failed."""
    limits = limits or Limits()
    start_id = wait_until_ready()
    name = f"janus-{uuid.uuid4().hex}"
    # The box prints one random marker before the command and one after it. Without the
    # first, the command never ran. Without the second, the box died around it. A
    # program can forge the second, but that only lets it choose its exit code.
    first, last = uuid.uuid4().hex.encode(), uuid.uuid4().hex.encode()
    script = (
        f'printf {first.decode()} >&2; env -- "$@"; code=$?; '
        f"printf {last.decode()} >&2; exit $code"
    )
    try:
        process = subprocess.Popen(
            [*_DOCKER, *run_args(name, limits, runtime), IMAGE]
            + ["sh", "-c", script, "sh", *command],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=_env(),
        )
    except (OSError, ValueError) as error:
        raise SandboxError(f"Docker could not be called: {error}") from error
    output = {"stdout": bytearray(), "stderr": bytearray()}
    allowed = limits.output_bytes + len(first) + len(last)
    lock = threading.Lock()
    too_much = threading.Event()

    def feed() -> None:
        try:
            process.stdin.write(stdin)
            process.stdin.close()
        except OSError:
            pass  # the command ended without reading its input

    def collect(stream, key: str) -> None:
        while chunk := stream.read1(65536):
            with lock:
                room = allowed - sum(map(len, output.values()))
                output[key] += chunk[:room]
                if len(chunk) > room:
                    too_much.set()
                    return

    threads = [
        threading.Thread(target=feed, daemon=True),
        threading.Thread(target=collect, args=(process.stdout, "stdout"), daemon=True),
        threading.Thread(target=collect, args=(process.stderr, "stderr"), daemon=True),
    ]
    finished = started = False
    state = {}
    try:
        for thread in threads:
            thread.start()
        deadline = time.monotonic() + START_SECONDS
        while process.poll() is None and not too_much.is_set():
            if not started and output["stderr"].startswith(first):
                started = True
                deadline = time.monotonic() + limits.seconds
            if time.monotonic() > deadline:
                break
            time.sleep(0.02)
        finished = process.poll() is not None and not too_much.is_set()
        if finished:
            for thread in threads[1:]:
                thread.join(timeout=10)
            if any(thread.is_alive() for thread in threads[1:]):
                raise SandboxError("Output did not end after the command stopped")
            finished = not too_much.is_set()
        if finished and output["stderr"].startswith(first):
            state = _final_state(name)
            same = _docker_start_id() == start_id
            if not same or state["ExitCode"] != process.returncode:
                raise SandboxError("Docker or its connection was lost during the run")
    finally:
        process.kill()
        _remove(name)
    for thread in threads[1:]:
        thread.join(timeout=10)

    with lock:
        stdout, stderr = bytes(output["stdout"]), bytes(output["stderr"])
    if not stderr.startswith(first):
        detail = stderr.decode("utf-8", "replace")[-500:]
        raise SandboxError(f"The command never started: {detail}")
    stderr = stderr[len(first) :]
    ended_normally = last in stderr
    stderr = stderr.replace(last, b"")
    if not finished:
        reason = "output" if too_much.is_set() else "time"
    elif state["OOMKilled"]:
        reason = "memory"
    elif not ended_normally:
        reason = "crash"
    else:
        return Result(state["ExitCode"], stdout, stderr, runtime)
    return Result(None, stdout[: limits.output_bytes], stderr, runtime, reason)
