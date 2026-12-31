"""The verification gate: decides whether a test shows a bug and whether a fix works.

No model takes part. The gate runs commands in the sandbox, stores what happened and
reads the result. Then the evidence store checks the whole proof once more. Only that
makes a verdict count as accepted.

Known limit: a fix that handles only the tested input can pass.
"""

import difflib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from janus_agents import harness, sandbox
from janus_agents.models import (
    Execution,
    Fix,
    Judgement,
    Purpose,
    Record,
    ReproTest,
    Run,
    Suite,
    Text,
    Verdict,
    same_file_key,
)
from janus_agents.project import Project, fingerprint
from janus_agents.sandbox import GVISOR, Limits
from janus_agents.store import REPEATS, NotProven, Store, new_id

HARNESS = Path(harness.__file__).read_text("utf-8")
TEST_LIMITS = Limits(seconds=120, output_bytes=5_000_000)
SUITE_LIMITS = Limits(seconds=900, memory_mb=4096, output_bytes=20_000_000)

# Only these reasons of the store speak against a fix. Any other means that the gate
# made a mistake, which must not count against the fix.
_WORSE = {
    f"not proven: {reason}"
    for reason in (
        "the project's own tests gave no result",
        "the verdict is wrong about whether the project has tests",
        "one of the project's own tests is now missing or failing",
        "the project's own tests fail now in a way they did not before",
    )
}

_LOADS = " (no loading error)"

# These errors usually mean that the setup is broken, so they cannot show a bug.
_SETUP_ERRORS = {"ImportError", "ModuleNotFoundError", "SyntaxError"}

_TEST_FOLDERS = {"test", "tests"}
_TEST_FILE = re.compile(r"(test_.*|.*_test|tests|conftest)\.py")
_TEST_SETTINGS = {
    "pytest.ini", ".pytest.ini", "pytest.toml", ".pytest.toml", "tox.ini", "noxfile.py",
    "sitecustomize.py", "usercustomize.py",
}  # fmt: skip
# The packages were installed before the fix, so a change here would not be tested.
_PACKAGE_FILES = {
    "pyproject.toml", "setup.cfg", "setup.py", "pipfile", "pipfile.lock",
    "poetry.lock", "uv.lock", "pdm.lock", "environment.yml",
}  # fmt: skip
_REQUIREMENTS = re.compile(
    r"(.*/)?(requirements/.*|[^/]*(requirements|constraints)[^/]*)\.(txt|in)"
)


class GateError(RuntimeError):
    """The gate cannot decide. This says nothing about the fix."""


@dataclass(frozen=True)
class TestCheck:
    """Whether a test shows the bug, and why not."""

    __test__ = False  # not a test, whatever pytest thinks of its name

    sha: str
    proven: bool
    reason: str


class Gate:
    """Checks tests and fixes for one run.

    Steps can be repeated after a crash. What is already stored is not run again.
    """

    def __init__(
        self,
        store: Store,
        run: Run,
        project: Project,
        image: str,
        runtime: str = GVISOR,
        imports: tuple[str, ...] = (".",),
    ) -> None:
        """image needs pytest. imports are folders that the tests import from."""
        if fingerprint(project.files) != run.files_sha:
            raise GateError("These are not the project files that the run names")
        self._store, self._run = store, run
        self._project, self._files = project, project.files
        self._image, self._runtime, self._imports = image, runtime, imports
        for old in store.executions(run.id):
            test = store.test(old.test_sha) if old.test_sha else None
            if (old.image, old.runtime, old.command) != (
                image,
                runtime,
                self._command(test),
            ):
                raise GateError(
                    "This run began with another image, runtime or test command. "
                    "Results would not be comparable, so start a new run"
                )

    @property
    def run(self) -> Run:
        return self._run

    @property
    def files(self) -> Mapping[str, bytes]:
        """The original project."""
        return self._files

    # Proving the bug

    def prove(self, test: ReproTest) -> TestCheck:
        """Run a new test on the original code. It must fail every time, as expected."""
        sha = self._store.add_test(self._run, test)
        if problem := self._test_problem(test):
            return TestCheck(sha, False, problem)
        for execution in self._executions(Purpose.REPRO_BEFORE, REPEATS, sha):
            if execution.judgement is not Judgement.FAILS_AS_EXPECTED:
                return TestCheck(sha, False, explain(execution, test))
        return TestCheck(sha, True, f"failed {REPEATS} times as expected")

    def _test_problem(self, test: ReproTest) -> str | None:
        name = test.path.split("/")[-1]
        if not re.fullmatch(r"test_.*\.py", name):
            return "a test file must be named test_*.py"
        if problem := self._place_problem(test.path):
            return problem
        if test.path in self._files:
            return "the project already has a file with this name"
        if _expected(test)[0] in _SETUP_ERRORS:
            return "this error cannot be told apart from a broken setup"
        return None

    # Checking a fix

    def check(self, fix: Fix) -> Verdict:
        """Decide about one fix. The first decision about a fix is final in this run."""
        sha = self._store.add_fix(self._run, fix)
        for verdict in self._store.verdicts(self._run.id):
            if verdict.fix_sha == sha:
                return verdict
        self._finish_proofs()
        proving, unsteady = self._tests_that_showed_the_bug()
        if not proving:
            raise GateError("No test shows the bug yet, so no fix can be checked")
        if problem := self._fix_problem(fix, (*proving, *unsteady)):
            return self._decide(sha, False, problem, proving, Suite.NOT_RUN)
        for test_sha in (*proving, *unsteady):
            for execution in self._executions(
                Purpose.REPRO_AFTER, REPEATS, test_sha, sha
            ):
                if execution.judgement is not Judgement.PASSES:
                    test = self._store.test(test_sha)
                    why = f"{test.path}: {explain(execution, test)}"
                    return self._decide(sha, False, why, proving, Suite.NOT_RUN)
        return self._compare_own_tests(sha, proving)

    def _compare_own_tests(self, sha: str, proving: tuple[str, ...]) -> Verdict:
        [before] = self._executions(Purpose.SUITE_BEFORE, 1)
        no_tests = before.judgement is Judgement.NO_TESTS
        if not (before.results or no_tests):
            raise GateError(
                f"The project's own tests cannot be compared: {explain(before)}"
            )
        report = read_report(before.stdout)
        if problem := self._changes_test_file(sha, before):
            return self._decide(sha, False, problem, proving, Suite.NOT_RUN)
        [after] = self._executions(Purpose.SUITE_AFTER, 1, fix_sha=sha)
        # The fix itself may have turned a file into a part of pytest.
        if problem := self._changes_test_file(sha, after):
            return self._decide(sha, False, problem, proving, Suite.NEW_FAILURES)
        suite = Suite.NO_TEST_SUITE if no_tests else Suite.NO_NEW_FAILURES
        reason = "every check passed"
        if no_tests:
            reason += ", but the project has no tests of its own"
        elif "passed" not in report["results"].values():
            reason += ", but none of the project's own tests passed before"
        try:
            return self._decide(sha, True, reason, proving, suite)
        except NotProven as problem:
            if str(problem) not in _WORSE:
                raise GateError(f"The gate could not finish: {problem}") from problem
            worse = [
                name
                for name in sorted({*before.results, *after.results})
                if not after.results.get(name, False) and before.results.get(name, True)
            ]
            why = f"{problem}. Tests that got worse: {', '.join(worse[:20]) or 'none'}"
            return self._decide(sha, False, why, proving, Suite.NEW_FAILURES)

    def _changes_test_file(self, sha: str, execution: Execution) -> str | None:
        """The project may have its own rules for naming test files."""
        report = read_report(execution.stdout)
        used = {same_file_key(path) for path in report["test_files"]} if report else ()
        for path in self._store.fix(sha).files:
            if same_file_key(path) in used:
                return f"a fix may not change tests or test settings: {path}"
        return None

    def _decide(
        self, sha: str, accepted: bool, reason: str, tests: tuple, suite: Suite
    ) -> Verdict:
        verdict = Verdict(
            run_id=self._run.id,
            bug_id=self._run.bug_id,
            fix_sha=sha,
            accepted=accepted,
            reason=reason,
            test_shas=tests,
            suite=suite,
        )
        self._store.add_verdict(verdict)
        return verdict

    def _finish_proofs(self) -> None:
        """A test that showed the bug may have been interrupted before all its runs."""
        shown = {
            execution.test_sha
            for execution in self._store.executions(self._run.id)
            if execution.purpose is Purpose.REPRO_BEFORE
            and execution.judgement is Judgement.FAILS_AS_EXPECTED
        }
        for test_sha in sorted(shown):
            done = self._executions(Purpose.REPRO_BEFORE, REPEATS, test_sha)
            if done[-1].judgement is Judgement.NO_RESULT:
                raise GateError(
                    f"A test that showed the bug did not finish: {explain(done[-1])}"
                )

    def _tests_that_showed_the_bug(self) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """Those that did every time, and those that did only sometimes."""
        found: dict[str, list[Judgement]] = {}
        for execution in self._store.executions(self._run.id):
            if (
                execution.purpose is Purpose.REPRO_BEFORE
                and execution.judgement is not Judgement.NO_RESULT
            ):
                found.setdefault(execution.test_sha, []).append(execution.judgement)
        shown = {
            sha: set(judgements) == {Judgement.FAILS_AS_EXPECTED}
            and len(judgements) >= REPEATS
            for sha, judgements in sorted(found.items())
            if Judgement.FAILS_AS_EXPECTED in judgements
        }
        return (
            tuple(sha for sha, steady in shown.items() if steady),
            tuple(sha for sha, steady in shown.items() if not steady),
        )

    def _fix_problem(self, fix: Fix, test_shas: tuple[str, ...]) -> str | None:
        """Why the fix may not even be tried."""
        tests = [self._store.test(sha).path for sha in test_shas]
        for path, content in fix.files.items():
            if is_test_file(path):
                return f"a fix may not change tests or test settings: {path}"
            for test in tests:
                if f"{same_file_key(test)}/".startswith(f"{same_file_key(path)}/"):
                    return f"the fix is in the place of a new test: {path}"
            if _is_package_file(path):
                return f"a change to the packages would not be tested: {path}"
            if problem := self._place_problem(path):
                return problem
            if content is None and path not in self._files:
                return f"the fix deletes a file that does not exist: {path}"
        changed = apply(self._files, fix)
        if changed == self._files:
            return "the fix changes nothing"
        if not changed:
            return "the fix deletes the whole project"
        return None

    def _place_problem(self, path: str) -> str | None:
        """Why no file may be written here."""
        if max(map(len, path.encode().split(b"/"))) > 255 or len(path) > 1000:
            return f"the name is too long for Linux: {path[:100]}..."
        key = same_file_key(path)
        for other in self._project.skipped:
            if f"{key}/".startswith(f"{same_file_key(other.rstrip('/'))}/"):
                return (
                    f"this was left out of the project, so it stays as it is: {other}"
                )
        for other in self._files:
            other_key = same_file_key(other)
            if other != path and other_key == key:
                return f"the name differs only in upper and lower case from {other}"
            if other_key.startswith(f"{key}/") or key.startswith(f"{other_key}/"):
                return f"{path} and {other} cannot both exist"
        return None

    # Running

    def _executions(
        self,
        purpose: Purpose,
        times: int,
        test_sha: str | None = None,
        fix_sha: str | None = None,
    ) -> list[Execution]:
        """Run until there are enough results, or until one is not as hoped for."""
        good = {
            Purpose.REPRO_BEFORE: Judgement.FAILS_AS_EXPECTED,
            Purpose.REPRO_AFTER: Judgement.PASSES,
        }.get(purpose)
        done = [
            execution
            for execution in self._store.executions(self._run.id)
            if (execution.purpose, execution.test_sha, execution.fix_sha)
            == (purpose, test_sha, fix_sha)
            # Being stopped on the original code says nothing, so that may be repeated.
            and (fix_sha or execution.judgement is not Judgement.NO_RESULT)
        ]
        while len(done) < times and all(
            good is None or execution.judgement is good for execution in done
        ):
            done.append(self._execute(purpose, test_sha, fix_sha))
        return done

    def _command(self, test: ReproTest | None) -> tuple[str, ...]:
        options = {
            "single": test is not None,
            "paths": [test.path] if test else [],
            "imports": list(self._imports),
        }
        return ("python", "-I", "-c", HARNESS, "start", json.dumps(options))

    def _execute(
        self, purpose: Purpose, test_sha: str | None, fix_sha: str | None
    ) -> Execution:
        files = dict(self._files)
        test = None
        if fix_sha:
            files = apply(files, self._store.fix(fix_sha))
        if test_sha:
            test = self._store.test(test_sha)
            files[test.path] = test.content.encode()
        command = self._command(test)
        limits = TEST_LIMITS if test else SUITE_LIMITS
        execution_id = new_id()
        result = sandbox.run(
            list(command),
            limits=limits,
            runtime=self._runtime,
            image=self._image,
            files=files,
        )
        report = read_report(result.stdout)
        if result.exit_code == harness.NO_PYTEST:
            raise GateError(f"pytest does not start in this image: {result.stderr!r}")
        if result.stopped_for == "crash":
            raise GateError("The box died, which can be trouble in the sandbox")
        judgement = judge(result.exit_code, report, test)
        if purpose is Purpose.SUITE_BEFORE and result.exit_code == harness.NO_ANSWER:
            # Nobody knows which tests are missing.
            judgement = Judgement.NO_RESULT
        if fix_sha and judgement is Judgement.PASSES and test_sha:
            if sorted(report["collected"]) != sorted(self._names_before(test_sha)):
                judgement = Judgement.NO_RESULT  # not the tests that failed before
        execution = Execution(
            id=execution_id,
            run_id=self._run.id,
            bug_id=self._run.bug_id,
            purpose=purpose,
            judgement=judgement,
            test_sha=test_sha,
            fix_sha=fix_sha,
            command=command,
            image=result.image,
            runtime=result.runtime,
            exit_code=result.exit_code,
            stopped_for=result.stopped_for,
            results=(
                {}
                if test or judgement is Judgement.NO_RESULT
                else self._own_results(judgement, report)
            ),
            stdout=result.stdout,
            stderr=result.stderr,
        )
        self._store.add_execution(execution)
        return execution

    def _own_results(self, judgement: Judgement, report: dict) -> dict[str, bool]:
        """What happened to each of the project's own tests, and to the files with them.

        Tests that were skipped or expected to fail are left out. So when a test starts
        to be one of those, it counts as missing.
        """
        if judgement is Judgement.NO_TESTS:
            return {}
        broken = {name.split("::")[0] or "the project" for name in report["not_loaded"]}
        files = {"the project", *report["test_files"], *broken}
        for execution in self._store.executions(self._run.id):
            # Whatever could not be loaded before the fix is looked at again after it.
            if execution.purpose is Purpose.SUITE_BEFORE:
                files.update(
                    name.removesuffix(_LOADS)
                    for name in execution.results
                    if name.endswith(_LOADS)
                )
        return {
            name: outcome == "passed"
            for name, outcome in report["results"].items()
            if outcome not in ("skipped", "xfailed")
        } | {f"{name}{_LOADS}": name not in broken for name in sorted(files)}

    def _names_before(self, test_sha: str) -> list[str]:
        for execution in self._store.executions(self._run.id):
            if (
                execution.purpose is Purpose.REPRO_BEFORE
                and execution.test_sha == test_sha
                and execution.judgement is Judgement.FAILS_AS_EXPECTED
            ):
                return read_report(execution.stdout)["collected"]
        raise GateError("This test never showed the bug")


# Reading results


class _Error(Record):
    phase: Text
    type: Text
    message: str


class _Report(Record):
    """What the harness prints. A program in the box may have made it up."""

    code: int
    pytest: str | None
    collected: list[Text]
    results: dict[Text, Text]
    errors: dict[Text, _Error]
    not_loaded: dict[str, str]
    test_files: list[Text]
    ran: dict[Text, list[Text]]
    finished: int | None
    returned: int


def read_report(stdout: bytes) -> dict | None:
    """None when the report is missing or damaged."""
    try:
        return _Report.model_validate_json(stdout).model_dump()
    except ValueError:
        return None


def judge(
    exit_code: int | None, report: dict | None, test: ReproTest | None
) -> Judgement:
    if exit_code is None or report is None or report["code"] != exit_code:
        return Judgement.NO_RESULT
    if exit_code == harness.PASSED:
        return Judgement.PASSES
    if exit_code == harness.NO_TESTS and test is None:
        return Judgement.NO_TESTS
    if test is not None and _why_not_as_expected(report, test) is None:
        return Judgement.FAILS_AS_EXPECTED
    return Judgement.FAILS_OTHERWISE


def _expected(test: ReproTest) -> tuple[str, str]:
    """Split "KeyError: 'id'" into the type and the text to look for."""
    kind, _, message = test.expected.partition(":")
    return kind.strip().split(".")[-1], message.strip()


def _why_not_as_expected(report: dict, test: ReproTest) -> str | None:
    """None when the test failed because of the expected error in the project's code."""
    if report["code"] != harness.FAILED:
        for name, outcome in report["results"].items():
            if outcome in ("skipped", "xfailed"):
                return f"{name} was skipped, or was expected to fail"
        if report["errors"] and set(report["results"].values()) == {"passed"}:
            return "a test passed only after it had failed first"
        return "the test did not run to its end"
    if report["not_loaded"]:
        return f"the test could not be loaded: {_first(report['not_loaded'])}"
    if set(report["collected"]) != set(report["results"]):
        return "not every test in the file ran"
    kind, message = _expected(test)
    for name, outcome in report["results"].items():
        if outcome not in ("passed", "failed"):
            return f"{name} was skipped, or was expected to fail"
        if outcome != "failed":
            continue
        error = report["errors"].get(name)
        if error is None:
            return f"{name} failed without an error"
        found = f"{error['type']}: {error['message']}"
        if error["phase"] != "call":
            return f"{name} failed while it was being prepared: {found}"
        if error["type"] != kind or message not in error["message"]:
            return f"expected {test.expected}, but got {found}"
        if all(is_test_file(path) for path in report["ran"].get(name, [])):
            return f"{name} never ran the project's code"
    return None


def explain(execution: Execution, test: ReproTest | None = None) -> str:
    """One sentence on what happened, for people and for the next try."""
    if execution.stopped_for:
        return f"it was stopped because of {execution.stopped_for}"
    report = read_report(execution.stdout)
    if report is None or report["code"] != execution.exit_code:
        return "the test report is missing or damaged"
    if execution.judgement is Judgement.NO_RESULT:
        if execution.exit_code == harness.NO_ANSWER:
            return "the tests ended early"
        return "different tests ran than on the original code"
    if execution.judgement is Judgement.PASSES:
        return "it passed"
    if execution.judgement is Judgement.FAILS_AS_EXPECTED:
        return f"it failed with {test.expected if test else 'the expected error'}"
    if execution.judgement is Judgement.NO_TESTS:
        return "there are no tests"
    if test is not None:
        return _why_not_as_expected(report, test) or "it failed"
    if report["not_loaded"]:
        return f"tests could not be loaded: {_first(report['not_loaded'])}"
    return f"pytest ended with {report['finished']}"


def _first(errors: Mapping[str, str]) -> str:
    name, message = next(iter(errors.items()))
    return f"{name}: {message[-500:]}"


# Applying a fix


def is_test_file(path: str) -> bool:
    *folders, name = path.lower().split("/")
    return (
        not _TEST_FOLDERS.isdisjoint(folders)
        or name in _TEST_SETTINGS
        or name.endswith(".pth")
        or bool(_TEST_FILE.fullmatch(name))
    )


def _is_package_file(path: str) -> bool:
    path = path.lower()
    return path.split("/")[-1] in _PACKAGE_FILES or bool(_REQUIREMENTS.fullmatch(path))


def apply(files: Mapping[str, bytes], fix: Fix) -> dict[str, bytes]:
    """A changed copy of the files. The original stays as it is."""
    changed = dict(files)
    for path, content in fix.files.items():
        if content is None:
            changed.pop(path, None)
        else:
            changed[path] = content.encode()
    return changed


def _lines(text: str) -> list[str]:
    """Only a line feed ends a line, as in other diff programs."""
    return re.findall(r"[^\n]*\n|[^\n]+", text)


def diff(files: Mapping[str, bytes], fix: Fix) -> str:
    """What the fix changes, worked out from the files and not taken from the model."""
    parts = []
    for path, content in sorted(fix.files.items()):
        old = files.get(path)
        new = None if content is None else content.encode()
        if old == new:
            continue
        lines = [
            [] if data is None else _lines(data.decode("utf-8", "backslashreplace"))
            for data in (old, new)
        ]
        names = [
            "/dev/null" if data is None else f"{side}/{path}"
            for side, data in (("a", old), ("b", new))
        ]
        # An empty file, or bytes that look the same as text, have no lines to show.
        shown = list(difflib.unified_diff(*lines, *names)) or [
            f"--- {names[0]}\n",
            f"+++ {names[1]}\n",
        ]
        for line in shown:
            is_whole = line.endswith("\n")
            parts.append(
                line if is_whole else f"{line}\n\\ No newline at end of file\n"
            )
    return "".join(parts)
