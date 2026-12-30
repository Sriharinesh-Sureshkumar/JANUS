"""The evidence store must make the old JANUS-Lite failures impossible.

Numbers such as "failure 1" refer to docs/REFERENCE_AUDIT.md.
"""

import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest
from pydantic import ValidationError

from janus_agents.models import (
    Bug,
    Execution,
    Fix,
    Judgement,
    Outcome,
    Purpose,
    ReproTest,
    Run,
    Source,
    Suite,
    Verdict,
)
from janus_agents.store import EvidenceError, Store, new_id

TEST = ReproTest(path="tests/test_bug.py", content="assert f()", expected="KeyError")
FIX = Fix(files={"app.py": "def f(): return 1\n"})
BEFORE, AFTER = Purpose.REPRO_BEFORE, Purpose.REPRO_AFTER
SUITE_BEFORE, SUITE_AFTER = Purpose.SUITE_BEFORE, Purpose.SUITE_AFTER
EXIT = {
    Judgement.PASSES: 0,
    Judgement.FAILS_AS_EXPECTED: 1,
    Judgement.FAILS_OTHERWISE: 2,
    Judgement.NO_TESTS: 5,
}

SUITE_RESULTS = {
    Judgement.PASSES: {"test_a": True, "test_b": True},
    Judgement.FAILS_OTHERWISE: {"test_a": True, "test_b": False},
}


@pytest.fixture
def path(tmp_path):
    return tmp_path / "evidence.db"


@pytest.fixture
def store(path):
    with Store(path) as opened:
        yield opened


def start(store: Store) -> Run:
    bug = Bug(id=new_id(), source=Source.MANUAL, source_ref="", text="It crashes")
    run = Run(
        id=new_id(), bug_id=bug.id, project="demo", commit="a" * 40, files_sha="b" * 64
    )
    store.add_bug(bug)
    store.add_run(run)
    return run


def execution(run: Run, purpose: Purpose, judgement: Judgement, **changes) -> Execution:
    values = {
        "id": new_id(),
        "run_id": run.id,
        "bug_id": run.bug_id,
        "purpose": purpose,
        "judgement": judgement,
        "test_sha": None,
        "fix_sha": None,
        "command": ("python", "-m", "pytest"),
        "image": "python@sha256:1",
        "runtime": "runsc",
        "exit_code": EXIT.get(judgement),
        "stopped_for": None if judgement in EXIT else "time",
        "results": SUITE_RESULTS.get(judgement, {}) if "suite" in purpose else {},
        "stdout": b"out",
        "stderr": b"",
    }
    return Execution(**values | changes)


class Case:
    """A complete, honest proof. Each test spoils one part of it."""

    def __init__(self, store: Store) -> None:
        self.store = store
        self.run = start(store)
        self.test = store.add_test(self.run, TEST)
        self.fix = store.add_fix(self.run, FIX)

    def repro(self, before: str = "eee", after: str = "ppp", test=None) -> None:
        letters = {
            "e": Judgement.FAILS_AS_EXPECTED,
            "o": Judgement.FAILS_OTHERWISE,
            "p": Judgement.PASSES,
            "n": Judgement.NO_RESULT,
        }
        test = test or self.test
        for letter in before:
            self.add(BEFORE, letters[letter], test_sha=test)
        for letter in after:
            self.add(AFTER, letters[letter], test_sha=test, fix_sha=self.fix)

    def suite(self, before=Judgement.PASSES, after=Judgement.PASSES) -> None:
        self.add(SUITE_BEFORE, before)
        self.add(SUITE_AFTER, after, fix_sha=self.fix)

    def add(self, purpose, judgement, **changes) -> None:
        self.store.add_execution(execution(self.run, purpose, judgement, **changes))

    def accept(self, tests=None, suite=Suite.NO_NEW_FAILURES, **changes) -> None:
        values = {
            "run_id": self.run.id,
            "bug_id": self.run.bug_id,
            "fix_sha": self.fix,
            "accepted": True,
            "reason": "proven",
            "test_shas": tests or (self.test,),
            "suite": suite,
        }
        self.store.add_verdict(Verdict(**values | changes))


@pytest.fixture
def case(store):
    return Case(store)


def refused(message: str):
    return pytest.raises(EvidenceError, match=message)


# The honest path


def test_a_complete_proof_is_accepted(case):
    case.repro()
    case.suite()
    case.accept()
    assert case.store.outcome(case.run.id) is None
    case.store.end_run(case.run, Outcome.VERIFIED_FIXED, "done", case.fix)
    assert case.store.outcome(case.run.id) is Outcome.VERIFIED_FIXED


def test_a_project_without_tests_is_recorded_as_that(case):
    case.repro()
    case.suite(Judgement.NO_TESTS, Judgement.NO_TESTS)
    with refused("whether the project has tests"):
        case.accept()
    case.accept(suite=Suite.NO_TEST_SUITE)


def test_tests_that_already_failed_do_not_block_a_fix(case):
    case.repro()
    case.suite(Judgement.FAILS_OTHERWISE, Judgement.FAILS_OTHERWISE)
    case.accept()


# Failure 1: the verifier graded itself. Failure 3: a "fixed" row was typed in by hand.


def test_verified_fixed_needs_an_accepted_verdict(case):
    case.repro()
    case.suite()
    with refused("no accepted verdict"):
        case.store.end_run(case.run, Outcome.VERIFIED_FIXED, "trust me", case.fix)
    case.accept(accepted=False)
    with refused("no accepted verdict"):
        case.store.end_run(case.run, Outcome.VERIFIED_FIXED, "trust me", case.fix)
    assert case.store.outcome(case.run.id) is None


def test_an_accepted_verdict_for_another_fix_does_not_count(case):
    case.repro()
    case.suite()
    case.accept()
    other = case.store.add_fix(case.run, Fix(files={"app.py": "other"}))
    with refused("no accepted verdict"):
        case.store.end_run(case.run, Outcome.VERIFIED_FIXED, "done", other)


@pytest.mark.parametrize(
    ("before", "after", "message"),
    [
        ("", "ppp", "did not fail often enough"),
        ("ee", "ppp", "did not fail often enough"),
        ("eee", "", "did not pass often enough"),
        ("eee", "pp", "did not pass often enough"),
        ("eeep", "ppp", "mixed results"),
        ("eeeo", "ppp", "mixed results"),
        ("eee", "pppe", "mixed results"),
        ("eee", "pppn", "mixed results"),
        ("ooo", "ppp", "did not fail often enough"),
    ],
)
def test_weak_test_evidence_is_refused(case, before, after, message):
    case.repro(before, after)
    case.suite()
    with refused(message):
        case.accept()


@pytest.mark.parametrize(
    ("before", "after", "message"),
    [
        (Judgement.PASSES, Judgement.FAILS_OTHERWISE, "missing or failing"),
        (Judgement.PASSES, Judgement.NO_TESTS, "whether the project has tests"),
        (Judgement.PASSES, Judgement.NO_RESULT, "gave no result"),
        (Judgement.NO_RESULT, Judgement.PASSES, "were not compared"),
    ],
)
def test_a_bad_suite_is_refused(case, before, after, message):
    case.repro()
    case.suite(before, after)
    with refused(message):
        case.accept()


@pytest.mark.parametrize("suite", [Suite.NO_NEW_FAILURES, Suite.NO_TEST_SUITE])
@pytest.mark.parametrize("only", [None, SUITE_BEFORE, SUITE_AFTER])
def test_a_missing_suite_run_is_refused(case, suite, only):
    case.repro()
    good = Judgement.PASSES if suite is Suite.NO_NEW_FAILURES else Judgement.NO_TESTS
    if only is SUITE_BEFORE:
        case.add(SUITE_BEFORE, good)
    if only is SUITE_AFTER:
        case.add(SUITE_AFTER, good, fix_sha=case.fix)
    with refused("were not compared"):
        case.accept(suite=suite)


def test_a_verdict_without_tests_is_refused_twice(case):
    case.repro("", "")
    case.suite()
    values = {
        "run_id": case.run.id,
        "bug_id": case.run.bug_id,
        "fix_sha": case.fix,
        "accepted": True,
        "reason": "trust me",
        "test_shas": (),
        "suite": Suite.NO_NEW_FAILURES,
    }
    with pytest.raises(ValidationError, match="without a proving test"):
        Verdict(**values)
    # The database must refuse it too, even if the record's own check is skipped.
    with refused("no proving test"):
        case.store.add_verdict(Verdict.model_construct(**values))


def test_a_failing_test_cannot_be_left_out(case):
    other = TEST.model_copy(update={"path": "tests/test_other.py"})
    second = case.store.add_test(case.run, other)
    case.repro()
    case.repro("eee", "", test=second)
    case.suite()
    with refused("was left out"):
        case.accept()
    case.repro("", "eee", test=second)
    with refused("still shows the bug"):
        case.accept()
    with refused("did not pass often enough"):
        case.accept(tests=(case.test, second))


def test_evidence_from_another_fix_does_not_count(case):
    case.repro()
    case.suite()
    other = case.store.add_fix(case.run, Fix(files={"app.py": "other"}))
    with refused("did not pass often enough"):
        case.accept(fix_sha=other)


@pytest.mark.parametrize("change", [{"image": "python@sha256:2"}, {"runtime": "runc"}])
def test_before_and_after_must_use_the_same_sandbox(case, change):
    case.repro("eee", "")
    for _ in range(3):
        case.add(
            AFTER, Judgement.PASSES, test_sha=case.test, fix_sha=case.fix, **change
        )
    case.suite()
    with refused("different images or runtimes"):
        case.accept()


# Ways a reviewer got a false "verified_fixed" into the first version.


def finish(case) -> None:
    case.store.end_run(case.run, Outcome.VERIFIED_FIXED, "done", case.fix)


@pytest.mark.parametrize(
    ("late", "message"),
    [
        (lambda c: c.repro("", "e"), "mixed results"),
        (lambda c: c.repro("p", ""), "mixed results"),
        (lambda c: c.suite(after=Judgement.FAILS_OTHERWISE), "missing or failing"),
        (lambda c: c.repro("e", "", test=c.second), "was left out"),
        (lambda c: c.repro("", "e", test=c.second), "still shows the bug"),
    ],
)
def test_evidence_after_the_verdict_still_counts(case, late, message):
    case.second = case.store.add_test(
        case.run, TEST.model_copy(update={"path": "tests/test_second.py"})
    )
    case.repro()
    case.suite()
    case.accept()
    late(case)
    with refused(message):
        finish(case)
    assert case.store.outcome(case.run.id) is None


def test_saving_one_execution_three_times_counts_once(case):
    values = {"test_sha": case.test}
    one = execution(case.run, BEFORE, Judgement.FAILS_AS_EXPECTED, **values)
    for _ in range(3):
        case.store.add_execution(one)
    assert case.store.executions(case.run.id) == [one]
    case.repro("", "ppp")
    case.suite()
    with refused("did not fail often enough"):
        case.accept()
    with refused("recorded differently"):
        case.store.add_execution(one.model_copy(update={"stdout": b"other"}))


@pytest.mark.parametrize(
    "changed",
    ["tests/test_bug.py", "Tests/TEST_bug.py", "tests", "tests/test_bug.py/x"],
)
def test_a_fix_cannot_change_its_own_test(case, changed):
    case.fix = case.store.add_fix(case.run, Fix(files={changed: "def test(): pass"}))
    case.repro()
    case.suite()
    with refused("changes a test"):
        case.accept()


def test_a_test_from_another_run_does_not_limit_the_fix(case):
    other = start(case.store)
    test = case.store.add_test(other, TEST.model_copy(update={"path": "app.py"}))
    case.store.add_execution(
        execution(other, BEFORE, Judgement.FAILS_AS_EXPECTED, test_sha=test)
    )
    case.repro()
    case.suite()
    case.accept()


def test_commands_must_stay_the_same(case):
    case.repro("eee", "")
    values = {"test_sha": case.test, "fix_sha": case.fix}
    for _ in range(3):
        case.add(AFTER, Judgement.PASSES, command=("true",), **values)
    case.suite()
    with refused("a test ran with a different command"):
        case.accept()


def test_the_suite_command_must_stay_the_same(case):
    case.repro()
    case.add(SUITE_BEFORE, Judgement.PASSES)
    case.add(SUITE_AFTER, Judgement.PASSES, fix_sha=case.fix, command=("true",))
    with refused("own tests ran with a different command"):
        case.accept()


@pytest.mark.parametrize(
    ("before", "after", "fine"),
    [
        ({"a": False, "b": True}, {"a": False, "b": True}, True),
        ({"a": False, "b": True}, {"a": True, "b": True}, True),
        ({"a": False, "b": True}, {"a": True, "b": False}, False),
        ({"a": False, "b": True}, {"a": False}, False),
        ({"a": False}, {"a": False, "new": False}, False),
        ({}, {}, False),
    ],
)
def test_each_of_the_projects_tests_is_compared(case, before, after, fine):
    case.repro()
    for purpose, results in ((SUITE_BEFORE, before), (SUITE_AFTER, after)):
        fix = case.fix if purpose is SUITE_AFTER else None
        good = bool(results) and all(results.values())
        judgement = Judgement.PASSES if good else Judgement.FAILS_OTHERWISE
        case.add(purpose, judgement, results=results, fix_sha=fix)
    if fine:
        case.accept()
    else:
        with refused("missing or failing|gave no result"):
            case.accept()


def test_a_test_that_sometimes_passed_before_must_not_fail_now(case):
    case.repro()
    case.suite(Judgement.PASSES, Judgement.PASSES)
    case.suite(Judgement.FAILS_OTHERWISE, Judgement.FAILS_OTHERWISE)
    with refused("missing or failing"):
        case.accept()


def test_being_stopped_does_not_excuse_leaving_a_test_out(case):
    other = TEST.model_copy(update={"path": "tests/test_other.py"})
    second = case.store.add_test(case.run, other)
    case.repro()
    case.repro("eeen", "", test=second)
    case.suite()
    with refused("was left out"):
        case.accept()


# Ways the second review still got a false "verified_fixed"


@pytest.mark.parametrize(
    ("before", "after", "fine"),
    [
        # exit code and results; a broken test file leaves every listed test passing
        ((0, {"a": True}), (1, {"a": True}), False),
        ((1, {"a": False}), (1, {"a": True}), False),
        ((1, {"a": False}), (2, {"a": False}), False),
        ((1, {"a": True}), (1, {"a": True}), True),
        ((1, {"a": False}), (1, {"a": False}), True),
    ],
)
def test_a_suite_must_not_start_failing_without_a_reason(case, before, after, fine):
    case.repro()
    for purpose, (code, results) in ((SUITE_BEFORE, before), (SUITE_AFTER, after)):
        judgement = Judgement.FAILS_OTHERWISE if code else Judgement.PASSES
        fix = case.fix if purpose is SUITE_AFTER else None
        case.add(purpose, judgement, exit_code=code, results=results, fix_sha=fix)
    if fine:
        case.accept()
    else:
        with refused("in a way they did not before"):
            case.accept()


@pytest.mark.parametrize("before", ["eeep", "eeeo"])
@pytest.mark.parametrize(
    ("after", "fine"),
    [("", False), ("pp", False), ("ooo", False), ("nnn", False), ("ppp", True)],
)
def test_an_unsteady_test_must_still_pass_on_the_fix(case, before, after, fine):
    other = TEST.model_copy(update={"path": "tests/test_other.py"})
    second = case.store.add_test(case.run, other)
    case.repro()
    case.repro(before, after, test=second)
    case.suite()
    if fine:
        case.accept()
    else:
        with refused("not reliable on the fixed code"):
            case.accept()


@pytest.mark.parametrize("change", [{"command": ("true",)}, {"image": "other"}])
def test_an_unsteady_test_must_keep_its_setup(case, change):
    other = TEST.model_copy(update={"path": "tests/test_other.py"})
    second = case.store.add_test(case.run, other)
    case.repro()
    case.repro("eeep", "", test=second)
    for _ in range(3):
        case.add(AFTER, Judgement.PASSES, test_sha=second, fix_sha=case.fix, **change)
    case.suite()
    with refused("different"):
        case.accept()


@pytest.mark.parametrize("extra", [Judgement.NO_RESULT, Judgement.FAILS_OTHERWISE])
def test_one_clean_suite_run_before_means_it_must_be_clean_after(case, extra):
    case.repro()
    case.add(SUITE_BEFORE, Judgement.PASSES)
    same = {"exit_code": 137, "results": {"test_a": True, "test_b": True}}
    case.add(SUITE_BEFORE, extra, stopped_for=None, **same)
    case.add(SUITE_AFTER, Judgement.FAILS_OTHERWISE, fix_sha=case.fix, **same)
    with refused("in a way they did not before"):
        case.accept()


def test_a_stopped_suite_run_does_not_explain_a_failure(case):
    case.repro()
    odd = {"exit_code": 137, "results": {"a": True}}
    case.add(SUITE_BEFORE, Judgement.NO_RESULT, stopped_for=None, **odd)
    case.add(SUITE_BEFORE, Judgement.FAILS_OTHERWISE, results={"a": True})
    case.add(SUITE_AFTER, Judgement.FAILS_OTHERWISE, fix_sha=case.fix, **odd)
    with refused("in a way they did not before"):
        case.accept()


# Honest runs that the first version blocked


def test_being_stopped_on_the_original_code_does_not_block_a_retry(case):
    case.add(SUITE_BEFORE, Judgement.NO_RESULT)
    case.repro("neee")
    case.suite()
    case.accept()


def test_a_discarded_test_on_another_image_does_not_matter(case):
    other = TEST.model_copy(update={"path": "tests/test_other.py"})
    second = case.store.add_test(case.run, other)
    case.add(BEFORE, Judgement.FAILS_OTHERWISE, test_sha=second, image="python@old")
    case.repro()
    case.suite()
    case.accept()


@pytest.mark.parametrize("change", [{"command": ("old",)}, {"image": "python@old"}])
def test_a_retry_after_a_stop_may_change_the_setup(case, change):
    case.add(SUITE_BEFORE, Judgement.NO_RESULT, **change)
    case.add(BEFORE, Judgement.NO_RESULT, test_sha=case.test, **change)
    case.repro()
    case.suite()
    case.accept()


def test_a_test_that_never_showed_the_bug_does_not_limit_the_fix(case):
    case.store.add_test(case.run, TEST.model_copy(update={"path": "app.py"}))
    case.repro()
    case.suite()
    case.accept()


def test_the_order_of_tests_in_a_verdict_does_not_matter(case):
    other = TEST.model_copy(update={"path": "tests/test_other.py"})
    second = case.store.add_test(case.run, other)
    case.repro()
    case.repro(test=second)
    case.suite()
    case.accept(tests=(case.test, second))
    case.accept(tests=(second, case.test))


def test_failed_fixes_do_not_block_a_later_one(case):
    first = case.fix
    case.repro("eee", "eo")
    case.add(SUITE_BEFORE, Judgement.PASSES)
    case.add(SUITE_AFTER, Judgement.NO_RESULT, fix_sha=first, image="python@other")
    case.add(SUITE_AFTER, Judgement.FAILS_OTHERWISE, fix_sha=first, command=("x",))
    case.accept(accepted=False, suite=Suite.NEW_FAILURES)
    case.fix = case.store.add_fix(case.run, Fix(files={"app.py": "better"}))
    case.repro("", "ppp")
    case.add(SUITE_AFTER, Judgement.PASSES, fix_sha=case.fix)
    case.accept()
    finish(case)
    assert [v.accepted for v in case.store.verdicts(case.run.id)] == [False, True]


def test_every_step_can_be_repeated(case):
    bug = case.store.bug(case.run.bug_id)
    case.repro()
    case.suite()
    for _ in range(2):
        case.store.add_bug(bug)
        case.store.add_run(case.run)
        case.accept()
    finish(case)
    finish(case)
    with refused("recorded differently"):
        case.store.add_bug(bug.model_copy(update={"text": "other"}))
    with refused("recorded differently"):
        case.store.add_run(case.run.model_copy(update={"project": "other"}))


# Each test's evidence belongs to one test and one run


def test_failures_of_another_test_do_not_count(case):
    other = TEST.model_copy(update={"path": "tests/test_other.py"})
    second = case.store.add_test(case.run, other)
    case.repro()
    case.repro("", "ppp", test=second)
    case.suite()
    with refused("did not fail often enough"):
        case.accept(tests=(case.test, second))


def test_failures_in_another_run_do_not_count(case):
    case.repro()
    case.suite()
    again = Case(case.store)
    again.repro("", "ppp")
    again.suite()
    with refused("did not fail often enough"):
        again.accept()


# Failure 2: evidence was attached to the wrong bug.


def test_evidence_for_another_bug_is_refused(case):
    other = start(case.store)
    mixed = case.run.model_copy(update={"bug_id": other.bug_id})
    with refused("FOREIGN KEY"):
        case.store.add_execution(execution(mixed, SUITE_BEFORE, Judgement.PASSES))
    with refused("FOREIGN KEY"):
        case.store.add_fix(mixed, Fix(files={"new.py": ""}))
    with refused("FOREIGN KEY"):
        case.store.end_run(mixed, Outcome.ESCALATED, "mixed up")
    case.repro()
    case.suite()
    with refused("FOREIGN KEY"):
        case.accept(bug_id=other.bug_id)


def test_a_test_or_fix_from_another_run_is_refused(case):
    other = start(case.store)
    row = execution(other, BEFORE, Judgement.FAILS_AS_EXPECTED, test_sha=case.test)
    with refused("FOREIGN KEY"):
        case.store.add_execution(row)


def test_a_fix_from_another_run_is_refused(case):
    other = start(case.store)
    with refused("FOREIGN KEY"):
        row = execution(other, SUITE_AFTER, Judgement.PASSES, fix_sha=case.fix)
        case.store.add_execution(row)
    case.run = other
    with refused("FOREIGN KEY"):
        case.accept(accepted=False)


def test_wrong_kinds_are_refused(case):
    with refused("Not a fix"):
        case.store.add_fix(case.run, TEST)
    with refused("Not a test"):
        case.store.add_test(case.run, FIX)


def test_unknown_runs_and_bugs_are_refused(store):
    run = start(store)
    lost = run.model_copy(update={"id": new_id()})
    with refused("FOREIGN KEY"):
        store.add_execution(execution(lost, SUITE_BEFORE, Judgement.PASSES))
    with refused("FOREIGN KEY"):
        store.add_run(run.model_copy(update={"id": new_id(), "bug_id": new_id()}))
    with refused("No run"):
        store.outcome(new_id())
    with refused("No bug"):
        store.bug(new_id())


# Failure 4: stored evidence was corrupted.


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"x" * 500_000,
        b"\ttabs  and   spaces\r\nlines\n\n",
        "नमस्ते தமிழ் é 🚀".encode(),
        bytes(range(256)),
    ],
)
def test_raw_output_comes_back_exactly(case, path, raw):
    case.add(SUITE_BEFORE, Judgement.PASSES, stdout=raw, stderr=raw)
    case.store.close()
    with Store(path) as again:
        [stored] = again.executions(case.run.id)
    assert (stored.stdout, stored.stderr) == (raw, raw)


def test_everything_comes_back_as_it_went_in(store):
    bug = Bug(
        id=new_id(), source=Source.GITHUB, source_ref="issue/1", text="नमस्ते\r\n\t'; --"
    )
    store.add_bug(bug)
    assert store.bug(bug.id) == bug
    run = start(store)
    test = ReproTest(path="tests/test_é.py", content='x = "\\n"\t\r\n', expected="E")
    fix = Fix(files={"a/b.py": "x\r\n", "old.py": None})
    assert store.test(store.add_test(run, test)) == test
    assert store.fix(store.add_fix(run, fix)) == fix
    row = execution(run, SUITE_BEFORE, Judgement.NO_RESULT)
    store.add_execution(row)
    assert store.executions(run.id) == [row]


def test_damaged_data_is_noticed(case, path):
    case.repro()
    case.suite()
    case.accept()
    case.add(SUITE_BEFORE, Judgement.PASSES, stdout=b"the truth")
    raw = sqlite3.connect(path)
    raw.execute("DROP TRIGGER blobs_no_UPDATE")
    raw.execute("UPDATE blobs SET data = ? WHERE data = ?", (b"a lie", b"the truth"))
    raw.commit()
    raw.close()
    with refused("missing or damaged"):
        case.store.executions(case.run.id)
    with refused("missing or damaged"):
        finish(case)
    with refused("missing or damaged"):
        case.add(SUITE_BEFORE, Judgement.PASSES, stdout=b"the truth")
    case.store.close()
    with refused("not a version"):  # a rule was removed
        Store(path)


def damage(path, table: str, column: str, value: object, where: str) -> None:
    raw = sqlite3.connect(path)
    [rule] = raw.execute(
        "SELECT sql FROM sqlite_schema WHERE name = ?", (f"{table}_no_UPDATE",)
    ).fetchone()
    raw.execute(f"DROP TRIGGER {table}_no_UPDATE")
    changed = raw.execute(f"UPDATE {table} SET {column} = ? WHERE {where}", (value,))
    assert changed.rowcount
    raw.execute(rule)
    raw.commit()
    raw.close()


@pytest.mark.parametrize(
    "where",
    [
        "data = x'6f7574'",  # standard output, "out"
        "data = x'657272'",  # error output, "err"
        "sha IN (SELECT sha FROM proposals)",
        "sha IN (SELECT text_sha FROM bugs)",
        "sha IN (SELECT question_sha FROM requests)",
        "sha IN (SELECT reply_sha FROM replies)",
    ],
)
def test_a_damaged_run_cannot_end_as_fixed(case, path, where):
    case.repro()
    case.suite()
    case.add(SUITE_BEFORE, Judgement.PASSES, stderr=b"err")
    case.store.add_reply(case.run, case.store.add_request(case.run, "s", "q"), "r")
    case.accept()
    damage(path, "blobs", "data", b"a lie", where)
    with refused("missing or damaged"):
        finish(case)


@pytest.mark.parametrize(
    ("column", "value"), [("command", "{"), ("command", "5"), ("results", "[1]")]
)
def test_damaged_rows_give_an_evidence_error(case, path, column, value):
    case.add(SUITE_BEFORE, Judgement.PASSES)
    damage(path, "executions", column, value, "true")
    with refused("."):
        case.store.executions(case.run.id)


def test_an_unknown_outcome_is_refused(case):
    with refused("not a valid Outcome"):
        case.store.end_run(case.run, "fixed, honest", "done")


def test_a_viewer_that_runs_analyze_does_no_harm(case, path):
    case.store.close()
    raw = sqlite3.connect(path)
    raw.execute("ANALYZE")
    raw.close()
    with Store(path) as store:
        assert store.outcome(case.run.id) is None


# Nothing can be changed later.


def tables(path) -> list[str]:
    raw = sqlite3.connect(path)
    names = [
        r[0] for r in raw.execute("SELECT name FROM sqlite_schema WHERE type='table'")
    ]
    raw.close()
    return names


def test_no_table_can_be_changed_or_emptied(case, path):
    case.repro()
    case.suite()
    case.accept()
    case.store.add_reply(case.run, case.store.add_request(case.run, "s", "q"), "r")
    case.store.add_work(case.run, 1)
    case.store.end_run(case.run, Outcome.VERIFIED_FIXED, "done", case.fix)
    names = tables(path)
    assert len(names) == 10
    raw = sqlite3.connect(path)
    for name in names:
        assert raw.execute(f"SELECT count(*) FROM {name}").fetchone()[0] > 0
        column = "sha" if name == "blobs" else "created_at"
        for sql in (f"UPDATE {name} SET {column} = 'x'", f"DELETE FROM {name}"):
            with pytest.raises(sqlite3.IntegrityError, match="cannot be changed"):
                raw.execute(sql)
    raw.close()


def test_no_row_can_be_replaced(case):
    # Through the store's own connection, which knows the fingerprint function.
    for table in ("blobs", "bugs", "runs", "proposals"):
        with pytest.raises(sqlite3.IntegrityError):
            case.store._db.execute(f"REPLACE INTO {table} SELECT * FROM {table}")


def test_a_wrong_fingerprint_is_refused(store):
    with pytest.raises(sqlite3.IntegrityError, match="fingerprint"):
        store._db.execute("INSERT INTO blobs VALUES ('abc', x'00')")


@pytest.mark.parametrize(
    ("rule", "changes"),
    [
        ("known_purpose", {"purpose": "other"}),
        ("test_named", {"purpose": "repro_before"}),
        ("fix_named", {"purpose": "suite_after"}),
        ("ended_or_stopped", {"stopped_for": "time"}),
        ("judgement_fits", {"exit_code": 1}),
        ("judgement_fits", {"judgement": "excellent"}),
        ("judgement_fits", {"judgement": "fails_as_expected", "exit_code": 1}),
        ("judgement_fits", {"exit_code": None, "stopped_for": "time"}),
    ],
)
def test_the_database_checks_executions_itself(case, rule, changes):
    case.add(SUITE_BEFORE, Judgement.PASSES)
    names = [
        r[1]
        for r in case.store._db.execute("PRAGMA table_info(executions)")
        if r[1] not in ("number", *changes, "id")
    ]
    columns = ", ".join(["id", *names, *changes])
    marks = ", ".join(["'new'", *names, *("?" for _ in changes)])
    with pytest.raises(sqlite3.IntegrityError, match=rule):
        case.store._db.execute(
            f"INSERT INTO executions ({columns}) SELECT {marks} FROM executions",
            tuple(changes.values()),
        )


def test_the_database_checks_outcomes_itself(case):
    sql = "INSERT INTO outcomes VALUES (?, ?, ?, ?, 'r', 't')"
    ids = (case.run.id, case.run.bug_id)
    with pytest.raises(sqlite3.IntegrityError, match="known_outcome"):
        case.store._db.execute(sql, (*ids, "fixed, honest", None))
    with pytest.raises(sqlite3.IntegrityError, match="fix_only_when_fixed"):
        case.store._db.execute(sql, (*ids, "escalated", case.fix))


def test_other_tools_cannot_add_rows(case, path):
    raw = sqlite3.connect(path)
    for table in tables(path):
        columns = [
            r[1] for r in raw.execute(f"PRAGMA table_info({table})") if r[1] != "number"
        ]
        marks = ", ".join("'x'" for _ in columns)
        with pytest.raises(sqlite3.OperationalError, match="no such function: janus_"):
            raw.execute(f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({marks})")
    raw.close()


def test_a_run_ends_once_and_takes_no_more_evidence(case):
    case.store.end_run(case.run, Outcome.UNPROVEN, "could not show it")
    case.store.end_run(case.run, Outcome.UNPROVEN, "could not show it")
    with refused("recorded differently"):
        case.store.end_run(case.run, Outcome.ESCALATED, "changed my mind")
    with refused("already ended"):
        case.suite()
    with refused("already ended"):
        case.store.add_fix(case.run, Fix(files={"new.py": ""}))
    with refused("already ended"):
        case.accept(accepted=False)
    with refused("already ended"):
        case.store.add_request(case.run, "tests 1", "?")
    with refused("already ended"):
        case.store.add_work(case.run, 1)


def test_one_verdict_per_fix(case):
    case.accept(accepted=False)
    case.accept(accepted=False)  # repeated after a crash
    case.repro()
    case.suite()
    with refused("recorded differently"):
        case.accept()
    assert [v.accepted for v in case.store.verdicts(case.run.id)] == [False]


def test_proposing_the_same_thing_twice_changes_nothing(case):
    assert case.store.add_fix(case.run, FIX) == case.fix
    assert case.store.add_test(case.run, TEST) == case.test


# Requests to a model


def test_requests_and_replies_come_back_as_they_went_in(case):
    store, run = case.store, case.run
    assert store.requests(run.id) == []
    assert store.add_request(run, "tests 1", "What is नमस्ते?\r\n") == 1
    assert store.add_request(run, "tests 1", "again") == 2
    store.add_reply(run, 2, "")
    store.add_reply(run, 2, "")  # repeated after a crash
    [first, second] = store.requests(run.id)
    assert (first.step, first.question) == ("tests 1", "What is नमस्ते?\r\n")
    assert (first.reply, second.reply) == (None, "")
    with refused("recorded differently"):
        store.add_reply(run, 2, "other")
    with refused("FOREIGN KEY"):
        store.add_reply(run, 3, "nobody asked")
    assert store.requests(start(store).id) == []


def test_the_database_limits_the_requests_of_each_run(case):
    for _ in range(20):
        case.store.add_request(case.run, "s", "q")
    with refused("too_many_requests"):
        case.store.add_request(case.run, "s", "q")
    assert len(case.store.requests(case.run.id)) == 20
    assert case.store.add_request(start(case.store), "s", "q") == 1


def test_working_time_adds_up(case):
    store, run = case.store, case.run
    assert store.worked(run.id) == 0
    for seconds in (1.5, 1.5, 0):
        store.add_work(run, seconds)
    assert store.worked(run.id) == 3
    assert store.worked(start(store).id) == 0
    for wrong in (-1, float("nan")):
        with refused("constraint"):
            store.add_work(run, wrong)


# Crashes and wrong files


def test_a_crash_loses_only_the_unfinished_record(path):
    code = """
import os, sys
sys.path.insert(0, "tests")
from pathlib import Path
from test_store import Store, start, FIX
store = Store(Path(sys.argv[1]))
run = start(store)
print(run.id, flush=True)
with store._write():
    store._put(b"half written")
    os._exit(1)
"""
    reply = subprocess.run(
        [sys.executable, "-c", code, str(path)], capture_output=True, text=True
    )
    assert reply.returncode == 1, reply.stderr
    with Store(path) as store:
        assert store.outcome(reply.stdout.strip()) is None
        count = store._one("SELECT count(*) FROM blobs WHERE data = ?", b"half written")
        assert count == (0,)


def test_two_connections_can_write(path):
    with Store(path) as one, Store(path) as two:
        first, second = start(one), start(two)
        assert one.outcome(second.id) is two.outcome(first.id) is None


def test_the_file_is_set_to_survive_a_crash(store):
    settings = ("journal_mode", "synchronous", "foreign_keys", "recursive_triggers")
    values = [store._one(f"PRAGMA {name}")[0] for name in settings]
    assert values == ["wal", 2, 1, 1]


def test_a_store_can_be_used_from_other_threads(store):
    with ThreadPoolExecutor(4) as pool:
        runs = list(pool.map(lambda _: start(store), range(20)))
    assert [store.outcome(run.id) for run in runs] == [None] * 20


def test_all_problems_are_evidence_errors(tmp_path, store):
    broken = tmp_path / "broken.db"
    broken.write_bytes(b"not a database" * 100)
    with refused("not a database"):
        Store(broken)
    with refused("unable to open"):
        Store(tmp_path / "missing" / "x.db")
    run = start(store)
    with refused("surrogates"):
        store.end_run(run, Outcome.ESCALATED, "\ud800")
    store.close()
    with refused("closed database"):
        store.outcome(run.id)


def test_connections_wait_for_each_other(path):
    def work(_) -> None:
        with Store(path) as own:
            for _ in range(20):
                start(own)

    Store(path).close()
    with ThreadPoolExecutor(6) as pool:
        list(pool.map(work, range(6)))
    with Store(path) as store:
        assert store._one("SELECT count(*) FROM runs") == (120,)


@pytest.mark.parametrize("mark", ["user_version", "application_id"])
def test_a_store_from_another_version_is_refused(path, mark):
    Store(path).close()
    raw = sqlite3.connect(path)
    raw.execute(f"PRAGMA {mark} = 99")
    raw.close()
    with refused("not a version"):
        Store(path)


def test_other_databases_are_refused(path):
    raw = sqlite3.connect(path)
    raw.execute("CREATE TABLE mine (x)")
    raw.commit()
    raw.close()
    with refused("not a version"):
        Store(path)
    assert tables(path) == ["mine"]
    raw = sqlite3.connect(path)
    raw.execute("PRAGMA user_version = 1")
    raw.close()
    with refused("not a version"):
        Store(path)


# Strict records


def test_unknown_fields_are_refused():
    with pytest.raises(ValidationError, match="Extra inputs"):
        Fix.model_validate_json('{"files": {"a.py": ""}, "status": "verified_fixed"}')


@pytest.mark.parametrize(
    "path",
    [
        "", ".", "..", "../x", "a/../../x", "/etc/x", "C:/x", "C:x", "a\\b", "a//b",
        "./a", "a/", ".git/config", "sub/.GIT/hooks/x", "a\nb", "a\0b", "x:stream",
        ".git./x", ".git /x", "GIT~1/x", "LONGFI~1.PY", "a.py.", "a.py ", " a.py",
        "d./x", "NUL", "nul.py", "aux/x.py", "COM1.txt", "e\u0301.py", "\ud800.py",
        "...", "nul .py", "COM1 .x",
    ],
)  # fmt: skip
def test_paths_outside_the_project_are_refused(path):
    with pytest.raises(ValidationError):
        Fix(files={path: "x"})


def test_a_fix_must_change_something():
    with pytest.raises(ValidationError):
        Fix(files={})


@pytest.mark.parametrize("files", [("A.py", "a.py"), ("É.py", "é.py"), ("a", "A/b")])
def test_names_that_clash_on_windows_are_refused(files):
    with pytest.raises(ValidationError, match="upper and lower|file and a folder"):
        Fix(files=dict.fromkeys(files, ""))


@pytest.mark.parametrize(
    "path", ["a.py", "src/über/né.py", ".gitignore", "a b.py", ".x"]
)
def test_normal_paths_are_accepted(path):
    assert Fix(files={path: "x"}).files == {path: "x"}


def test_text_that_cannot_be_saved_is_refused():
    with pytest.raises(ValidationError):
        Fix(files={"a.py": "\ud800"})
    with pytest.raises(ValidationError):
        Bug(id=new_id(), source=Source.MANUAL, source_ref="\ud800", text="x")


def test_records_cannot_be_edited_or_loosely_typed():
    with pytest.raises(ValidationError, match="frozen"):
        FIX.files = {}
    with pytest.raises(ValidationError):
        Run(id=new_id(), bug_id=new_id(), project=5, commit=None, files_sha="b" * 64)


@pytest.mark.parametrize(
    "changes",
    [
        {"accepted": 1},  # not a real true or false
        {"test_shas": ("a" * 64, "a" * 64)},
        {"test_shas": ()},
        {"suite": Suite.NEW_FAILURES},
        {"suite": Suite.NOT_RUN},
    ],
)
def test_bad_verdicts_are_refused(changes):
    good = Verdict(
        run_id=new_id(),
        bug_id=new_id(),
        fix_sha="f" * 64,
        accepted=True,
        reason="proven",
        test_shas=("a" * 64,),
        suite=Suite.NO_NEW_FAILURES,
    )
    with pytest.raises(ValidationError):
        Verdict(**dict(good) | changes)


def test_the_same_fix_always_has_the_same_fingerprint():
    one, two = Fix(files={"a": "1", "b": "2"}), Fix(files={"b": "2", "a": "1"})
    assert one.to_bytes() == two.to_bytes()


@pytest.mark.parametrize(
    "changes",
    [
        {"exit_code": 1},
        {"exit_code": None},
        {"stopped_for": "time"},
        {"test_sha": "c" * 64},
        {"fix_sha": "c" * 64},
        {"judgement": Judgement.FAILS_OTHERWISE},
        {"purpose": BEFORE},
        {"purpose": SUITE_AFTER},
        {"purpose": BEFORE, "test_sha": "c" * 64, "judgement": Judgement.NO_TESTS},
        {"run_id": "short"},
        {"exit_code": 256},
        {"results": {}},
        {"results": {"test_a": False}},
        {"judgement": Judgement.FAILS_AS_EXPECTED, "exit_code": 1},
        {"judgement": Judgement.NO_TESTS, "exit_code": 5},
    ],
)
def test_contradicting_executions_are_refused(changes):
    run = Run(
        id=new_id(), bug_id=new_id(), project="p", commit=None, files_sha="b" * 64
    )
    good = execution(run, SUITE_BEFORE, Judgement.PASSES)
    with pytest.raises(ValidationError):
        Execution(**dict(good) | changes)
