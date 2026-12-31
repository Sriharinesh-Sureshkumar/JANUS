"""Strict records that move between the parts of JANUS.

Unknown fields and wrong types are refused, so a model's reply cannot add a field such
as "status" and have it believed.
"""

import hashlib
import json
import re
import unicodedata
from enum import StrEnum
from typing import Annotated, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator


class Source(StrEnum):
    """Where a report came from. Set by the code that received it, never by a model."""

    MANUAL = "manual"
    SCAN = "scan"
    GITHUB = "github"
    SLACK = "slack"
    EMAIL = "email"


class Purpose(StrEnum):
    REPRO_BEFORE = "repro_before"  # the new test on the original code
    REPRO_AFTER = "repro_after"  # the same test on the fixed code
    SUITE_BEFORE = "suite_before"  # the project's own tests, original code
    SUITE_AFTER = "suite_after"  # the project's own tests, fixed code


class Judgement(StrEnum):
    """What the gate read from one execution."""

    PASSES = "passes"
    FAILS_AS_EXPECTED = "fails_as_expected"  # because of the bug
    FAILS_OTHERWISE = "fails_otherwise"  # a bad import, a broken setup, another error
    NO_TESTS = "no_tests"  # the command ran, but the project has no tests
    NO_RESULT = "no_result"  # stopped for time, output, memory or a crash


class Suite(StrEnum):
    NO_NEW_FAILURES = "no_new_failures"
    NEW_FAILURES = "new_failures"
    NO_TEST_SUITE = "no_test_suite"  # never reported as passed
    NOT_RUN = "not_run"


class Outcome(StrEnum):
    """How a run ended. A run without an outcome is incomplete."""

    VERIFIED_FIXED = "verified_fixed"
    UNPROVEN = "unproven"
    ESCALATED = "escalated"


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# Names that Windows treats as devices, whatever their extension.
_RESERVED = re.compile(r"(con|prn|aux|nul|conin\$|conout\$|(com|lpt)[0-9¹²³]) *(\.|$)")


def _project_path(path: str) -> str:
    """Accept only a plain path inside the project that means one file on any system."""
    for part in path.split("/"):
        if (
            not part.strip(". ")  # empty, "." or ".."
            or part[-1] in ". "  # Windows drops these
            or part[0] == " "
            or part.lower() == ".git"
            or re.search(r"~[0-9]", part)  # Windows short names, such as GIT~1
            or _RESERVED.match(part.lower())
            or any(ord(c) < 32 or c in '\\:*?"<>|' for c in part)
        ):
            raise ValueError(f"not a safe path inside the project: {path!r}")
    if unicodedata.normalize("NFC", path) != path:
        raise ValueError(f"the path has a second spelling: {path!r}")
    return path


def same_file_key(path: str) -> str:
    """Equal for two names that Windows may treat as one file."""
    return unicodedata.normalize("NFC", path.casefold())


def _storable(text: str) -> str:
    try:
        text.encode()
    except UnicodeEncodeError:
        raise ValueError("the text has characters that cannot be saved") from None
    return text


Str = Annotated[str, AfterValidator(_storable)]
ProjectPath = Annotated[Str, AfterValidator(_project_path)]
Id = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
Sha = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Text = Annotated[Str, Field(min_length=1)]


class Record(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)


class Bug(Record):
    id: Id
    source: Source
    source_ref: Str  # for example an issue link; empty for pasted text
    text: Text  # exactly as received, and untrusted


class Run(Record):
    """One try at one bug, on one exact version of one project."""

    id: Id
    bug_id: Id
    project: Text
    commit: Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")] | None
    files_sha: Sha  # fingerprint of the project files that were used


class Request(Record):
    """One request to a model. Without a reply, it failed or JANUS was cut off."""

    number: int  # counted in the run, starting at 1
    step: Text  # for example "fixes 2"
    question: Text
    reply: str | None  # exactly as received, and untrusted


class ReproTest(Record):
    """A test that should fail because of the bug."""

    path: ProjectPath
    content: Text
    expected: Text  # the error it should fail with

    def to_bytes(self) -> bytes:
        return _stable_json(self.model_dump(mode="json"))


class Fix(Record):
    """Complete new contents for each changed file. None deletes the file."""

    files: Annotated[dict[ProjectPath, Str | None], Field(min_length=1)]

    @model_validator(mode="after")
    def _one_name_for_each_file(self) -> Self:
        keys = {same_file_key(path) for path in self.files}
        if len(keys) != len(self.files):
            raise ValueError("two paths differ only in upper and lower case")
        for key in keys:
            if any(other.startswith(f"{key}/") for other in keys):
                raise ValueError("a path is used as both a file and a folder")
        return self

    def to_bytes(self) -> bytes:
        return _stable_json(self.model_dump(mode="json"))


def _stable_json(value: object) -> bytes:
    """The same value always gives the same bytes, so fingerprints can be compared."""
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode()


class Execution(Record):
    """One command run in the sandbox, with its raw output."""

    id: Id  # made before the command runs, so saving it twice cannot count twice
    run_id: Id
    bug_id: Id
    purpose: Purpose
    judgement: Judgement
    test_sha: Sha | None  # None when the project's own tests ran
    fix_sha: Sha | None  # None on the original code
    command: Annotated[tuple[Str, ...], Field(min_length=1)]
    image: Text
    runtime: Text
    exit_code: Annotated[int, Field(ge=0, le=255)] | None
    stopped_for: Text | None
    # Each of the project's own tests that ran, and whether it passed. Skipped tests are
    # left out, so a test that starts being skipped counts as missing.
    results: dict[Text, bool]
    stdout: bytes
    stderr: bytes

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        is_repro = self.purpose in (Purpose.REPRO_BEFORE, Purpose.REPRO_AFTER)
        is_after = self.purpose in (Purpose.REPRO_AFTER, Purpose.SUITE_AFTER)
        if is_repro != (self.test_sha is not None):
            raise ValueError("a test is needed for repro runs, and only for them")
        if is_after != (self.fix_sha is not None):
            raise ValueError(
                "a fix is needed for runs on fixed code, and only for them"
            )
        if (self.exit_code is None) != (self.stopped_for is not None):
            raise ValueError("a command either has an exit code or was stopped")
        if self.judgement is Judgement.NO_TESTS and is_repro:
            raise ValueError("only the project's own tests can be missing")
        if self.judgement is Judgement.FAILS_AS_EXPECTED and not is_repro:
            raise ValueError("only a new test can fail as expected")
        if self.results and (is_repro or self.judgement is Judgement.NO_TESTS):
            raise ValueError("results are only for the project's own tests")
        passes = self.judgement is Judgement.PASSES
        if passes and not is_repro:
            if not self.results or not all(self.results.values()):
                raise ValueError("a passing suite needs results, all of them passing")
        if self.judgement is Judgement.NO_RESULT:
            return self
        if self.exit_code is None or passes != (self.exit_code == 0):
            raise ValueError("the judgement does not match the exit code")
        return self


class Verdict(Record):
    """What the gate decided about one fix. Only the gate may create one."""

    run_id: Id
    bug_id: Id
    fix_sha: Sha
    accepted: bool
    reason: Text
    test_shas: tuple[Sha, ...]
    suite: Suite

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if len(set(self.test_shas)) != len(self.test_shas):
            raise ValueError("a test is listed twice")
        good = (Suite.NO_NEW_FAILURES, Suite.NO_TEST_SUITE)
        if self.accepted and not (self.test_shas and self.suite in good):
            raise ValueError("accepted without a proving test or a clean suite")
        return self
