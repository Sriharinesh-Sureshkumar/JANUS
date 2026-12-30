"""Runs pytest inside the box and reports what happened to each test.

JANUS sends the text of this file to the box as a command. There, one process starts
pytest in another. Everything the tests print goes to the error output. The
standard output holds only the report, so a printed "1 passed" means nothing.
A test that quits early leaves the report unfinished, which never counts as a pass.

Code that attacks pytest from inside its own process can still forge a report.
"""

import json
import os
import subprocess
import sys
import tempfile

PASSED, FAILED, NO_ANSWER, NO_TESTS, NO_PYTEST = 0, 1, 3, 5, 70
LONGEST = 2000  # letters kept of one error message


def start(options: str) -> int:
    code = sys.orig_argv[sys.orig_argv.index("-c") + 1]
    with tempfile.TemporaryFile() as file:
        fd = file.fileno()
        # -P keeps the project's folder off the import path until pytest is loaded.
        child = subprocess.run(
            [sys.executable, "-P", "-c", code, "inside", options, str(fd)],
            stdin=subprocess.DEVNULL,
            stdout=sys.stderr,
            pass_fds=[fd],
        )
        file.seek(0)
        lines = file.read().split(b"\n")[:-1]  # the last one may be cut off
    report = summarise([json.loads(line) for line in lines], child.returncode)
    report["code"] = exit_code(report, json.loads(options)["single"])
    # Characters that cannot be saved become question marks.
    sys.stdout.buffer.write(
        json.dumps(report, ensure_ascii=False).encode("utf-8", "replace")
    )
    return report["code"]


def summarise(records: list[dict], returned: int) -> dict:
    report = {
        "pytest": None,  # its version
        "collected": [],
        "results": {},  # test name: passed, failed, xfailed, skipped or started
        "errors": {},  # test name: phase, type and message of the first error
        "not_loaded": {},  # file, folder or class with tests: why
        "test_files": [],  # Python test files, and files that are pytest plugins
        "ran": {},  # test name: files with a function that ran during it
        "finished": None,  # the exit code pytest decided on
        "returned": returned,  # the exit code its process really gave
    }
    for record in records:
        kind = record.pop("kind")
        if kind in ("pytest", "finished", "collected"):
            report[kind] = record["value"]
        elif kind == "test_files":
            report[kind] = sorted({*report[kind], *record["value"]})
        elif kind == "ran":
            report["ran"][record["name"]] = record["value"]
        elif kind == "not_loaded":
            report["not_loaded"][record["name"]] = record["message"]
        elif kind == "error":
            name = record.pop("name")
            report["errors"].setdefault(name, record)
        else:
            name, phase, outcome = record["name"], record["phase"], record["outcome"]
            before = report["results"].get(name, "started")
            if outcome in ("failed", "rerun"):
                now = outcome
            elif before in ("failed", "skipped", "xfailed"):
                now = before  # a part of the test, such as a subtest, already was
            elif outcome == "skipped" or phase == "call":
                now = outcome
            else:
                now = before
            report["results"][name] = now
    return report


def exit_code(report: dict, single: bool) -> int:
    """0 only when everything that should have run did run and passed.

    With single, one new test file ran. There, every test must have passed at once,
    without being skipped, expected to fail, or repeated after an error.
    """
    outcomes = set(report["results"].values())
    if report["pytest"] is None:
        return NO_PYTEST
    if report["finished"] != report["returned"] or report["finished"] not in (0, 1, 5):
        return NO_ANSWER
    if "failed" in outcomes or report["not_loaded"]:
        return FAILED
    if "started" in outcomes:
        return NO_ANSWER
    if single:
        complete = set(report["collected"]) == set(report["results"])
        all_passed = outcomes == {"passed"} and not report["errors"]
        return PASSED if complete and all_passed else NO_ANSWER
    if not outcomes:
        return NO_TESTS
    return PASSED if report["finished"] == 0 else FAILED  # or too little coverage


def inside(options: str, fd: str) -> int:
    def write(kind: str, **facts) -> None:
        line = json.dumps({"kind": kind, **facts}).encode() + b"\n"
        while line:
            line = line[os.write(int(fd), line) :]

    import pytest

    write("pytest", value=pytest.__version__)
    # A program that reads these should not find the report by accident.
    sys.argv, sys.orig_argv = ["pytest"], ["pytest"]
    wanted = json.loads(options)
    here = os.getcwd()

    def in_project(path) -> list[str]:
        path = os.path.normpath(os.path.join(here, path))
        is_ours = path.startswith(here + os.sep) and os.path.isfile(path)
        return [os.path.relpath(path, here)] if is_ours else []

    sys.path[:0] = [os.path.normpath(f"{here}/{path}") for path in wanted["imports"]]

    class Reporter:
        modules = set()

        @pytest.hookimpl(wrapper=True)
        def pytest_cmdline_parse(self):
            config = yield
            for options in (config.option, config.known_args_namespace):
                if hasattr(options, "numprocesses"):  # pytest-xdist
                    options.numprocesses = 0  # others would not report to JANUS
                if hasattr(options, "cov_fail_under"):  # pytest-cov
                    options.cov_fail_under = 0  # the new test would not count
            return config

        def pytest_collection_finish(self, session):
            write("collected", value=[item.nodeid for item in session.items])
            manager = session.config.pluginmanager
            paths = {
                getattr(plugin, "__file__", None) for plugin in manager.get_plugins()
            }
            for caller in list(vars(manager.hook).values()):
                for hook in getattr(caller, "get_hookimpls", list)():
                    code = getattr(hook.function, "__code__", None)
                    paths.add(getattr(code, "co_filename", None))
            for path in paths - {None}:
                write("test_files", value=in_project(path))

        def pytest_pycollect_makemodule(self, module_path):
            self.modules.update(in_project(module_path))

        def pytest_itemcollected(self, item):
            # Program files with examples in their docstrings must stay fixable.
            if isinstance(item, pytest.Function) or item.path.suffix != ".py":
                write("test_files", value=in_project(item.path))

        def pytest_collectreport(self, report):
            if report.failed:
                name, message = report.nodeid, str(report.longrepr)[-LONGEST:]
                write("not_loaded", name=name, message=message)
                path = name.split("::")[0]
                write("test_files", value=[path] if path in self.modules else [])

        def pytest_runtest_logreport(self, report):
            name, phase, outcome = report.nodeid, report.when, report.outcome
            if hasattr(report, "wasxfail") and outcome == "skipped":
                outcome = "xfailed"  # it failed, and was expected to
            write("result", name=name, phase=phase, outcome=outcome)

        def pytest_runtest_makereport(self, item, call):
            if call.excinfo is not None:
                error = call.excinfo
                try:
                    message = str(error.value)[:LONGEST]
                except Exception as problem:
                    message = f"unreadable message: {type(problem).__name__}"
                kind = error.typename
                write(
                    "error",
                    name=item.nodeid,
                    phase=call.when,
                    type=kind,
                    message=message,
                )

    class OneFile:
        """The project's settings stay, except for those that choose tests."""

        def pytest_configure(self, config):
            config.args = list(wanted["paths"])
            config.option.keyword = config.option.markexpr = ""
            config.option.deselect = None
            config.option.ignore = config.option.ignore_glob = None

        @pytest.hookimpl(trylast=True)
        def pytest_collection_modifyitems(self, items):
            # Style checkers and the like add their own items.
            items[:] = [item for item in items if isinstance(item, pytest.Function)]

    plugins = [Reporter()]
    arguments = ["--maxfail=0", "--continue-on-collection-errors"]
    if wanted["single"]:
        plugins += [OneFile(), watch_project(write, here, wanted["paths"])]
    code = int(pytest.main([*arguments, *wanted["paths"]], plugins=plugins))
    write("finished", value=code)
    return code


def watch_project(write, here: str, tests: list[str]):
    """Notes in which files a function runs during each test.

    What runs while a test is prepared counts for all later tests, which may share it.
    """
    import pytest

    monitor, me = sys.monitoring, 4
    prepared, seen = set(), set()
    not_project = {os.path.join(here, path) for path in tests}
    is_function = 0x1  # CO_OPTIMIZED, which modules and classes do not have

    def on_start(code, _offset):
        path = os.path.normpath(os.path.join(here, code.co_filename))
        if (
            code.co_flags & is_function
            and path.startswith(here + os.sep)
            and os.path.isfile(path)  # Python has names like "<frozen os>"
            and path not in not_project
        ):
            seen.add(os.path.relpath(path, here))
        return monitor.DISABLE

    monitor.use_tool_id(me, "janus")
    monitor.register_callback(me, monitor.events.PY_START, on_start)

    def watch():
        seen.clear()
        monitor.restart_events()
        monitor.set_events(me, monitor.events.PY_START)
        try:
            return (yield)
        finally:
            monitor.set_events(me, 0)

    class Watcher:
        @pytest.hookimpl(wrapper=True)
        def pytest_runtest_setup(self, item):
            try:
                return (yield from watch())
            finally:
                prepared.update(seen)

        @pytest.hookimpl(wrapper=True)
        def pytest_runtest_call(self, item):
            try:
                return (yield from watch())
            finally:
                write("ran", name=item.nodeid, value=sorted(prepared | seen))

    return Watcher()


if __name__ == "__main__":
    role, *rest = sys.argv[1:]
    sys.exit(start(*rest) if role == "start" else inside(*rest))
