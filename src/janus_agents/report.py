"""Writes the report of one run from the evidence store.

Everything in it is read from the evidence. The texts are untrusted, so they stand in
code blocks that they cannot leave.
"""

import json
import re
import unicodedata
from collections.abc import Mapping

from janus_agents.flow import FlowLimits, read_fix, read_proposals
from janus_agents.gate import diff, explain
from janus_agents.models import Judgement, Outcome, Purpose, ReproTest, Run
from janus_agents.store import Store

LONGEST = 20_000  # characters of one text

_HEADLINES = {
    None: "Incomplete: the run has not ended yet",
    Outcome.VERIFIED_FIXED: "Fixed, and checked by the gate",
    Outcome.UNPROVEN: "Unproven: no test shows the bug",
    Outcome.ESCALATED: "Not fixed: a person has to look at it",
}


def write_report(store: Store, run: Run, files: Mapping[str, bytes]) -> str:
    """Markdown. files: the original project."""
    outcome = store.outcome(run.id)
    parts = [f"# {_HEADLINES[outcome]}", f"Run `{run.id}`"]
    final_fix = None
    if outcome is not None:
        reason, final_fix = store.end(run.id)
        parts.append(f"**Reason**\n\n{_block(reason)}")
    parts.append(f"## The report\n\n{_block(store.bug(run.bug_id).text)}")

    executions = store.executions(run.id)
    tests = store.proposals(run.id, "test")
    parts.append(f"## Tests\n\n{len(tests)} tried.")
    for number, sha in enumerate(tests, 1):
        test = store.test(sha)
        before = [
            e
            for e in executions
            if (e.purpose, e.test_sha) == (Purpose.REPRO_BEFORE, sha)
        ]
        # A run that was stopped says nothing. The gate repeats it later.
        clear = [e for e in before if e.judgement is not Judgement.NO_RESULT]
        failed = [e for e in clear if e.judgement is Judgement.FAILS_AS_EXPECTED]
        others = [e for e in before if e not in failed] if not failed else []
        others = others or [e for e in clear if e not in failed]
        if not before:
            result = "It was not run: the gate refused it, or the run ended before."
        elif failed:
            result = f"It showed the bug in {len(failed)} of {len(clear)} runs."
        else:
            result = "It does not show the bug."
        parts.append(f"### Test {number}\n\n{result}")
        if others:
            parts.append(_block(explain(others[0], test)))
        parts.append(_block(f"# {test.path}\n{test.content}", "python"))

    verdicts = {verdict.fix_sha: verdict for verdict in store.verdicts(run.id)}
    fixes = store.proposals(run.id, "fix")
    parts.append(f"## Fixes\n\n{len(fixes)} tried.")
    for number, sha in enumerate(fixes, 1):
        verdict = verdicts.get(sha)
        if verdict is None:
            result = "Not checked."
        elif verdict.accepted:
            result = f"Accepted. The project's own tests: {verdict.suite.value}."
        else:
            result = "Refused."
        chosen = " (this one ended the run)" if sha == final_fix else ""
        parts.append(f"### Fix {number}{chosen}\n\n{result}")
        if verdict:
            parts.append(_block(verdict.reason))
        parts.append(_block(diff(files, store.fix(sha)), "diff"))

    if unusable := _unusable(store, run, files):
        parts.append(f"## Proposals that could not be used\n\n{len(unusable)} in all.")
        parts.append(_block("\n".join(unusable)))

    requests = store.requests(run.id)
    lines = [f"## Requests to models\n\n{len(requests)} made.\n"]
    for request in requests:
        try:
            model = json.loads(request.question)["model"]
        except (ValueError, LookupError, TypeError):
            model = "unknown"
        answer = "no reply" if request.reply is None else "answered"
        lines.append(f"{request.number}. `{request.step}` to `{model}`: {answer}")
    parts.append("\n".join(lines))
    parts.append(f"Working time: {store.worked(run.id) / 60:.1f} minutes")
    return "\n\n".join(parts) + "\n"


def _unusable(store: Store, run: Run, files: Mapping[str, bytes]) -> list[str]:
    """What the replies proposed that could not even be read as a test or fix."""
    limits, found = FlowLimits(), []
    kinds = {
        "tests": (ReproTest.model_validate, limits.tests),
        "fixes": (lambda item: read_fix(files, item), limits.fixes),
    }
    for request in store.requests(run.id):
        kind = request.step.split()[0]
        if request.reply is not None and kind in kinds:
            make, most = kinds[kind]
            _, problems = read_proposals(request.reply, kind, make, most)
            found += [f"{request.step}: {why}" for _, why in problems]
    return found


def _is_harmless(letter: str) -> bool:
    is_space = unicodedata.category(letter) == "Zs"  # such as the wide Japanese one
    return letter.isprintable() or is_space or letter in "\n\t"


def _block(text: str, language: str = "text") -> str:
    """A code block with a fence that is longer than any inside the text."""
    if len(text) > LONGEST:
        text = f"{text[:LONGEST]}\n[... cut ...]"
    text = text.replace("\r\n", "\n")
    text = "".join(c if _is_harmless(c) else "\ufffd" for c in text)
    longest = max(map(len, re.findall("`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}{language}\n{text}\n{fence}"
