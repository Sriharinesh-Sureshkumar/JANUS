"""Creates or repairs the sandbox system. Usage: uv run python sandbox/setup.py [FOLDER]

Touches only the WSL system named janus-sandbox. Safe to run again.
"""

import os
import subprocess
import sys
from pathlib import Path

from janus_agents.sandbox import DISTRO, IMAGE

ENV = {k: v for k, v in os.environ.items() if k != "WSLENV"} | {"WSL_UTF8": "1"}


def wsl(*args: str) -> None:
    command = ["wsl.exe", *args]
    subprocess.run(command, stdin=subprocess.DEVNULL, env=ENV, check=True)


def main() -> None:
    folder = Path(sys.argv[1] if len(sys.argv) > 1 else r"D:\WSL\janus-sandbox")
    listed = subprocess.run(
        ["wsl.exe", "--list", "--quiet"], env=ENV, capture_output=True
    )
    if DISTRO not in listed.stdout.decode().split():
        where = ("--name", DISTRO, "--location", str(folder))
        wsl("--install", "Ubuntu-24.04", *where, "--no-launch")

    as_root = ("-d", DISTRO, "-u", "root", "--exec")
    for name in ("provision.sh", "runsc_limited.py", "sweep.sh"):
        script = (Path(__file__).parent / name).read_bytes().replace(b"\r\n", b"\n")
        copy = ["wsl.exe", *as_root, "tee", f"/root/{name}"]
        subprocess.run(
            copy, input=script, env=ENV, check=True, stdout=subprocess.DEVNULL
        )
    wsl(*as_root, "bash", "/root/provision.sh", "system")
    wsl("--terminate", DISTRO)  # wsl.conf is only read at start
    wsl(*as_root, "bash", "/root/provision.sh", "docker", IMAGE)
    print("Sandbox ready. Prove it with: uv run pytest -m sandbox")


if __name__ == "__main__":
    main()
