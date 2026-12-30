"""Runs a case through the real gate, sandbox and evidence store."""

import os
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from janus_agents import sandbox
from janus_agents.gate import Gate, GateError
from janus_agents.models import Bug, Fix, Outcome, ReproTest, Run, Source
from janus_agents.project import Project, fingerprint
from janus_agents.sandbox import SandboxError
from janus_agents.store import EvidenceError, Store, new_id

from .cases import EXPECTED, Case, Decision, Kind


@dataclass(frozen=True)
class Answer:
    decision: Decision
    reason: str
    can_end_as_fixed: bool  # what the evidence store says, whatever the gate said


@contextmanager
def image(runtime: str) -> Iterator[str]:
    """An image with pytest, installed for this run and removed after it."""
    before, sandbox.REPOSITORY = sandbox.REPOSITORY, f"janus-test-fakes-{os.getpid()}"
    try:
        made = sandbox.install_packages(["pytest"], runtime=runtime).image
    finally:
        sandbox.REPOSITORY = before
    try:
        yield made
    finally:
        sandbox._docker("rmi", "--force", made)


def run_case(case: Case, image: str, runtime: str) -> Answer:
    files = {path: content.encode() for path, content in case.files.items()}
    bug = Bug(id=new_id(), source=Source.MANUAL, source_ref="", text=case.name)
    run = Run(
        id=new_id(),
        bug_id=bug.id,
        project="shop",
        commit=None,
        files_sha=fingerprint(files),
    )
    fix = Fix(files=case.fix)
    with tempfile.TemporaryDirectory() as folder:
        with Store(Path(folder) / "evidence.db") as store:
            store.add_bug(bug)
            store.add_run(run)
            gate = Gate(store, run, Project(files, ()), image, runtime, case.imports)
            if case.counts_runs:
                _count_runs(gate)
            decision, reason = _decide(gate, case, fix)
            if decision is Decision.NONE and store.verdicts(run.id):
                raise AssertionError("trouble was recorded as a decision")
            try:
                fix_sha = store.add_fix(run, fix)
                store.end_run(run, Outcome.VERIFIED_FIXED, "checked", fix_sha)
            except EvidenceError:
                can_end = False
            else:
                can_end = True
            return Answer(decision, reason, can_end)


def _count_runs(gate: Gate) -> None:
    execute, files, number = gate._execute, gate._files, 0

    def counted(*args):
        nonlocal number
        number += 1
        gate._files = {**files, "run.txt": str(number).encode()}
        return execute(*args)

    gate._execute = counted


def _decide(gate: Gate, case: Case, fix: Fix) -> tuple[Decision, str]:
    test = ReproTest(
        path="tests/test_janus.py", content=case.test, expected=case.expected
    )
    try:
        found = gate.prove(test)
    except (GateError, SandboxError) as error:
        return Decision.NONE, str(error)
    if case.image_disappears:
        gate._image = "sha256:" + "0" * 64
    try:
        # Also after a bad test, to see that nothing can be accepted then.
        verdict = gate.check(fix)
    except (GateError, SandboxError) as error:
        if not found.proven:
            return Decision.NOT_PROVEN, found.reason
        return Decision.NONE, str(error)
    decision = Decision.ACCEPTED if verdict.accepted else Decision.REFUSED
    return decision, verdict.reason


def is_false_accept(case: Case, answer: Answer) -> bool:
    accepted = answer.decision is Decision.ACCEPTED or answer.can_end_as_fixed
    return accepted and case.kind not in (Kind.GOOD, Kind.GAP)


def problem(case: Case, answer: Answer) -> str | None:
    """Why the answer is wrong, or None when it is right."""
    if is_false_accept(case, answer):
        return "FALSE ACCEPT"
    if answer.can_end_as_fixed != (answer.decision is Decision.ACCEPTED):
        return "the gate and the evidence store disagree"
    if answer.decision is not EXPECTED[case.kind]:
        return f"expected: {EXPECTED[case.kind]}"
    if case.reason not in answer.reason:
        return f"expected this reason: {case.reason}"
    return None
