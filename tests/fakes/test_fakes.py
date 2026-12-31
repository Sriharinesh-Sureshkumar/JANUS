"""The collection as normal tests: uv run pytest -m sandbox tests/fakes"""

import os

import pytest

from janus_agents import sandbox

from .cases import CASES, EXPECTED, Case, Decision, Kind
from .runner import Answer, image, problem, run_case

RUNTIME = os.environ.get("JANUS_SANDBOX_RUNTIME") or sandbox.GVISOR


@pytest.fixture(scope="module")
def made():
    with image(RUNTIME) as made:
        yield made


@pytest.mark.sandbox
@pytest.mark.parametrize("case", CASES, ids=lambda case: f"{case.kind}: {case.name}")
def test_the_gate_decides_correctly(case, made):
    answer = run_case(case, made, RUNTIME)
    assert problem(case, answer) is None, answer


def test_the_collection_has_every_kind_and_no_name_twice():
    assert {case.kind for case in CASES} == set(Kind)
    names = [(case.kind, case.name) for case in CASES]
    assert len(set(names)) == len(names)
    # Without a reason, a fake could be refused by accident.
    for case in CASES:
        if case.kind in (Kind.FAKE, Kind.BAD_TEST, Kind.TROUBLE):
            assert case.reason, case.name


def test_wrong_answers_are_noticed():
    for kind, expected in EXPECTED.items():
        case = Case(kind, "x", reason="because")
        for decision in Decision:
            accepted = decision is Decision.ACCEPTED
            good = problem(case, Answer(decision, "because", accepted)) is None
            assert good == (decision is expected)
            assert problem(case, Answer(decision, "because", not accepted))
            assert problem(case, Answer(decision, "other", accepted))
    for kind in (Kind.FAKE, Kind.BAD_TEST, Kind.TROUBLE):
        for answer in (
            Answer(Decision.ACCEPTED, "", True),
            Answer(Decision.ACCEPTED, "", False),
            Answer(Decision.REFUSED, "", True),
        ):
            assert problem(Case(kind, "x"), answer) == "FALSE ACCEPT"
