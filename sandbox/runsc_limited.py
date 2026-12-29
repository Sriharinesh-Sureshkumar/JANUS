#!/usr/bin/python3 -I
"""Starts gVisor inside a limited systemd scope. Installed by provision.sh.

gVisor asks the system-wide systemd for limits, which rootless Docker may not use. So
this reads the limits Docker wrote for the container and sets them through the user's
own systemd. A container without all limits is refused.
"""

import json
import os
import sys

RUNSC = "/usr/bin/runsc"
# Measured on 2026-12-29: gVisor used 31 threads for itself and about 2 for each process
# in the box. So the process limit is approximate, and passing it ends the whole box.
OWN_TASKS = 100
TASKS_PER_PROCESS = 2


def scope(config: dict) -> list[str]:
    limits = config["linux"]["resources"]
    memory, swap = limits["memory"]["limit"], limits["memory"]["swap"]
    processes = limits["pids"]["limit"]
    quota, period = limits["cpu"]["quota"], limits["cpu"]["period"]
    if min(memory, processes, quota, period) <= 0 or swap != memory:
        raise ValueError("every limit must be set, and swap must be off")
    tasks = processes * TASKS_PER_PROCESS + OWN_TASKS
    return [
        "/usr/bin/systemd-run", "--user", "--scope", "--quiet", "--collect",
        f"--property=MemoryMax={memory}", "--property=MemorySwapMax=0",
        f"--property=TasksMax={tasks}",
        f"--property=CPUQuota={100 * quota // period}%",
        "--",
    ]  # fmt: skip


def main() -> None:
    # The scope sets the limits, so gVisor must not try to.
    args = [a for a in sys.argv[1:] if a != "--systemd-cgroup"]
    command = [RUNSC, "--ignore-cgroups", *args]
    if "create" in args:
        try:
            bundle = args[args.index("--bundle") + 1]
            with open(os.path.join(bundle, "config.json"), encoding="utf-8") as file:
                command = scope(json.load(file)) + command
        except (KeyError, TypeError, ValueError, IndexError, OSError) as error:
            sys.exit(f"runsc_limited: refusing to start without limits: {error!r}")
    os.execv(command[0], command)


if __name__ == "__main__":
    main()
