"""Puts the changed parts that a model hands in into the original files (D-017).

A model often sees only pieces of a file, so it does not hand in a whole one. It quotes
the old text and gives the new text. The old text must be in the original file exactly
once. Nothing is guessed: if it does not fit, the fix is refused, with a reason that
helps the model to do better.

Everything outside the changed parts stays as it is, byte for byte. A model writes LF,
so new text gets the line ends that the file uses.
"""

from bisect import bisect_left
from collections.abc import Mapping
from typing import Annotated

from pydantic import Field

from janus_agents.context import NOT_SHOWN
from janus_agents.models import Fix, ProjectPath, Record, Str

MOST = 50  # changes in one fix


class ChangeError(ValueError):
    """The changes do not fit the original files."""


class Change(Record):
    """One changed part. With an empty old text, it is a whole file."""

    path: ProjectPath
    old: Str
    new: Str | None  # None deletes the file


class Changes(Record):
    """One fix, as a model hands it in."""

    changes: Annotated[list[Change], Field(min_length=1, max_length=MOST)]


def build(files: Mapping[str, bytes], proposal: Changes) -> Fix:
    """The complete new files. The order of the changes makes no difference."""
    by_path: dict[str, list[Change]] = {}
    for change in proposal.changes:
        by_path.setdefault(change.path, []).append(change)
    return Fix(
        files={path: _file(path, files.get(path), by_path[path]) for path in by_path}
    )


def _file(path: str, data: bytes | None, changes: list[Change]) -> str | None:
    whole = [change for change in changes if not change.old]
    if whole:
        if len(changes) > 1:
            raise ChangeError(f"{path}: a new or deleted file allows only one change")
        [change] = whole
        if change.new is not None and data:
            raise ChangeError(
                f"{path}: this file exists, so quote the old text that you replace"
            )
        return change.new
    if data is None:
        raise ChangeError(f"{path}: there is no such file")
    try:
        text = data.decode()
    except UnicodeDecodeError:
        raise ChangeError(f"{path}: this file is not UTF-8, so it stays") from None
    return _replace(path, text, changes)


def _replace(path: str, original: str, changes: list[Change]) -> str:
    text = original.replace("\r\n", "\n")
    # Where a line of the text ended with CRLF, the original is one letter longer.
    longer, at = [], -1
    while (at := original.find("\r\n", at + 1)) >= 0:
        longer.append(at - len(longer))
    uses_crlf = len(longer) * 2 > text.count("\n")

    parts = []
    for change in changes:
        if change.new is None:
            raise ChangeError(f"{path}: to delete the file, leave the old text empty")
        old, new = change.old.replace("\r\n", "\n"), change.new.replace("\r\n", "\n")
        if NOT_SHOWN.search(new) and not NOT_SHOWN.search(old):
            raise ChangeError(f"{path}: the new text has a note about lines not shown")
        start = text.find(old)
        if start < 0:
            raise ChangeError(f"{path}: {_why_not_found(text, old)}")
        if text.find(old, start + 1) >= 0:
            raise ChangeError(
                f"{path}: the old text is there more than once, so quote more lines "
                f"around it: {_begin(old)}"
            )
        end = start + len(old)
        parts.append(
            (
                start + bisect_left(longer, start),
                end + bisect_left(longer, end),
                new.replace("\n", "\r\n") if uses_crlf else new,
            )
        )
    parts.sort(key=lambda part: part[:2])
    result, before = [], 0
    for start, end, new in parts:
        if start < before:
            raise ChangeError(f"{path}: two changes overlap, so make them one")
        result += [original[before:start], new]
        before = end
    return "".join([*result, original[before:]])


def _why_not_found(text: str, old: str) -> str:
    if NOT_SHOWN.search(old):
        return "the old text has a note about lines not shown, which is not in the file"
    if "".join(old.split()) in "".join(text.split()):
        return f"the old text is there only with other spacing: {_begin(old)}"
    return f"the old text is not in the file: {_begin(old)}"


def _begin(text: str) -> str:
    return repr(text.strip()[:200])
