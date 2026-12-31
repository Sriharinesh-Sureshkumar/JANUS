"""Takes one bug from step to step, and goes on where it was after a crash.

LangGraph only decides what comes next and saves the progress after each step. Whether a
test shows the bug or a fix works is decided by the gate, and the evidence store checks
it. So a mistake in here can waste time, but it cannot make a bad fix look verified.

Every step can be repeated: replies, test runs and decisions that are already stored are
used again. Only what was going on at the moment of the crash is done once more.

Whoever starts a flow passes a function that asks a model, and one that writes out the
question for it. questions.py has both.
"""

import ast
import json
import re
import sqlite3
import threading
import time
import warnings
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass, fields
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import TypedDict

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import START, StateGraph
from langgraph.types import StateSnapshot
from langsmith import tracing_context
from pydantic import ValidationError

from janus_agents.changes import ChangeError, Changes, build
from janus_agents.gate import Gate, GateError, diff, explain
from janus_agents.llm import AskError, Paused
from janus_agents.models import (
    Fix,
    Judgement,
    Outcome,
    Purpose,
    Record,
    ReproTest,
    Run,
)
from janus_agents.sandbox import SandboxError
from janus_agents.store import REQUESTS, EvidenceError, Store, sha256

BEAT = 30  # seconds between two notes of the working time
REPLY = 200_000  # the longest reply that is read, in characters


class FlowError(RuntimeError):
    """The flow cannot start or go on."""


class _Stop(Exception):
    """A limit was reached, or trouble did not go away."""


# Gets the name of the step and the question, returns the reply. May raise AskError.
# It must always come back, because nothing here can interrupt it.
# Any other error, such as Paused, stops the flow without ending the run.
Ask = Callable[[str, str], str]
# Gets the name of the step and the facts, returns the question. It is stored as it is.
Write = Callable[[str, dict], str]


def _as_json(step: str, facts: dict) -> str:
    return json.dumps(facts, ensure_ascii=False)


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
            whole = field.type is int
            if type(value) is not int and (whole or type(value) is not float):
                raise ValueError(f"{field.name} must be a {'whole ' * whole}number")
            least, most = int(whole), 1_000_000
            if not least <= value <= most:  # also refuses nan
                raise ValueError(f"{field.name} must be from {least} to {most}")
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
    size: int  # how much evidence there was
    seal: str  # a fingerprint of all of the above, to notice damage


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
    "size": 0,
    "seal": "",
}


def _seal(state: Mapping) -> str:
    values = {name: value for name, value in state.items() if name != "seal"}
    return sha256(json.dumps(values, sort_keys=True).encode())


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
        write: Write = _as_json,
    ) -> None:
        if gate.run != run:
            raise ValueError("The gate belongs to another run")
        self._store, self._run, self._gate = store, run, gate
        self._ask_model, self._limits, self._write = ask, limits, write
        self._clock: _Clock | None = None
        self._diffs: dict[str, str] = {}
        self._failure: Exception | None = None  # what went wrong inside a step

    def _file(self, name: str) -> Path:
        """Next to the evidence, so that every JANUS with this store uses the same."""
        path = self._store.path
        return path.with_name(f"{path.name}-{self._run.id}-{name}")

    def run(self) -> Outcome:
        """Work until the run has ended. Stop it at any time, and call this again."""
        with self._only_one(), tracing_context(enabled=False):
            # Tracing would send the project's code to an outside service.
            self._failure = None
            if done := self._store.outcome(self._run.id):
                return done
            with _Clock(self._store, self._run) as self._clock:
                self._go_on()
            outcome = self._store.outcome(self._run.id)
            if outcome is None:
                raise FlowError("The flow ended without an outcome")
            return outcome

    def _go_on(self) -> None:
        """From the saved progress if it is of any use, or else from the beginning.

        Beginning again loses nothing, because it uses everything in the evidence store.
        """
        progress = self._file("progress")
        for last, saved in enumerate((progress.exists(), False)):
            try:
                if not saved:
                    self._set_progress_aside()
                if self._go(progress, saved) or self._store.outcome(self._run.id):
                    return
            except Exception as error:
                # Damaged progress can cause any kind of error, but not inside a step.
                if self._failure is not None:
                    raise self._failure from None
                code = getattr(error, "sqlite_errorcode", None)
                if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                    raise FlowError("Another program uses the progress") from error
                if self._store.outcome(self._run.id):
                    return
                if last:
                    raise FlowError(f"Cannot save the progress: {error}") from error

    def _go(self, progress: Path, saved: bool) -> bool:
        """Return False if the saved progress does not fit."""
        opened = sqlite3.connect(progress, check_same_thread=False)
        try:
            graph = self._graph().compile(checkpointer=SqliteSaver(opened))
            config = {
                "configurable": {"thread_id": self._run.id},
                "recursion_limit": 10_000,  # our own limits end the flow long before
            }
            if saved and not self._fits(graph.get_state(config)):
                return False
            graph.invoke(None if saved else _BEGIN, config, durability="sync")
            return True
        finally:
            opened.close()

    def _fits(self, found: StateSnapshot) -> bool:
        state = found.values
        return (
            state.keys() == _BEGIN.keys()
            and state["seal"] == _seal(state)
            and (
                found.next == (state["next"],)
                # Killed after a step was saved, but before it was marked as done.
                or (not found.next and any(t.name != "finish" for t in found.tasks))
            )
            # Otherwise the evidence is older, for example from a backup.
            and state["size"] <= self._store.size(self._run.id)
        )

    def _set_progress_aside(self) -> None:
        progress = self._file("progress")
        if progress.exists():
            progress.replace(self._file("progress-old"))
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
            graph.add_node(name, self._watched(partial(self._limited, step)))
            graph.add_conditional_edges(name, lambda state: state["next"], names)
        graph.add_node("finish", self._watched(self._finish))
        graph.add_edge(START, "write_tests")
        return graph

    def _watched(self, step: Callable[[State], dict]) -> Callable[[State], dict]:
        def watched(state: State) -> dict:
            try:
                return step(state)
            except Exception as error:
                self._failure = error
                raise

        return watched

    def _limited(self, step: Callable[[State], dict], state: State) -> dict:
        # A good fix may have been found just before a crash.
        if not (changes := self._accepted()):
            try:
                self._check_time()
                changes = step(state)
            except _Stop as stop:
                changes = _end(Outcome.ESCALATED, str(stop))
        self._clock.note()
        changes = changes | {"size": self._store.size(self._run.id)}
        return changes | {"seal": _seal({**state, **changes})}

    def _accepted(self) -> dict | None:
        for verdict in self._store.verdicts(self._run.id):
            if verdict.accepted:
                reason = f"the gate accepted a fix: {verdict.reason}"
                return _end(Outcome.VERIFIED_FIXED, reason, verdict.fix_sha)
        return None

    def _check_time(self) -> None:
        if self._clock.seconds() > self._limits.seconds:
            raise _Stop("the time for this bug is used up")

    # Steps

    def _write_tests(self, state: State) -> dict:
        number = state["test_round"] + 1
        question = {"bug": self._bug_text(), "tried": self._tried_tests(state)}
        reply = self._ask(f"tests {number}", question)
        tests, problems = read_proposals(
            reply, "tests", ReproTest.model_validate, self._limits.tests
        )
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
            if problem := self._why_not_proven(sha):
                changes = {"tests": [*state["tests"], [sha, _short(problem)]]}
            else:
                changes = {"proven": [*state["proven"], sha]}
            changes |= {"waiting": waiting}
            if waiting:
                return changes | {"next": "prove_tests"}
        if changes.get("proven", state["proven"]):
            return changes | {"next": "write_fixes"}
        if state["test_round"] >= self._limits.test_rounds:
            return changes | _end(Outcome.UNPROVEN, "no test shows the bug")
        return changes | {"next": "write_tests"}

    def _why_not_proven(self, sha: str) -> str | None:
        test = self._store.test(sha)
        for done in self._store.executions(self._run.id):
            # The gate would give a stopped test another chance. Then beginning again
            # could end differently, even after a fix was accepted.
            if (done.purpose, done.test_sha) == (Purpose.REPRO_BEFORE, sha):
                if done.judgement is Judgement.NO_RESULT:
                    return explain(done, test)
        found = self._patiently(partial(self._gate.prove, test))
        return None if found.proven else found.reason

    def _write_fixes(self, state: State) -> dict:
        number = state["fix_round"] + 1
        question = {
            "bug": self._bug_text(),
            "tests": [self._store.test(sha).model_dump() for sha in state["proven"]],
            "tried": self._tried_fixes(state),
            "context": state["context"],
        }
        reply = self._ask(f"fixes {number}", question)
        fixes, problems = read_proposals(reply, "fixes", self._fix, self._limits.fixes)
        shas = [self._store.add_fix(self._run, fix) for fix in fixes]
        return {
            "next": "check_fixes",
            "fix_round": number,
            "waiting": list(dict.fromkeys(shas)),
            "fixes": state["fixes"] + problems,
        }

    def _fix(self, item: object) -> Fix:
        return read_fix(self._gate.files, item)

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
                if accepted := self._accepted():
                    return accepted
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
        return [
            {"fix": sha and self._diff(sha), "why": why} for sha, why in state["fixes"]
        ]

    def _diff(self, sha: str) -> str:
        """Kept, because it can take long for a large file and is needed every round."""
        if sha not in self._diffs:
            whole = diff(self._gate.files, self._store.fix(sha))
            self._diffs[sha] = _short(whole, 4000)
        return self._diffs[sha]

    def _bug_text(self) -> str:
        return self._store.bug(self._run.bug_id).text

    def _ask(self, step: str, question: dict) -> str:
        """Ask a model once. A reply that is already stored is used again."""
        earlier = self._store.requests(self._run.id)
        for request in earlier:
            if request.step == step and request.reply is not None:
                return request.reply
        for left in reversed(range(self._limits.tries)):
            self._check_time()
            if len(self._store.requests(self._run.id)) >= self._limits.requests:
                raise _Stop("the requests for this bug are used up")
            text = self._write(step, question)  # a second try can ask differently
            number = self._store.add_request(self._run, step, text)
            try:
                reply = self._ask_model(step, text)
                if not isinstance(reply, str):
                    raise AskError("the reply is not text")
            except AskError as error:
                if not left:
                    if error.wait:  # a limit says nothing about the bug
                        until = datetime.now(UTC) + timedelta(seconds=error.wait)
                        raise Paused(str(error), until) from error
                    raise _Stop(f"the model does not reply: {error}") from error
                time.sleep(max(self._limits.wait, error.wait))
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


def read_fix(files: Mapping[str, bytes], item: object) -> Fix:
    """A fix from its changed parts, as a model hands them in."""
    return build(files, Changes.model_validate(item))


def read_proposals[R: Record](
    reply: str, key: str, make: Callable[[object], R], most: int
) -> tuple[list[R], list[list[str]]]:
    """The usable proposals in a reply, and what is wrong with the others."""
    if len(reply) > REPLY:
        return [], [["", "the reply was too long"]]
    try:
        found = _find(reply, key)[key]
        if not isinstance(found, list):
            raise TypeError("not a list")
    except (ValueError, TypeError, LookupError, RecursionError) as error:
        return [], [["", f"the reply could not be read: {error}"[:500]]]
    good, problems = [], []
    for item in found[:most]:
        try:
            good.append(make(item))
        except ValidationError as error:
            first = error.errors(include_url=False, include_input=False)[0]
            where = ".".join(map(str, first["loc"]))
            problems.append(["", f"not usable: {where}: {first['msg']}"[:500]])
        except ChangeError as error:
            problems.append(["", f"not usable: {error}"[:500]])
    if not found:
        problems.append(["", "the reply had no proposals"])
    return good, problems


def _find(reply: str, key: str) -> dict:
    """The JSON object in a reply. Models like to write something around it.

    The last one that proposes something counts, because drafts come first. Line breaks
    inside a text are accepted, although JSON forbids them.
    """
    decoder = json.JSONDecoder(strict=False)
    try:
        return decoder.decode(reply)
    except ValueError as error:
        problem = error
    begins = re.compile(rf'\{{\s*"{key}"\s*:|(?<=```json)\s*\{{|(?<=```)\s*\{{')
    starts = [reply.index("{", found.start()) for found in begins.finditer(reply)]
    empty = None
    for start in reversed(starts[-10:]):
        try:
            found = decoder.raw_decode(reply, start)[0]
        except ValueError as error:
            problem = error
            continue
        if found.get(key):
            return found
        empty = empty or found
    if empty is None:
        raise problem
    return empty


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
        first = re.split(r"\r\n|\r|\n", content)[:2]
        special = [line for line in first if line.lstrip(" \t\f")[:1] == "#"]
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                return f"code: {special} {ast.dump(ast.parse(content))}"
        except (SyntaxError, ValueError, RecursionError, MemoryError):
            pass  # not valid Python
    return f"text: {content}"
