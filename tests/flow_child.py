"""Runs one flow in a process of its own, which can be told to die at a certain point.

Usage: python flow_child.py FOLDER POINT, where point 0 means never. The model and the
sandbox are stand-ins. test_flow.py starts this file.
"""

import json
import os
import sys
from contextlib import contextmanager
from pathlib import Path

from langgraph.checkpoint.sqlite import SqliteSaver
from test_gate import FILES, IMAGE, report

from janus_agents import gate
from janus_agents.flow import Flow, FlowLimits
from janus_agents.models import Bug, Run, Source
from janus_agents.project import Project, fingerprint
from janus_agents.sandbox import Result
from janus_agents.store import Store

RUN = Run(
    id="a" * 32, bug_id="b" * 32, project="demo", commit=None,
    files_sha=fingerprint(FILES),
)  # fmt: skip
BUG = Bug(id=RUN.bug_id, source=Source.MANUAL, source_ref="", text="it crashes")


def a_test(name: str, content: str = "shows the bug") -> dict:
    return {"path": f"test_{name}.py", "content": content, "expected": "KeyError: 'id'"}


def whole_files(files: dict[str, str | None], original=FILES) -> dict:
    """A fix that replaces, adds or deletes whole files."""
    return {
        "changes": [
            {
                "path": path,
                "old": "" if new is None else original.get(path, b"").decode(),
                "new": new,
            }
            for path, new in files.items()
        ]
    }


def fix(content: str) -> dict:
    return whole_files({"app.py": content})


# A long way: a useless test, refused fixes, advice, a repeated fix, and a good fix.
REPLIES = {
    "tests 1": {"tests": [a_test("useless", "useless"), {"path": "../x"}]},
    "tests 2": {"tests": [a_test("a"), a_test("b")]},
    "fixes 1": {"fixes": [fix("bad = 1\n"), fix("bad = 2\n")]},
    "context 1": "look at the key",
    "fixes 2": {"fixes": [fix("bad = 1  # better\n"), fix("bad = 3\n"), fix("good\n")]},
}


def ask(step: str, question: str) -> str:
    reply = REPLIES[step]
    return reply if isinstance(reply, str) else json.dumps(reply)


def run_in_box(command, *, limits, runtime, image, files) -> Result:
    """Judges by words in the files instead of running anything."""
    options = json.loads(command[-1])
    is_fixed = b"good" in files["app.py"]
    if options["single"]:
        [path] = options["paths"]
        passes = is_fixed or b"useless" in files[path]
        made = report({f"{path}::test_bug": "passed" if passes else "failed"})
    else:
        made = report({"tests/test_old.py::test_a": "passed"}, single=False)
    return Result(made["code"], json.dumps(made).encode(), b"", runtime, None, image)


def main(folder: Path, point: int) -> None:
    passed = 0

    def moment() -> None:
        nonlocal passed
        passed += 1
        if passed == point:
            os._exit(9)  # like a power cut: nothing is cleaned up

    def both_sides(function, log=None):
        def wrapped(*args, **kwargs):
            moment()
            if log:
                with open(folder / log, "a") as file:
                    file.write("x")
            result = function(*args, **kwargs)
            moment()
            return result

        return wrapped

    write = Store._write

    @contextmanager
    def watched_write(self):
        moment()
        with write(self):
            yield
            moment()  # written, but not yet saved
        moment()

    gate.sandbox.run = both_sides(run_in_box, "boxes")
    with Store(folder / "evidence.db") as store:
        store.add_bug(BUG)
        store.add_run(RUN)
        Store._write = watched_write
        for name in ("put", "put_writes"):
            setattr(SqliteSaver, name, both_sides(getattr(SqliteSaver, name)))
        judge = gate.Gate(store, RUN, Project(FILES, ()), IMAGE)
        asked = both_sides(ask, "asked")
        Flow(store, RUN, judge, asked, FlowLimits(wait=0)).run()
    (folder / "points").write_text(str(passed))


if __name__ == "__main__":
    main(Path(sys.argv[1]), int(sys.argv[2]))
