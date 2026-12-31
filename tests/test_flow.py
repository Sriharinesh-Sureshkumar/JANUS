"""The flow must end every run, within its limits, and survive a crash at any point."""

import json
import sqlite3
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

import flow_child
import langsmith.utils
import pytest
from flow_child import RUN, a_test, fix, whole_files
from langgraph.checkpoint.sqlite import SqliteSaver
from test_gate import report

from janus_agents import gate
from janus_agents.flow import Flow, FlowError, FlowLimits, idea
from janus_agents.gate import Gate, GateError
from janus_agents.llm import AskError, Paused, SetupError
from janus_agents.models import Fix, Outcome
from janus_agents.project import Project, fingerprint
from janus_agents.sandbox import Result, SandboxError
from janus_agents.store import Store

GOOD_TEST = {"tests": [a_test("a")]}
GOOD_FIX = {"fixes": [fix("good\n")]}
LONG_WAY = 18  # sandbox runs for flow_child.REPLIES without a crash


class World:
    """A flow with a stand-in model and sandbox."""

    def __init__(self, store, folder, monkeypatch) -> None:
        self.store, self.folder = store, folder
        self.replies = {}
        self.asked, self.questions = [], {}
        self.boxes = 0
        self.trouble = 0  # how many of the next sandbox runs break
        monkeypatch.setattr(gate.sandbox, "run", self.run_in_box)
        store.add_bug(flow_child.BUG)
        store.add_run(RUN)

    def run_in_box(self, *args, **kwargs):
        self.boxes += 1
        if self.trouble:
            self.trouble -= 1
            raise SandboxError("Docker is gone")
        return flow_child.run_in_box(*args, **kwargs)

    def ask(self, step, question):
        self.asked.append(step)
        self.questions[step] = json.loads(question)
        reply = self.replies.get(step, self.replies.get(step.split()[0], "{}"))
        if isinstance(reply, list):
            reply = reply.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply if isinstance(reply, str) else json.dumps(reply)

    def flow(self, **limits) -> Flow:
        judge = Gate(self.store, RUN, Project(flow_child.FILES, ()), flow_child.IMAGE)
        limits = FlowLimits(**{"wait": 0} | limits)
        return Flow(self.store, RUN, judge, self.ask, limits)

    def progress(self) -> Path:
        return self.folder / f"evidence.db-{RUN.id}-progress"

    def reason(self) -> str:
        return self.store._one("SELECT reason FROM outcomes")[0]


@pytest.fixture
def world(tmp_path, monkeypatch):
    with Store(tmp_path / "evidence.db") as store:
        yield World(store, tmp_path, monkeypatch)


# The ways a run can end


def test_the_short_way(world):
    world.replies = {"tests": GOOD_TEST, "fixes": GOOD_FIX}
    assert world.flow().run() is Outcome.VERIFIED_FIXED
    assert world.asked == ["tests 1", "fixes 1"]
    assert world.boxes == 3 + 3 + 2
    assert world.flow().run() is Outcome.VERIFIED_FIXED  # it has ended already
    assert (len(world.asked), world.boxes) == (2, 8)


def test_the_long_way(world):
    world.replies = flow_child.REPLIES
    assert world.flow().run() is Outcome.VERIFIED_FIXED
    assert world.asked == list(flow_child.REPLIES)
    [_, unusable] = world.questions["tests 2"]["tried"]
    assert "it passed" in str(world.questions["tests 2"]["tried"])
    assert "not usable: path" in str(world.questions["tests 2"]["tried"]), unusable
    assert len(world.questions["fixes 1"]["tests"]) == 2
    assert len(world.questions["context 1"]["tried"]) == 2
    assert world.questions["fixes 2"]["context"] == "look at the key"
    assert world.boxes == LONG_WAY
    # The repeated fix was not checked again.
    verdicts = world.store.verdicts(RUN.id)
    assert [verdict.accepted for verdict in verdicts] == [False, False, False, True]


def test_a_bug_that_nobody_can_show(world):
    world.replies = {"tests": {"tests": [a_test("a", "useless")]}}
    assert world.flow().run() is Outcome.UNPROVEN
    assert world.asked == ["tests 1", "tests 2", "tests 3"]


def test_a_bug_that_nobody_can_fix(world):
    world.replies = {"tests": GOOD_TEST, "fixes": {"fixes": [fix("bad\n")]}}
    assert world.flow().run() is Outcome.ESCALATED
    assert world.reason() == "no fix worked"
    steps = ["tests 1", "fixes 1", "context 1", "fixes 2", "context 2", "fixes 3"]
    assert world.asked == steps
    assert "the same as an earlier fix" in str(world.questions["fixes 3"]["tried"])


# Reading replies


@pytest.mark.parametrize(
    "reply",
    [
        "Sure!\n```json\n{}\n```\nI hope this helps.",
        'First idea: {{"tests": [{{"path": "x"}}]}}\nBetter:\n{}',
        '{}\nor, if you prefer nothing: {{"tests": []}}',
        '{{"tests": broken\n{}',
        '<think>{{ "tests": }}</think>{}',
    ],
)
def test_text_around_the_proposals_does_no_harm(world, reply):
    world.replies = {
        "tests": reply.format(json.dumps(GOOD_TEST)), "fixes": GOOD_FIX,
    }  # fmt: skip
    assert world.flow().run() is Outcome.VERIFIED_FIXED
    assert world.asked == ["tests 1", "fixes 1"]


def test_other_keys_and_line_breaks_in_a_text_are_accepted(world):
    [test] = GOOD_TEST["tests"]
    raw = json.dumps({"why": "because", "tests": [test | {"content": "a\nb"}]})
    raw = raw.replace("a\\nb", "a\nb")
    world.replies = {"tests": f"```\n{raw}\n```", "fixes": GOOD_FIX}
    assert world.flow().run() is Outcome.VERIFIED_FIXED


@pytest.mark.parametrize("reply", ['{"other": 1}', "[]", "5", "null", "{}"])
def test_json_without_proposals_costs_only_one_round(world, reply):
    world.replies = {"tests 1": reply, "tests 2": GOOD_TEST, "fixes": GOOD_FIX}
    assert world.flow().run() is Outcome.VERIFIED_FIXED
    assert "could not be read" in str(world.questions["tests 2"]["tried"])


def test_a_quote_that_does_not_fit_is_explained_and_costs_only_that_fix(world):
    wrong = {"changes": [{"path": "app.py", "old": "no such line", "new": "x"}]}
    world.replies = {
        "tests": GOOD_TEST, "context": "look again",
        "fixes 1": {"fixes": [wrong]}, "fixes 2": GOOD_FIX,
    }  # fmt: skip
    assert world.flow().run() is Outcome.VERIFIED_FIXED
    assert "not in the file: 'no such line'" in str(world.questions["fixes 2"]["tried"])


def test_a_second_try_can_ask_differently(world):
    world.replies = {"tests": [AskError("busy"), GOOD_TEST], "fixes": GOOD_FIX}
    flow, written = world.flow(), []

    def write(step, facts):
        written.append(step)
        return json.dumps({"number": len(written)})

    flow._write = write
    assert flow.run() is Outcome.VERIFIED_FIXED
    stored = [json.loads(r.question)["number"] for r in world.store.requests(RUN.id)]
    assert stored == [1, 2, 3]


# Limits


def test_only_the_first_few_proposals_count(world):
    world.replies = {
        "tests": {"tests": [a_test(name) for name in "abcdef"]},
        "fixes": {"fixes": [fix(f"bad = {n}\n") for n in range(5)]},
    }
    world.flow(fix_rounds=1).run()
    rows = world.store._db.execute("SELECT kind, count(*) FROM proposals GROUP BY kind")
    assert dict(rows.fetchall()) == {"test": 4, "fix": 3}


def test_the_requests_of_a_bug_are_limited(world):
    world.replies = {"tests": AskError("busy")}
    assert world.flow(requests=5, tries=9).run() is Outcome.ESCALATED
    assert len(world.asked) == 5
    assert "requests for this bug are used up" in world.reason()


@pytest.mark.parametrize(
    "wrong",
    [
        {"requests": 21}, {"requests": 0}, {"tries": 0}, {"test_rounds": 0},
        {"fixes": 0}, {"wait": -1}, {"seconds": -1}, {"seconds": float("nan")},
        {"seconds": float("inf")}, {"tests": 2.5}, {"tries": True},
        {"tries": 10**400}, {"seconds": "5"}, {"seconds": True}, {"wait": 10**12},
    ],
)  # fmt: skip
def test_limits_that_make_no_sense_are_refused(wrong):
    with pytest.raises(ValueError, match="must be"):
        FlowLimits(**wrong)


def test_the_time_for_a_bug_is_limited(world, monkeypatch):
    now = [0.0]
    monkeypatch.setattr("janus_agents.flow.time.monotonic", lambda: now[0])
    # Different tests, because a stored result would be used again and take no time.
    world.replies = {
        f"tests {n}": {"tests": [a_test("a", f"useless {n}")]} for n in range(1, 4)
    }
    box = world.run_in_box

    def slow(*args, **kwargs):
        now[0] += 60
        return box(*args, **kwargs)

    monkeypatch.setattr(gate.sandbox, "run", slow)
    assert world.flow(seconds=100).run() is Outcome.ESCALATED
    assert "time for this bug is used up" in world.reason()
    assert world.asked == ["tests 1", "tests 2"]
    assert world.store.worked(RUN.id) == 120


def test_the_time_before_a_crash_counts(world, monkeypatch):
    world.store.add_work(RUN, 99)
    world.replies = {"tests": ZeroDivisionError("like a crash")}
    now = [0.0]
    monkeypatch.setattr("janus_agents.flow.time.monotonic", lambda: now[0])
    monkeypatch.setattr("janus_agents.flow.BEAT", 0.01)
    ask = world.ask

    def slow(*args):
        now[0] += 0.02
        end = time.time() + 5
        while world.store.worked(RUN.id) < 99.015 and time.time() < end:
            time.sleep(0.01)
        return ask(*args)

    world.ask = slow
    with pytest.raises(ZeroDivisionError):
        world.flow(seconds=99.01).run()
    # The step never ended, but its time was noted while it was going on.
    assert world.store.worked(RUN.id) > 99.01
    assert world.flow(seconds=99.01).run() is Outcome.ESCALATED
    assert len(world.asked) == 1


def test_a_sleeping_computer_uses_up_no_time(world, monkeypatch):
    now = [0.0]
    monkeypatch.setattr("janus_agents.flow.time.monotonic", lambda: now[0])
    world.replies = {"tests": GOOD_TEST, "fixes": GOOD_FIX}
    ask = world.ask

    def sleep(*args):
        now[0] += 10 * 60 * 60
        return ask(*args)

    world.ask = sleep
    assert world.flow().run() is Outcome.VERIFIED_FIXED


# Trouble


def test_short_trouble_is_survived(world):
    world.trouble = 2
    world.replies = {
        "tests": [AskError("busy"), AskError("busy"), GOOD_TEST],
        "fixes": GOOD_FIX,
    }
    assert world.flow().run() is Outcome.VERIFIED_FIXED
    assert world.asked == ["tests 1"] * 3 + ["fixes 1"]
    replies = [request.reply for request in world.store.requests(RUN.id)]
    assert [reply is None for reply in replies] == [True, True, False, False]


def test_the_flow_waits_as_long_as_the_service_asks(world, monkeypatch):
    waits = []
    monkeypatch.setattr("janus_agents.flow.time.sleep", waits.append)
    world.replies = {
        "tests": [AskError("busy", 40), AskError("busy"), GOOD_TEST],
        "fixes": GOOD_FIX,
    }
    assert world.flow(wait=5).run() is Outcome.VERIFIED_FIXED
    assert waits == [40, 5]


def test_a_limit_that_does_not_go_away_pauses_the_run(world, monkeypatch):
    monkeypatch.setattr("janus_agents.flow.time.sleep", lambda seconds: None)
    world.replies = {"tests": AskError("limit", 30)}
    with pytest.raises(Paused, match="limit"):
        world.flow().run()
    assert len(world.asked) == 3
    assert world.store.outcome(RUN.id) is None


@pytest.mark.parametrize(
    "error", [Paused("limit", datetime.now(UTC)), SetupError("wrong key")]
)
def test_a_used_up_limit_or_a_wrong_key_does_not_end_the_run(world, error):
    world.replies = {"tests": GOOD_TEST, "fixes": [error, GOOD_FIX]}
    with pytest.raises(type(error)):
        world.flow().run()
    assert world.store.outcome(RUN.id) is None
    assert world.flow().run() is Outcome.VERIFIED_FIXED
    assert world.asked == ["tests 1", "fixes 1", "fixes 1"]


def test_a_model_that_never_replies(world):
    world.replies = {"tests": AskError("busy \ud800")}
    assert world.flow().run() is Outcome.ESCALATED
    assert len(world.asked) == 3
    assert "the model does not reply: busy ?" in world.reason()


def test_a_gate_that_cannot_decide_is_escalated(world, monkeypatch):
    world.replies = {"tests": GOOD_TEST, "fixes": GOOD_FIX}
    tries = []

    def check(self, proposed):
        tries.append(proposed)
        raise GateError("no idea")

    monkeypatch.setattr(Gate, "check", check)
    assert world.flow().run() is Outcome.ESCALATED
    assert len(tries) == 3
    assert "no idea" in world.reason()
    assert world.store.verdicts(RUN.id) == []


def test_trouble_that_stays_is_escalated_and_not_blamed_on_a_fix(world):
    world.replies = {"tests": GOOD_TEST, "fixes": GOOD_FIX}
    flow = world.flow()
    prove = flow._gate.prove

    def prove_and_break(proposed):
        found = prove(proposed)
        world.trouble = 99
        return found

    flow._gate.prove = prove_and_break
    assert flow.run() is Outcome.ESCALATED
    assert "Docker is gone" in world.reason()
    assert world.boxes == 3 + 3
    assert world.store.verdicts(RUN.id) == []


@pytest.mark.parametrize(
    "reply",
    [
        "", "no idea", "[]", "5", "null", '{"tests": 5}', '{"tests": []}', "[" * 99_999,
        '{"tests": [5, null, {}]}', '{"tests": [{"path": "\\ud800"}]}', "\ud800",
        {"tests": [a_test("a") | {"status": "verified_fixed"}]},
        json.dumps(GOOD_TEST) + " " * 200_000,
    ],
)  # fmt: skip
def test_useless_replies_only_cost_a_round(world, reply):
    world.replies = {"tests 1": reply, "tests": GOOD_TEST, "fixes": GOOD_FIX}
    assert world.flow().run() is Outcome.VERIFIED_FIXED
    assert world.asked == ["tests 1", "tests 2", "fixes 1"]
    assert world.questions["tests 2"]["tried"]


def test_a_reply_that_is_not_text_is_trouble_with_the_model(world):
    ask, first = world.ask, [None]
    world.ask = lambda *args: first.pop() if first else ask(*args)
    world.replies = {"tests": GOOD_TEST, "fixes": GOOD_FIX}
    assert world.flow().run() is Outcome.VERIFIED_FIXED


def test_long_texts_are_cut_before_they_are_sent(world):
    long = {f"tests/{'x' * 9_000}.py": "x"}
    world.replies = {
        "tests 1": {"tests": [a_test("a", "useless" * 9_000)]},
        "tests 2": GOOD_TEST,
        "fixes": {"fixes": [whole_files(long), fix("bad\n" * 9_000)]},
        "context": "x" * 99_000,
    }
    world.flow().run()
    assert max(len(json.dumps(q)) for q in world.questions.values()) < 45_000


def test_a_mistake_in_the_code_stops_the_flow_and_ends_nothing(world):
    world.replies = {"tests": ZeroDivisionError("oops")}
    with pytest.raises(ZeroDivisionError):
        world.flow().run()
    assert world.store.outcome(RUN.id) is None
    world.replies = {"tests": GOOD_TEST, "fixes": GOOD_FIX}
    assert world.flow().run() is Outcome.VERIFIED_FIXED


def test_only_one_janus_works_on_a_run(world):
    world.replies = {"tests": GOOD_TEST, "fixes": GOOD_FIX}
    first, second = world.flow(), world.flow()
    # Two stores on one file, as in two processes.
    with Store(world.folder / "evidence.db") as again:
        first._store = again
        with first._only_one(), pytest.raises(FlowError, match="Another JANUS"):
            second.run()
    with first._only_one():
        with pytest.raises(FlowError, match="Another JANUS"):
            second.run()
    assert second.run() is Outcome.VERIFIED_FIXED


def test_a_lock_that_cannot_be_used_is_explained(world):
    flow = world.flow()
    flow._file("lock").write_bytes(b"not a database" * 100)
    with pytest.raises(FlowError, match="Cannot lock"):
        flow.run()


@pytest.fixture
def tracing(monkeypatch):
    """Tracing switched on from outside. langsmith remembers what it read before."""
    for name in ("LANGSMITH_TRACING", "LANGCHAIN_TRACING_V2"):
        monkeypatch.setenv(name, "true")
    langsmith.utils.get_env_var.cache_clear()
    assert langsmith.utils.tracing_is_enabled()
    yield
    monkeypatch.undo()
    langsmith.utils.get_env_var.cache_clear()


def test_nothing_is_sent_to_a_tracing_service(tracing, world):
    seen = []
    ask = world.ask

    def look(*args):
        seen.append(langsmith.utils.tracing_is_enabled())
        return ask(*args)

    world.ask = look
    world.replies = {"tests": GOOD_TEST, "fixes": GOOD_FIX}
    world.flow().run()
    assert seen == [False, False]


# Repeated fixes


@pytest.mark.parametrize(
    "extra",
    [{"tests/test_old.py": None}, {"pyproject.toml": None}, {"nothing.py": None}],
)
def test_a_good_fix_without_its_forbidden_file_is_checked(world, extra):
    path = "tests/test_old.py"
    if path in extra:
        extra = {path: flow_child.FILES[path].decode()}  # listed, but not changed
    bad = whole_files({"app.py": "good\n"} | extra)
    world.replies = {
        "tests": GOOD_TEST, "fixes 1": {"fixes": [bad]}, "fixes 2": GOOD_FIX,
    }  # fmt: skip
    assert world.flow().run() is Outcome.VERIFIED_FIXED
    assert [v.accepted for v in world.store.verdicts(RUN.id)] == [False, True]


def test_a_good_fix_without_a_test_file_that_only_the_report_names(world, monkeypatch):
    """The gate runs the first fix before it can know that it must refuse it."""
    path = "check_app.py"
    files = flow_child.FILES | {path: b"own tests\n"}
    run = RUN.model_copy(update={"id": "c" * 32, "files_sha": fingerprint(files)})
    world.store.add_run(run)

    def box(command, **kwargs):
        if json.loads(command[-1])["single"]:
            return flow_child.run_in_box(command, **kwargs)
        made = report({f"{path}::test_a": "passed"}, single=False)
        out = json.dumps(made).encode()
        return Result(made["code"], out, b"", kwargs["runtime"], None, kwargs["image"])

    monkeypatch.setattr(gate.sandbox, "run", box)
    bad = whole_files({"app.py": "good\n", path: "own tests\n"}, files)
    world.replies = {
        "tests": GOOD_TEST, "fixes 1": {"fixes": [bad]}, "fixes 2": GOOD_FIX,
    }  # fmt: skip
    judge = Gate(world.store, run, Project(files, ()), flow_child.IMAGE)
    flow = Flow(world.store, run, judge, world.ask, FlowLimits(wait=0))
    assert flow.run() is Outcome.VERIFIED_FIXED
    [first, second] = world.store.verdicts(run.id)
    assert path in first.reason and second.accepted
    ran = [row.fix_sha for row in world.store.executions(run.id)]
    assert first.fix_sha in ran


def test_fixes_that_change_only_comments_are_not_taken_for_each_other(world):
    original = flow_child.FILES["app.py"].decode()
    fixes = [fix(f"{original}# {word}\n") for word in ("bad", "good")]
    world.replies = {"tests": GOOD_TEST, "fixes": {"fixes": fixes}}
    assert world.flow().run() is Outcome.VERIFIED_FIXED


def test_the_first_good_fix_wins(world):
    fixes = [fix("bad\n"), fix("bad # again\n"), fix("good = 1\n"), fix("good\n")]
    world.replies = {"tests": GOOD_TEST, "fixes": {"fixes": fixes}}
    assert world.flow(fixes=4).run() is Outcome.VERIFIED_FIXED
    first = Fix(files={"app.py": "good = 1\n"})
    [sha] = world.store._one("SELECT fix_sha FROM outcomes")
    assert world.store.fix(sha) == first
    # The repeated fix and the one after the good one were not checked.
    assert len(world.store.verdicts(RUN.id)) == 2


def test_the_model_sees_what_it_tried(world):
    world.replies = flow_child.REPLIES
    world.flow().run()
    assert world.questions["tests 2"]["tried"][-1]["test"] == "useless"
    [first, _] = world.questions["fixes 2"]["tried"]
    assert "+bad = 1\n" in first["fix"]
    assert "KeyError" in first["why"]


@pytest.mark.parametrize(
    ("one", "two", "same"),
    [
        ("x = 1\n", "x  =  1 # new\n\n\n", True),
        ("if a:\n  b\n", "if a:\n        b\n", True),
        ("if a:\n  b\nc\n", "if a:\n  b\n  c\n", False),
        ("x = 1\n", "x = 2\n", False),
        ("x = 'a # b'\n", "x = 'a # c'\n", False),
        ("def (\n", "def (   \n", False),  # not valid Python, so better be careful
        ("x = (\n", "y = (\n", False),
        ("print(f'{x = }')", "print(f'{x=}')", False),
        ("# coding: latin-1\nx = 1\n", "x = 1\n", False),
        ("\r# coding: latin-1\nx = 1\n", "x = 1\n", False),
        ("\n # coding: latin-1\nx = 1\n", "x = 1\n", False),
        ("x = 'a\\\nb'\n", "x = 'a\\\n b'\n", False),
    ],
)
def test_the_same_idea_is_recognised(one, two, same):
    ideas = [idea(Fix(files={"a.py": text}), {}) for text in (one, two)]
    assert (ideas[0] == ideas[1]) is same


def test_files_that_do_not_really_change_do_not_make_a_new_idea():
    original = {"a.py": b"x = 1\n", "b.py": b"y = 1\n", "c.yml": b"k:\n  v: 1\n"}
    base = Fix(files={"a.py": "x = 2\n"})
    more = Fix(files={"a.py": "x = 2\n", "b.py": "y = 1  # hi\n"})
    assert idea(base, original) == idea(more, original)
    gone = Fix(files={"a.py": "x = 2\n", "b.py": None})
    assert idea(base, original) != idea(gone, original)
    for one, two in (("a\r\n", "a\n"), ("a\t\n", "a\n"), ("a\n", "a")):
        pair = [Fix(files={"run.sh": text}) for text in (one, two)]
        assert idea(pair[0], original) != idea(pair[1], original)
    repaired = Fix(files={"d.py": "x = 1 # e\n"})
    assert idea(repaired, {"d.py": b"x = 1 # \xe9\n"})
    nested = Fix(files={"c.yml": "k:\nv: 1\n"})
    assert idea(nested, original) != idea(Fix(files={"c.yml": "k:\n v: 1\n"}), original)


# The saved progress


def stop_at(world, step: str) -> None:
    world.replies = dict(flow_child.REPLIES) | {step: ZeroDivisionError("a crash")}
    with pytest.raises(ZeroDivisionError):
        world.flow().run()
    world.replies = flow_child.REPLIES


def test_the_flow_goes_on_from_the_saved_progress(world, monkeypatch):
    stop_at(world, "fixes 2")
    flow = world.flow()
    # The earlier steps do not run again, not even with stored replies.
    monkeypatch.setattr(flow, "_write_tests", None)
    monkeypatch.setattr(flow, "_prove_tests", None)
    monkeypatch.setattr(flow, "_explain", None)
    assert flow.run() is Outcome.VERIFIED_FIXED


@pytest.mark.parametrize("damage", ["gone", "empty", "noise", "short", "zeros"])
def test_lost_or_damaged_progress_loses_no_evidence(world, damage):
    stop_at(world, "fixes 2")
    asked, path = len(world.asked), world.progress()
    whole = path.read_bytes()
    if damage == "gone":
        path.unlink()
    else:
        path.write_bytes(
            {
                "empty": b"",
                "noise": b"noise" * 5_000,
                "short": whole[: len(whole) // 2],
                "zeros": whole[:4096] + bytes(len(whole) - 4096),
            }[damage]
        )
    assert world.flow().run() is Outcome.VERIFIED_FIXED
    assert world.asked[asked:] == ["fixes 2"]
    assert world.boxes == LONG_WAY


@pytest.mark.parametrize("step", ["fixes 1", "fixes 2"])
def test_lost_evidence_starts_the_run_again(world, tmp_path, step):
    stop_at(world, step)
    saved = world.progress().read_bytes()
    folder = tmp_path / "new"
    folder.mkdir()
    (folder / world.progress().name).write_bytes(saved)
    with Store(folder / "evidence.db") as store:
        store.add_bug(flow_child.BUG)
        store.add_run(RUN)
        world.store = store
        assert world.flow().run() is Outcome.VERIFIED_FIXED


@pytest.mark.parametrize("crash", ["asking", "checking"])
def test_progress_that_is_newer_than_the_evidence_is_ignored(
    world, tmp_path, monkeypatch, crash
):
    folder = tmp_path / "old"
    folder.mkdir()
    stop_at(world, "fixes 1")
    old = sqlite3.connect(folder / "evidence.db")
    world.store._db.backup(old)
    old.close()
    if crash == "asking":
        stop_at(world, "fixes 2")
    else:
        with monkeypatch.context() as patch, pytest.raises(TypeError):
            patch.setattr(Gate, "check", None)  # the fixes are waiting now
            world.flow().run()
    (folder / world.progress().name).write_bytes(world.progress().read_bytes())
    with Store(folder / "evidence.db") as store:
        world.store = store
        assert world.flow().run() is Outcome.VERIFIED_FIXED


@pytest.mark.parametrize("ended", [True, False])
def test_progress_that_breaks_during_the_run(world, monkeypatch, ended):
    """Also after the last step, when the run has already ended well."""
    world.replies = flow_child.REPLIES
    put, broken = SqliteSaver.put, []

    def breaks(*args):
        now = world.store.outcome(RUN.id) if ended else "fixes 1" in world.asked
        if now and not broken:
            broken.append(True)
            raise sqlite3.DatabaseError("database disk image is malformed")
        return put(*args)

    monkeypatch.setattr(SqliteSaver, "put", breaks)
    assert world.flow().run() is Outcome.VERIFIED_FIXED
    assert broken
    assert world.asked == list(flow_child.REPLIES)
    assert world.boxes == LONG_WAY


@pytest.mark.parametrize("kind", [sqlite3.DatabaseError, sqlite3.OperationalError])
def test_a_database_error_of_the_model_layer_is_not_ours(world, kind):
    world.replies = {"tests": kind("my cache")}
    with pytest.raises(kind, match="my cache"):
        world.flow().run()
    assert len(world.asked) == 1
    assert world.progress().exists()


def change(path: Path, sql: str, *values) -> None:
    raw = sqlite3.connect(path)
    raw.execute(sql, values)
    raw.commit()
    raw.close()


NEWEST = "WHERE checkpoint_id = (SELECT max(checkpoint_id) FROM checkpoints)"


@pytest.mark.parametrize(
    ("sql", "value"),
    [
        (f"UPDATE checkpoints SET checkpoint = ? {NEWEST}", b"\xc1noise"),
        (f"UPDATE checkpoints SET checkpoint = ? {NEWEST}", b""),
        (f"UPDATE checkpoints SET metadata = ? {NEWEST}", b"noise"),
        (f"UPDATE checkpoints SET type = ? {NEWEST}", "strange"),
        ("UPDATE writes SET value = ?", b"\xc1noise"),
        ("UPDATE writes SET channel = CAST(? AS TEXT)", b"\xff\xfe"),
        ("ALTER TABLE checkpoints RENAME COLUMN thread_id TO other", None),
    ],
)
def test_damage_inside_the_progress_never_blocks_a_run(world, sql, value):
    stop_at(world, "fixes 2")
    asked = len(world.asked)
    change(world.progress(), sql, *([] if value is None else [value]))
    assert world.flow().run() is Outcome.VERIFIED_FIXED
    assert world.asked[asked:] == ["fixes 2"]
    assert world.boxes == LONG_WAY


def test_a_wrong_value_in_the_progress_is_noticed(world):
    """Such as 99 finished rounds, which would end the run at once."""
    stop_at(world, "fixes 2")
    raw = sqlite3.connect(world.progress())
    saver = SqliteSaver(raw)
    config = {"configurable": {"thread_id": RUN.id}}
    found = saver.get_tuple(config)
    found.checkpoint["channel_values"]["fix_round"] = 99
    kind, data = saver.serde.dumps_typed(found.checkpoint)
    raw.close()
    change(
        world.progress(), f"UPDATE checkpoints SET type = ?, checkpoint = ? {NEWEST}",
        kind, data,
    )  # fmt: skip
    assert world.flow().run() is Outcome.VERIFIED_FIXED


def test_progress_that_points_to_the_wrong_step_is_not_used(world):
    stop_at(world, "fixes 2")
    raw = sqlite3.connect(world.progress())
    flow = world.flow()
    graph = flow._graph().compile(checkpointer=SqliteSaver(raw))
    found = graph.get_state({"configurable": {"thread_id": RUN.id}})
    raw.close()
    assert flow._fits(found)
    assert not flow._fits(found._replace(next=("finish",)))
    assert not flow._fits(found._replace(next=(), tasks=()))


def test_every_older_state_of_the_evidence_is_enough(world, tmp_path, monkeypatch):
    """As if a backup of the evidence had been restored, but not of the progress."""
    copies = []
    write = Store._write

    @contextmanager
    def copied(store):
        with write(store):
            yield
        if store is world.store:
            copy = sqlite3.connect(tmp_path / f"copy{len(copies)}.db")
            store._db.backup(copy)
            copy.close()
            copies.append(copy)

    monkeypatch.setattr(Store, "_write", copied)
    world.replies = flow_child.REPLIES
    flow = world.flow()
    monkeypatch.setattr(flow, "_finish", lambda state: 1 / 0)  # just before the end
    with pytest.raises(ZeroDivisionError):
        flow.run()
    saved, original = world.progress().read_bytes(), world.store
    for number in range(len(copies)):
        folder = tmp_path / str(number)
        folder.mkdir()
        (tmp_path / f"copy{number}.db").replace(folder / "evidence.db")
        (folder / world.progress().name).write_bytes(saved)
        with Store(folder / "evidence.db") as store:
            world.store = store
            assert world.flow().run() is Outcome.VERIFIED_FIXED, number
    world.store = original
    assert len(copies) > 40


def test_a_good_fix_found_just_before_a_crash_is_not_lost(world, monkeypatch):
    """Even if the time is used up when JANUS starts again."""
    world.replies = {"tests": GOOD_TEST, "fixes": GOOD_FIX}
    check = Gate.check

    def crash(self, proposed):
        check(self, proposed)
        raise ZeroDivisionError("a crash")

    with monkeypatch.context() as patch, pytest.raises(ZeroDivisionError):
        patch.setattr(Gate, "check", crash)
        world.flow().run()
    world.store.add_work(RUN, 100)
    assert world.flow(seconds=50).run() is Outcome.VERIFIED_FIXED


@pytest.mark.parametrize("lost", ["progress", "nothing"])
def test_a_stopped_test_gets_no_second_chance(world, monkeypatch, lost):
    """It would show the bug now, and make the proof of the good fix incomplete."""
    world.replies = {
        "tests": {"tests": [a_test("slow", "hangs once"), a_test("a")]},
        "fixes": GOOD_FIX,
    }
    runs = []

    def box(command, **kwargs):
        paths = json.loads(command[-1])["paths"]
        runs.append(paths)
        if paths == ["test_slow.py"] and runs.count(paths) == 1:
            return Result(None, b"", b"", kwargs["runtime"], "time", kwargs["image"])
        return flow_child.run_in_box(command, **kwargs)

    monkeypatch.setattr(gate.sandbox, "run", box)
    put_writes = SqliteSaver.put_writes

    def killed(*args):
        put_writes(*args)  # saved, but not marked as done
        if world.store.verdicts(RUN.id):
            raise KeyboardInterrupt

    with monkeypatch.context() as patch, pytest.raises(KeyboardInterrupt):
        patch.setattr(SqliteSaver, "put_writes", killed)
        world.flow().run()
    if lost == "progress":
        world.progress().unlink()
    before = len(runs)
    assert world.flow().run() is Outcome.VERIFIED_FIXED
    assert len(runs) == before
    assert not world.progress().with_name(f"{world.progress().name}-old").exists()


def test_beginning_again_does_not_run_a_stopped_test_again(world, monkeypatch):
    world.replies = {"tests": {"tests": [a_test("slow", "hangs")]}}
    runs = []

    def box(command, **kwargs):
        runs.append(command)
        return Result(None, b"", b"", kwargs["runtime"], "time", kwargs["image"])

    monkeypatch.setattr(gate.sandbox, "run", box)
    world.replies["tests 2"] = ZeroDivisionError("a crash")
    with pytest.raises(ZeroDivisionError):
        world.flow().run()
    reason = world.questions["tests 2"]["tried"][0]["why"]
    world.progress().unlink()
    with pytest.raises(ZeroDivisionError):
        world.flow().run()
    assert len(runs) == 1
    assert world.questions["tests 2"]["tried"][0]["why"] == reason


@pytest.mark.parametrize("kind", [StopIteration, ValueError, GeneratorExit])
def test_an_error_in_a_step_never_begins_the_run_again(world, kind):
    world.replies = {"tests": GOOD_TEST, "fixes": Exception()}
    ask = world.ask

    def fails(step, question):
        if step == "fixes 1":
            world.asked.append(step)
            raise kind("oops")
        return ask(step, question)

    world.ask = fails
    with pytest.raises(BaseException, match="oops"):
        world.flow().run()
    assert world.asked == ["tests 1", "fixes 1"]
    assert not list(world.folder.glob("*-progress-old"))


def test_an_earlier_error_does_not_hide_damaged_progress(world):
    world.replies = {"tests": GOOD_TEST, "fixes": ZeroDivisionError("a crash")}
    flow = world.flow()
    with pytest.raises(ZeroDivisionError):
        flow.run()
    world.progress().write_bytes(b"noise" * 5_000)
    world.replies["fixes"] = GOOD_FIX
    assert flow.run() is Outcome.VERIFIED_FIXED


def test_progress_that_another_program_uses_is_not_thrown_away(world, monkeypatch):
    stop_at(world, "fixes 2")
    connect = sqlite3.connect
    monkeypatch.setattr(
        "janus_agents.flow.sqlite3.connect",
        lambda *args, **kwargs: connect(*args, **{"timeout": 0} | kwargs),
    )
    other = connect(world.progress(), isolation_level=None)
    other.execute("PRAGMA locking_mode = EXCLUSIVE")
    other.execute("BEGIN EXCLUSIVE")
    other.execute("UPDATE checkpoints SET type = type")
    with pytest.raises(FlowError, match="Another program uses the progress"):
        world.flow().run()
    other.execute("ROLLBACK")
    other.close()
    monkeypatch.undo()
    monkeypatch.setattr(gate.sandbox, "run", world.run_in_box)
    assert world.flow().run() is Outcome.VERIFIED_FIXED
    assert not list(world.folder.glob("*-progress-old"))


def test_a_gate_of_another_run_is_refused(world):
    other = RUN.model_copy(update={"id": "d" * 32})
    with pytest.raises(ValueError, match="another run"):
        Flow(world.store, other, world.flow()._gate, world.ask)


def test_a_stopped_test_is_not_repeated_after_a_crash(world, monkeypatch):
    """Four hanging tests, and a crash during each of them."""
    names = "abcd"
    world.replies = {"tests": {"tests": [a_test(name, "hangs") for name in names]}}
    runs = []

    def box(command, **kwargs):
        [path] = json.loads(command[-1])["paths"]
        runs.append(path)
        if runs.count(path) == 1:
            raise ZeroDivisionError("a crash")
        return Result(None, b"", b"", kwargs["runtime"], "time", kwargs["image"])

    monkeypatch.setattr(gate.sandbox, "run", box)
    for _ in names:
        with pytest.raises(ZeroDivisionError):
            world.flow(test_rounds=1).run()
    assert world.flow(test_rounds=1).run() is Outcome.UNPROVEN
    once = runs.count("test_a.py")
    assert [runs.count(f"test_{name}.py") for name in names] == [once] * 4


# Crashes. A real process is killed, so nothing gets a chance to clean up.


def start(folder: Path, point: int) -> int:
    folder.mkdir(exist_ok=True)
    child = subprocess.run(
        [sys.executable, flow_child.__file__, str(folder), str(point)],
        capture_output=True,
        text=True,
    )
    assert child.returncode in (0, 9), child.stderr
    return child.returncode


def story(folder: Path) -> dict:
    """Everything that was stored, apart from times and random names."""
    with Store(folder / "evidence.db") as store:
        requests = store.requests(RUN.id)
        return {
            "executions": [
                (row.purpose, row.test_sha, row.fix_sha, row.judgement, row.stdout)
                for row in store.executions(RUN.id)
            ],
            "replies": [
                (request.step, request.question, request.reply)
                for request in requests
                if request.reply is not None
            ],
            "unanswered": sum(request.reply is None for request in requests),
            "verdicts": store.verdicts(RUN.id),
            "proposals": store._db.execute(
                "SELECT kind, sha FROM proposals"
            ).fetchall(),
            "outcome": store._db.execute(
                "SELECT outcome, fix_sha, reason FROM outcomes"
            ).fetchall(),
        }


def size(folder: Path, name: str) -> int:
    return (folder / name).stat().st_size


@pytest.fixture(scope="module")
def whole(tmp_path_factory):
    """A run that was never interrupted."""
    folder = tmp_path_factory.mktemp("whole")
    assert start(folder, 0) == 0
    found = story(folder)
    assert found["outcome"][0][0] == "verified_fixed"
    assert found["unanswered"] == 0
    return folder, found


def crash_at(points: range, whole, tmp_path) -> None:
    folder, expected = whole

    def crash_and_go_on(point: int) -> None:
        mine = tmp_path / str(point)
        assert start(mine, point) == 9
        with Store(mine / "evidence.db") as store:
            is_under_way = bool(store.executions(RUN.id))
        assert start(mine, 0) == 0
        if is_under_way:  # it went on, and did not begin again
            assert not list(mine.glob("*-progress-old")), f"point {point}"
        found = story(mine)
        lost = found.pop("unanswered")
        assert found | {"unanswered": 0} == expected, f"point {point}"
        # Only what was going on at that moment is done once more.
        assert size(mine, "boxes") <= size(folder, "boxes") + 1
        assert size(mine, "asked") <= size(folder, "asked") + 1
        assert lost <= 1
        assert size(mine, "asked") <= len(found["replies"]) + lost

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(crash_and_go_on, points))


def last_point(whole) -> int:
    points = int((whole[0] / "points").read_text())
    assert points > 100
    return points


def test_a_crash_at_some_points_loses_and_repeats_nothing(whole, tmp_path):
    crash_at(range(7, last_point(whole) + 1, 29), whole, tmp_path)


@pytest.mark.crash
def test_a_crash_at_any_point_loses_and_repeats_nothing(whole, tmp_path):
    points = last_point(whole)
    print(f"{points} points")
    crash_at(range(1, points + 1), whole, tmp_path)


@pytest.mark.crash
def test_many_crashes_in_one_run(whole, tmp_path):
    _, expected = whole
    for _ in range(100):
        if start(tmp_path / "x", 25) == 0:
            break
    else:
        pytest.fail("it never ended")
    found = story(tmp_path / "x")
    assert found | {"unanswered": 0} == expected
