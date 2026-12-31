"""The evidence store: one SQLite file that is only ever added to.

The database itself enforces the rules, so a bug in JANUS cannot record a false claim:
- Nothing can be changed or deleted.
- Evidence must name a run and the bug that the run belongs to.
- An accepted verdict needs the executions that prove it, already stored.
- A run gets a fixed number of requests to a model, and each is counted before it is
  sent.
- A run can end as verified_fixed only with an accepted verdict. The proof is checked
  again at that moment, so evidence that arrived later counts.

Saving the same record twice is safe, so a step can be repeated after a crash.

These rules stop mistakes and hand-typed rows. They cannot stop someone who owns the
file and sets out to change it.
"""

import json
import sqlite3
import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from string import Template

from janus_agents.models import (
    Bug,
    Execution,
    Fix,
    Judgement,
    Outcome,
    Purpose,
    ReproTest,
    Request,
    Run,
    Source,
    Suite,
    Verdict,
    same_file_key,
    sha256,
)

APPLICATION = 0x4A4E5553  # "JNUS", marks the file as ours
VERSION = 2  # raise it with any change to the tables or rules below
REPEATS = 3  # how often each test must fail before the fix, and pass after it
EVIDENCE = ("requests", "replies", "proposals", "executions", "verdicts")
REQUESTS = 20  # the most requests to a model that one run may make

_TABLES = (
    """CREATE TABLE blobs (
        sha TEXT PRIMARY KEY,
        data BLOB NOT NULL
    ) STRICT""",
    """CREATE TABLE bugs (
        id TEXT PRIMARY KEY,
        source TEXT NOT NULL,
        source_ref TEXT NOT NULL,
        text_sha TEXT NOT NULL REFERENCES blobs (sha),
        created_at TEXT NOT NULL
    ) STRICT""",
    """CREATE TABLE runs (
        id TEXT PRIMARY KEY,
        bug_id TEXT NOT NULL REFERENCES bugs (id),
        project TEXT NOT NULL,
        commit_sha TEXT,
        files_sha TEXT NOT NULL,
        created_at TEXT NOT NULL,
        UNIQUE (id, bug_id)
    ) STRICT""",
    # Tests and fixes that were proposed in a run.
    """CREATE TABLE proposals (
        run_id TEXT NOT NULL,
        bug_id TEXT NOT NULL,
        kind TEXT NOT NULL CHECK (kind IN ('test', 'fix')),
        sha TEXT NOT NULL REFERENCES blobs (sha),
        created_at TEXT NOT NULL,
        PRIMARY KEY (run_id, kind, sha),
        FOREIGN KEY (run_id, bug_id) REFERENCES runs (id, bug_id)
    ) STRICT""",
    f"""CREATE TABLE requests (
        run_id TEXT NOT NULL,
        bug_id TEXT NOT NULL,
        number INTEGER NOT NULL,
        step TEXT NOT NULL,
        question_sha TEXT NOT NULL REFERENCES blobs (sha),
        created_at TEXT NOT NULL,
        PRIMARY KEY (run_id, number),
        FOREIGN KEY (run_id, bug_id) REFERENCES runs (id, bug_id),
        CONSTRAINT too_many_requests CHECK (number BETWEEN 1 AND {REQUESTS})
    ) STRICT""",
    """CREATE TABLE replies (
        run_id TEXT NOT NULL,
        number INTEGER NOT NULL,
        reply_sha TEXT NOT NULL REFERENCES blobs (sha),
        created_at TEXT NOT NULL,
        PRIMARY KEY (run_id, number),
        FOREIGN KEY (run_id, number) REFERENCES requests (run_id, number)
    ) STRICT""",
    """CREATE TABLE work (
        run_id TEXT NOT NULL REFERENCES runs (id),
        number INTEGER NOT NULL,
        seconds REAL NOT NULL CHECK (seconds >= 0),
        created_at TEXT NOT NULL,
        PRIMARY KEY (run_id, number)
    ) STRICT""",
    """CREATE TABLE executions (
        number INTEGER PRIMARY KEY,
        id TEXT NOT NULL UNIQUE,
        run_id TEXT NOT NULL,
        bug_id TEXT NOT NULL,
        purpose TEXT NOT NULL,
        judgement TEXT NOT NULL,
        test_kind TEXT AS (iif(test_sha IS NULL, NULL, 'test')) STORED,
        test_sha TEXT,
        fix_kind TEXT AS (iif(fix_sha IS NULL, NULL, 'fix')) STORED,
        fix_sha TEXT,
        command TEXT NOT NULL,
        image TEXT NOT NULL,
        runtime TEXT NOT NULL,
        exit_code INTEGER,
        stopped_for TEXT,
        results TEXT NOT NULL,
        stdout_sha TEXT NOT NULL REFERENCES blobs (sha),
        stderr_sha TEXT NOT NULL REFERENCES blobs (sha),
        created_at TEXT NOT NULL,
        FOREIGN KEY (run_id, bug_id) REFERENCES runs (id, bug_id),
        FOREIGN KEY (run_id, test_kind, test_sha)
            REFERENCES proposals (run_id, kind, sha),
        FOREIGN KEY (run_id, fix_kind, fix_sha)
            REFERENCES proposals (run_id, kind, sha),
        CONSTRAINT known_purpose CHECK (purpose IN
            ('repro_before', 'repro_after', 'suite_before', 'suite_after')),
        CONSTRAINT test_named CHECK (
            (purpose IN ('repro_before', 'repro_after')) = (test_sha IS NOT NULL)),
        CONSTRAINT fix_named CHECK (
            (purpose IN ('repro_after', 'suite_after')) = (fix_sha IS NOT NULL)),
        CONSTRAINT ended_or_stopped CHECK (
            (exit_code IS NULL) = (stopped_for IS NOT NULL)),
        CONSTRAINT judgement_fits CHECK (CASE judgement
            WHEN 'no_result' THEN 1
            WHEN 'passes' THEN exit_code IS 0
            WHEN 'fails_as_expected' THEN exit_code > 0 AND test_sha IS NOT NULL
            WHEN 'fails_otherwise' THEN exit_code > 0
            WHEN 'no_tests' THEN exit_code > 0 AND test_sha IS NULL
            ELSE 0 END IS 1)
    ) STRICT""",
    """CREATE TABLE verdicts (
        run_id TEXT NOT NULL,
        bug_id TEXT NOT NULL,
        fix_kind TEXT AS ('fix') STORED,
        fix_sha TEXT NOT NULL,
        accepted INTEGER NOT NULL CHECK (accepted IN (0, 1)),
        reason TEXT NOT NULL,
        test_shas TEXT NOT NULL,
        suite TEXT NOT NULL,
        created_at TEXT NOT NULL,
        PRIMARY KEY (run_id, fix_sha),
        FOREIGN KEY (run_id, bug_id) REFERENCES runs (id, bug_id),
        FOREIGN KEY (run_id, fix_kind, fix_sha)
            REFERENCES proposals (run_id, kind, sha)
    ) STRICT""",
    """CREATE TABLE outcomes (
        run_id TEXT PRIMARY KEY,
        bug_id TEXT NOT NULL,
        outcome TEXT NOT NULL,
        fix_sha TEXT,
        reason TEXT NOT NULL,
        created_at TEXT NOT NULL,
        FOREIGN KEY (run_id, bug_id) REFERENCES runs (id, bug_id),
        CONSTRAINT known_outcome CHECK (
            outcome IN ('verified_fixed', 'unproven', 'escalated')),
        CONSTRAINT fix_only_when_fixed CHECK (
            (outcome = 'verified_fixed') = (fix_sha IS NOT NULL))
    ) STRICT""",
)

# When a rule is true, the proof is refused with its message. The first match counts.
# $run, $fix, $tests and $suite are filled in from the verdict. "Here" means in this run
# and on either the original code or this fix. Being stopped on the original code says
# nothing, so "useful" leaves that out. On the fixed code, it may be the fix that hangs.
_HERE = "e.run_id = $run AND (e.fix_sha IS NULL OR e.fix_sha = $fix)"
_USEFUL = f"{_HERE} AND (e.fix_sha IS NOT NULL OR e.judgement <> 'no_result')"
_SHOWS_BUG = "e.purpose = 'repro_before' AND e.judgement = 'fails_as_expected'"
_SHOWED_BUG = """e.test_sha IN (SELECT o.test_sha FROM executions AS o
    WHERE o.run_id = $run AND o.judgement = 'fails_as_expected')"""
_LISTED = "e.test_sha IN (SELECT value FROM json_each($tests))"
_PROOF_RULES = {
    "no proving test": "json_array_length($tests) = 0",
    "the fix changes a test that should prove it": """
        EXISTS (SELECT 1 FROM executions AS e JOIN blobs AS t ON t.sha = e.test_sha
            JOIN blobs AS f ON f.sha = $fix
            WHERE e.run_id = $run AND e.judgement = 'fails_as_expected'
            AND janus_touches(f.data, t.data))""",
    "a test did not fail often enough on the original code": f"""
        EXISTS (SELECT 1 FROM json_each($tests) AS t WHERE {REPEATS} > (
            SELECT count(*) FROM executions AS e
            WHERE e.run_id = $run AND e.purpose = 'repro_before'
            AND e.test_sha = t.value AND e.judgement = 'fails_as_expected'))""",
    "a test did not pass often enough on the fixed code": f"""
        EXISTS (SELECT 1 FROM json_each($tests) AS t WHERE {REPEATS} > (
            SELECT count(*) FROM executions AS e
            WHERE e.run_id = $run AND e.purpose = 'repro_after'
            AND e.test_sha = t.value AND e.fix_sha = $fix
            AND e.judgement = 'passes'))""",
    "a test gave mixed results": f"""
        EXISTS (SELECT 1 FROM executions AS e WHERE {_USEFUL} AND {_LISTED} AND (
            (e.purpose = 'repro_before' AND e.judgement <> 'fails_as_expected')
            OR (e.purpose = 'repro_after' AND e.judgement <> 'passes')))""",
    "a test still shows the bug on the fixed code": f"""
        EXISTS (SELECT 1 FROM executions AS e WHERE {_HERE}
            AND e.purpose = 'repro_after' AND e.judgement = 'fails_as_expected')""",
    "a test that proves the bug was left out": f"""
        EXISTS (SELECT 1 FROM executions AS e WHERE {_HERE} AND NOT {_LISTED}
            AND {_SHOWS_BUG}
            AND NOT EXISTS (SELECT 1 FROM executions AS o
                WHERE o.run_id = $run AND o.test_sha = e.test_sha
                AND o.purpose = 'repro_before'
                AND o.judgement IN ('passes', 'fails_otherwise')))""",
    # Even a test that only sometimes showed the bug must pass every time now.
    "a test that showed the bug is not reliable on the fixed code": f"""
        EXISTS (SELECT 1 FROM executions AS e WHERE {_HERE} AND {_SHOWS_BUG} AND (
            SELECT count(*) < {REPEATS} OR sum(a.judgement <> 'passes') > 0
            FROM executions AS a WHERE a.run_id = $run AND a.fix_sha = $fix
            AND a.test_sha = e.test_sha))""",
    "a test ran with a different command after the fix": f"""
        EXISTS (SELECT 1 FROM executions AS e WHERE {_USEFUL} AND {_SHOWED_BUG}
            GROUP BY e.test_sha HAVING count(DISTINCT e.command) > 1)""",
    "the project's own tests were not compared": f"""
        $suite NOT IN ('no_new_failures', 'no_test_suite')
        OR 2 > (SELECT count(DISTINCT e.purpose) FROM executions AS e WHERE {_HERE}
            AND (e.purpose = 'suite_after' OR (e.purpose = 'suite_before'
                AND e.judgement <> 'no_result')))""",
    "the project's own tests gave no result": f"""
        EXISTS (SELECT 1 FROM executions AS e WHERE {_HERE}
            AND ((e.purpose = 'suite_after' AND e.judgement = 'no_result')
                OR (e.purpose IN ('suite_before', 'suite_after')
                    AND e.judgement IN ('passes', 'fails_otherwise')
                    AND e.results = '{{}}')))""",
    "the verdict is wrong about whether the project has tests": f"""
        EXISTS (SELECT 1 FROM executions AS e WHERE {_HERE}
            AND e.purpose IN ('suite_before', 'suite_after')
            AND e.judgement <> 'no_result'
            AND (e.judgement = 'no_tests') <> ($suite = 'no_test_suite'))""",
    "one of the project's own tests is now missing or failing": f"""
        EXISTS (SELECT 1 FROM executions AS e JOIN executions AS a
            WHERE {_HERE} AND e.purpose = 'suite_before'
            AND e.judgement <> 'no_result'
            AND a.run_id = $run AND a.purpose = 'suite_after' AND a.fix_sha = $fix
            AND janus_regressed(e.results, a.results))""",
    # For example a broken test file, which leaves every test that did run passing.
    "the project's own tests fail now in a way they did not before": f"""
        EXISTS (SELECT 1 FROM executions AS a WHERE a.run_id = $run
            AND a.fix_sha = $fix AND a.purpose = 'suite_after'
            AND a.judgement = 'fails_otherwise' AND (
                EXISTS (SELECT 1 FROM executions AS e WHERE {_HERE}
                    AND e.purpose = 'suite_before' AND e.judgement = 'passes')
                OR NOT EXISTS (SELECT 1 FROM executions AS e WHERE {_HERE}
                    AND e.purpose = 'suite_before'
                    AND e.judgement = 'fails_otherwise' AND e.exit_code = a.exit_code
                    AND (janus_explained(a.results)
                        OR NOT janus_explained(e.results)))))""",
    "the project's own tests ran with a different command after the fix": f"""
        1 < (SELECT count(DISTINCT e.command) FROM executions AS e WHERE {_USEFUL}
            AND e.purpose IN ('suite_before', 'suite_after'))""",
    "the runs used different images or runtimes": f"""
        1 < (SELECT count(*) FROM (SELECT DISTINCT e.image, e.runtime
            FROM executions AS e WHERE {_USEFUL}
            AND (e.test_sha IS NULL OR {_SHOWED_BUG})))""",
}


def _touches(fix: bytes, test: bytes) -> bool:
    """True when the fix changes the test's file, or a file or folder in its place."""
    test_key = same_file_key(json.loads(test)["path"])
    keys = [same_file_key(path) for path in json.loads(fix)["files"]]
    return any(
        f"{test_key}/".startswith(f"{key}/") or key.startswith(f"{test_key}/")
        for key in keys
    )


def _regressed(before: str, after: str) -> bool:
    """True when a test is missing now, or fails now and did not fail before."""
    old, new = json.loads(before), json.loads(after)
    return any(name not in new for name in old) or any(
        not passed and old.get(name, True) for name, passed in new.items()
    )


def _explained(results: str) -> bool:
    """True when a listed test failed, which explains why the whole suite failed."""
    return not all(json.loads(results).values())


def _proof(**names: str) -> str:
    cases = (
        "WHEN ({}) THEN raise(ABORT, 'not proven: {}')".format(
            Template(rule).substitute(names), message.replace("'", "''")
        )
        for message, rule in _PROOF_RULES.items()
    )
    # One CASE, because SQLite does not promise an order between several triggers.
    return f"SELECT CASE {' '.join(cases)} END"


def _triggers() -> Iterator[str]:
    for table in ("blobs", "bugs", "runs", "work", *EVIDENCE, "outcomes"):
        for action in ("UPDATE", "DELETE"):
            yield f"""CREATE TRIGGER {table}_no_{action} BEFORE {action} ON {table}
                BEGIN SELECT raise(ABORT, 'evidence cannot be changed'); END"""
        # Only JANUS has janus_sha256, so other tools cannot add rows by accident.
        known = "janus_sha256(x'') IS NOT NULL"
        check = "janus_sha256(NEW.data) = NEW.sha" if table == "blobs" else known
        yield f"""CREATE TRIGGER {table}_insert BEFORE INSERT ON {table}
            WHEN NOT ({check})
            BEGIN SELECT raise(ABORT, 'the fingerprint does not match'); END"""
    for table in ("work", *EVIDENCE):
        yield f"""CREATE TRIGGER {table}_after_end BEFORE INSERT ON {table}
            WHEN EXISTS (SELECT 1 FROM outcomes WHERE run_id = NEW.run_id)
            BEGIN SELECT raise(ABORT, 'the run has already ended'); END"""
    new = {"run": "NEW.run_id", "fix": "NEW.fix_sha"}
    yield f"""CREATE TRIGGER verdicts_proof BEFORE INSERT ON verdicts
        WHEN NEW.accepted = 1
        BEGIN {_proof(**new, tests="NEW.test_shas", suite="NEW.suite")}; END"""
    verdict = "FROM verdicts WHERE run_id = NEW.run_id AND fix_sha = NEW.fix_sha"
    stored = {
        "tests": f"(SELECT test_shas {verdict})",
        "suite": f"(SELECT suite {verdict})",
    }
    yield f"""CREATE TRIGGER outcomes_proof BEFORE INSERT ON outcomes
        WHEN NEW.outcome = 'verified_fixed'
        BEGIN
            SELECT raise(ABORT, 'not proven: no accepted verdict')
                WHERE NOT EXISTS (SELECT 1 {verdict} AND accepted = 1);
            {_proof(**new, **stored)};
        END"""


class EvidenceError(RuntimeError):
    """The store refused a record, or what it holds is damaged."""


class NotProven(EvidenceError):
    """The stored executions do not prove what the record claims."""


def new_id() -> str:
    return uuid.uuid4().hex


def _schema(db: sqlite3.Connection) -> list[tuple]:
    # SQLite adds its own sqlite_ tables, for example when a viewer runs ANALYZE.
    return db.execute(
        "SELECT type, name, sql FROM sqlite_schema "
        "WHERE name NOT GLOB 'sqlite_*' ORDER BY type, name"
    ).fetchall()


def _build(db: sqlite3.Connection) -> None:
    for statement in (*_TABLES, *_triggers()):
        db.execute(statement)
    db.execute(f"PRAGMA application_id = {APPLICATION}")
    db.execute(f"PRAGMA user_version = {VERSION}")


class Store:
    """Use as a context manager, or call close(). May be shared between threads."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path).absolute()
        self._lock = threading.RLock()
        try:
            self._db = sqlite3.connect(
                path, isolation_level=None, timeout=30, check_same_thread=False
            )
        except sqlite3.Error as error:
            raise EvidenceError(f"Cannot open {path}: {error}") from error
        try:
            for name, count, function in (
                ("janus_sha256", 1, sha256),
                ("janus_touches", 2, _touches),
                ("janus_regressed", 2, _regressed),
                ("janus_explained", 1, _explained),
            ):
                self._db.create_function(name, count, function, deterministic=True)
            with self._write():
                self._check_or_create()
            with self._guard():
                self._db.execute("PRAGMA foreign_keys = ON")
                # Without this, INSERT OR REPLACE could delete rows unseen.
                self._db.execute("PRAGMA recursive_triggers = ON")
                self._db.execute("PRAGMA synchronous = FULL")
                self._db.execute("PRAGMA journal_mode = WAL")
        except BaseException:
            self._db.close()
            raise

    def _check_or_create(self) -> None:
        found = _schema(self._db)
        if not found:
            _build(self._db)
            return
        marks = [
            self._db.execute(f"PRAGMA {name}").fetchone()[0]
            for name in ("application_id", "user_version")
        ]
        fresh = sqlite3.connect(":memory:", isolation_level=None)
        try:
            _build(fresh)
            if marks != [APPLICATION, VERSION] or found != _schema(fresh):
                raise EvidenceError(f"This is not a version {VERSION} evidence store")
        finally:
            fresh.close()

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    @contextmanager
    def _guard(self) -> Iterator[None]:
        """One thread at a time, and one kind of error."""
        with self._lock:
            try:
                yield
            except (sqlite3.Error, ValueError, TypeError, OverflowError) as error:
                if str(error).startswith("not proven: "):
                    raise NotProven(str(error)) from error
                raise EvidenceError(str(error)) from error

    @contextmanager
    def _write(self) -> Iterator[None]:
        """Everything inside is saved together or not at all."""
        with self._guard():
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield
                self._db.execute("COMMIT")
            except BaseException:
                if self._db.in_transaction:
                    self._db.execute("ROLLBACK")
                raise

    def _one(self, sql: str, *values: object) -> tuple | None:
        with self._guard():
            return self._db.execute(sql, values).fetchone()

    def _add(self, table: str, key: tuple[str, ...], **values: object) -> None:
        """Insert a row. An identical row is fine, a different one is refused."""
        where = " AND ".join(f"{name} = ?" for name in key)
        known = self._one(
            f"SELECT {', '.join(values)} FROM {table} WHERE {where}",
            *(values[name] for name in key),
        )
        if known is not None:
            if known != tuple(values.values()):
                raise EvidenceError(f"Already recorded differently in {table}")
            return
        values["created_at"] = datetime.now(UTC).isoformat()
        names, marks = ", ".join(values), ", ".join("?" * len(values))
        self._db.execute(
            f"INSERT INTO {table} ({names}) VALUES ({marks})", tuple(values.values())
        )

    def _put(self, data: bytes) -> str:
        sha = sha256(data)
        if self._one("SELECT 1 FROM blobs WHERE sha = ?", sha):
            self._get(sha)  # never build on a damaged copy
        else:
            self._db.execute("INSERT INTO blobs (sha, data) VALUES (?, ?)", (sha, data))
        return sha

    def _get(self, sha: str) -> bytes:
        row = self._one("SELECT data FROM blobs WHERE sha = ?", sha)
        if row is None or sha256(row[0]) != sha:
            raise EvidenceError(f"Stored data is missing or damaged: {sha}")
        return row[0]

    # Writing

    def add_bug(self, bug: Bug) -> None:
        with self._write():
            self._add(
                "bugs",
                ("id",),
                id=bug.id,
                source=bug.source.value,
                source_ref=bug.source_ref,
                text_sha=self._put(bug.text.encode()),
            )

    def add_run(self, run: Run) -> None:
        with self._write():
            self._add(
                "runs",
                ("id",),
                id=run.id,
                bug_id=run.bug_id,
                project=run.project,
                commit_sha=run.commit,
                files_sha=run.files_sha,
            )

    def add_request(self, run: Run, step: str, question: str) -> int:
        """Count a request before it is sent. Return its number."""
        with self._write():
            number = self._next("requests", run)
            self._add(
                "requests",
                ("run_id", "number"),
                run_id=run.id,
                bug_id=run.bug_id,
                number=number,
                step=step,
                question_sha=self._put(question.encode()),
            )
        return number

    def add_reply(self, run: Run, number: int, reply: str) -> None:
        with self._write():
            self._add(
                "replies",
                ("run_id", "number"),
                run_id=run.id,
                number=number,
                reply_sha=self._put(reply.encode()),
            )

    def _next(self, table: str, run: Run) -> int:
        return self._one(
            f"SELECT coalesce(max(number), 0) + 1 FROM {table} WHERE run_id = ?", run.id
        )[0]

    def add_work(self, run: Run, seconds: float) -> None:
        """Time in which JANUS worked on the run since this was last called."""
        with self._write():
            self._add(
                "work",
                ("run_id", "number"),
                run_id=run.id,
                number=self._next("work", run),
                seconds=float(seconds),
            )

    def add_test(self, run: Run, test: ReproTest) -> str:
        """Return the test's fingerprint."""
        if not isinstance(test, ReproTest):
            raise EvidenceError(f"Not a test: {type(test).__name__}")
        return self._propose(run, "test", test.to_bytes())

    def add_fix(self, run: Run, fix: Fix) -> str:
        """Return the fix's fingerprint."""
        if not isinstance(fix, Fix):
            raise EvidenceError(f"Not a fix: {type(fix).__name__}")
        return self._propose(run, "fix", fix.to_bytes())

    def _propose(self, run: Run, kind: str, data: bytes) -> str:
        with self._write():
            sha = self._put(data)
            self._add(
                "proposals",
                ("run_id", "kind", "sha"),
                run_id=run.id,
                bug_id=run.bug_id,
                kind=kind,
                sha=sha,
            )
        return sha

    def add_execution(self, execution: Execution) -> None:
        with self._write():
            self._add(
                "executions",
                ("id",),
                id=execution.id,
                run_id=execution.run_id,
                bug_id=execution.bug_id,
                purpose=execution.purpose.value,
                judgement=execution.judgement.value,
                test_sha=execution.test_sha,
                fix_sha=execution.fix_sha,
                command=json.dumps(execution.command),
                image=execution.image,
                runtime=execution.runtime,
                exit_code=execution.exit_code,
                stopped_for=execution.stopped_for,
                results=json.dumps(execution.results, sort_keys=True),
                stdout_sha=self._put(execution.stdout),
                stderr_sha=self._put(execution.stderr),
            )

    def add_verdict(self, verdict: Verdict) -> None:
        """For the gate only. The database checks the proof again.

        A fix gets one verdict per run. A refused fix is not tried again, so trouble in
        the sandbox must not be recorded as a refusal.
        """
        with self._write():
            self._add(
                "verdicts",
                ("run_id", "fix_sha"),
                run_id=verdict.run_id,
                bug_id=verdict.bug_id,
                fix_sha=verdict.fix_sha,
                accepted=int(verdict.accepted),
                reason=verdict.reason,
                test_shas=json.dumps(sorted(verdict.test_shas)),
                suite=verdict.suite.value,
            )

    def end_run(
        self, run: Run, outcome: Outcome, reason: str, fix_sha: str | None = None
    ) -> None:
        """Repeat with the same reason, word for word, or it is refused."""
        with self._write():
            outcome = Outcome(outcome)
            if outcome is Outcome.VERIFIED_FIXED:
                self._check_undamaged(run)
            self._add(
                "outcomes",
                ("run_id",),
                run_id=run.id,
                bug_id=run.bug_id,
                outcome=outcome.value,
                fix_sha=fix_sha,
                reason=reason,
            )

    def _check_undamaged(self, run: Run) -> None:
        rows = self._db.execute(
            """SELECT stdout_sha FROM executions WHERE run_id = :run
            UNION SELECT stderr_sha FROM executions WHERE run_id = :run
            UNION SELECT sha FROM proposals WHERE run_id = :run
            UNION SELECT question_sha FROM requests WHERE run_id = :run
            UNION SELECT reply_sha FROM replies WHERE run_id = :run
            UNION SELECT text_sha FROM bugs WHERE id = :bug""",
            {"run": run.id, "bug": run.bug_id},
        ).fetchall()
        for (sha,) in rows:
            self._get(sha)

    # Reading

    def bug(self, bug_id: str) -> Bug:
        row = self._one(
            "SELECT source, source_ref, text_sha FROM bugs WHERE id = ?", bug_id
        )
        if row is None:
            raise EvidenceError(f"No bug {bug_id}")
        with self._guard():
            return Bug(
                id=bug_id,
                source=Source(row[0]),
                source_ref=row[1],
                text=self._get(row[2]).decode(),
            )

    def test(self, sha: str) -> ReproTest:
        with self._guard():
            return ReproTest.model_validate_json(self._get(sha))

    def fix(self, sha: str) -> Fix:
        with self._guard():
            return Fix.model_validate_json(self._get(sha))

    def proposals(self, run_id: str, kind: str) -> list[str]:
        """Fingerprints of the tests or fixes of a run, oldest first."""
        sql = "SELECT sha FROM proposals WHERE (run_id, kind) = (?, ?) ORDER BY rowid"
        with self._guard():
            return [sha for (sha,) in self._db.execute(sql, (run_id, kind))]

    def end(self, run_id: str) -> tuple[str, str | None]:
        """Why the run ended, and the fix that ended it, if any."""
        sql = "SELECT reason, fix_sha FROM outcomes WHERE run_id = ?"
        if (row := self._one(sql, run_id)) is None:
            raise EvidenceError(f"The run {run_id} has not ended")
        return row

    def worked(self, run_id: str) -> float:
        """Seconds in which JANUS worked on the run, all starts together."""
        sql = "SELECT coalesce(sum(seconds), 0.0) FROM work WHERE run_id = ?"
        return self._one(sql, run_id)[0]

    def size(self, run_id: str) -> int:
        """How many pieces of evidence the run has. It only ever grows."""
        parts = (f"(SELECT count(*) FROM {t} WHERE run_id = :run)" for t in EVIDENCE)
        with self._guard():
            sql = f"SELECT {' + '.join(parts)}"
            return self._db.execute(sql, {"run": run_id}).fetchone()[0]

    def requests(self, run_id: str) -> list[Request]:
        """Oldest first."""
        with self._guard():
            rows = self._db.execute(
                """SELECT number, step, question_sha, reply_sha
                FROM requests LEFT JOIN replies USING (run_id, number)
                WHERE run_id = ? ORDER BY number""",
                (run_id,),
            ).fetchall()
            return [
                Request(
                    number=number,
                    step=step,
                    question=self._get(question).decode(),
                    reply=None if reply is None else self._get(reply).decode(),
                )
                for number, step, question, reply in rows
            ]

    def _rows(self, table: str, names: str, order: str, run_id: str) -> list[dict]:
        with self._guard():
            rows = self._db.execute(
                f"SELECT {names.replace(' ', ', ')} FROM {table} "
                f"WHERE run_id = ? ORDER BY {order}",
                (run_id,),
            ).fetchall()
        return [dict(zip(names.split(), row, strict=True)) for row in rows]

    def executions(self, run_id: str) -> list[Execution]:
        """Oldest first. Raw output is checked against its fingerprint."""
        names = (
            "id run_id bug_id purpose judgement test_sha fix_sha command image runtime "
            "exit_code stopped_for results stdout_sha stderr_sha"
        )
        rows = self._rows("executions", names, "number", run_id)
        with self._guard():
            for row in rows:
                row["purpose"] = Purpose(row["purpose"])
                row["judgement"] = Judgement(row["judgement"])
                row["command"] = tuple(json.loads(row["command"]))
                row["results"] = json.loads(row["results"])
                row["stdout"] = self._get(row.pop("stdout_sha"))
                row["stderr"] = self._get(row.pop("stderr_sha"))
            return [Execution(**row) for row in rows]

    def verdicts(self, run_id: str) -> list[Verdict]:
        """Oldest first."""
        names = "run_id bug_id fix_sha accepted reason test_shas suite"
        rows = self._rows("verdicts", names, "rowid", run_id)
        with self._guard():
            for row in rows:
                row["accepted"] = bool(row["accepted"])
                row["test_shas"] = tuple(json.loads(row["test_shas"]))
                row["suite"] = Suite(row["suite"])
            return [Verdict(**row) for row in rows]

    def outcome(self, run_id: str) -> Outcome | None:
        """None means the run is incomplete: still going, or cut off."""
        if self._one("SELECT 1 FROM runs WHERE id = ?", run_id) is None:
            raise EvidenceError(f"No run {run_id}")
        row = self._one("SELECT outcome FROM outcomes WHERE run_id = ?", run_id)
        return Outcome(row[0]) if row else None
