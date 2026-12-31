"""The flow with the real gate and sandbox, killed again and again.

Only the replies of the model are written by hand.
Needs the sandbox: uv run pytest -m sandbox
"""

import json
import os
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

import pytest
from fakes.cases import APP, GOOD, SHOP, SHOWS_BUG
from fakes.runner import image
from flow_child import whole_files

from janus_agents import sandbox
from janus_agents.flow import Flow, FlowLimits
from janus_agents.gate import Gate
from janus_agents.models import Bug, Judgement, Outcome, Purpose, Run, Source
from janus_agents.project import Project, fingerprint
from janus_agents.store import Store

RUNTIME = os.environ.get("JANUS_SANDBOX_RUNTIME") or sandbox.GVISOR
FILES = {path: content.encode() for path, content in SHOP.items()}
RUN = Run(
    id="a" * 32,
    bug_id="b" * 32,
    project="shop",
    commit=None,
    files_sha=fingerprint(FILES),
)
TEST = {
    "path": "tests/test_janus.py",
    "content": SHOWS_BUG,
    "expected": "KeyError: 'id'",
}
REPLIES = {
    "tests 1": {"tests": [TEST]},
    "fixes 1": {"fixes": [whole_files({"shop/app.py": APP + "# done\n"}, FILES)]},
    "context 1": {},
    "fixes 2": {"fixes": [whole_files({"shop/app.py": GOOD}, FILES)]},
}


def main(folder: Path, image: str) -> None:
    with Store(folder / "evidence.db") as store:
        store.add_bug(
            Bug(id=RUN.bug_id, source=Source.MANUAL, source_ref="", text="it crashes")
        )
        store.add_run(RUN)
        gate = Gate(store, RUN, Project(FILES, ()), image, RUNTIME)
        limits = FlowLimits(tries=1)  # leftovers of a crash must not cause trouble
        Flow(
            store,
            RUN,
            gate,
            lambda step, _: json.dumps(REPLIES[step]),
            limits,
        ).run()


def boxes() -> set[str]:
    reply = sandbox._docker("ps", "--all", "--quiet", "--filter=name=janus-")
    assert reply.returncode == 0
    return set(reply.stdout.decode().split())


@pytest.fixture
def no_boxes_left():
    """A killed JANUS leaves its box to the clean-up timer, which can take minutes."""
    sandbox.wait_until_ready()
    before = boxes()
    yield
    for box in boxes() - before:
        sandbox._docker("rm", "--force", box)
    assert boxes() <= before


@pytest.mark.sandbox
def test_a_run_that_is_killed_again_and_again_ends_correctly(tmp_path, no_boxes_left):
    def executions() -> list:
        with Store(tmp_path / "evidence.db") as store:
            return store.executions(RUN.id)

    executions()  # creates the file
    kills = 0
    with image(RUNTIME) as made:
        while True:
            seen = len(executions())
            command = [sys.executable, __file__, str(tmp_path), made]
            child = subprocess.Popen(command, stderr=subprocess.PIPE, text=True)
            # Wait for two more results, then kill it while the next box is running.
            end = time.monotonic() + 300
            while child.poll() is None and len(executions()) < seen + 2:
                assert time.monotonic() < end, "it is stuck"
                time.sleep(0.2)
            if child.poll() is None:
                time.sleep(1)
                child.kill()
                kills += 1
            problems = child.communicate()[1]
            if child.returncode == 0:
                break
            assert not problems, problems
    assert kills >= 3
    with Store(tmp_path / "evidence.db") as store:
        assert store.outcome(RUN.id) is Outcome.VERIFIED_FIXED
        assert [v.accepted for v in store.verdicts(RUN.id)] == [False, True]
        assert len(store.requests(RUN.id)) == 4
        rows = store.executions(RUN.id)
    assert all(row.judgement is not Judgement.NO_RESULT for row in rows)
    counts = Counter((row.purpose, row.fix_sha) for row in rows)
    assert counts[Purpose.REPRO_BEFORE, None] == 3
    assert counts[Purpose.SUITE_BEFORE, None] == 1
    assert max(counts.values()) == 3


if __name__ == "__main__":
    main(Path(sys.argv[1]), sys.argv[2])
