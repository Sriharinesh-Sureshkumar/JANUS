"""Known bugs of real projects, to try out JANUS. They are listed in bugs/bugs.toml.

    uv run python -m janus_agents.bugset fetch [NAME ...]
    uv run python -m janus_agents.bugset prove [NAME ...]

fetch downloads the projects from GitHub. Nothing of them is run on this machine.
prove checks in the sandbox that hidden.py fails because of the bug, and that the gate
accepts the real fix.
"""

import argparse
import io
import re
import stat
import sys
import tempfile
import time
import tomllib
import zipfile
import zlib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import httpx
from pydantic import TypeAdapter, ValidationError

from janus_agents.changes import ChangeError, Changes, build
from janus_agents.context import pick
from janus_agents.gate import Gate, GateError, apply, is_test_file
from janus_agents.models import Bug, ProjectPath, ReproTest, Run, Source
from janus_agents.project import (
    MAX_FILES,
    Project,
    ProjectError,
    fingerprint,
    read_project,
)
from janus_agents.sandbox import (
    GVISOR,
    PackagesError,
    SandboxError,
    install_packages,
)
from janus_agents.store import EvidenceError, Store, new_id

LIST = Path(__file__).parents[2] / "bugs" / "bugs.toml"
PLACE = Path(r"D:\caches\janus\bugs")
MOST_BYTES = 100_000_000  # of a download, and again when it is unpacked
MOST_SECONDS = 600  # for one download
HIDDEN = "test_janus_hidden.py"

_PATH = TypeAdapter(ProjectPath)


class BugSetError(RuntimeError):
    """A bug cannot be prepared."""


@dataclass(frozen=True)
class Known:
    name: str
    repository: str  # owner/name on GitHub
    commit: str
    files_sha: str
    fixed_sha: str  # the same after the real fix
    report: str
    hidden: ReproTest
    imports: tuple[str, ...] = (".",)
    packages: tuple[str, ...] = ()
    leave_out: tuple[str, ...] = ()
    fix: str | None = None  # the pull request with the real fix
    changes: tuple[dict, ...] = ()  # or the real fix itself


def known(path: Path = LIST) -> dict[str, Known]:
    bugs = {}
    for name, facts in tomllib.loads(path.read_text("utf-8")).items():
        lists = {key: tuple(v) for key, v in facts.items() if isinstance(v, list)}
        folder = path.parent / name
        bugs[name] = Known(
            name=name,
            report=(folder / "report.txt").read_text("utf-8"),
            hidden=ReproTest(
                path=HIDDEN,
                content=(folder / "hidden.py").read_text("utf-8"),
                expected=_expected(name),
            ),
            **facts | lists,
        )
    return bugs


def _expected(name: str) -> str:
    return "KeyError: 'id'" if name == "demo" else "AssertionError"


def fetch(bug: Known, place: Path = PLACE, get=None) -> Path:
    """The folder of the project, downloaded if it is not there yet."""
    folder = place / bug.name
    if not folder.exists():
        url = f"https://codeload.github.com/{bug.repository}/zip/{bug.commit}"
        data = (get or _download)(url)
        place.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=place) as unfinished:
            _unpack(data, Path(unfinished) / bug.name, bug.leave_out)
            _same(bug, read_project(Path(unfinished) / bug.name))
            (Path(unfinished) / bug.name).rename(folder)
    try:
        _same(bug, read_project(folder))
    except (BugSetError, ProjectError) as error:
        raise BugSetError(f"{error}. Delete {folder} and fetch it again") from error
    return folder


def _same(bug: Known, project: Project) -> None:
    found = fingerprint(project.files)
    if found != bug.files_sha:
        raise BugSetError(f"{bug.name}: other files than expected. Found {found}")


def _download(url: str) -> bytes:
    parts, size, end = [], 0, time.monotonic() + MOST_SECONDS
    try:
        with httpx.stream("GET", url, timeout=60, follow_redirects=True) as reply:
            reply.raise_for_status()
            for part in reply.iter_bytes():
                size += len(part)
                if size > MOST_BYTES:
                    raise BugSetError(f"{url} is too large")
                if time.monotonic() > end:
                    raise BugSetError(f"{url} takes too long")
                parts.append(part)
    except httpx.HTTPError as error:
        raise BugSetError(f"{url} could not be downloaded: {error}") from error
    return b"".join(parts)


def _unpack(data: bytes, folder: Path, leave_out: tuple[str, ...]) -> None:
    """Write the files of a ZIP from GitHub. Links are left out."""
    room = MOST_BYTES
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
            if len(entries) > MAX_FILES:
                raise BugSetError("The project has too many files")
            for entry in entries:
                path = entry.filename.partition("/")[2]  # GitHub adds one folder
                is_link = stat.S_ISLNK(entry.external_attr >> 16)
                if entry.is_dir() or is_link or path.startswith(leave_out):
                    continue
                target = folder / _PATH.validate_python(path)
                room -= entry.file_size
                if room < 0:
                    raise BugSetError("The unpacked project is too large")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(archive.read(entry))
    except BugSetError:
        raise
    except (
        zipfile.BadZipFile,
        zlib.error,
        ValidationError,
        OSError,
        RuntimeError,  # encrypted, or packed in an unknown way
    ) as error:
        raise BugSetError(f"The download cannot be unpacked: {error}") from error


def real_changes(bug: Known, files: Mapping[str, bytes], get=None) -> list[dict]:
    """The real fix, as changed parts. Another fix than the one checked is refused."""
    changes = list(bug.changes)
    try:
        if bug.fix:
            changes = from_diff((get or _download)(f"{bug.fix}.diff").decode())
        fix = build(files, Changes.model_validate({"changes": changes}))
    except (ChangeError, UnicodeDecodeError, ValidationError) as error:
        raise BugSetError(f"{bug.name}: the real fix does not fit: {error}") from error
    if (found := fingerprint(apply(files, fix))) != bug.fixed_sha:
        raise BugSetError(f"{bug.name}: the real fix has changed. Found {found}")
    return changes


def from_diff(text: str) -> list[dict]:
    """The changes that a diff makes to code. Tests and documents are left out.

    Only changes inside existing files are supported, which is all the known bugs need.
    """
    changes = []
    for part in re.split(r"(?m)^diff --git ", text)[1:]:
        head, *blocks = re.split(r"(?m)^@@ [^\n]*\n", part)
        path = re.match(r"a/(.*) b/", head)[1]
        if not path.endswith(".py") or is_test_file(path):
            continue
        special = re.search(r"(?m)^(new|deleted|rename|copy|Binary) ", head)
        if special or "\n\\ " in part:
            raise BugSetError(f"This kind of change is not supported: {path}")
        for block in blocks:
            lines = [line + "\n" for line in block.split("\n") if line]
            old = "".join(line[1:] for line in lines if line[0] in " -")
            new = "".join(line[1:] for line in lines if line[0] in " +")
            changes.append({"path": path, "old": old, "new": new})
    return changes


def is_shown(files: Mapping[str, bytes], report: str, changes: list[dict]) -> bool:
    """Whether a model that gets this report sees every part that the fix changes."""
    shown = {file.path: file.text for file in pick(files, report).files}
    return all(change["old"] in shown.get(change["path"], "") for change in changes)


def prove(bug: Known, folder: Path, store: Store, runtime: str = GVISOR) -> list[str]:
    """What is wrong with this bug as a test for JANUS. Nothing, if it is a good one."""
    project = read_project(folder)
    _same(bug, project)
    image = install_packages(["pytest", *bug.packages], runtime=runtime).image
    record = Bug(id=new_id(), source=Source.MANUAL, source_ref="", text=bug.report)
    run = Run(
        id=new_id(),
        bug_id=record.id,
        project=bug.name,
        commit=bug.commit,
        files_sha=bug.files_sha,
    )
    store.add_bug(record)
    store.add_run(run)
    gate = Gate(store, run, project, image, runtime, bug.imports)
    shown = gate.prove(bug.hidden)
    if not shown.proven:
        return [f"hidden.py does not show the bug: {shown.reason}"]
    changes = real_changes(bug, project.files)
    fix = build(project.files, Changes.model_validate({"changes": changes}))
    problems = []
    if not is_shown(project.files, bug.report, changes):
        problems.append("the code picker does not show the code that must change")
    verdict = gate.check(fix)
    if not verdict.accepted:
        problems.append(f"the real fix is refused: {verdict.reason}")
    return problems


def main(words: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="janus_agents.bugset")
    parser.add_argument("command", choices=["fetch", "prove"])
    parser.add_argument("names", nargs="*", help="all bugs, if left out")
    parser.add_argument("--place", type=Path, default=PLACE)
    options = parser.parse_args(words)
    bugs, failed = known(), False
    if unknown := set(options.names) - set(bugs):
        parser.error(f"unknown: {', '.join(sorted(unknown))}")
    for name in options.names or bugs:
        try:
            folder = fetch(bugs[name], options.place)
            problems = []
            if options.command == "prove":
                with Store(options.place / "proofs.db") as store:
                    problems = prove(bugs[name], folder, store)
        except (
            BugSetError,
            EvidenceError,
            GateError,
            OSError,
            PackagesError,
            ProjectError,
            SandboxError,
        ) as error:
            problems = [" ".join(str(error).split())]
        failed = failed or bool(problems)
        line = f"{name}: {'; '.join(problems) or 'ok'}"
        print(line.encode("ascii", "backslashreplace").decode(), flush=True)
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
