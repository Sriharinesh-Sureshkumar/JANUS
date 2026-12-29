"""Checks of the sandbox module that need no sandbox."""

import copy
import importlib.util
from pathlib import Path

import pytest

from janus_agents.sandbox import IMAGE, Limits, SandboxError, check_info, run_args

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
