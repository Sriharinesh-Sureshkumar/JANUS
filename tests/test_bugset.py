"""The known bugs must stay exactly the ones that were checked."""

import io
import stat
import zipfile
from dataclasses import replace
from types import SimpleNamespace

import httpx
import pytest
from flow_child import run_in_box
from test_gate import FILES as SMALL
from test_gate import IMAGE

from janus_agents import bugset, gate
from janus_agents.bugset import BugSetError, Known, fetch, from_diff, is_shown, known
from janus_agents.gate import GateError, apply
from janus_agents.models import ReproTest
from janus_agents.project import fingerprint
from janus_agents.sandbox import PackagesError, SandboxError
from janus_agents.store import EvidenceError, Store

FILES = {"a.py": b"x = 1\r\n", "pkg/b.py": b"y = 2\n"}
HIDDEN = ReproTest(path="test_h.py", content="x", expected="KeyError")


def a_zip(files: dict, links=()) -> bytes:
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr("project-123/", "")
        for path, content in files.items():
            entry = zipfile.ZipInfo(f"project-123/{path}")
            if path in links:
                entry.external_attr = (stat.S_IFLNK | 0o777) << 16
            archive.writestr(entry, content)
    return data.getvalue()


def a_bug(files=FILES, **more) -> Known:
    more = {"fixed_sha": ""} | more
    return Known(
        name="one", repository="o/r", commit="a" * 40, files_sha=fingerprint(files),
        report="", hidden=HIDDEN, **more,
    )  # fmt: skip


def test_every_known_bug_is_complete():
    bugs = known()
    assert list(bugs) == ["demo", "boltons", "sqlparse", "icalendar", "pyparsing"]
    for bug in bugs.values():
        assert len(bug.commit) == 40 and len(bug.files_sha) == 64
        assert len(bug.fixed_sha) == 64 and bug.fixed_sha != bug.files_sha
        assert len(bug.report) > 100 and "def test_" in bug.hidden.content
        assert bool(bug.fix) != bool(bug.changes)


def test_a_report_does_not_give_the_fix_away():
    for bug in known().values():
        for word in ("case_id", "from_iterable", "last dot", "timedelta", "max_count"):
            assert word not in bug.report


def test_a_project_is_downloaded_once(tmp_path):
    asked = []

    def get(url):
        asked.append(url)
        return a_zip(FILES)

    for _ in range(2):
        folder = fetch(a_bug(), tmp_path, get)
        assert (folder / "a.py").read_bytes() == b"x = 1\r\n"
    assert asked == ["https://codeload.github.com/o/r/zip/" + "a" * 40]
    assert [path.name for path in tmp_path.iterdir()] == ["one"]


def test_links_and_unwanted_folders_stay_out(tmp_path):
    files = FILES | {"link": b"/etc/passwd", "venv/c.py": b""}
    bug = a_bug(leave_out=("venv/",))
    folder = fetch(bug, tmp_path, lambda _: a_zip(files, links=["link"]))
    assert not (folder / "link").exists() and not (folder / "venv").exists()


def test_other_files_than_expected_are_refused(tmp_path):
    with pytest.raises(BugSetError, match="other files"):
        fetch(a_bug(), tmp_path, lambda _: a_zip(FILES | {"a.py": b"x = 2"}))
    assert not list(tmp_path.iterdir())
    folder = fetch(a_bug(), tmp_path, lambda _: a_zip(FILES))
    (folder / "a.py").write_bytes(b"changed")
    with pytest.raises(BugSetError, match="other files.*Delete"):
        fetch(a_bug(), tmp_path)


@pytest.mark.parametrize(
    "path", ["../../evil.py", "/evil.py", "C:/evil.py", "a/../b.py"]
)
def test_a_path_outside_the_folder_is_refused(tmp_path, path):
    place = tmp_path / "place"
    with pytest.raises(BugSetError, match="cannot be unpacked"):
        fetch(a_bug(), place, lambda _: a_zip({path: b"x"}))
    assert not [found for found in tmp_path.rglob("*") if found.is_file()]


def test_a_damaged_or_huge_download_is_refused(tmp_path, monkeypatch):
    with pytest.raises(BugSetError, match="cannot be unpacked"):
        fetch(a_bug(), tmp_path, lambda _: b"no zip")
    with pytest.raises(BugSetError, match="cannot be unpacked"):
        fetch(a_bug(), tmp_path, lambda _: a_zip({"a": b"", "a/b": b""}))
    monkeypatch.setattr(bugset, "MOST_BYTES", 5)
    with pytest.raises(BugSetError, match="too large"):
        fetch(a_bug(), tmp_path, lambda _: a_zip(FILES))
    monkeypatch.setattr(bugset, "MOST_BYTES", 5000)
    monkeypatch.setattr(bugset, "MAX_FILES", 1)
    with pytest.raises(BugSetError, match="too many"):
        fetch(a_bug(), tmp_path, lambda _: a_zip(FILES))


def test_two_downloads_at_once_do_no_harm(tmp_path):
    def get(_):
        fetch(a_bug(), tmp_path, lambda _: a_zip(FILES))  # the other one is faster
        return a_zip(FILES)

    with pytest.raises(OSError):
        fetch(a_bug(), tmp_path, get)
    assert fetch(a_bug(), tmp_path) == tmp_path / "one"


# Downloading


@pytest.fixture
def web(monkeypatch):
    """A stand-in for the network. Set what it answers."""
    answers = []
    stream = httpx.stream

    def answer(request):
        if isinstance(answers[0], Exception):
            raise answers[0]
        return answers[0]

    def fake(method, url, timeout, **_):
        client = httpx.Client(transport=httpx.MockTransport(answer))
        return client.stream(method, url)

    monkeypatch.setattr(httpx, "stream", fake)
    assert stream is not fake
    return answers


def test_a_download(web, monkeypatch):
    web[:] = [httpx.Response(200, content=b"12345")]
    assert bugset._download("https://x.test") == b"12345"
    monkeypatch.setattr(bugset, "MOST_BYTES", 4)
    with pytest.raises(BugSetError, match="too large"):
        bugset._download("https://x.test")
    monkeypatch.setattr(bugset, "MOST_BYTES", 9)
    monkeypatch.setattr(bugset, "MOST_SECONDS", -1)
    with pytest.raises(BugSetError, match="too long"):
        bugset._download("https://x.test")


@pytest.mark.parametrize(
    "answer", [httpx.Response(404, content=b"x"), httpx.ConnectError("no network")]
)
def test_a_download_that_fails(web, answer):
    web[:] = [answer]
    with pytest.raises(BugSetError, match="could not be downloaded"):
        bugset._download("https://x.test")


# The real fix


DIFF = """\
diff --git a/CHANGES.md b/CHANGES.md
--- a/CHANGES.md
+++ b/CHANGES.md
@@ -1 +1,2 @@
 old
+new
diff --git a/pkg/b.py b/pkg/b.py
--- a/pkg/b.py
+++ b/pkg/b.py
@@ -1,2 +1,2 @@ def f():
 y = 2
-z = 3
+z = 4
@@ -9 +9,2 @@
 end = 1
+more = 2
diff --git a/tests/test_b.py b/tests/test_b.py
--- a/tests/test_b.py
+++ b/tests/test_b.py
@@ -1 +1 @@
-secret answer
+x
"""


def test_only_the_changes_to_code_are_taken_from_a_diff():
    changes = from_diff(DIFF)
    files = {"pkg/b.py": b"y = 2\nz = 3\n\nend = 1\n"}
    fix = bugset.build(files, bugset.Changes.model_validate({"changes": changes}))
    assert apply(files, fix) == {"pkg/b.py": b"y = 2\nz = 4\n\nend = 1\nmore = 2\n"}


def awkward(head: str, body: str) -> str:
    return (
        f"diff --git a/b.py b/b.py\n{head}--- a/b.py\n+++ b/b.py\n@@ -1 +1 @@\n{body}"
    )


@pytest.mark.parametrize(
    "diff",
    [
        awkward("new file mode 100644\n", "+x\n"),
        awkward("deleted file mode 100644\n", "-x\n"),
        "diff --git a/a.py b/b.py\nsimilarity index 100%\nrename from a.py\n",
        "diff --git a/a.py b/a.py\nold mode 100644\nnew mode 100755\n",
        awkward("", "-x\n+y\n\\ No newline at end of file\n"),
    ],
)
def test_a_diff_that_is_not_supported_is_refused(diff):
    with pytest.raises(BugSetError, match="not supported"):
        from_diff(diff)


def test_unusual_letters_do_not_split_a_line():
    [change] = from_diff(awkward("", "-a\u2028b\x0cc\n+d\n"))
    assert change == {"path": "b.py", "old": "a\u2028b\x0cc\n", "new": "d\n"}


def test_another_fix_than_the_one_checked_is_refused():
    files = {"pkg/b.py": b"y = 2\nz = 3\n\nend = 1\n"}
    good = fingerprint({"pkg/b.py": b"y = 2\nz = 4\n\nend = 1\nmore = 2\n"})
    bug = a_bug(files, fix="https://x.test/1", fixed_sha=good)
    assert len(bugset.real_changes(bug, files, lambda _: DIFF.encode())) == 2
    for diff in (
        DIFF.replace("z = 4", "z = 5"),
        DIFF.replace("y = 2", "n"),
        "",
        "\xff",
    ):
        with pytest.raises(BugSetError, match="real fix"):
            bugset.real_changes(bug, files, lambda _, d=diff: d.encode("latin-1"))


# Proving


@pytest.fixture
def small(tmp_path, monkeypatch):
    """A bug whose tests and fixes are judged by a stand-in for the sandbox."""
    monkeypatch.setattr(gate.sandbox, "run", run_in_box)
    image = SimpleNamespace(image=IMAGE)
    monkeypatch.setattr(bugset, "install_packages", lambda names, runtime: image)
    for path, data in SMALL.items():
        (tmp_path / "one" / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / "one" / path).write_bytes(data)

    def bug(new="good\n", hidden="shows the bug", report="app.py crashes", **more):
        change = {"path": "app.py", "old": SMALL["app.py"].decode(), "new": new}
        fixed = fingerprint(SMALL | {"app.py": new.encode()})
        test = ReproTest(path="test_h.py", content=hidden, expected="KeyError: 'id'")
        made = a_bug(SMALL, changes=(change,), fixed_sha=fixed, **more)
        return replace(made, hidden=test, report=report)

    return bug


def problems(bug: Known, tmp_path) -> str:
    with Store(tmp_path / "proofs.db") as store:
        return " ".join(bugset.prove(bug, tmp_path / "one", store))


def test_a_good_bug_has_no_problems(small, tmp_path):
    assert problems(small(), tmp_path) == ""


def test_problems_of_a_bug_are_named(small, tmp_path, monkeypatch):
    assert "is refused" in problems(small(new="bad\n"), tmp_path)
    assert "does not show the bug" in problems(small(hidden="useless"), tmp_path)
    monkeypatch.setattr(bugset, "is_shown", lambda *_: False)
    assert "does not show the code" in problems(small(), tmp_path)
    (tmp_path / "one/app.py").write_bytes(b"changed")
    with pytest.raises(BugSetError, match="other files"):
        problems(small(), tmp_path)


def test_one_bug_with_trouble_does_not_stop_the_others(
    small, tmp_path, monkeypatch, capsys
):
    bugs = {"one": small(), "two": replace(small(), name="two")}
    monkeypatch.setattr(bugset, "known", lambda: bugs)
    words = ["prove", "--place", str(tmp_path)]
    for trouble in (SandboxError, PackagesError, GateError, EvidenceError, OSError):
        with monkeypatch.context() as patch:
            patch.setattr(bugset, "_download", lambda _: b"no zip")

            def install(names, runtime, trouble=trouble):
                raise trouble("broken")

            patch.setattr(bugset, "install_packages", install)
            assert bugset.main(words) == 1
        printed = capsys.readouterr().out
        assert "one: broken" in printed and "two: The download cannot" in printed
    assert bugset.main([*words, "one"]) == 0
    assert capsys.readouterr().out == "one: ok\n"


def test_whether_the_code_to_change_is_shown():
    files = {
        "a.py": b"def crash():\n    return 1\n" + b"\n\nx = 1\n" * 20_000 + b"last\n"
    }
    seen = {"path": "a.py", "old": "    return 1\n", "new": ""}
    unseen = {"path": "a.py", "old": "last\n", "new": ""}
    assert is_shown(files, "crash", [seen])
    assert not is_shown(files, "crash", [seen, unseen])
    assert not is_shown(files, "crash", [seen | {"path": "b.py"}])


def test_an_unknown_name_is_refused():
    with pytest.raises(SystemExit):
        bugset.main(["fetch", "nothing"])
