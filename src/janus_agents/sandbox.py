"""Runs one untrusted command in a locked, throwaway container.

A project's files are copied in, never shared. Its packages are installed beforehand, in
another box, which is the only kind with network access and never holds project code.

The container lives in its own WSL system (see sandbox/setup.py), under rootless Docker.
Its output is untrusted too: a program can print anything and choose its own exit code.
"""

import hashlib
import io
import json
import math
import os
import re
import sqlite3
import subprocess
import tarfile
import tempfile
import threading
import time
import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

DISTRO = "janus-sandbox"
# python:3.12-slim on 2026-12-29
IMAGE = "python@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76"

GVISOR = "runsc"  # the default, see D-008
PLAIN = "runc"  # only for projects that do not work with gVisor
START_SECONDS = 20  # to start a box and copy files in, before the command's time

INDEX = "https://pypi.org/simple"  # the only place packages come from
REPOSITORY = "janus-packages"  # images with packages are saved under this name
# A name, extras, versions and a marker. No addresses, paths or options: the list
# comes from the untrusted project.
_REQUIREMENT = re.compile(
    r"[A-Za-z0-9]([A-Za-z0-9._-]*[A-Za-z0-9])?"
    r" *(\[[A-Za-z0-9._, -]*\])?"
    r" *([<>=!~]=?=? *[A-Za-z0-9.*+!_-]+ *(, *[<>=!~]=?=? *[A-Za-z0-9.*+!_-]+ *)*)?"
    r"(;[A-Za-z0-9 ._<>=!~()'\"+*-]+)?"
)
# Packages may carry copies of others inside them, which do not count.
_INSTALLED = re.compile(
    r"lib/python3\.\d+/site-packages/([\w.+!-]+)\.dist-info/METADATA", re.ASCII
)
_PROBE = "import sys, urllib.request as u; u.urlopen(sys.argv[1], timeout=20)"
_NO_INDEX = 75
_RETRIED = re.compile(rb"^WARNING: Retrying \(Retry\(", re.MULTILINE)
_IMAGE_ID = re.compile(r"(python@)?sha256:[0-9a-f]{64}")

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


class PackagesError(RuntimeError):
    """The packages could not be installed, for the reason given."""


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
    image: str = IMAGE


@dataclass(frozen=True)
class Packages:
    image: str  # pass this to run()
    versions: tuple[str, ...]  # what was installed, such as "pytest-9.2.0"


def _env() -> dict[str, str]:
    # WSLENV would copy Windows variables into Linux.
    return {k: v for k, v in os.environ.items() if k != "WSLENV"} | {"WSL_UTF8": "1"}


def _docker(
    *args: str, timeout: float = 30, stdin: bytes = b""
) -> subprocess.CompletedProcess[bytes]:
    try:
        return subprocess.run(
            [*_DOCKER, *args],
            input=stdin,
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


def run_args(
    name: str, limits: Limits, runtime: str = GVISOR, network: bool = False
) -> list[str]:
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
        "--network=bridge" if network else "--network=none",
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


def _pack(files: Mapping[str, bytes], last: str) -> bytes:
    """A tar archive of the files, with an empty file named last at the end."""
    packed = io.BytesIO()
    with tarfile.open(fileobj=packed, mode="w", format=tarfile.PAX_FORMAT) as archive:
        for name, data in [*files.items(), (last, b"")]:
            parts = name.split("/")
            if "\0" in name or not {"", ".", ".."}.isdisjoint(parts):
                raise ValueError(f"not a path inside the project: {name!r}")
            if any(len(part.encode()) > 255 for part in parts):
                raise ValueError(f"a name is too long for Linux: {name!r}")
            entry = tarfile.TarInfo(name)
            entry.size, entry.mode, entry.mtime = len(data), 0o644, 1_600_000_000
            archive.addfile(entry, io.BytesIO(data))
    return packed.getvalue()


def run(
    command: list[str],
    stdin: bytes = b"",
    limits: Limits | None = None,
    runtime: str = GVISOR,
    image: str = IMAGE,
    files: Mapping[str, bytes] | None = None,
) -> Result:
    """Run command in a new container. SandboxError means the sandbox itself failed.

    With files, they are copied to /tmp/project, where the command then starts. It gets
    no input.
    """
    if not command or not command[0] or "=" in command[0]:
        raise ValueError(f"not a command: {command!r}")  # env would not start it
    if not _IMAGE_ID.fullmatch(image):
        raise ValueError(f"the image must be named by its fingerprint: {image!r}")
    if files is None:
        return _run(command, stdin, limits, runtime, image)
    if stdin:
        raise ValueError("a command with files cannot have input too")
    # The last file shows that the whole archive arrived.
    last = f"janus-{uuid.uuid4().hex}"
    unpack = (
        f"/bin/mkdir /tmp/project && cd /tmp/project && /bin/tar -x && /bin/rm {last}"
    )
    return _run(command, _pack(files, last), limits, runtime, image, unpack)


def _run(
    command: list[str],
    stdin: bytes,
    limits: Limits | None,
    runtime: str,
    image: str,
    prepare: str = "",
    network: bool = False,
) -> Result:
    limits = limits or Limits()
    start_id = wait_until_ready()
    name = f"janus-{uuid.uuid4().hex}"
    # The box prints one random marker before the command and one after it. Without the
    # first, the command never ran. Without the second, the box died around it. A
    # program can forge the second, but that only lets it choose its exit code.
    first, last = uuid.uuid4().hex.encode(), uuid.uuid4().hex.encode()
    # Full paths, because a package may bring its own programs with the same names.
    before, no_input = (
        (f"{{ {prepare}; }} || exit 1; ", "</dev/null") if prepare else ("", "")
    )
    script = (
        f"{before}printf {first.decode()} >&2; "
        f'/usr/bin/env -- "$@" {no_input}; code=$?; '
        f"printf {last.decode()} >&2; exit $code"
    )
    try:
        process = subprocess.Popen(
            [*_DOCKER, *run_args(name, limits, runtime, network), image]
            + ["/bin/sh", "-c", script, "sh", *command],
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
        return Result(state["ExitCode"], stdout, stderr, runtime, image=image)
    stdout = stdout[: limits.output_bytes]
    return Result(None, stdout, stderr, runtime, reason, image)


INSTALL_LIMITS = Limits(
    seconds=600, memory_mb=4096, disk_mb=3072, output_bytes=1_000_000_000
)


def install_packages(
    requirements: list[str],
    limits: Limits = INSTALL_LIMITS,
    runtime: str = GVISOR,
) -> Packages:
    """Return an image with these packages, and with everything they need.

    The same list gives the same image every time, even after newer versions come out.
    Installing ready-built packages runs none of their code.
    """
    for text in requirements:
        if not _REQUIREMENT.fullmatch(text):
            raise PackagesError(f"Only names and versions are allowed, not {text!r}")
    wanted = sorted(set(requirements))
    if not wanted:
        return Packages(IMAGE, ())
    if sum(map(len, wanted)) + len(wanted) > 15_000:  # Windows allows about 32,000
        raise PackagesError("The package list is too long")
    key = hashlib.sha256(json.dumps([1, IMAGE, INDEX, wanted]).encode()).hexdigest()
    tag = f"{REPOSITORY}:{key}"
    wait_until_ready()
    if known := _find_packages(tag):
        return known
    with _only_one_install(key, limits.seconds + 1000):
        # Another JANUS may have finished the same list in the meantime.
        return _find_packages(tag) or _install(wanted, limits, runtime, tag)


@contextmanager
def _only_one_install(key: str, seconds: float) -> Iterator[None]:
    """Wait until no other JANUS on this machine installs the same list.

    An SQLite file is the lock. It stays empty, works on every system, and Windows or
    Linux frees it when JANUS ends, however that happens.
    """
    path = Path(tempfile.gettempdir()) / f"janus-install-{key}.lock"
    try:
        lock = sqlite3.connect(path, timeout=seconds, isolation_level=None)
    except sqlite3.Error as error:
        raise SandboxError(f"Cannot open {path}: {error}") from error
    try:
        try:
            lock.execute("BEGIN EXCLUSIVE")
        except sqlite3.Error as error:
            raise SandboxError(f"The install lock was not free: {error}") from error
        yield
    finally:
        lock.close()


def _install(wanted: list[str], limits: Limits, runtime: str, tag: str) -> Packages:
    last = f"janus-{uuid.uuid4().hex}"
    pip = (
        f"mkdir /tmp/new && : > /tmp/{last} && "
        "pip install --isolated --no-input --disable-pip-version-check --no-cache-dir "
        "--progress-bar=off --ignore-installed --only-binary=:all: "
        f'--index-url={INDEX} --prefix=/tmp/new -- "$@" >&2 || '
        # Was it the packages, or is the index itself out of reach?
        f"{{ python -I -c '{_PROBE}' {INDEX}/pip/ && exit 1; exit {_NO_INDEX}; }}; "
        f"exec /bin/tar -c -C /tmp/new . -C /tmp {last}"
    )
    command = ["/bin/sh", "-c", pip, "sh", *wanted]
    result = _run(command, b"", limits, runtime, IMAGE, network=True)
    if result.exit_code != 0:
        why = result.stopped_for or result.stderr.decode("utf-8", "replace")[-2000:]
        if result.exit_code == _NO_INDEX or _RETRIED.search(result.stderr):
            raise SandboxError(f"The package index could not be reached: {why}")
        raise PackagesError(f"The packages could not be installed: {why}")
    archive, versions = _clean_archive(result.stdout, last)
    return _save_image(archive, versions, tag, last)


def _find_packages(name: str) -> Packages | None:
    reply = _docker("image", "inspect", "--format", "{{json .}}", name)
    if reply.returncode:
        if b"No such image" in reply.stderr:
            return None
        raise SandboxError(f"Docker could not look for {name}: {reply.stderr!r}")
    facts = _json(reply.stdout)
    labels = facts["Config"].get("Labels") or {}
    return Packages(facts["Id"], tuple(labels.get("janus.packages", "").split()))


def _clean_archive(data: bytes, last: str) -> tuple[bytes, tuple[str, ...]]:
    """Keep only normal files and folders, owned by the administrator.

    Reading stops silently at damage, so the file named last must be the final one.
    """
    versions = set()
    name = ""
    cleaned = io.BytesIO()
    try:
        with (
            tarfile.open(fileobj=io.BytesIO(data)) as old,
            tarfile.open(fileobj=cleaned, mode="w", format=tarfile.PAX_FORMAT) as new,
        ):
            for entry in old:
                name = entry.name.removeprefix("./")
                if name == ".":
                    continue
                if name.startswith("/") or ".." in name.split("/"):
                    raise SandboxError(f"A package has an unsafe path: {name!r}")
                if not (entry.isfile() or entry.isdir()):
                    raise SandboxError(f"A package has a special file: {name!r}")
                if found := _INSTALLED.fullmatch(name):
                    versions.add(found[1])
                clean = tarfile.TarInfo(name)
                clean.type, clean.size = entry.type, entry.size
                clean.mtime = int(entry.mtime)  # compiled files record it
                is_program = entry.isdir() or entry.mode & 0o111
                clean.mode = 0o755 if is_program else 0o644
                new.addfile(clean, old.extractfile(entry) if entry.isfile() else None)
    except tarfile.TarError as error:
        raise SandboxError(f"The installed packages are unreadable: {error}") from error
    if name != last:
        raise SandboxError("The installed packages did not arrive completely")
    return cleaned.getvalue(), tuple(sorted(versions))


def _save_image(
    archive: bytes, versions: tuple[str, ...], tag: str, last: str
) -> Packages:
    """Add the files to a copy of the image. Nothing is started for this."""
    name = f"janus-{uuid.uuid4().hex}"
    try:
        label = "--label=janus.seconds=1000"
        made = ["create", "--pull=never", "--network=none", label, f"--name={name}"]
        _must(_docker(*made, IMAGE, "true"))
        _must(_docker("cp", "-", f"{name}:/usr/local", stdin=archive, timeout=300))
        # The final file is there only if all the others are.
        _must(_docker("cp", f"{name}:/usr/local/{last}", "-"))
        change = f'LABEL janus.packages="{" ".join(versions)}"'
        reply = _docker("commit", f"--change={change}", name, tag, timeout=300)
        _must(reply)
    finally:
        _remove(name)
    saved = _find_packages(reply.stdout.decode().strip())
    if saved is None or saved.versions != versions:
        raise SandboxError("The image with the packages was not saved")
    return saved


def _must(reply: subprocess.CompletedProcess[bytes]) -> None:
    if reply.returncode:
        raise SandboxError(f"Docker refused: {reply.stderr.decode('utf-8', 'replace')}")
