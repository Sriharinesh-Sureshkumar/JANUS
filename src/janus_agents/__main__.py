"""Takes one bug from a report to a checked fix.

    uv run python -m janus_agents fix FOLDER REPORT --public
    uv run python -m janus_agents go-on RUN

It changes nothing in the project. The result is a report with the fix as a diff.
"""

import argparse
import codecs
import json
import os
import sys
from collections.abc import Callable
from pathlib import Path

from janus_agents.flow import Flow, FlowError
from janus_agents.gate import Gate, GateError, diff
from janus_agents.llm import Client, Paused, SetupError, load, read_env
from janus_agents.models import Bug, Outcome, Run, Source
from janus_agents.project import ProjectError, fingerprint, read_project
from janus_agents.questions import Place, Questions
from janus_agents.report import write_report
from janus_agents.sandbox import (
    GVISOR,
    PLAIN,
    PackagesError,
    SandboxError,
    install_packages,
)
from janus_agents.store import EvidenceError, Store, new_id

DATA = Path("var")
LARGEST_REPORT = 1_000_000  # bytes
SHORT = "qwen"  # the model that gives advice

FIXED, NOT_FIXED, FAILED, PAUSED = 0, 1, 2, 3  # exit codes


def main(words: list[str] | None = None, client: Callable = Client) -> int:
    options = _options().parse_args(words)
    try:
        if options.command == "fix":
            _check_place(options.data, options.project)
        with _open_store(options.data) as store:
            if options.command == "fix":
                run = _begin(options, client)
            else:
                run = options.run
            return _work(store, run, options.data, client)
    except (
        EvidenceError,
        FlowError,
        GateError,
        OSError,
        PackagesError,
        ProjectError,
        SandboxError,
        SetupError,
    ) as error:
        _say(f"Stopped: {_one_line(error)}")
        return FAILED


def _options() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="janus_agents")
    parser.add_argument("--data", type=Path, default=DATA, help="where runs are kept")
    commands = parser.add_subparsers(dest="command", required=True)
    fix = commands.add_parser("fix", help="start with a new bug")
    fix.add_argument("project", type=Path, help="the project's folder")
    fix.add_argument("report", type=Path, help="a text file with the bug report")
    fix.add_argument("--package", action="append", default=[], help="that it needs")
    fix.add_argument("--imports", action="append", help="folder to import from")
    fix.add_argument("--model", default="nemotron", help="writes tests and fixes")
    fix.add_argument("--plain-docker", action="store_true", help="without gVisor")
    fix.add_argument(
        "--public",
        action="store_true",
        required=True,
        help="confirms that the code is public, because it is sent to outside models",
    )
    go_on = commands.add_parser("go-on", help="go on with a run that was stopped")
    go_on.add_argument("run", help="its number")
    return parser


def _check_place(data: Path, project: Path) -> None:
    data, project = data.resolve(), project.resolve()
    if data == project or project in data.parents:
        raise ProjectError(
            f"JANUS would write its data into the project: {data}. "
            "Start it from another folder, or name one with --data before the word fix"
        )


def _open_store(folder: Path) -> Store:
    folder.mkdir(parents=True, exist_ok=True)
    return Store(folder / "evidence.db")


def _begin(options: argparse.Namespace, client: Callable) -> str:
    """Write down everything needed to work on the bug, also later. Return the run."""
    with open(options.report, "rb") as file:
        data = file.read(LARGEST_REPORT + 1)
    if len(data) > LARGEST_REPORT:
        raise ProjectError(f"The report is larger than {LARGEST_REPORT} bytes")
    text = _read_text(data)
    if not text.strip():
        raise ProjectError("The report is empty")
    _clients(options.model, client)  # a missing key should show before the long work
    project = read_project(options.project)
    runtime = PLAIN if options.plain_docker else GVISOR
    _say("Preparing the packages. The first time takes a few minutes.")
    packages = install_packages(["pytest", *options.package], runtime=runtime)
    bug = Bug(id=new_id(), source=Source.MANUAL, source_ref="", text=text)
    run = Run(
        id=new_id(),
        bug_id=bug.id,
        project=options.project.resolve().name or "project",
        commit=None,  # the folder may differ from any commit
        files_sha=fingerprint(project.files),
    )
    settings = {
        "bug": bug.model_dump(mode="json"),
        "run": run.model_dump(mode="json"),
        "project": str(options.project.resolve()),
        "image": packages.image,
        "packages": packages.versions,
        "imports": options.imports or ["."],
        "runtime": runtime,
        "model": options.model,
    }
    path = _settings(options.data, run.id)
    unfinished = path.with_suffix(".tmp")
    unfinished.write_text(json.dumps(settings, indent=1), "utf-8")
    unfinished.replace(path)  # so that the file is there completely or not at all
    return run.id


def _read_text(data: bytes) -> str:
    """PowerShell and Notepad also write UTF-16, with a mark at the beginning."""
    is_wide = data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE))
    try:
        return data.decode("utf-16" if is_wide else "utf-8-sig")
    except UnicodeDecodeError:
        raise ProjectError("The report is not UTF-8. Save it as UTF-8") from None


def _settings(folder: Path, run: str) -> Path:
    if not (len(run) == 32 and set(run) <= set("0123456789abcdef")):
        raise FlowError(f"{run!r} is not the number of a run")
    return folder / f"{run}.json"


def _clients(model: str, client: Callable) -> tuple[Client, Client | None]:
    keys = {**os.environ, **read_env(Path(".env"))}
    main = client(load(model, keys))
    try:
        return main, client(load(SHORT, keys))
    except SetupError as error:
        _say(f"{error}. The main model gives the advice too.")
        return main, None


def _work(store: Store, number: str, folder: Path, client: Callable) -> int:
    path = _settings(folder, number)
    if not path.exists():
        raise FlowError(f"There is no run {number}")
    try:
        settings = json.loads(path.read_text("utf-8"))
        bug = Bug.model_validate_json(json.dumps(settings["bug"]))
        run = Run.model_validate_json(json.dumps(settings["run"]))
        project = read_project(Path(settings["project"]))
        imports, packages = tuple(settings["imports"]), tuple(settings["packages"])
        image, runtime = settings["image"], settings["runtime"]
        model = settings["model"]
    except (ValueError, LookupError, TypeError) as error:
        raise FlowError(f"{path} is damaged: {error}") from error
    if fingerprint(project.files) != run.files_sha:
        raise FlowError("The project has changed since the run began. Start a new run")
    store.add_bug(bug)  # nothing happens if they are there already
    store.add_run(run)
    gate = Gate(store, run, project, image, runtime, imports)
    main, short = _clients(model, client)
    questions = Questions(Place(project.files, imports, packages), main, short)

    def ask(step: str, text: str) -> str:
        _say(f"Asking {json.loads(text)['model']}: {step}")
        return questions.ask(step, text)

    _say(f"Run {number}")
    go_on = f"uv run python -m janus_agents --data '{folder}' go-on {number}"
    try:
        outcome = Flow(store, run, gate, ask, write=questions.write).run()
    except Paused as pause:
        _say(f"Paused: {_one_line(pause)}\nTo go on: {go_on}")
        return PAUSED
    except KeyboardInterrupt:
        _say(f"Stopped by you. To go on: {go_on}")
        return PAUSED
    except Exception:
        _say(f"The run is not over. When the trouble is gone: {go_on}")
        raise
    finally:
        _save_report(store, run, project.files, folder)
    _say(f"Result: {outcome.value}")
    return FIXED if outcome is Outcome.VERIFIED_FIXED else NOT_FIXED


def _save_report(store: Store, run: Run, files: dict, folder: Path) -> None:
    """Trouble here must not hide how the run ended."""
    try:
        report = folder / f"{run.id}.md"
        report.write_text(write_report(store, run, files), "utf-8")
        _say(f"Report: {report}")
        if store.outcome(run.id) is Outcome.VERIFIED_FIXED:
            _, sha = store.end(run.id)
            patch = folder / f"{run.id}.diff"
            patch.write_bytes(diff(files, store.fix(sha)).encode())
            _say(f"The fix: {patch}")
    except OSError as error:
        _say(f"The report could not be written: {_one_line(error)}")


def _one_line(error: Exception) -> str:
    """An error can hold text from outside, which must not look like our own lines."""
    return " ".join(str(error).split())


def _say(text: str) -> None:
    """Texts from outside must not control the terminal or break it."""
    text = "".join(c if c.isprintable() or c == "\n" else " " for c in text)
    print(text.encode("ascii", "backslashreplace").decode(), flush=True)


if __name__ == "__main__":
    sys.exit(main())
