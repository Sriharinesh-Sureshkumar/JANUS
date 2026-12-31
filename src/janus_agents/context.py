"""Picks the code a model gets to see for one bug, without asking a model.

It compares the words of the report with the words of each file. Files named in the
report come first, then files that share rare words with it. A file that is used by a
good match counts a little too, because the cause is often one step away from the
place where people notice a bug.

This is a guess, and the right file can be missed. Everything that matched but is not
shown is listed. Report and code are untrusted: they are only compared, never followed.

The text shown is for reading. Line ends are unified and large files are cut, so it must
never be written back as the new contents of a file.
"""

import math
import re
from bisect import bisect_right
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from janus_agents.gate import is_test_file

SIZE = 60_000  # characters of code for one question, about 15,000 tokens
LARGEST_FILE = 2_000_000  # bytes. Larger ones are data or generated code
REPORT = 50_000  # characters of the report that are compared
PIECE = 80  # lines at most in one piece of a large file
NOTE = 60  # characters kept free for a note about lines left out
SAME_NAME = 5  # a place says nothing if it fits more files than this
FOLDERS = 8  # parts at the end of a path that are compared

_WORD = re.compile(r"[^\W\d_]+")  # no numbers: most are line numbers and dates
_HUMP = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
# A name that nobody writes by accident: save_case, _save, saveCase, `save` or save()
_NAME = re.compile(
    r"\b(?:_*[^\W_]+_\w+|_+[^\W_]\w{2,}|\w*[a-z0-9][A-Z]\w*)"
    r"|(?<=`)\w{3,}(?=`)|\b\w{3,}(?=\()"
)
_PLACE = re.compile(r"[\w./\\~-]{1,300}\.[A-Za-z]\w{0,9}")
_LINE = re.compile(r"\"?,? line (\d{1,7})|:(\d{1,7})|#L(\d{1,7})|\((\d{1,7})")
# The part of a path before the packages that are installed or belong to Python
_INSTALLED = re.compile(
    r".*/(?:(?:site|dist)-packages|lib(?:64)?/python[\d.]+|python[\d.]+/lib)/"
)
_COLOUR = re.compile(r"\x1b\[[\d;]*m")
# Chinese, Japanese, Korean and Thai are written without spaces around a name.
_NO_SPACES = "\u0e00-\u0e7f\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af"
_BORDER = re.compile(rf"(?<=[{_NO_SPACES}])(?=[!-~])|(?<=[!-~])(?=[{_NO_SPACES}])")
_DEFINES = re.compile(r"^[ \t]*(?:async[ \t]+def|def|class)[ \t]+(\w+)", re.MULTILINE)
_MODULE = re.compile(r"\w+")
_IMPORT = re.compile(
    r"^[ \t]*(?:from[ \t]+([\w.]+)[ \t]+import[ \t]+(\([^)]{0,2000}\)|[^\n#]*)"
    r"|import[ \t]+([^\n#]*))",
    re.MULTILINE,
)
_START = re.compile(r"(?: {4}|\t)?(@[\w.]+[ \t]*(?:[(#\n]|$)|async def |def |class )")
NOT_SHOWN = re.compile(r"# \[lines \d+ to \d+ are not shown\]")
_COMMON = frozenset(
    """
    a about after all also an and any are as at be been before but by can cannot
    could did do does doesn don error expected fail fails file for from get gets got
    had has have how i if import in instead into is isn it its just last like line
    most my no not now of on only or other our out python recent return see self
    should so some still than that the their them then there these they this to
    traceback try up use used using was we were what when where which while who why
    will with work works would you your
    """.split()
)


@dataclass(frozen=True)
class Shown:
    path: str
    text: str
    whole: bool  # False: only pieces, with a note where lines are left out


@dataclass(frozen=True)
class Picked:
    files: tuple[Shown, ...]  # the best match first
    left_out: tuple[str, ...]  # matched too, but too weakly or without room. Best first
    unreadable: tuple[str, ...]  # code or named files that are too large or not UTF-8
    report_cut: bool  # the middle of a very long report was not compared


@dataclass
class _Words:
    """How often the words of the report occur, and how many words there are in all."""

    counts: Counter[str]
    total: int


@dataclass
class _File:
    path: str
    text: str
    words: _Words


@dataclass
class _Named:
    """What the report says about places in the project."""

    lines: dict[str, set[int]] = field(default_factory=dict)  # for each named file
    last: str | None = None  # the last one with a line number: where it went wrong


def pick(files: Mapping[str, bytes], report: str, size: int = SIZE) -> Picked:
    """The files that match the report best, with at most `size` characters of code."""
    is_cut = len(report) > REPORT
    if is_cut:  # the end is worth more, because errors usually stand there
        report = f"{report[: REPORT // 5]}\n{report[-REPORT * 4 // 5 :]}"
    plain = _COLOUR.sub("", report)
    report = _BORDER.sub(" ", plain)
    named = _named(files, report)
    if report != plain:  # a file's own name can mix alphabets too
        exact = _named(files, plain)
        named.last = exact.last or named.last
        for path, lines in exact.lines.items():
            named.lines.setdefault(path, set()).update(lines)
    wanted = frozenset(_split(report))
    found, unreadable = [], []
    for path, data in sorted(files.items()):
        if not (path.endswith(".py") or path in named.lines):
            continue
        text = _read(data)
        if text is None:
            unreadable.append(path)
        elif text.strip():
            words = _count(f"{path}\n{text}", wanted)
            found.append(_File(path, text, words))
    scores = _scores(found, wanted, named, set(_NAME.findall(report)))
    ranked = [file for file in found if scores[file.path] > 0]
    ranked.sort(key=lambda file: (-scores[file.path], file.path))

    shown: list[tuple[_File, str]] = []
    left_out, room, has_main = [], size, False
    for file in ranked:
        # The best code gets up to half, so that there is room for others too.
        is_main = not has_main and file.path.endswith(".py")
        most = min(room, size // 2 if is_main else size // 4)
        is_weak = scores[file.path] <= scores[ranked[0].path] / 10
        text = "" if is_weak else _fit(file, wanted, named, most)
        if text:
            shown.append((file, text))
            room -= len(text)
            has_main = has_main or is_main
        else:
            left_out.append(file.path)
    texts = {file.path: text for file, text in shown}
    # Room that nobody needed goes to the best files, code before anything else.
    for file, text in sorted(shown, key=lambda pair: not pair[0].path.endswith(".py")):
        if text != file.text and room > NOTE:
            more = _fit(file, wanted, named, len(text) + room)
            if len(more) > len(text):
                room -= len(more) - len(text)
                texts[file.path] = more
    result = [
        Shown(file.path, texts[file.path], texts[file.path] == file.text)
        for file, _ in shown
    ]
    return Picked(tuple(result), tuple(left_out), tuple(unreadable), is_cut)


def _read(data: bytes) -> str | None:
    if len(data) > LARGEST_FILE or b"\0" in data:
        return None
    try:
        return data.decode("utf-8-sig").replace("\r\n", "\n")
    except UnicodeDecodeError:
        return None


def _split(text: str) -> Iterable[str]:
    """Names are split: saveCase and save_cases both give save and case."""
    for word in _WORD.findall(_HUMP.sub(" ", text)):
        word = word.lower()
        if len(word) < 2 or word in _COMMON:
            continue
        if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]
        yield word


def _count(text: str, wanted: frozenset[str]) -> _Words:
    counts, total = Counter(), 0
    for word in _split(text):
        total += 1
        if word in wanted:
            counts[word] += 1
    return _Words(counts, total)


def _named(files: Mapping[str, bytes], report: str) -> _Named:
    """Files that the report names, such as in a traceback, with the line numbers."""
    ends: dict[str, list[str]] = {}  # the last parts of a path, and who has them
    top: dict[str, list[str]] = {}  # files directly in the project's folder
    for path in sorted(files):
        parts = path.lower().split("/")
        if len(parts) == 1:
            top.setdefault(parts[0], []).append(path)
        for length in range(1, min(len(parts), FOLDERS) + 1):
            same = ends.setdefault("/".join(parts[-length:]), [])
            if len(same) <= SAME_NAME:  # one more is enough to know that it is too many
                same.append(path)

    def find(place: str) -> list[str]:
        installed = _INSTALLED.match(place)
        parts = place[installed.end() if installed else 0 :].strip("/").split("/")
        parts = parts[-FOLDERS:]
        found = ends.get("/".join(parts), [])
        if not installed:  # otherwise it would be a file of someone else's package
            for start in range(1, len(parts) - 1):
                found = found or ends.get("/".join(parts[start:]), [])
            found = found or top.get(parts[-1], [])
        return found if len(found) <= SAME_NAME else []

    named, known = _Named(), {}
    for match in _PLACE.finditer(report):
        place = match[0].replace("\\", "/").lower().removeprefix("./")
        if place not in known:
            known[place] = find(place)
        line = _LINE.match(report, match.end())
        for path in known[place]:
            lines = named.lines.setdefault(path, set())
            if line:
                lines.add(int(line[line.lastindex]))
                named.last = path
    return named


def _rarity(documents: list[_Words]) -> dict[str, float]:
    """Close to 0 for a word that is everywhere, such as the project's own name."""
    seen = Counter(word for words in documents for word in words.counts)
    most = len(documents) + 0.5
    return {word: math.log(1 + (most - n) / (n + 0.5)) for word, n in seen.items()}


def _match(words: _Words, rarity: Mapping[str, float]) -> float:
    """More of the same word adds less and less. Long texts get no advantage."""
    long = 1 + math.log10(1 + words.total / 200)
    found = sorted(words.counts.items())  # so that rounding is the same every time
    return sum(rarity[word] * (1 + math.log(n)) for word, n in found) / long


def _scores(
    files: list[_File], wanted: frozenset[str], named: _Named, names: set[str]
) -> dict[str, float]:
    rarity = _rarity([file.words for file in files])
    scores = {file.path: _match(file.words, rarity) for file in files}
    top = max(scores.values(), default=0) or 1
    for file in files:
        path = file.path
        if names and not names.isdisjoint(_DEFINES.findall(file.text)):
            scores[path] += top / 2
        if path in named.lines:
            scores[path] += top * (2 if path.endswith(".py") else 1)
        if path == named.last:
            scores[path] += top
        if is_test_file(path):
            scores[path] *= 0.3
    used = _used(files, scores)
    return {path: score + 0.3 * used.get(path, 0) for path, score in scores.items()}


def _used(files: list[_File], scores: Mapping[str, float]) -> dict[str, float]:
    """The best score among the files that import each file.

    Only the last part of a module's name is compared, so it can be wrong.
    """
    modules = {file.path: _module(file.path) for file in files}
    known = set(modules.values())
    best: dict[str, list[tuple[float, str]]] = {}  # two, as one may be the file itself
    for file in files:
        if is_test_file(file.path):
            continue
        names = set()
        for parts in _IMPORT.findall(file.text):
            names.update(_MODULE.findall(" ".join(parts)))
        for name in names & known:
            users = [*best.get(name, ()), (scores[file.path], file.path)]
            best[name] = sorted(users, reverse=True)[:2]
    return {
        path: max((s for s, user in best.get(name, ()) if user != path), default=0)
        for path, name in modules.items()
    }


def _module(path: str) -> str:
    return path.removesuffix(".py").removesuffix("/__init__").split("/")[-1]


def _fit(file: _File, wanted: frozenset[str], named: _Named, most: int) -> str:
    """The whole text if there is room, otherwise the best pieces of it."""
    if len(file.text) <= most:
        return file.text
    lines = named.lines.get(file.path)
    return _pieces(file.text, wanted, lines or set(), lines is not None, most)


def _pieces(
    text: str, wanted: frozenset[str], lines: set[int], is_named: bool, most: int
) -> str:
    """The best pieces, in their order. Empty if nothing matches or fits."""
    if most <= NOTE:
        return ""
    *full, rest = text.split("\n")
    rows = [f"{row}\n" for row in full] + ([rest] if rest else [])
    starts, heads, decorated = [0], [0], False
    for number, row in enumerate(rows):
        begins = _START.match(row)
        if number and begins and not decorated:
            starts.append(number)
            heads.append(len(heads))
        elif number - starts[-1] >= PIECE:
            starts.append(number)
            heads.append(heads[-1])  # goes on with the function that began there
        if begins:
            decorated = begins[1].startswith("@")
    pieces = list(zip(starts, [*starts[1:], len(rows)], strict=True))
    words = [_count("".join(rows[start:end]), wanted) for start, end in pieces]
    rarity = _rarity(words)
    values, ordered = {}, sorted(lines)
    for index, (start, end) in enumerate(pieces):
        after = bisect_right(ordered, start)
        has_line = after < len(ordered) and ordered[after] <= end
        values[index] = (has_line, _match(words[index], rarity))
    good = [index for index in values if values[index] > (False, 0)]
    good.sort(key=values.get, reverse=True)
    order = []
    for index in good or (values if is_named else ()):
        order += [index, heads[index]]
    if order:
        order.insert(2, 0)  # the imports at the top help to read the rest
    chosen, room = set(), most - NOTE
    for index in order:
        start, end = pieces[index]
        length = sum(map(len, rows[start:end])) + NOTE
        if index not in chosen and length <= room:
            chosen.add(index)
            room -= length
    if not chosen:
        return ""
    result, before = [], 0
    for index in sorted(chosen):
        start, end = pieces[index]
        if start > before:
            result.append(_gap(before, start))
        result += rows[start:end]
        before = end
    if before < len(rows):
        result.append(_gap(before, len(rows)))
    return "".join(result)


def _gap(start: int, end: int) -> str:
    return f"# [lines {start + 1} to {end} are not shown]\n"
