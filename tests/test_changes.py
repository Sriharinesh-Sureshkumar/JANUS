"""Changed parts must land exactly where they belong, or be refused with a reason."""

import random

import pytest
from pydantic import ValidationError

from janus_agents.changes import ChangeError, Changes, build
from janus_agents.gate import apply, diff

APP = "def f(c):\n    return c['id']\n\n\ndef g(c):\n    return 1\n"


def changed(files: dict, *changes) -> dict[str, bytes]:
    items = [dict(zip(("path", "old", "new"), c, strict=True)) for c in changes]
    return apply(files, build(files, Changes.model_validate({"changes": items})))


def test_one_part_is_replaced():
    files = {"app.py": APP.encode(), "b.py": b"x\n"}
    after = changed(files, ("app.py", "c['id']", "c['key']"))
    assert after == files | {"app.py": APP.replace("id", "key").encode()}


def test_several_parts_in_any_order():
    first, second = ("app.py", "c['id']", "2"), ("app.py", "return 1", "return 3")
    expected = APP.replace("c['id']", "2").replace("return 1", "return 3").encode()
    for changes in ([first, second], [second, first]):
        assert changed({"app.py": APP.encode()}, *changes)["app.py"] == expected


def test_each_part_is_looked_up_in_the_original():
    after = changed({"a.py": b"one two"}, ("a.py", "one", "two"), ("a.py", "two", "3"))
    assert after["a.py"] == b"two 3"


def test_files_can_be_added_and_deleted():
    files = {"a.py": b"x\n", "empty.py": b""}
    after = changed(
        files, ("n/b.py", "", "y\n"), ("a.py", "", None), ("empty.py", "", "z")
    )
    assert after == {"n/b.py": b"y\n", "empty.py": b"z"}


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ([("app.py", "nothing", "x")], "not in the file: 'nothing'"),
        ([("app.py", "return  c['id']", "x")], "only with other spacing"),
        ([("app.py", "return", "x")], "more than once"),
        ([("no.py", "a", "b")], "no such file"),
        ([("app.py", "", "x")], "quote the old text"),
        ([("app.py", "c['id']", None)], "leave the old text empty"),
        ([("app.py", "c['id']", "1"), ("app.py", "['id']", "2")], "overlap"),
        ([("app.py", "", None), ("app.py", "c['id']", "1")], "only one change"),
        ([("app.py", "x # [lines 1 to 2 are not shown]", "")], "note about lines"),
        (
            [("app.py", "return 1", "# [lines 1 to 2 are not shown]")],
            "note about lines",
        ),
        ([("latin.py", "a", "b")], "not UTF-8"),
    ],
)
def test_what_does_not_fit_is_refused(changes, reason):
    files = {"app.py": APP.encode(), "latin.py": b"a \xe9"}
    with pytest.raises(ChangeError, match=reason.replace("[", r"\[")):
        changed(files, *changes)


def test_text_that_overlaps_itself_is_there_twice():
    with pytest.raises(ChangeError, match="more than once"):
        changed({"a.py": b"aaa"}, ("a.py", "aa", "b"))


@pytest.mark.parametrize("path", ["../a.py", "/a.py", "a\\b.py", ".git/x", "C:a.py"])
def test_a_path_outside_the_project_is_refused(path):
    with pytest.raises(ValidationError):
        changed({}, (path, "", "x"))


@pytest.mark.parametrize(
    "item",
    [{}, {"changes": []}, {"files": {"a.py": "x"}}, [], None, {"changes": [{}]},
     {"changes": [{"path": "a", "old": "", "new": "", "accepted": True}]},
     {"changes": [{"path": "a", "old": "", "new": ""}] * 51}],
)  # fmt: skip
def test_another_form_is_refused(item):
    with pytest.raises(ValidationError):
        Changes.model_validate(item)


# Exact bytes


def test_windows_line_ends_and_the_mark_at_the_beginning_stay():
    data = b"\xef\xbb\xbfa = 1\r\nb = 2\r\nc = 3\r\n"
    change = ("a.py", "b = 2\nc", "b = 5\nx = 6\nc")
    after = changed({"a.py": data}, change)["a.py"]
    assert after == b"\xef\xbb\xbfa = 1\r\nb = 5\r\nx = 6\r\nc = 3\r\n"
    fix = build(
        {"a.py": data},
        Changes.model_validate(
            {"changes": [{"path": "a.py", "old": "= 2", "new": "= 5"}]}
        ),
    )
    lines = diff({"a.py": data}, fix).splitlines()
    assert sum(line[0] in "+-" for line in lines) == 4  # two names and one real change


def test_a_model_may_write_windows_line_ends_itself():
    for data, end in ((b"a\r\nb\r\nc\r\n", b"\r\n"), (b"a\nb\nc\n", b"\n")):
        after = changed({"a.py": data}, ("a.py", "a\r\nb", "x\r\ny"))["a.py"]
        assert after == end.join([b"x", b"y", b"c", b""])


def test_a_note_that_is_really_in_the_file_can_be_quoted():
    note = "# [lines 1 to 2 are not shown]"
    after = changed(
        {"a.py": f"{note}\nx\n".encode()}, ("a.py", f"{note}\nx", f"{note}\ny")
    )
    assert after["a.py"] == f"{note}\ny\n".encode()


def test_random_changes_touch_nothing_else():
    """Compared with a slow and simple way to do the same."""
    dice = random.Random(1)
    for _ in range(3000):
        rows = [f"row{n} = {dice.choice('xyé')}" for n in range(dice.randint(1, 8))]
        ends = [dice.choice(["\n", "\r\n"]) for _ in rows]
        if dice.random() < 0.3:
            ends[-1] = ""
        original = "".join(r + e for r, e in zip(rows, ends, strict=True))
        first = dice.randrange(len(rows))
        last = dice.randint(first, min(first + 2, len(rows) - 1))
        old = "\n".join(rows[first : last + 1])
        new = "\n".join(dice.choice(["", "new = 1", "é"]) for _ in range(3))
        windows = ends.count("\r\n") * 2 > len([e for e in ends if e])
        middle = new.replace("\n", "\r\n") if windows else new
        before = "".join(r + e for r, e in list(zip(rows, ends, strict=True))[:first])
        rest = "".join(r + e for r, e in list(zip(rows, ends, strict=True))[last + 1 :])
        expected = before + middle + ends[last] + rest
        after = changed({"a.py": original.encode()}, ("a.py", old, new))["a.py"]
        assert after.decode() == expected, (original, old, new)
