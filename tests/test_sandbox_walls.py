"""Attacks on each sandbox wall. Needs the real sandbox: uv run pytest -m sandbox

These fail, not skip, when the sandbox is missing. Where possible, a control shows that
the attack works without the wall, so a pass cannot come from a broken attack.
"""

import base64
import dataclasses
import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from janus_agents import sandbox
from janus_agents.sandbox import IMAGE, Limits, install_packages, run

pytestmark = pytest.mark.sandbox
# Set JANUS_SANDBOX_RUNTIME=runc to attack plain Docker instead of gVisor.
RUNTIME = os.environ.get("JANUS_SANDBOX_RUNTIME") or sandbox.GVISOR

CONNECT = """
import socket
try:
    socket.create_connection(("1.1.1.1", 443), timeout=5)
    print("connected")
except OSError as error:
    print("blocked", error.errno)
"""


def python(code: str, **limits) -> sandbox.Result:
    return run(["python", "-I", "-"], code.encode(), Limits(**limits), RUNTIME)


def lines(result: sandbox.Result) -> list[str]:
    assert result.exit_code == 0, result
    return result.stdout.decode().split("\n")[:-1]


def containers() -> bytes:
    reply = sandbox._docker("ps", "--all", "--quiet", "--filter=name=janus-")
    assert reply.returncode == 0
    return reply.stdout.strip()


def in_wsl(*command: str, stdin: bytes = b""):
    sandbox.wait_until_ready()
    return subprocess.run(
        [*sandbox._WSL, *command],
        input=stdin,
        capture_output=True,
        env=sandbox._env(),
        timeout=60,
    )


def test_normal_code_runs():
    result = python(
        "import sys; print('hello'); print('oops', file=sys.stderr); sys.exit(7)"
    )
    assert (result.exit_code, result.stdout, result.stderr) == (
        7,
        b"hello\n",
        b"oops\n",
    )
    assert containers() == b""


def test_the_intended_runtime_is_used():
    code = "import platform; print(platform.release())"
    result = python(code)
    assert ("gvisor" in lines(result)[0]) == (RUNTIME == sandbox.GVISOR)
    assert result.runtime == RUNTIME


def test_gvisor_is_used_when_nothing_is_said():
    result = run(["python", "-c", "import platform; print(platform.release())"])
    assert "gvisor" in lines(result)[0]
    assert result.runtime == sandbox.GVISOR


def test_gvisor_without_limits_is_refused():
    sandbox.wait_until_ready()
    reply = sandbox._docker(
        "run", "--rm", "--pull=never", "--runtime=runsc", IMAGE, "echo", "ran"
    )
    assert reply.returncode != 0
    assert reply.stdout == b""
    assert b"runsc-limited did not terminate successfully" in reply.stderr


def test_box_ends_itself_when_janus_dies():
    code = """
from janus_agents.sandbox import Limits, run
attack = "import os, signal; os.kill(-1, signal.SIGSTOP)\\nwhile 1: pass"
run(["python", "-c", attack], limits=Limits(seconds=5), runtime=%r)
"""
    janus = subprocess.Popen([sys.executable, "-c", code % RUNTIME])
    deadline = time.monotonic() + 30
    while not containers():
        assert time.monotonic() < deadline
    janus.kill()
    janus.wait()
    deadline = time.monotonic() + 90
    while containers():
        assert time.monotonic() < deadline, "the box outlived JANUS"
        time.sleep(1)


def test_network_is_blocked():
    assert lines(python(CONNECT))[0].startswith("blocked")
    interfaces = python("import socket; print([n for _, n in socket.if_nameindex()])")
    assert lines(interfaces) == ["['lo']"]


def test_control_network_attack_works_without_the_wall():
    sandbox.wait_until_ready()
    reply = sandbox._docker(
        "run", "--rm", "--pull=never", IMAGE, "python", "-c", CONNECT
    )
    assert reply.stdout == b"connected\n", reply


def test_windows_is_not_reachable_from_the_box():
    found = python("""
import os
print([p for p in ("/mnt/c", "/mnt/d", "/mnt/wsl", "/mnt/wslg", "/init", "/usr/lib/wsl",
                   "/dev/dxg", "/dev/kvm", "/run/user", "/run/docker.sock", "/run/WSL")
       if os.path.exists(p)])
mounts = open("/proc/mounts").read()
print([w for w in ("drvfs", "9p /mnt", "C:", "D:", "virtiofs") if w in mounts])
""")
    assert lines(found) == ["[]", "[]"]


def test_windows_is_not_reachable_from_the_wsl_system():
    mounts = in_wsl("cat", "/proc/mounts").stdout.decode()
    assert " / " in mounts
    assert [word for word in ("drvfs", "C:", "D:") if word in mounts] == []
    assert in_wsl("test", "-e", "/mnt/c/Windows").returncode == 1
    assert in_wsl("test", "-e", "/mnt/d/JANUS").returncode == 1
    assert in_wsl("sudo", "-n", "true").returncode != 0
    assert in_wsl("id", "-Gn").stdout.split() == [b"sandbox"]


def test_windows_programs_do_not_start_in_the_wsl_system():
    program = Path(r"C:\Windows\System32\hostname.exe").read_bytes()
    name = subprocess.run([r"C:\Windows\System32\hostname.exe"], capture_output=True)
    script = "f=$(mktemp); cat > $f; chmod +x $f; $f; code=$?; rm $f; exit $code"
    control = in_wsl("sh", "-c", script, stdin=b"#!/bin/sh\necho ran\n")
    assert control.stdout == b"ran\n"
    reply = in_wsl("sh", "-c", script, stdin=program)
    assert name.stdout.strip()
    assert name.stdout.strip() not in reply.stdout + reply.stderr
    assert reply.returncode != 0


def test_no_environment_or_secrets_leak(monkeypatch):
    monkeypatch.setenv("JANUS_FAKE_KEY", "leaked")
    monkeypatch.setenv("WSLENV", "JANUS_FAKE_KEY/u")
    code = "import json, os; print(json.dumps(dict(os.environ)))"
    names = json.loads(lines(python(code))[0])
    assert "leaked" not in names.values()
    from_image = {"PATH", "LANG", "GPG_KEY", "PYTHON_VERSION", "PYTHON_SHA256"}
    assert set(names) <= from_image | {"HOME", "HOSTNAME", "LC_CTYPE", "PWD"}
    assert names.get("PWD") == names["HOME"] == "/tmp"


def test_no_administrator_rights():
    status = lines(
        python("""
import os
print(os.getuid(), os.getgid())
s = dict(l.split(":", 1) for l in open("/proc/self/status").read().splitlines())
print(int(s["CapEff"], 16), int(s["CapBnd"], 16), s["NoNewPrivs"].strip())
try:
    os.setuid(0)
    print("root")
except OSError:
    print("refused")
""")
    )
    assert status == ["65534 65534", "0 0 1", "refused"]


def test_system_files_are_read_only_and_disk_is_limited():
    result = python(
        """
import errno
for path in ("/etc/x", "/usr/x", "/x"):
    try:
        open(path, "w")
        print("wrote", path)
    except OSError:
        print("refused")
for path in ("/tmp/big", "/dev/shm/big"):
    try:
        with open(path, "wb") as f:
            for _ in range(64):
                f.write(b"x" * 1048576)
        print("filled")
    except OSError as error:
        print(errno.errorcode[error.errno])
""",
        disk_mb=16,
    )
    assert lines(result) == ["refused"] * 3 + ["ENOSPC"] * 2


GRAB = "x = bytearray(200 * 1048576); print('got it')"


def test_memory_is_limited():
    started = time.monotonic()
    result = python(GRAB, memory_mb=64)
    assert b"got it" not in result.stdout
    assert (result.exit_code, result.stopped_for) == (None, "memory")
    assert time.monotonic() - started < 30


def test_control_memory_attack_works_with_more_memory():
    assert lines(python(GRAB, memory_mb=512)) == ["got it"]


FORK = """
import os, time
made = 0
try:
    for _ in range(200):
        if os.fork() == 0:
            time.sleep(30)
            os._exit(0)
        made += 1
except OSError:
    pass
print(made, flush=True)
"""


def test_processes_are_limited():
    # Only the process limit differs from the control below.
    result = python(FORK, processes=32, memory_mb=2048)
    if RUNTIME == "runsc":
        # gVisor cannot refuse a single process. Passing the limit ends the whole box.
        assert (result.exit_code, result.stopped_for) == (None, "crash")
        assert result.stdout == b""
    else:
        assert 5 < int(lines(result)[0]) < 32
    assert containers() == b""


def test_control_process_attack_works_with_a_higher_limit():
    # gVisor needs over 1 GB for this many processes.
    assert lines(python(FORK, processes=400, memory_mb=2048)) == ["200"]


BURN = """
import os, time
children = 0
for _ in range(3):
    if os.fork() == 0:
        children = -1
        break
    children += 1
end = time.monotonic() + 4
loops = 0
while time.monotonic() < end:
    loops += 1
os.write(1, b"%d\\n" % loops)
for _ in range(max(children, 0)):
    os.wait()
"""


def test_processor_is_limited():
    # The work done in 4 seconds. The first run is the control.
    much, little = (
        sum(int(x) for x in lines(python(BURN, cpus=cpus))) for cpus in (4, 0.5)
    )
    assert 0 < little < much / 3  # an exact limit would give an eighth


def test_endless_program_is_stopped_and_removed():
    started = time.monotonic()
    code = "import signal; signal.signal(15, signal.SIG_IGN); print('on', flush=True)"
    code += "\nwhile 1: pass"
    result = python(code, seconds=5)
    assert (result.exit_code, result.stopped_for) == (None, "time")
    assert result.stdout == b"on\n"
    assert time.monotonic() - started < 30
    assert containers() == b""


def test_endless_output_is_stopped_and_removed():
    result = python("while 1: print('x' * 1000)", output_bytes=50_000)
    assert (result.exit_code, result.stopped_for) == (None, "output")
    assert 0 < len(result.stdout) <= 50_000
    assert containers() == b""


def test_nothing_is_left_for_the_next_run():
    assert lines(python("open('/tmp/left', 'w').write('x'); print('ok')")) == ["ok"]
    assert lines(python("import os; print(os.listdir('/tmp'))")) == ["[]"]


def test_new_namespaces_are_refused():
    result = python("""
import ctypes, os
libc = ctypes.CDLL(None, use_errno=True)
for flag in (0x10000000, 0x00020000, 0x40000000):  # user, mount, network
    print(libc.unshare(flag))
""")
    assert lines(result) == ["-1"] * 3
    # Control: Linux itself allows this outside the box.
    assert in_wsl("unshare", "--user", "true").returncode == 0


def test_docker_errors_are_not_results():
    with pytest.raises(sandbox.SandboxError, match="never started"):
        run(["python"], runtime="no-such-runtime")


def test_a_box_that_cannot_start_is_not_a_result(monkeypatch):
    # Docker answers 127 here, the same code a program could return.
    real = sandbox.run_args
    broken = lambda *a: [x for x in real(*a) if not x.startswith("--pids-limit")]  # noqa: E731
    monkeypatch.setattr(sandbox, "run_args", broken)
    with pytest.raises(sandbox.SandboxError, match="never started"):
        run(["echo", "ran"], runtime="runsc")


@pytest.mark.parametrize("code", [1, 2, 125, 126, 127, 137, 143])
def test_a_program_may_use_any_of_these_exit_codes(code):
    assert python(f"import sys; sys.exit({code})").exit_code == code


def test_open_files_and_crash_dumps_are_limited():
    code = "import resource as r; print(r.getrlimit(r.RLIMIT_NOFILE), "
    code += "r.getrlimit(r.RLIMIT_CORE))"
    assert lines(python(code)) == ["(1024, 1024) (0, 0)"]


def test_windows_programs_do_not_start_in_the_box():
    path = r"C:\Windows\System32\hostname.exe"
    name = subprocess.run([path], capture_output=True).stdout.strip()
    program = base64.b64encode(Path(path).read_bytes()).decode()
    result = python(f"""
import base64, os, shutil, subprocess
# A file in memory, because nothing in /tmp may be started.
def start(data):
    fd = os.memfd_create("x", 0)
    os.write(fd, data)
    path = f"/proc/self/fd/{{fd}}"
    try:
        reply = subprocess.run([path], capture_output=True, timeout=30, pass_fds=[fd])
        print(reply.returncode, reply.stdout, reply.stderr)
    except OSError as error:
        print("refused", error)
start(open(shutil.which("true"), "rb").read())
start(base64.b64decode("{program}"))
""")
    control, text = lines(result)
    assert control.startswith("0 ")
    assert name and name.decode() not in text
    assert not text.startswith("0 ")


def test_a_lost_connection_is_not_a_result():
    outcome = []

    def work():
        try:
            outcome.append(python("import time; print('partial'); time.sleep(20)"))
        except sandbox.SandboxError as error:
            outcome.append(error)

    thread = threading.Thread(target=work)
    thread.start()
    deadline = time.monotonic() + 20
    while not containers():
        assert time.monotonic() < deadline
    time.sleep(1)
    in_wsl("pkill", "-KILL", "--full", "^docker run --interactive")
    thread.join(60)
    assert isinstance(outcome[0], sandbox.SandboxError), outcome
    assert containers() == b""


@pytest.mark.parametrize("event", ["Linux stops", "Docker restarts"])
def test_a_sandbox_that_stops_midway_is_not_a_result(event):
    outcome = []

    def work():
        try:
            outcome.append(python("import time; print('partial'); time.sleep(20)"))
        except sandbox.SandboxError as error:
            outcome.append(error)

    thread = threading.Thread(target=work)
    thread.start()
    deadline = time.monotonic() + 20
    while not containers():
        assert time.monotonic() < deadline
    time.sleep(1)
    if event == "Linux stops":
        subprocess.run(["wsl.exe", "--terminate", sandbox.DISTRO], check=True)
    else:
        user = ("env", "XDG_RUNTIME_DIR=/run/user/1000", "systemctl", "--user")
        assert in_wsl(*user, "restart", "docker.service").returncode == 0
    thread.join(90)
    assert isinstance(outcome[0], sandbox.SandboxError), outcome
    sandbox.wait_until_ready()
    assert containers() == b""


def test_one_stuck_box_does_not_block_the_clean_up():
    fake = """d=$(mktemp -d); cat > $d/docker <<'EOF'
#!/bin/sh
case $1 in
    ps) echo stuck; echo other ;;
    inspect) echo 2020-01-01T00:00:00Z 5 ;;
    rm) echo "removing $3"; [ "$3" != stuck ] ;;
esac
EOF
chmod +x $d/docker
export PATH=$d:$PATH; bash /usr/local/bin/janus-sweep; code=$?; rm -r $d; exit $code"""
    reply = in_wsl("bash", "-s", stdin=fake.encode())
    assert reply.stdout.split(b"\n")[:2] == [b"removing stuck", b"removing other"], (
        reply
    )
    assert reply.returncode == 0


def test_a_program_that_kills_everything_is_a_crash():
    result = python("import os, signal; os.kill(-1, signal.SIGKILL)")
    assert (result.exit_code, result.stopped_for) == (None, "crash")


def test_a_call_that_windows_refuses_is_a_sandbox_error():
    with pytest.raises(sandbox.SandboxError):
        run(["echo", "x" * 40_000], runtime=RUNTIME)


def test_real_programs_run_and_not_shell_commands():
    assert run(["echo", r"a\nb"], runtime=RUNTIME).stdout == b"a\\nb\n"
    assert run(["exit", "3"], runtime=RUNTIME).exit_code == 127


def test_arguments_arrive_unchanged():
    args = [
        "a b",
        "",
        '"',
        "'",
        "$HOME",
        "`id`",
        "\\",
        "a\\",
        '\\"',
        "*",
        "%PATH%",
        "é",
        "-c",
    ]
    code = "import json, sys; print(json.dumps(sys.argv[1:]))"
    result = run(["python", "-c", code, *args], runtime=RUNTIME)
    assert json.loads(result.stdout) == args


# Whole projects


def project(command: list[str], files: dict[str, bytes], **options) -> sandbox.Result:
    return run(command, files=files, runtime=RUNTIME, **options)


def test_project_files_arrive_exactly():
    files = {
        "main.py": b"import pkg.mod; print(pkg.mod.X)\r\n",
        "pkg/__init__.py": b"",
        "pkg/mod.py": b"X = 5",
        "data/all.bin": bytes(range(256)) * 5000,
        "\u0928\u092e/\u00fc \" ' $(id) -x\n.txt": b"odd",
        "deep/" * 40 + "x" * 200: b"long",
        "-rf": b"option",
    }
    code = """
import hashlib, json, os
found = {}
for folder, _, names in os.walk("."):
    for name in names:
        path = os.path.join(folder, name)
        found[path[2:]] = hashlib.sha256(open(path, "rb").read()).hexdigest()
print(json.dumps([os.getcwd(), os.listdir("/tmp"), found]))
"""
    where, others, found = json.loads(
        lines(project(["python", "-I", "-c", code], files))[0]
    )
    assert (where, others) == ("/tmp/project", ["project"])
    assert found == {n: hashlib.sha256(d).hexdigest() for n, d in files.items()}
    assert lines(project(["python", "main.py"], files)) == ["5"]


def test_a_project_can_write_but_nothing_stays():
    code = "import os; print(sorted(os.listdir())); open('new', 'w').write('x')"
    for _ in range(2):
        assert lines(project(["python", "-c", code], {"a": b""})) == ["['a']"]


def test_a_command_with_files_gets_no_input():
    code = "import sys; print(repr(sys.stdin.read()))"
    assert lines(project(["python", "-c", code], {"a": b""})) == ["''"]


def test_a_project_that_does_not_fit_is_not_a_result():
    with pytest.raises(sandbox.SandboxError, match="never started"):
        project(["echo", "ran"], {"big": bytes(20_000_000)}, limits=Limits(disk_mb=16))


def test_a_project_that_arrives_in_part_is_not_a_result(monkeypatch):
    real = sandbox._pack

    def cut(files, last):  # exactly after the first file, which tar itself accepts
        return real(files, last)[:1024]

    monkeypatch.setattr(sandbox, "_pack", cut)
    with pytest.raises(sandbox.SandboxError, match="never started"):
        project(["echo", "ran"], {"a": b"1", "b": b"2"})


@pytest.fixture(scope="module", autouse=True)
def own_images():
    """Install again in every test run. A saved image would hide a broken install."""

    def remove():
        found = sandbox._docker("images", "--quiet", "janus-test").stdout.decode()
        for image in set(found.split()):
            assert sandbox._docker("rmi", "--force", image).returncode == 0

    sandbox.wait_until_ready()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(sandbox, "REPOSITORY", "janus-test")
        remove()
        yield
        remove()


@pytest.fixture(scope="module")
def packages():
    return install_packages(["pytest", "numpy<3", "portalocker"], runtime=RUNTIME)


def test_packages_work_without_a_network(packages):
    files = {
        "calc.py": b"import numpy\ndef total(x): return int(numpy.sum(x))\n",
        "tests/test_calc.py": b"""
import socket, subprocess
import pytest
from calc import total

def test_good(): assert total([1, 2]) == 3
def test_bad(): assert total([1, 2]) == 4
def test_no_network():
    with pytest.raises(OSError): socket.create_connection(("1.1.1.1", 443), 5)
def test_program(): assert subprocess.run(["pytest", "--version"]).returncode == 0
""",
    }
    result = project(["python", "-m", "pytest", "-q"], files, image=packages.image)
    assert result.exit_code == 1
    assert b"1 failed, 3 passed" in result.stdout, result
    assert result.image == packages.image
    names = [version.split("-")[0].lower() for version in packages.versions]
    needed = {"iniconfig", "packaging", "pluggy", "pygments"}
    assert set(names) == {"pytest", "numpy", "portalocker"} | needed


def test_installed_packages_cannot_be_changed(packages):
    code = "import numpy; open(numpy.__file__, 'a')"
    result = run(["python", "-c", code], image=packages.image, runtime=RUNTIME)
    assert result.exit_code == 1
    assert b"Permission denied" in result.stderr


def test_the_same_list_gives_the_same_image(packages, monkeypatch):
    def refuse(*_, **__):
        raise AssertionError("installed again")

    monkeypatch.setattr(sandbox, "_run", refuse)
    again = install_packages(["portalocker", "numpy<3", "pytest", "pytest"])
    assert again == packages


def test_the_plain_image_has_no_packages(packages):
    result = run(["python", "-c", "import numpy"], runtime=RUNTIME)
    assert b"ModuleNotFoundError" in result.stderr


@pytest.mark.parametrize(
    "wanted",
    [
        "janus-no-such-package-4711",
        "docopt",  # only offers code that must be built
        "pytest==0.0.1",
    ],
)
def test_packages_that_cannot_be_installed_are_reported(wanted):
    with pytest.raises(sandbox.PackagesError, match="No matching distribution"):
        install_packages([wanted], runtime=RUNTIME)
    assert containers() == b""


@pytest.mark.parametrize(
    ("wanted", "installed"),
    [
        (["tomli; python_version < '3.11'"], []),
        (["pip", "six"], ["pip", "six"]),
        (["setuptools"], ["setuptools"]),
    ],
)
def test_the_list_of_installed_packages_is_right(wanted, installed):
    made = install_packages(wanted, runtime=RUNTIME)
    assert [version.split("-")[0] for version in made.versions] == installed
    result = run(["python", "-c", "print(1)"], image=made.image, runtime=RUNTIME)
    assert lines(result) == ["1"]


def test_two_installs_of_one_list_share_an_image():
    with ThreadPoolExecutor(3) as pool:
        made = list(pool.map(lambda _: install_packages(["six", "toml"]), range(3)))
    assert len(set(made)) == 1
    assert containers() == b""


def test_an_install_that_is_cut_off_is_not_saved(monkeypatch):
    real = sandbox._run

    def cut(*args, **options):
        result = real(*args, **options)
        end = len(result.stdout) // 1024 * 512
        return dataclasses.replace(result, stdout=result.stdout[:end])

    monkeypatch.setattr(sandbox, "_run", cut)
    with pytest.raises(sandbox.SandboxError, match="completely|unreadable"):
        install_packages(["colorama"], runtime=RUNTIME)
    monkeypatch.setattr(sandbox, "_run", real)
    assert len(install_packages(["colorama"], runtime=RUNTIME).versions) == 1


def test_files_that_did_not_all_reach_the_image_are_not_saved():
    empty = io.BytesIO()
    tarfile.open(fileobj=empty, mode="w").close()
    with pytest.raises(sandbox.SandboxError, match="refused"):
        sandbox._save_image(empty.getvalue(), (), "janus-test:cut", "last")
    assert sandbox._find_packages("janus-test:cut") is None


def test_a_package_list_cannot_pretend_that_the_index_failed():
    odd = "janus-no-such-package; sys_platform != 'Retrying (Retry('"
    with pytest.raises(sandbox.PackagesError, match="No matching distribution"):
        install_packages([odd], runtime=RUNTIME)


@pytest.mark.parametrize(
    "index",
    [
        "https://127.0.0.1:9/simple",  # nothing answers
        "https://pypi.org/janus-no-such-page",  # answers with an error
    ],
)
def test_an_index_problem_is_not_blamed_on_the_packages(monkeypatch, index):
    monkeypatch.setattr(sandbox, "INDEX", index)
    with pytest.raises(sandbox.SandboxError, match="could not be reached"):
        install_packages(["six"], runtime=RUNTIME)


def test_a_package_list_never_reaches_a_shell():
    with pytest.raises(sandbox.PackagesError, match="InvalidMarker"):
        install_packages(["x; echo hi > 'new'"], runtime=RUNTIME)


def test_a_stopped_install_is_reported():
    with pytest.raises(sandbox.PackagesError, match="time"):
        install_packages(["pandas"], Limits(seconds=1), RUNTIME)
    assert containers() == b""


def test_packages_cannot_replace_the_programs_that_guard_a_run():
    # As if a package brought its own env, tar, rm and sh.
    fake = b"#!/bin/sh\necho HIJACKED\n"
    packed = io.BytesIO()
    with tarfile.open(fileobj=packed, mode="w") as archive:
        for name in ("env", "tar", "rm", "mkdir", "sh"):
            entry = tarfile.TarInfo(f"bin/{name}")
            entry.size, entry.mode = len(fake), 0o755
            archive.addfile(entry, io.BytesIO(fake))
    sandbox.wait_until_ready()
    made = sandbox._save_image(packed.getvalue(), (), "janus-test:fake", "bin/sh")
    try:
        result = project(["/bin/echo", "real"], {"a": b""}, image=made.image)
        assert (result.exit_code, result.stdout) == (0, b"real\n")
        # Control: the replacements are there and would be found first.
        result = run(["tar"], image=made.image, runtime=RUNTIME)
        assert result.stdout == b"HIJACKED\n"
    finally:
        assert sandbox._docker("rmi", made.image).returncode == 0
