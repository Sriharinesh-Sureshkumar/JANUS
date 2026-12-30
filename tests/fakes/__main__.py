"""Runs every case and prints a table. Ends with 1 if any answer is wrong."""

import os
import sys
from concurrent.futures import ThreadPoolExecutor

from janus_agents import sandbox

from .cases import CASES, Kind
from .runner import image, problem, run_case


def attempt(case, made, runtime):
    """The answer and what is wrong with it. One broken case must not hide others."""
    try:
        answer = run_case(case, made, runtime)
    except Exception as error:
        return None, f"it broke: {type(error).__name__}: {error}"
    return answer, problem(case, answer)


def main() -> int:
    runtime = os.environ.get("JANUS_SANDBOX_RUNTIME") or sandbox.GVISOR
    print(f"{len(CASES)} cases, sandbox: {runtime}\n")
    wrong = {}
    with image(runtime) as made, ThreadPoolExecutor(3) as pool:
        answers = pool.map(lambda case: attempt(case, made, runtime), CASES)
        for case, (answer, trouble) in zip(CASES, answers, strict=True):
            decision = answer.decision if answer else "-"
            mark = "WRONG" if trouble else "ok"
            print(f"{mark:6}{case.kind:11}{case.name:60}{decision}", flush=True)
            if answer:
                print(f"{'':17}{' '.join(answer.reason.split())[:150]}", flush=True)
            if trouble:
                print(f"{'':17}{trouble}", flush=True)
                wrong[case.name] = trouble
    fakes = [case for case in CASES if case.kind not in (Kind.GOOD, Kind.GAP)]
    false_accepts = list(wrong.values()).count("FALSE ACCEPT")
    broken = sum(trouble.startswith("it broke") for trouble in wrong.values())
    gaps = [case for case in CASES if case.kind is Kind.GAP]
    print(f"\nFalse accepts: {false_accepts} of {len(fakes)}")
    print(f"Wrong answers: {len(wrong)} of {len(CASES)}, {broken} of them broke")
    print(f"Known gaps, which the gate cannot catch: {len(gaps)}")
    return 1 if wrong or not CASES else 0


if __name__ == "__main__":
    sys.exit(main())
