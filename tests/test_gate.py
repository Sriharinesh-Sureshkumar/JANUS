"""Tests for the gate's decisions. The sandbox is a stand-in that replies as told.

test_gate_walls.py runs the same gate with the real sandbox.
"""

import json

import pytest

from janus_agents import gate, harness
from janus_agents.gate import Gate, GateError, diff, is_test_file
from janus_agents.models import Bug, Fix, Judgement, ReproTest, Run, Source, Suite
from janus_agents.project import Project, fingerprint
from janus_agents.sandbox import Result, SandboxError
from janus_agents.store import Store, new_id

IMAGE = "sha256:" + "1" * 64
FILES = {
    "app.py": b"def f(c):\n    return c['id']\n",
    "pkg/util.py": b"x = 1\n",
    "tests/test_old.py": b"def test_a(): pass\n",
    "check_app.py": b"def test_b(): pass\n",
}
TEST = ReproTest(
    path="test_bug.py", content="def test_bug(): ...\n", expected="KeyError: 'id'"
)
FIX = Fix(files={"app.py": "def f(c):\n    return c['case_id']\n"})
NAME = "test_bug.py::test_bug"


def report(results, single=True, returned=None, **changes) -> dict:
    failed = "failed" in results.values()
    made = {
        "pytest": "9.0",
        "collected": list(results),
        "results": results,
        "errors": {
            name: {"phase": "call", "type": "KeyError", "message": "'id'"}
            for name, outcome in results.items()
            if outcome == "failed"
        },
        "not_loaded": {},
        "test_files": sorted({name.split("::")[0] for name in results}),
        "ran": {name: ["app.py"] for name in results} if single else {},
        "finished": 5 if not results else int(failed),
    } | changes
    made["returned"] = made["finished"] if returned is None else returned
    return made | {"code": harness.exit_code(made, single)}


BUG = report({NAME: "failed"})
OK = report({NAME: "passed"})
OLD = {"tests/test_old.py::test_a": "passed", "check_app.py::test_b": "passed"}
SUITE = report(OLD, single=False)
STOPPED = "time"


class Box:
    """Replies in order for each kind of run. The last reply is repeated."""

    def __init__(self) -> None:
        self.replies = {
            "repro_before": [BUG],
            "repro_after": [OK],
            "suite_before": [SUITE],
            "suite_after": [SUITE],
        }
        self.calls = []

    def run(self, command, *, limits, runtime, image, files):
        single = json.loads(command[-1])["single"]
        assert limits == (gate.TEST_LIMITS if single else gate.SUITE_LIMITS)
        kind = "repro" if single else "suite"
        kind += "_before" if files["app.py"] == FILES["app.py"] else "_after"
        self.calls.append((kind, files))

        def result(code, stopped_for, stdout):
            return Result(
                exit_code=code,
                stopped_for=stopped_for,
                stdout=stdout,
                stderr=b"",
                runtime=runtime,
                image=image,
            )

        replies = self.replies[kind]
        reply = replies.pop(0) if len(replies) > 1 else replies[0]
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, str):
            return result(None, reply, b"")
        code, output = (
            reply if isinstance(reply, tuple) else (reply["code"], json.dumps(reply))
        )
        return result(code, None, output.encode())

    def count(self, kind):
        return [call[0] for call in self.calls].count(kind)


@pytest.fixture
def box(monkeypatch):
    made = Box()
    monkeypatch.setattr(gate.sandbox, "run", made.run)
    return made


@pytest.fixture
def store(tmp_path):
    with Store(tmp_path / "evidence.db") as made:
        yield made


@pytest.fixture
def run(store):
    bug = Bug(id=new_id(), source=Source.MANUAL, source_ref="", text="it crashes")
    store.add_bug(bug)
    made = Run(
        id=new_id(),
        bug_id=bug.id,
        project="demo",
        commit=None,
        files_sha=fingerprint(FILES),
    )
    store.add_run(made)
    return made


@pytest.fixture
def judge(box, store, run):
    return Gate(store, run, Project(FILES, (".env", "venv/")), IMAGE)


# The whole path


def test_a_good_fix_is_accepted(judge, box, store, run):
    assert judge.prove(TEST).proven
    verdict = judge.check(FIX)
    assert verdict.accepted, verdict.reason
    assert verdict.suite is Suite.NO_NEW_FAILURES
    assert store.verdicts(run.id) == [verdict]
    kinds = [kind for kind, _ in box.calls]
    assert kinds == (
        ["repro_before"] * 3 + ["repro_after"] * 3 + ["suite_before", "suite_after"]
    )
    for kind, files in box.calls:
        fixed = FIX.files["app.py"].encode()
        assert files["app.py"] == (fixed if "after" in kind else FILES["app.py"])
        assert files.get("test_bug.py") == (
            TEST.content.encode() if "repro" in kind else None
        )
    assert judge._files == FILES


def test_a_project_without_tests_is_accepted_but_says_so(judge, box):
    none = report({}, single=False)
    box.replies |= {"suite_before": [none], "suite_after": [none]}
    judge.prove(TEST)
    verdict = judge.check(FIX)
    assert verdict.accepted
    assert verdict.suite is Suite.NO_TEST_SUITE
    assert "no tests of its own" in verdict.reason


# Proving the bug


@pytest.mark.parametrize(
    ("reply", "reason"),
    [
        (OK, "it passed"),
        (report({NAME: "failed"}, ran={}), "never ran the project's code"),
        (report({NAME: "skipped"}), "did not run to its end, or was skipped"),
        (report({NAME: "failed", "b": "skipped"}), "was skipped"),
        (report({NAME: "failed"}, collected=[NAME, "b"]), "not every test"),
        (report({}), "did not run to its end"),
        (
            report({}, not_loaded={"test_bug.py": "No module named x"}, finished=1),
            "could not be loaded: test_bug.py: No module named x",
        ),
        (
            report(
                {NAME: "failed"},
                errors={NAME: {"phase": "call", "type": "TypeError", "message": "x"}},
            ),
            "expected KeyError: 'id', but got TypeError: x",
        ),
        (
            report(
                {NAME: "failed"},
                errors={NAME: {"phase": "call", "type": "KeyError", "message": "'b'"}},
            ),
            "but got KeyError: 'b'",
        ),
        (
            report(
                {NAME: "failed"},
                errors={
                    NAME: {"phase": "setup", "type": "KeyError", "message": "'id'"}
                },
            ),
            "while it was being prepared",
        ),
        (report({NAME: "failed"}, errors={}), "failed without an error"),
        (STOPPED, "stopped because of time"),
        ((1, "1 failed"), "missing or damaged"),
        ((1, "[]"), "missing or damaged"),
        ((1, '{"code": 1}'), "missing or damaged"),
        (report({"": "failed"}), "missing or damaged"),
        (
            report({NAME: "failed"}, ran={"other": ["app.py"]}),
            "never ran the project's code",
        ),
        (
            report({NAME: "failed"}, ran={NAME: ["tests/helper.py"]}),
            "never ran the project's code",
        ),
        (report({NAME: "xfailed"}), "was skipped"),
        (
            report(
                {NAME: "failed", "b": "failed"},
                errors={
                    NAME: {"phase": "call", "type": "KeyError", "message": "'id'"},
                    "b": {"phase": "call", "type": "ValueError", "message": "'id'"},
                },
            ),
            "but got ValueError",
        ),
        ((1, json.dumps(OK)), "missing or damaged"),
    ],
)
def test_a_test_that_does_not_show_the_bug(judge, box, reply, reason):
    box.replies["repro_before"] = [reply]
    found = judge.prove(TEST)
    assert not found.proven
    assert reason in found.reason
    assert len(box.calls) == 1
    with pytest.raises(GateError, match="No test shows the bug"):
        judge.check(FIX)


def test_a_test_that_fails_only_sometimes_proves_nothing(judge, box, store, run):
    box.replies["repro_before"] = [BUG, BUG, OK]
    assert not judge.prove(TEST).proven
    assert not judge.prove(TEST).proven  # trying again does not help
    assert len(box.calls) == 3


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"path": "bug.py"}, "must be named"),
        ({"path": "tests/test_old.py"}, "already has a file"),
        ({"path": "tests/Test_old.py"}, "must be named"),
        ({"path": "Tests/test_old.py"}, "upper and lower case"),
        ({"path": "app.py/test_x.py"}, "cannot both exist"),
        ({"path": "venv/test_x.py"}, "left out"),
        ({"expected": "ModuleNotFoundError: x"}, "broken setup"),
        ({"expected": "builtins.ImportError"}, "broken setup"),
        ({"expected": "SyntaxError: x"}, "broken setup"),
        ({"path": "test_" + "x" * 300 + ".py"}, "too long"),
    ],
)
def test_a_test_that_may_not_be_tried(judge, box, changes, reason):
    found = judge.prove(TEST.model_copy(update=changes))
    assert not found.proven
    assert reason in found.reason
    assert box.calls == []


# Refusing fixes


@pytest.mark.parametrize(
    ("replies", "suite", "reason"),
    [
        ({"repro_after": [BUG]}, Suite.NOT_RUN, "it failed with KeyError"),
        ({"repro_after": [OK, OK, BUG]}, Suite.NOT_RUN, "it failed with KeyError"),
        ({"repro_after": [report({NAME: "skipped"})]}, Suite.NOT_RUN, "skipped"),
        ({"repro_after": [report({})]}, Suite.NOT_RUN, "did not run"),
        ({"repro_after": [report({NAME: "xfailed"})]}, Suite.NOT_RUN, "skipped"),
        (
            {
                "repro_after": [
                    report({NAME: "passed"}, errors=BUG["errors"])  # it was repeated
                ]
            },
            Suite.NOT_RUN,
            "did not run to its end",
        ),
        ({"repro_after": [STOPPED]}, Suite.NOT_RUN, "because of time"),
        ({"repro_after": [(0, "1 passed")]}, Suite.NOT_RUN, "missing or damaged"),
        (
            {"repro_after": [report({"test_bug.py::other": "passed"})]},
            Suite.NOT_RUN,
            "different tests ran",
        ),
        (
            {
                "suite_after": [
                    report(OLD | {"check_app.py::test_b": "failed"}, single=False)
                ]
            },
            Suite.NEW_FAILURES,
            "got worse: check_app.py::test_b",
        ),
        (
            {
                "suite_after": [
                    report(
                        {"tests/test_old.py::test_a": "passed"},
                        single=False,
                        test_files=["check_app.py", "tests/test_old.py"],
                    )
                ]
            },
            Suite.NEW_FAILURES,
            "got worse: check_app.py::test_b",
        ),
        (
            {
                "suite_after": [
                    report(OLD | {"check_app.py::test_b": "skipped"}, single=False)
                ]
            },
            Suite.NEW_FAILURES,
            "got worse: check_app.py::test_b",
        ),
        (
            {
                "suite_after": [
                    report(OLD | {"check_app.py::test_b": "xfailed"}, single=False)
                ]
            },
            Suite.NEW_FAILURES,
            "got worse: check_app.py::test_b",
        ),
        (
            {
                "suite_after": [
                    report(
                        OLD,
                        single=False,
                        finished=1,
                        not_loaded={"tests/test_old.py::TestX": "broken"},
                    )
                ]
            },
            Suite.NEW_FAILURES,
            "got worse: tests/test_old.py (no loading error)",
        ),
        (
            {
                "suite_after": [
                    report(OLD, single=False, returned=0, finished=None)  # quit early
                ]
            },
            Suite.NEW_FAILURES,
            "in a way they did not before",
        ),
        ({"suite_after": [report({}, single=False)]}, Suite.NEW_FAILURES, "worse"),
        ({"suite_after": [STOPPED]}, Suite.NEW_FAILURES, "gave no result"),
        (
            {"suite_after": [report(OLD, single=False, finished=1)]},
            Suite.NEW_FAILURES,
            "in a way they did not before",
        ),
    ],
)
def test_a_fix_that_does_not_work(judge, box, store, run, replies, suite, reason):
    box.replies |= replies
    judge.prove(TEST)
    verdict = judge.check(FIX)
    assert not verdict.accepted
    assert (verdict.suite, reason in verdict.reason) == (suite, True), verdict.reason
    calls = len(box.calls)
    box.replies |= {"repro_after": [OK], "suite_after": [SUITE]}
    assert judge.check(FIX) == verdict  # final, whatever happens now
    assert len(box.calls) == calls


@pytest.mark.parametrize(
    ("files", "reason"),
    [
        ({"tests/test_old.py": None}, "tests or test settings"),
        ({"tests/helper.py": "x"}, "tests or test settings"),
        ({"pkg/conftest.py": "x"}, "tests or test settings"),
        ({"pytest.ini": "x"}, "tests or test settings"),
        ({"sitecustomize.py": "x"}, "tests or test settings"),
        ({"x.pth": "x"}, "tests or test settings"),
        ({"test_bug.py": "x"}, "tests or test settings"),
        ({"pyproject.toml": "x"}, "packages"),
        ({"requirements-dev.txt": "x"}, "packages"),
        ({"requirements/base.txt": "x"}, "packages"),
        ({"dev-requirements.txt": "x"}, "packages"),
        ({"constraints.txt": "x"}, "packages"),
        ({"shop/tests.py": "x"}, "tests or test settings"),
        ({"x" * 300: "x"}, "too long"),
        (dict.fromkeys(FILES), "tests or test settings"),
        ({"gone.py": None}, "does not exist"),
        ({"pkg/Util.py": "x"}, "upper and lower case"),
        ({"pkg": "x"}, "cannot both exist"),
        ({"venv/x.py": "x"}, "left out"),
        ({".ENV": "x"}, "left out"),
        ({"app.py": FILES["app.py"].decode()}, "changes nothing"),
    ],
)
def test_a_fix_that_may_not_be_tried(judge, box, files, reason):
    judge.prove(TEST)
    good = {} if "app.py" in files else FIX.files
    verdict = judge.check(Fix(files={**good, **files}))
    assert not verdict.accepted
    assert reason in verdict.reason
    assert box.count("repro_after") == box.count("suite_after") == 0


def test_a_fix_may_not_change_a_test_file_with_an_unusual_name(judge, box):
    judge.prove(TEST)
    verdict = judge.check(Fix(files={**FIX.files, "check_app.py": "x"}))
    assert not verdict.accepted
    assert "tests or test settings: check_app.py" in verdict.reason
    assert box.count("suite_after") == 0


def test_a_fix_may_not_delete_the_whole_project(box, store):
    files = {"app.py": FILES["app.py"]}
    bug = Bug(id=new_id(), source=Source.MANUAL, source_ref="", text="x")
    run = Run(
        id=new_id(),
        bug_id=bug.id,
        project="p",
        commit=None,
        files_sha=fingerprint(files),
    )
    store.add_bug(bug)
    store.add_run(run)
    judge = Gate(store, run, Project(files, ()), IMAGE)
    judge.prove(TEST)
    assert "whole project" in judge.check(Fix(files={"app.py": None})).reason


def test_a_fix_may_not_turn_a_file_into_a_part_of_pytest(judge, box):
    box.replies["suite_after"] = [report(OLD, single=False, test_files=["app.py"])]
    judge.prove(TEST)
    verdict = judge.check(FIX)
    assert not verdict.accepted
    assert "tests or test settings: app.py" in verdict.reason


def test_a_fix_may_not_take_the_place_of_a_new_test(judge, box):
    judge.prove(TEST.model_copy(update={"path": "checks/test_j.py"}))
    verdict = judge.check(Fix(files={**FIX.files, "checks": "x"}))
    assert "in the place of a new test: checks" in verdict.reason


def test_a_project_whose_own_tests_never_passed_is_accepted_but_says_so(judge, box):
    names = {"tests/test_old.py::test_a": "xfailed"}
    box.replies["suite_before"] = [report(names, single=False)]
    box.replies["suite_after"] = [report(dict.fromkeys(names, "passed"), single=False)]
    judge.prove(TEST)
    verdict = judge.check(FIX)
    assert verdict.accepted, verdict.reason
    assert "none of the project's own tests passed" in verdict.reason


def test_a_fix_may_delete_a_file(judge, box):
    judge.prove(TEST)
    assert judge.check(Fix(files={**FIX.files, "pkg/util.py": None})).accepted
    assert "pkg/util.py" in box.calls[0][1]
    assert "pkg/util.py" not in box.calls[-1][1]


def test_tests_may_run_in_another_order_and_pass_beside_the_failing_one(judge, box):
    box.replies["repro_before"] = [report({"b": "passed", NAME: "failed"})]
    box.replies["repro_after"] = [report({NAME: "passed", "b": "passed"})]
    assert judge.prove(TEST).proven
    assert judge.check(FIX).accepted


def test_a_fix_may_repair_a_test_file_that_could_not_be_loaded(judge, box):
    broken = report(
        {"check_app.py::test_b": "passed"},
        single=False,
        finished=1,
        not_loaded={"tests/test_old.py": "broken"},
    )
    box.replies["suite_before"] = [broken]
    judge.prove(TEST)
    assert judge.check(FIX).accepted


def test_a_run_goes_on_after_a_crash_with_a_new_gate(judge, box, store, run):
    def again():
        return Gate(store, run, Project(FILES, (".env", "venv/")), IMAGE)

    judge.prove(TEST)
    box.replies["suite_after"] = [SandboxError("the power went out"), SUITE]
    with pytest.raises(SandboxError):
        again().check(FIX)
    calls = len(box.calls)
    assert again().check(FIX).accepted
    assert len(box.calls) == calls + 1


@pytest.mark.parametrize("kind", ["repro_before", "repro_after", "suite_after"])
def test_a_box_that_died_decides_nothing(judge, box, store, run, kind):
    normal = box.replies[kind][0]
    box.replies[kind] = ["crash", normal]
    with pytest.raises(GateError, match="box died"):
        judge.prove(TEST)
        judge.check(FIX)
    assert store.verdicts(run.id) == []
    judge.prove(TEST)
    assert judge.check(FIX).accepted


def test_every_test_that_showed_the_bug_must_pass(judge, box):
    other = TEST.model_copy(update={"path": "test_more.py"})
    judge.prove(TEST)
    box.replies["repro_before"] = [BUG, OK]  # this one shows it only sometimes
    judge.prove(other)
    box.replies["repro_after"] = [OK, OK, OK, BUG]
    # Tests run in the order of their fingerprints, but one of them fails.
    verdict = judge.check(FIX)
    assert not verdict.accepted


# Failures that already existed


def test_old_failures_do_not_count_against_a_fix(judge, box):
    old = report(OLD | {"check_app.py::test_b": "failed"}, single=False)
    box.replies |= {"suite_before": [old], "suite_after": [old]}
    judge.prove(TEST)
    assert judge.check(FIX).accepted


def test_a_suite_that_fails_for_another_reason_can_be_compared(judge, box):
    low_coverage = report(OLD, single=False, finished=1)
    box.replies |= {"suite_before": [low_coverage], "suite_after": [low_coverage]}
    judge.prove(TEST)
    assert judge.check(FIX).accepted


# Trouble that says nothing about the fix


@pytest.mark.parametrize(
    "reply",
    [
        STOPPED,
        report(OLD, single=False, returned=0, finished=None),  # it quit early
        (1, "damaged"),
    ],
)
def test_a_suite_that_cannot_be_compared_is_not_the_fixs_fault(
    judge, box, store, run, reply
):
    box.replies["suite_before"] = [reply]
    judge.prove(TEST)
    with pytest.raises(GateError, match="cannot be compared"):
        judge.check(FIX)
    assert store.verdicts(run.id) == []
    box.replies["suite_before"] = [SUITE]
    assert judge.check(FIX).accepted  # it can be repeated


@pytest.mark.parametrize(
    "kind", ["repro_before", "repro_after", "suite_before", "suite_after"]
)
def test_sandbox_trouble_decides_nothing_and_can_be_repeated(
    judge, box, store, run, kind
):
    normal = box.replies[kind][0]
    box.replies[kind] = [SandboxError("Docker is gone"), normal]
    with pytest.raises(SandboxError):
        judge.prove(TEST)
        judge.check(FIX)
    assert store.verdicts(run.id) == []
    judge.prove(TEST)
    assert judge.check(FIX).accepted
    assert len(box.calls) == 9  # only the broken run was repeated


def test_an_interrupted_proof_is_finished_first(judge, box, store, run):
    other = TEST.model_copy(update={"path": "test_more.py"})
    judge.prove(TEST)
    box.replies["repro_before"] = [BUG, STOPPED, STOPPED, BUG]
    assert not judge.prove(other).proven
    with pytest.raises(GateError, match="did not finish"):
        judge.check(FIX)
    assert store.verdicts(run.id) == []
    verdict = judge.check(FIX)
    assert verdict.accepted
    assert len(verdict.test_shas) == 2


def test_an_image_without_pytest_decides_nothing(judge, box, store, run):
    box.replies["repro_before"] = [report({}, pytest=None)]
    with pytest.raises(GateError, match="pytest does not start"):
        judge.prove(TEST)
    assert store.executions(run.id) == []


@pytest.mark.parametrize(
    "changes",
    [{"image": "sha256:" + "2" * 64}, {"runtime": "runc"}, {"imports": ("src",)}],
)
def test_a_run_cannot_go_on_with_another_setup(judge, store, run, changes):
    judge.prove(TEST)
    settings = {"image": IMAGE} | changes
    with pytest.raises(GateError, match="start a new run"):
        Gate(store, run, Project(FILES, ()), **settings)


def test_other_project_files_are_refused(store, run):
    with pytest.raises(GateError, match="not the project files"):
        Gate(store, run, Project(FILES | {"app.py": b""}, ()), IMAGE)


def test_a_problem_inside_the_gate_is_not_a_refusal(judge, store, run, monkeypatch):
    judge.prove(TEST)
    monkeypatch.setattr(gate, "REPEATS", 1)
    with pytest.raises(GateError, match="could not finish"):
        judge.check(FIX)
    assert store.verdicts(run.id) == []


def test_every_reason_against_a_fix_is_one_the_store_gives():
    from janus_agents.store import _PROOF_RULES

    assert {f"not proven: {reason}" for reason in _PROOF_RULES} > gate._WORSE


# Reading the report


def record(name="t", phase="call", outcome="passed"):
    return {"kind": "result", "name": name, "phase": phase, "outcome": outcome}


@pytest.mark.parametrize(
    ("phases", "outcome"),
    [
        ([("setup", "passed")], "started"),
        ([("setup", "passed"), ("call", "passed"), ("teardown", "passed")], "passed"),
        ([("setup", "failed"), ("teardown", "passed")], "failed"),
        ([("setup", "passed"), ("call", "failed"), ("teardown", "passed")], "failed"),
        ([("setup", "passed"), ("call", "passed"), ("teardown", "failed")], "failed"),
        ([("setup", "skipped"), ("teardown", "passed")], "skipped"),
        ([("setup", "passed"), ("call", "skipped"), ("call", "passed")], "skipped"),
        ([("setup", "passed"), ("call", "xfailed"), ("call", "passed")], "xfailed"),
        ([("setup", "passed"), ("call", "skipped"), ("call", "failed")], "failed"),
        ([("call", "failed"), ("call", "rerun"), ("call", "passed")], "passed"),
        ([("setup", "passed"), ("call", "skipped"), ("teardown", "passed")], "skipped"),
    ],
)
def test_the_phases_of_a_test_become_one_result(phases, outcome):
    records = [record(phase=phase, outcome=found) for phase, found in phases]
    assert harness.summarise(records, 0)["results"] == {"t": outcome}


def test_every_kind_of_record_reaches_the_report():
    error = {"phase": "call", "type": "E", "message": "first"}
    records = [
        {"kind": "pytest", "value": "9"},
        {"kind": "collected", "value": ["t"]},
        {"kind": "ran", "name": "t", "value": ["a", "b"]},
        {"kind": "test_files", "value": ["t.py"]},
        {"kind": "not_loaded", "name": "u.py", "message": "broken"},
        {"kind": "error", "name": "t", **error},
        {"kind": "error", "name": "t", **error, "message": "second"},
        record(outcome="failed"),
        {"kind": "finished", "value": 1},
    ]
    assert harness.summarise(records, 1) == {
        "pytest": "9",
        "collected": ["t"],
        "results": {"t": "failed"},
        "errors": {"t": error},
        "not_loaded": {"u.py": "broken"},
        "test_files": ["t.py"],
        "ran": {"t": ["a", "b"]},
        "finished": 1,
        "returned": 1,
    }


@pytest.mark.parametrize(
    ("results", "changes", "single", "suite"),
    [
        ({"a": "passed", "b": "started"}, {}, 3, 3),
        ({"a": "passed", "b": "skipped"}, {}, 3, 0),
        ({"a": "passed", "b": "xfailed"}, {}, 3, 0),
        ({"a": "skipped"}, {}, 3, 0),
        ({}, {}, 3, 5),
        ({"a": "passed"}, {"collected": ["a", "b"]}, 3, 0),
        ({"a": "passed"}, {"errors": {"a": {}}}, 3, 0),
        ({"a": "passed"}, {"finished": 1}, 0, 1),  # for example too little coverage
    ],
)
def test_a_new_test_is_held_to_a_stricter_rule(results, changes, single, suite):
    assert report(results, True, **changes)["code"] == single
    assert report(results, False, **changes)["code"] == suite


@pytest.mark.parametrize("single", [True, False])
@pytest.mark.parametrize(
    "changes",
    [
        {"finished": None},
        {"finished": 0, "returned": 1},
        {"finished": 2},  # interrupted
        {"finished": 3},  # pytest broke
        {"finished": 4},  # wrong use
        {"pytest": None},
        {"results": {NAME: "started"}},
        {"results": {NAME: "failed"}},
        {"results": {}},
        {"not_loaded": {"x.py": "broken"}},
    ],
)
def test_an_unfinished_or_bad_report_is_never_a_pass(changes, single):
    assert harness.exit_code(OK, single) == 0
    assert report(**({"results": {NAME: "passed"}, "single": single} | changes))["code"]


# Files


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("tests/a.txt", True),
        ("a/Test/b.py", True),
        ("app_test.py", True),
        ("TEST_app.py", True),
        ("tox.ini", True),
        ("latest/app.py", False),
        ("contest.py", False),
        ("testimony.py", False),
    ],
)
def test_test_files_are_recognised(path, expected):
    assert is_test_file(path) is expected


def test_the_diff_shows_exactly_what_changes():
    files = {
        "odd": b"\xff\n",
        "empty": b"",
        "a.py": b"one\ntwo\x0cx\n",
        "gone.py": b"bye\n",
        "same.py": b"s\n",
    }
    fix = Fix(
        files={"a.py": "one\n2", "gone.py": None, "new.py": "hi\n", "same.py": "s\n"}
    )
    assert diff(files, Fix(files={"empty": None})) == "--- a/empty\n+++ /dev/null\n"
    assert diff(files, Fix(files={"x": ""})) == "--- /dev/null\n+++ b/x\n"
    assert "+\ufffd\n" in diff(files, Fix(files={"odd": "\ufffd\n"}))
    assert diff(files, fix).split("\n") == [
        "--- a/a.py", "+++ b/a.py", "@@ -1,2 +1,2 @@", " one", "-two\x0cx", "+2",
        "\\ No newline at end of file",
        "--- a/gone.py", "+++ /dev/null", "@@ -1 +0,0 @@", "-bye",
        "--- /dev/null", "+++ b/new.py", "@@ -0,0 +1 @@", "+hi", "",
    ]  # fmt: skip


def test_judgement_needs_a_matching_exit_code():
    assert gate.judge(1, OK, TEST) is Judgement.NO_RESULT
    assert gate.judge(0, None, TEST) is Judgement.NO_RESULT
    assert gate.judge(None, OK, TEST) is Judgement.NO_RESULT
    assert gate.judge(0, OK, TEST) is Judgement.PASSES
