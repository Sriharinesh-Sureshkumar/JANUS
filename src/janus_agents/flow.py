"""Takes one bug from step to step, and goes on where it was after a crash.

LangGraph only decides what comes next and saves the progress after each step. Whether a
test shows the bug or a fix works is decided by the gate, and the evidence store checks
it. So a mistake in here can waste time, but it cannot make a bad fix look verified.

Every step can be repeated: replies, test runs and decisions that are already stored are
used again. Only what was going on at the moment of the crash is done once more.

The agents are not built yet. Whoever starts a flow passes a function that answers for
them.
"""

import ast
import json
import math
import sqlite3
import threading
import time
import warnings
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass, fields
from functools import partial
from pathlib import Path
from typing import TypedDict

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langsmith import tracing_context
from pydantic import ValidationError

from janus_agents.gate import Gate, GateError, diff
from janus_agents.models import Fix, Outcome, Record, ReproTest, Run
from janus_agents.sandbox import SandboxError
from janus_agents.store import REQUESTS, EvidenceError, Store

BEAT = 30  # seconds between two notes of the working time
REPLY = 200_000  # the longest reply that is read, in characters


class AskError(RuntimeError):
    """The model gave no reply."""


class FlowError(RuntimeError):
    """The flow cannot start or go on."""


class _Stop(Exception):
    """A limit was reached, or trouble did not go away."""


# Gets the name of the step and the question, returns the reply. May raise AskError.
# It must come back within a few minutes, because nothing here can interrupt it.
Ask = Callable[[str, str], str]


@dataclass(frozen=True)
class FlowLimits:
    test_rounds: int = 3
    tests: int = 4  # in each round
    fix_rounds: int = 3
    fixes: int = 3  # in each round
    requests: int = REQUESTS  # the evidence store refuses more in any case
    # Time in which JANUS worked, without breaks. It is checked before each request,
    # test and fix, so the last of them can take longer.
    seconds: float = 4 * 60 * 60
    tries: int = 3  # when the sandbox or the model has trouble
    wait: float = 5  # seconds between two tries

    def __post_init__(self) -> None:
        for field in fields(self):
            value = getattr(self, field.name)
            least = 0 if field.name in ("seconds", "wait") else 1
            if field.type is int and type(value) is not int:
                raise ValueError(f"{field.name} must be a whole number")
            if not (math.isfinite(value) and value >= least):
                raise ValueError(f"{field.name} must be at least {least}")
        if self.requests > REQUESTS:
            raise ValueError(f"requests must be at most {REQUESTS}")


class State(TypedDict):
    """What is saved after each step. Everything else is in the evidence store."""

    next: str
    test_round: int
    fix_round: int
    waiting: list[str]  # fingerprints of the tests or fixes still to be checked
    proven: list[str]  # fingerprints of the tests that show the bug
    tests: list[list[str]]  # what was tried, and why it does not show the bug
    fixes: list[list[str]]  # what was tried, and why it was refused
    context: str  # the Reviewer's advice for the next round
    outcome: str
    reason: str
    fix: str | None


_BEGIN: State = {
    "next": "write_tests",
    "test_round": 0,
    "fix_round": 0,
    "waiting": [],
    "proven": [],
    "tests": [],
    "fixes": [],
    "context": "",
    "outcome": "",
    "reason": "",
    "fix": None,
}


def _end(outcome: Outcome, reason: str, fix: str | None = None) -> dict:
    return {
        "next": "finish",
        "outcome": outcome.value,
        "reason": _short(reason),
        "fix": fix,
    }


def _short(text: str, most: int = 1000) -> str:
    """Safe to store, and not too long for a question."""
    text = text.encode("utf-8", "replace").decode()
    return text if len(text) <= most else f"{text[:most]} [cut]"


class _Clock:
    """Counts the working time, and notes it often enough to survive a crash.

    A computer that sleeps for hours does not use up the time of a bug.
    """

    def __init__(self, store: Store, run: Run) -> None:
        self._store, self._run = store, run
        self._lock, self._stop = threading.Lock(), threading.Event()
        self._noted = store.worked(run.id)
        self._last = time.monotonic()
        self._thread = threading.Thread(target=self._beat, daemon=True)

    def __enter__(self) -> "_Clock":
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._stop.set()
        self._thread.join()

    def _since(self, now: float) -> float:
        return min(now - self._last, 2 * BEAT)

    def seconds(self) -> float:
        with self._lock:
            return self._noted + self._since(time.monotonic())

    def note(self) -> None:
        with self._lock:
            now = time.monotonic()
            passed = self._since(now)
            self._store.add_work(self._run, passed)
            self._noted, self._last = self._noted + passed, now

    def _beat(self) -> None:
        while not self._stop.wait(BEAT):
            with suppress(EvidenceError):  # the run may have ended just now
                self.note()


class Flow:
    """One run. To go on after a crash, make it again in the same way and call run()."""

    def __init__(
        self,
        store: Store,
        run: Run,
        gate: Gate,
        ask: Ask,
        limits: FlowLimits = FlowLimits(),  # noqa: B008, it cannot be changed
    ) -> None:
        self._store, self._run, self._gate = store, run, gate
        self._ask_model, self._limits = ask, limits
        self._clock: _Clock | None = None

    def _file(self, name: str) -> Path:
        """Next to the evidence, so that every JANUS with this store uses the same."""
        path = self._store.path
        return path.with_name(f"{path.name}-{self._run.id}-{name}")

    def run(self) -> Outcome:
        """Work until the run has ended. Stop it at any time, and call this again."""
        with self._only_one(), tracing_context(enabled=False):
            # Tracing would send the project's code to an outside service.
            if done := self._store.outcome(self._run.id):
                return done
            with _Clock(self._store, self._run) as self._clock:
                try:
                    self._go_on()
                except sqlite3.DatabaseError as error:
                    # The store has its own kind of error, so this is the progress.
                    if type(error) is not sqlite3.DatabaseError:
                        raise FlowError(f"Cannot save the progress: {error}") from error
                    self._set_progress_aside()
                    if not self._store.outcome(self._run.id):
                        self._go_on()
            outcome = self._store.outcome(self._run.id)
            if outcome is None:
                raise FlowError("The flow ended without an outcome")
            return outcome

    def _go_on(self) -> None:
        saved = sqlite3.connect(self._file("progress"), check_same_thread=False)
        try:
            graph = self._graph().compile(checkpointer=SqliteSaver(saved))
            config = {
                "configurable": {"thread_id": self._run.id},
                "recursion_limit": 10_000,  # our own limits end the flow long before
            }
            fits = self._fits(graph, config)
            graph.invoke(None if fits else _BEGIN, config, durability="sync")
        finally:
            saved.close()

    def _fits(self, graph: CompiledStateGraph, config: dict) -> bool:
        """Whether the saved progress can be read and belongs to the evidence.

        If not, the flow begins again, and uses everything in the evidence store.
        """
        try:
            found = graph.get_state(config)
            state = found.values
            if not found.next or state.keys() != _BEGIN.keys():
                return False
            for sha in [*state["proven"], *(sha for sha, _ in state["tests"] if sha)]:
                self._store.test(sha)
            for sha in [sha for sha, _ in state["fixes"] if sha]:
                self._store.fix(sha)
            kind = self._store.fix if state["fix_round"] else self._store.test
            for sha in state["waiting"]:
                kind(sha)
            return True
        except sqlite3.Error:
            raise
        except Exception:  # damaged data can cause any kind of error
            return False

    def _set_progress_aside(self) -> None:
        """Nothing is lost: beginning again uses everything in the evidence store."""
        progress = self._file("progress")
        progress.replace(self._file("progress-damaged"))
        for end in ("-wal", "-shm"):
            progress.with_name(progress.name + end).unlink(missing_ok=True)

    def _graph(self) -> StateGraph:
        steps = {
            "write_tests": self._write_tests,
            "prove_tests": self._prove_tests,
            "write_fixes": self._write_fixes,
            "check_fixes": self._check_fixes,
            "explain": self._explain,
        }
        graph = StateGraph(State)
        names = [*steps, "finish"]
        for name, step in steps.items():
            graph.add_node(name, partial(self._limited, step))
            graph.add_conditional_edges(name, lambda state: state["next"], names)
        graph.add_node("finish", self._finish)
        graph.add_edge(START, "write_tests")
        return graph

    def _limited(self, step: Callable[[State], dict], state: State) -> dict:
        try:
            self._check_time()
            changes = step(state)
        except _Stop as stop:
            changes = _end(Outcome.ESCALATED, str(stop))
        self._clock.note()
        return changes

    def _check_time(self) -> None:
        if self._clock.seconds() > self._limits.seconds:
            raise _Stop("the time for this bug is used up")

    # Steps

    def _write_tests(self, state: State) -> dict:
        number = state["test_round"] + 1
        question = {"bug": self._bug_text(), "tried": self._tried_tests(state)}
        reply = self._ask(f"tests {number}", question)
        tests, problems = _read(reply, "tests", ReproTest, self._limits.tests)
        shas = [self._store.add_test(self._run, test) for test in tests]
        return {
            "next": "prove_tests",
            "test_round": number,
            "waiting": list(dict.fromkeys(shas)),
            "tests": state["tests"] + problems,
        }

    def _prove_tests(self, state: State) -> dict:
        """One test at a time, so that a crash repeats no more than that."""
        changes = {}
        if state["waiting"]:
            sha, *waiting = state["waiting"]
            found = self._patiently(partial(self._gate.prove, self._store.test(sha)))
            if found.proven:
                changes = {"proven": [*state["proven"], sha]}
            else:
                changes = {"tests": [*state["tests"], [sha, _short(found.reason)]]}
            changes |= {"waiting": waiting}
            if waiting:
                return changes | {"next": "prove_tests"}
        if changes.get("proven", state["proven"]):
            return changes | {"next": "write_fixes"}
        if state["test_round"] >= self._limits.test_rounds:
            return changes | _end(Outcome.UNPROVEN, "no test shows the bug")
        return changes | {"next": "write_tests"}

    def _write_fixes(self, state: State) -> dict:
        number = state["fix_round"] + 1
        question = {
            "bug": self._bug_text(),
            "tests": [self._store.test(sha).model_dump() for sha in state["proven"]],
            "tried": self._tried_fixes(state),
            "context": state["context"],
        }
        reply = self._ask(f"fixes {number}", question)
        fixes, problems = _read(reply, "fixes", Fix, self._limits.fixes)
        shas = [self._store.add_fix(self._run, fix) for fix in fixes]
        return {
            "next": "check_fixes",
            "fix_round": number,
            "waiting": list(dict.fromkeys(shas)),
            "fixes": state["fixes"] + problems,
        }

    def _check_fixes(self, state: State) -> dict:
        """One at a time, in the order given. The first good one ends the run."""
        changes = {}
        if state["waiting"]:
            sha, *waiting = state["waiting"]
            fix = self._store.fix(sha)
            if self._was_tried(fix, state):
                why = "the same as an earlier fix, apart from spacing and comments"
            else:
                verdict = self._patiently(partial(self._gate.check, fix))
                if verdict.accepted:
                    reason = f"the gate accepted a fix: {verdict.reason}"
                    return _end(Outcome.VERIFIED_FIXED, reason, sha)
                why = _short(verdict.reason)
            changes = {"waiting": waiting, "fixes": [*state["fixes"], [sha, why]]}
            if waiting:
                return changes | {"next": "check_fixes"}
        if state["fix_round"] >= self._limits.fix_rounds:
            return changes | _end(Outcome.ESCALATED, "no fix worked")
        return changes | {"next": "explain"}

    def _was_tried(self, fix: Fix, state: State) -> bool:
        """Whether an earlier fix names the same files and has the same idea.

        The gate refuses some files whatever is in them. So a fix that no longer names
        such a file is a new one, even if everything else is the same.
        """
        mine = idea(fix, self._gate.files)
        for tried in [tried for tried, _ in state["fixes"] if tried]:
            other = self._store.fix(tried)
            # An empty idea says only that nothing but spacing and comments changes.
            if mine and other.files.keys() == fix.files.keys():
                if mine == idea(other, self._gate.files):
                    return True
        return False

    def _explain(self, state: State) -> dict:
        question = {"bug": self._bug_text(), "tried": self._tried_fixes(state)}
        reply = self._ask(f"context {state['fix_round']}", question)
        return {"next": "write_fixes", "context": _short(reply, 4000)}

    def _finish(self, state: State) -> dict:
        # The state is saved, so a repeated finish says exactly the same.
        self._store.end_run(
            self._run, Outcome(state["outcome"]), state["reason"], state["fix"]
        )
        return {}

    # Helpers

    def _tried_tests(self, state: State) -> list[dict]:
        return [
            {"test": sha and _short(self._store.test(sha).content, 4000), "why": why}
            for sha, why in state["tests"]
        ]

    def _tried_fixes(self, state: State) -> list[dict]:
        files = self._gate.files
        return [
            {"fix": sha and _short(diff(files, self._store.fix(sha)), 4000), "why": why}
            for sha, why in state["fixes"]
        ]

    def _bug_text(self) -> str:
        return self._store.bug(self._run.bug_id).text

    def _ask(self, step: str, question: dict) -> str:
        """Ask a model once. A reply that is already stored is used again."""
        earlier = self._store.requests(self._run.id)
        for request in earlier:
            if request.step == step and request.reply is not None:
                return request.reply
        text = json.dumps(question, ensure_ascii=False)
        for left in reversed(range(self._limits.tries)):
            self._check_time()
            if len(self._store.requests(self._run.id)) >= self._limits.requests:
                raise _Stop("the requests for this bug are used up")
            number = self._store.add_request(self._run, step, text)
            try:
                reply = self._ask_model(step, text)
                if not isinstance(reply, str):
                    raise AskError("the reply is not text")
            except sqlite3.Error as error:  # not to be taken for our saved progress
                raise FlowError(f"Asking the model failed: {error}") from error
            except AskError as error:
                if not left:
                    raise _Stop(f"the model does not reply: {error}") from error
                time.sleep(self._limits.wait)
            else:
                reply = reply.encode("utf-8", "replace").decode()
                self._store.add_reply(self._run, number, reply)
                return reply
        raise AssertionError("FlowLimits asks for at least one try")

    def _patiently[T](self, action: Callable[[], T]) -> T:
        """Trouble says nothing about a test or a fix, so try again a few times."""
        for left in reversed(range(self._limits.tries)):
            self._check_time()
            try:
                return action()
            except (GateError, SandboxError) as error:
                if not left:
                    raise _Stop(f"trouble that did not go away: {error}") from error
                time.sleep(self._limits.wait)
        raise AssertionError("FlowLimits asks for at least one try")

    @contextmanager
    def _only_one(self) -> Iterator[None]:
        """Two processes on one run would ask and test everything twice.

        An empty SQLite file is the lock. The system frees it when JANUS ends.
        """
        lock = None
        try:
            try:
                lock = sqlite3.connect(
                    self._file("lock"), timeout=0, isolation_level=None
                )
                lock.execute("BEGIN EXCLUSIVE")
            except sqlite3.Error as error:
                if getattr(error, "sqlite_errorcode", None) == sqlite3.SQLITE_BUSY:
                    raise FlowError("Another JANUS is working on this run") from error
                raise FlowError(f"Cannot lock the run: {error}") from error
            yield
        finally:
            if lock:
                lock.close()


def _read[R: Record](
    reply: str, key: str, kind: type[R], most: int
) -> tuple[list[R], list[list[str]]]:
    """The usable proposals in a reply, and what is wrong with the others."""
    if len(reply) > REPLY:
        return [], [["", "the reply was too long"]]
    try:
        found = json.loads(reply)[key]
        if not isinstance(found, list):
            raise TypeError("not a list")
    except (ValueError, TypeError, LookupError, RecursionError) as error:
        return [], [["", f"the reply could not be read: {error}"[:500]]]
    good, problems = [], []
    for item in found[:most]:
        try:
            good.append(kind.model_validate(item))
        except ValidationError as error:
            first = error.errors(include_url=False, include_input=False)[0]
            where = ".".join(map(str, first["loc"]))
            problems.append(["", f"not usable: {where}: {first['msg']}"[:500]])
    if not found:
        problems.append(["", "the reply had no proposals"])
    return good, problems


def idea(fix: Fix, original: Mapping[str, bytes]) -> frozenset[tuple[str, str]]:
    """Equal for two fixes that differ only in the spacing and comments of Python code.

    When in doubt they are different, because then the only cost is one more check.
    """
    changes = set()
    for path, content in fix.files.items():
        old = original.get(path)
        try:
            before = None if old is None else _meaning(path, old.decode())
        except UnicodeDecodeError:
            before = "not text"
        after = None if content is None else _meaning(path, content)
        if before != after:
            changes.add((path, "deleted" if after is None else f"now {after}"))
    return frozenset(changes)


def _meaning(path: str, content: str) -> str:
    """Python code without spacing and comments. Everything else stays as it is."""
    if path.endswith(".py"):
        # Comments in the first two lines can have an effect, such as an encoding.
        special = [
            line for line in content.split("\n")[:2] if line.lstrip(" \t\f")[:1] == "#"
        ]
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                return f"code: {special} {ast.dump(ast.parse(content))}"
        except (SyntaxError, ValueError, RecursionError, MemoryError):
            pass  # not valid Python
    return f"text: {content}"
