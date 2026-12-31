"""Checks of the sandbox module that need no sandbox."""

import copy
import importlib.util
import io
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

from janus_agents import sandbox
from janus_agents.sandbox import (
    IMAGE,
    Limits,
    PackagesError,
    SandboxError,
    check_info,
    install_packages,
    run,
    run_args,
)

GOOD = {
    "CgroupDriver": "systemd",
    "CgroupVersion": "2",
    "MemoryLimit": True,
    "SwapLimit": True,
    "PidsLimit": True,
    "CpuCfsQuota": True,
    "SecurityOptions": ["name=seccomp,profile=builtin", "name=rootless"],
}


def test_good_docker_is_accepted():
    check_info(GOOD)


@pytest.mark.parametrize(
    "change",
    [
        {"CgroupDriver": "none"},
        {"CgroupVersion": "1"},
        {"MemoryLimit": False},
        {"SwapLimit": False},
        {"PidsLimit": False},
        {"CpuCfsQuota": False},
        {"SecurityOptions": ["name=seccomp,profile=builtin"]},
        {"SecurityOptions": ["name=rootless"]},
        {"SecurityOptions": ["name=rootless", "name=seccomp,profile=unconfined"]},
        {"SecurityOptions": None},
    ],
)
def test_docker_without_working_walls_is_refused(change):
    with pytest.raises(SandboxError):
        check_info(GOOD | change)


def test_every_wall_is_in_the_command():
    args = run_args("x", Limits(memory_mb=64, cpus=0.5, processes=9, disk_mb=8))
    assert {
        "--runtime=runsc",
        "--network=none", "--read-only", "--cap-drop=ALL", "--user=65534:65534",
        "--security-opt=no-new-privileges", "--memory=64m", "--memory-swap=64m",
        "--cpus=0.5", "--pids-limit=9", "--pull=never", "--log-driver=none",
    } <= set(args)  # fmt: skip
    assert any(a.startswith("--tmpfs=/tmp:") and "size=6m" in a for a in args)
    assert "--shm-size=2m" in args
    assert "--label=janus.seconds=90" in args
    openings = ("--volume", "-v", "--mount", "--privileged")
    assert not any(a.startswith(openings) for a in args)


@pytest.mark.parametrize(
    "name", ["seconds", "memory_mb", "cpus", "processes", "disk_mb", "output_bytes"]
)
@pytest.mark.parametrize("value", [0, -1, float("inf"), float("nan")])
def test_limits_that_would_remove_a_wall_are_refused(name, value):
    with pytest.raises(ValueError):
        Limits(**{name: value})


def test_a_processor_limit_that_rounds_to_nothing_is_refused():
    with pytest.raises(ValueError):
        Limits(cpus=0.000000001)


def test_image_is_pinned():
    assert "@sha256:" in IMAGE


def test_only_the_install_box_has_a_network():
    closed, opened = (run_args("x", Limits(), network=n) for n in (False, True))
    assert set(closed) - set(opened) == {"--network=none"}
    assert set(opened) - set(closed) == {"--network=bridge"}


@pytest.fixture
def no_docker(monkeypatch):
    def refuse(*_, **__):
        raise AssertionError("Docker was called")

    monkeypatch.setattr(sandbox, "wait_until_ready", refuse)
    monkeypatch.setattr(sandbox, "_docker", refuse)


@pytest.mark.parametrize(
    "image", ["python", "python:3.12", "--privileged", "", IMAGE + "\n", "sha256:abc"]
)
def test_an_image_without_a_fingerprint_is_refused(no_docker, image):
    with pytest.raises(ValueError, match="fingerprint"):
        run(["true"], image=image)


@pytest.mark.parametrize("name", ["", "/etc/x", "../x", "a/../x", "a//b", "./a", "a\0"])
def test_files_outside_the_project_are_refused(no_docker, name):
    with pytest.raises(ValueError, match="inside the project"):
        run(["true"], files={name: b""})


def test_names_that_linux_cannot_hold_are_refused(no_docker):
    for name in ("\u0928" * 90, "\ud800"):
        with pytest.raises(ValueError):
            run(["true"], files={name: b""})


@pytest.mark.parametrize("command", [[], [""], ["A=1"], ["A=1", "python"]])
def test_a_call_without_a_command_is_refused(no_docker, command):
    with pytest.raises(ValueError, match="not a command"):
        run(command)


def test_files_and_input_together_are_refused(no_docker):
    with pytest.raises(ValueError, match="input"):
        run(["true"], b"input", files={"a": b""})


@pytest.mark.parametrize(
    "text",
    [
        "", " ", "-r x.txt", "--index-url=http://evil", "-e .", ".", "./x", "/tmp/x",
        "x @ https://evil/x.whl", "https://evil/x.whl", "git+https://evil/x", "a b",
        "x; $(id)", "x $(id)", "x`id`", "x\ny", "x\n", "x==1 --pre", "x>=1,", "x[a",
        "x --hash=sha256:0", "a/b", "file:x", "x==1 y",
    ],
)  # fmt: skip
def test_package_lists_with_anything_but_names_are_refused(no_docker, text):
    with pytest.raises(PackagesError, match="Only names and versions"):
        install_packages(["pytest", text])


@pytest.mark.parametrize(
    "text",
    [
        "pytest", "a", "ruamel.yaml", "typing_extensions", "pytest>=8", "x==1.*",
        "x ~= 1.2", "x>=1,<2", "x >= 1.0 , != 1.5", "uvicorn[standard]>=0.3",
        "x[a, b]", "x===1.0+local", "x==1!2.0rc1",
        "tomli>=1; python_version < '3.11'", 'x>1; sys_platform == "win32"',
    ],
)  # fmt: skip
def test_normal_package_names_are_accepted(text):
    assert sandbox._REQUIREMENT.fullmatch(text)


def test_a_very_long_package_list_is_refused(no_docker):
    with pytest.raises(PackagesError, match="too long"):
        install_packages([f"package-{number}" for number in range(3000)])


def test_the_saved_image_depends_on_everything_that_matters(monkeypatch):
    names = []

    def find(name):
        names.append(name)
        return sandbox.Packages(IMAGE, ("x",))

    monkeypatch.setattr(sandbox, "wait_until_ready", lambda: "")
    monkeypatch.setattr(sandbox, "_find_packages", find)
    install_packages(["a", "b"])
    install_packages(["b", "a", "a"])
    assert names[0] == names[1]
    install_packages(["a"])
    monkeypatch.setattr(sandbox, "INDEX", "https://other")
    install_packages(["a", "b"])
    monkeypatch.setattr(sandbox, "IMAGE", "other")
    install_packages(["a", "b"])
    assert len(set(names)) == 4


def test_an_install_waits_for_the_same_one(tmp_path, monkeypatch):
    monkeypatch.setattr(sandbox.tempfile, "gettempdir", lambda: str(tmp_path))
    with sandbox._only_one_install("a", 1):
        with sandbox._only_one_install("b", 0.1):  # another list is not affected
            pass
        with pytest.raises(SandboxError, match="not free"):
            with sandbox._only_one_install("a", 0.1):
                pass
    with pytest.raises(KeyError):
        with sandbox._only_one_install("a", 0.1):
            raise KeyError
    with sandbox._only_one_install("a", 0.1):
        pass


def test_a_killed_janus_does_not_block_an_install(tmp_path, monkeypatch):
    monkeypatch.setattr(sandbox.tempfile, "gettempdir", lambda: str(tmp_path))
    code = f"""
import sys, time
from janus_agents import sandbox
sandbox.tempfile.gettempdir = lambda: {str(tmp_path)!r}
with sandbox._only_one_install("a", 1):
    print("locked", flush=True)
    time.sleep(60)
"""
    other = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE)
    try:
        assert other.stdout.readline().strip() == b"locked"
        with pytest.raises(SandboxError, match="not free"):
            with sandbox._only_one_install("a", 0.1):
                pass
    finally:
        other.kill()
        other.communicate()
    with sandbox._only_one_install("a", 5):
        pass


def test_no_packages_means_the_plain_image(no_docker):
    assert install_packages([]) == sandbox.Packages(IMAGE, ())


LAST = ("last", {})


def archive(*entries) -> bytes:
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w") as made:
        for name, changes in entries:
            entry = tarfile.TarInfo(name)
            for key, value in changes.items():
                setattr(entry, key, value)
            made.addfile(entry, io.BytesIO(b"x" * entry.size))
    return data.getvalue()


@pytest.mark.parametrize(
    ("name", "changes"),
    [
        ("../x", {}),
        ("./lib/../../x", {}),
        ("/etc/x", {}),
        ("x", {"type": tarfile.SYMTYPE, "linkname": "/etc/passwd"}),
        ("x", {"type": tarfile.LNKTYPE, "linkname": "/etc/passwd"}),
        ("x", {"type": tarfile.CHRTYPE}),
        ("x", {"type": tarfile.FIFOTYPE}),
    ],
)
def test_strange_package_files_are_refused(name, changes):
    with pytest.raises(SandboxError, match="unsafe path|special file"):
        sandbox._clean_archive(archive(("ok", {}), (name, changes), LAST), "last")


def test_package_files_lose_their_owner_and_special_rights():
    kept = {"size": 3, "mtime": 5}
    odd = {"uid": 5, "gid": 6, "uname": "me"}
    info = "./lib/python3.12/site-packages/PyTest-9.2.0.dist-info/METADATA"
    inner = "./lib/python3.12/site-packages/x/_vendor/Y-1.dist-info/METADATA"
    data, versions = sandbox._clean_archive(
        archive(
            (".", {"type": tarfile.DIRTYPE}),
            ("./bin/run", {"mode": 0o6777} | kept | odd),
            (info, {"mode": 0o666} | kept),
            (inner, kept),
            LAST,
        ),
        "last",
    )
    with tarfile.open(fileobj=io.BytesIO(data)) as cleaned:
        facts = [
            (e.name, e.mode, e.size, e.mtime, e.uid, e.gid, e.uname) for e in cleaned
        ][:2]
    assert facts == [
        ("bin/run", 0o755, 3, 5, 0, 0, ""),
        (info[2:], 0o644, 3, 5, 0, 0, ""),
    ]
    assert versions == ("PyTest-9.2.0",)


def test_unreadable_package_files_are_refused():
    with pytest.raises(SandboxError, match="unreadable"):
        sandbox._clean_archive(b"not an archive" * 100, "last")


def test_package_files_that_arrive_in_part_are_refused():
    whole = archive(("a", {"size": 5}), ("b", {"size": 5}), LAST)
    sandbox._clean_archive(whole, "last")
    damaged = bytearray(whole)
    damaged[1024] ^= 1  # the start of the second file's entry
    for data in (whole[:1024], whole[:2048], bytes(damaged)):
        with pytest.raises(SandboxError, match="completely|unreadable"):
            sandbox._clean_archive(data, "last")


LAUNCHER = Path(__file__).parents[1] / "sandbox" / "runsc_limited.py"
spec = importlib.util.spec_from_file_location("runsc_limited", LAUNCHER)
runsc_limited = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runsc_limited)

CONFIG = {
    "linux": {
        "resources": {
            "memory": {"limit": 1000, "swap": 1000},
            "pids": {"limit": 10},
            "cpu": {"quota": 50000, "period": 100000},
        }
    }
}


def test_gvisor_launcher_sets_every_limit():
    assert {
        "--property=MemoryMax=1000",
        "--property=MemorySwapMax=0",
        "--property=TasksMax=120",
        "--property=CPUQuota=50%",
    } <= set(runsc_limited.scope(CONFIG))


@pytest.mark.parametrize(
    "path",
    [("memory", "limit"), ("memory", "swap"), ("pids", "limit"), ("cpu", "quota")],
)
@pytest.mark.parametrize("value", [None, 0, -1, "missing"])
def test_gvisor_launcher_refuses_a_missing_limit(path, value):
    config = copy.deepcopy(CONFIG)
    group = config["linux"]["resources"][path[0]]
    if value == "missing":
        del group[path[1]]
    else:
        group[path[1]] = value
    with pytest.raises((KeyError, TypeError, ValueError)):
        runsc_limited.scope(config)
