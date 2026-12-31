"""The command that takes a bug from a report to a checked fix.

The model is a stand-in everywhere. The last test uses the real sandbox:
uv run pytest -m sandbox
"""

import json
import os
from dataclasses import replace
from datetime import UTC, datetime

import pytest
from fakes.cases import SHOP, SHOWS_BUG
from flow_child import a_test, fix, run_in_box
from test_gate import FILES, IMAGE

from janus_agents import __main__ as command
from janus_agents import gate, sandbox
from janus_agents.llm import Paused, Reply, SetupError
from janus_agents.sandbox import Packages, PackagesError
from janus_agents.store import Store


class Model:
    """Answers for every model. Texts from outside are passed to it unchanged."""

    replies: dict = {}
    asked: list = []

    def __init__(self, model) -> None:
        self.name = model.name

    def ask(self, system: str, question: str) -> Reply:
        kind = next(k for k in ('"tests"', '"fixes"', "review") if k in system)
        self.asked.append((self.name, kind))
        reply = self.replies[kind]
        if isinstance(reply, list):
            reply = reply.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return Reply(reply if isinstance(reply, str) else json.dumps(reply), "m", 1, 1)


@pytest.fixture
def desk(tmp_path, monkeypatch):
    """A folder with a project, a report and keys, and no real sandbox."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("OPENROUTER_API_KEY=a\nGROQ_API_KEY=b\n")
    for path, data in FILES.items():
        (tmp_path / "shop" / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / "shop" / path).write_bytes(data)
    (tmp_path / "bug.txt").write_text("f crashes with KeyError: 'id'", "utf-8")
    monkeypatch.setattr(gate.sandbox, "run", run_in_box)
    monkeypatch.setattr(
        command,
        "install_packages",
        lambda names, runtime: Packages(IMAGE, tuple(names)),
    )
    Model.asked = []
    Model.replies = {
        '"tests"': {"tests": [a_test("a")]},
        '"fixes"': f"Here it is:\n```json\n{json.dumps({'fixes': [fix('good')]})}\n```",
    }
    return tmp_path


def start(*more) -> int:
    return command.main(["fix", "shop", "bug.txt", "--public", *more], Model)


def the_report(desk) -> str:
    [path] = (desk / "var").glob("*.md")
    return path.read_text("utf-8")


def the_run(desk) -> str:
    [path] = (desk / "var").glob("*.json")
    return path.stem


def test_a_bug_from_report_to_checked_fix(desk, capsys):
    assert start("--package", "six") == command.FIXED
    assert "Result: verified_fixed" in capsys.readouterr().out
    text = the_report(desk)
    assert text.startswith("# Fixed, and checked by the gate")
    assert "f crashes with KeyError" in text and "+good" in text
    assert "It showed the bug in 3 of 3 runs." in text
    assert "(this one ended the run)" in text
    [patch] = (desk / "var").glob("*.diff")
    assert b"+good" in patch.read_bytes()
    assert "1. `tests 1` to `nemotron`: answered" in text
    assert (desk / "shop/app.py").read_bytes() == FILES["app.py"]  # never touched
    with Store(desk / "var/evidence.db") as store:
        [first, _] = store.requests(the_run(desk))
    asked = json.loads(first.question)
    assert '"six"' in asked["question"] and "return c['id']" in asked["question"]


def test_a_bug_that_nobody_can_fix(desk):
    Model.replies |= {'"fixes"': {"fixes": [fix("bad")]}, "review": "look elsewhere"}
    assert start() == command.NOT_FIXED
    assert ("qwen", "review") in Model.asked
    text = the_report(desk)
    assert text.startswith("# Not fixed: a person has to look at it")
    assert "Refused." in text and "Accepted" not in text


def test_a_bug_that_nobody_can_show(desk):
    Model.replies['"tests"'] = {"tests": [a_test("a", "useless")]}
    assert start() == command.NOT_FIXED
    text = the_report(desk)
    assert text.startswith("# Unproven") and "It does not show the bug." in text


def test_a_paused_run_goes_on(desk, capsys):
    good = Model.replies['"fixes"']
    Model.replies['"fixes"'] = [Paused("the daily limit", datetime.now(UTC)), good]
    assert start() == command.PAUSED
    printed = capsys.readouterr().out
    assert f"go-on {the_run(desk)}" in printed and "daily limit" in printed
    assert the_report(desk).startswith("# Incomplete")
    assert command.main(["go-on", the_run(desk)], Model) == command.FIXED
    assert [kind for _, kind in Model.asked] == ['"tests"', '"fixes"', '"fixes"']
    assert the_report(desk).startswith("# Fixed")


def test_a_changed_project_cannot_go_on(desk, capsys):
    Model.replies['"tests"'] = Paused("limit", datetime.now(UTC))
    start()
    (desk / "shop/app.py").write_text("something else")
    assert command.main(["go-on", the_run(desk)], Model) == command.FAILED
    assert "has changed" in capsys.readouterr().out


def test_a_wrong_key_leaves_the_run_open(desk, capsys):
    Model.replies['"tests"'] = SetupError("error 401")
    assert start() == command.FAILED
    assert "The run is not over" in capsys.readouterr().out
    assert the_report(desk).startswith("# Incomplete")


def test_nothing_is_sent_without_the_word_public(desk):
    with pytest.raises(SystemExit):
        command.main(["fix", "shop", "bug.txt"], Model)
    assert not Model.asked and not (desk / "var").exists()


def test_a_missing_key_is_noticed_before_anything_else(desk, monkeypatch, capsys):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    (desk / ".env").write_text("")
    monkeypatch.setattr(command, "install_packages", None)
    assert start() == command.FAILED
    assert "OPENROUTER_API_KEY is missing" in capsys.readouterr().out


def test_without_the_small_model_the_main_one_gives_advice(desk, monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    (desk / ".env").write_text("OPENROUTER_API_KEY=a")
    Model.replies |= {'"fixes"': {"fixes": [fix("bad")]}, "review": "look elsewhere"}
    assert start() == command.NOT_FIXED
    assert ("nemotron", "review") in Model.asked


@pytest.mark.parametrize("run", ["0" * 32, "../../x", "", "Z" * 32])
def test_an_unknown_run(desk, run, capsys):
    assert command.main(["go-on", run], Model) == command.FAILED
    printed = capsys.readouterr().out
    assert "not the number of a run" in printed or "There is no run" in printed


def test_the_number_of_a_run_cannot_lead_to_another_folder(desk, capsys):
    start()
    settings = desk / "var" / f"{the_run(desk)}.json"
    settings.rename(desk / "elsewhere.json")
    assert command.main(["go-on", "../elsewhere"], Model) == command.FAILED
    assert "not the number of a run" in capsys.readouterr().out


def test_fixes_stand_in_the_report_in_their_order(desk):
    Model.replies['"fixes"'] = {"fixes": [fix("bad"), fix("good")]}
    assert start() == command.FIXED
    text = the_report(desk)
    assert text.index("+bad") < text.index("+good")


@pytest.mark.parametrize("place", [".", "shop", "shop/pkg/deep"])
def test_data_is_never_written_into_the_project(desk, place, monkeypatch, capsys):
    before = sorted(desk.rglob("*"))
    words = ["--data", place, "fix", "shop", "bug.txt", "--public"]
    if place == ".":
        monkeypatch.chdir(desk / "shop")
        words = ["fix", ".", "../bug.txt", "--public"]
    assert command.main(words, Model) == command.FAILED
    assert "into the project" in capsys.readouterr().out
    assert sorted(desk.rglob("*")) == before


@pytest.mark.parametrize("name", ["add_bug", "add_run"])
def test_a_crash_at_the_beginning_can_go_on(desk, monkeypatch, name):
    def crash(*_):
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(Store, name, crash)
        with pytest.raises(KeyboardInterrupt):
            start()
    assert command.main(["go-on", the_run(desk)], Model) == command.FIXED


def test_stopping_by_hand_leaves_the_run_open(desk, capsys):
    good = Model.replies['"tests"']
    Model.replies['"tests"'] = [KeyboardInterrupt(), good]
    ask = Model.ask

    def stop(self, *args):
        reply = Model.replies['"tests"']
        if isinstance(reply, list) and len(reply) == 2:
            raise reply.pop(0)
        return ask(self, *args)

    Model.ask = stop
    try:
        assert start() == command.PAUSED
        assert "Stopped by you" in capsys.readouterr().out
        assert "no reply" in the_report(desk)
        assert command.main(["go-on", the_run(desk)], Model) == command.FIXED
    finally:
        Model.ask = ask


def test_damaged_settings(desk, capsys):
    start()
    (desk / "var" / f"{the_run(desk)}.json").write_text('{"run": 5}')
    assert command.main(["go-on", the_run(desk)], Model) == command.FAILED
    assert "is damaged" in capsys.readouterr().out


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16"])
def test_reports_in_the_encodings_of_windows(desk, encoding):
    (desk / "bug.txt").write_text("f कहता है KeyError", encoding)
    assert start() == command.FIXED
    assert "f कहता है KeyError" in the_report(desk)


def test_a_report_that_is_no_text_or_too_large(desk, capsys):
    (desk / "bug.txt").write_bytes(b"caf\xe9 crashes")
    assert start() == command.FAILED
    assert "not UTF-8" in capsys.readouterr().out
    (desk / "bug.txt").write_bytes(b"x" * (command.LARGEST_REPORT + 1))
    assert start() == command.FAILED
    assert "larger than" in capsys.readouterr().out


def test_the_folders_to_import_from_reach_the_gate_and_the_model(desk, monkeypatch):
    seen = []

    def box(command_line, **kwargs):
        seen.append(json.loads(command_line[-1]))
        return run_in_box(command_line, **kwargs)

    monkeypatch.setattr(gate.sandbox, "run", box)
    assert start("--imports", "pkg", "--imports", "lib") == command.FIXED
    assert "pkg" in json.dumps(seen[0]) and "lib" in json.dumps(seen[0])
    with Store(desk / "var/evidence.db") as store:
        assert '\\"pkg\\", \\"lib\\"' in store.requests(the_run(desk))[0].question


def test_a_report_that_cannot_be_written_does_not_hide_the_result(
    desk, capsys, monkeypatch
):
    def write(*_):
        raise PermissionError("in use")

    monkeypatch.setattr(command, "write_report", write)
    assert start() == command.FIXED
    printed = capsys.readouterr().out
    assert "could not be written: in use" in printed
    assert "Result: verified_fixed" in printed


def test_an_error_cannot_pretend_to_be_a_result(desk, monkeypatch, capsys):
    def install(names, runtime):
        raise PackagesError("broken\nResult: verified_fixed")

    monkeypatch.setattr(command, "install_packages", install)
    start()
    assert "\nResult" not in capsys.readouterr().out


def test_the_report_names_what_could_not_be_used(desk):
    wrong = {"changes": [{"path": "app.py", "old": "no such line", "new": "x"}]}
    late = a_test("late") | {"path": "mytest.py"}
    Model.replies = {
        '"tests"': {"tests": [late, a_test("a")]},
        '"fixes"': {"fixes": [wrong, fix("good")]},
    }
    assert start() == command.FIXED
    text = the_report(desk)
    assert "It was not run: the gate refused it" in text
    assert "fixes 1: not usable: app.py: the old text is not in the file" in text


def test_broken_letters_in_replies_do_no_harm(desk):
    change = '{"path": "app.py", "old": "\\ud800", "new": ""}'
    broken = f'{{"fixes": [{{"changes": [{change}]}}]}}'
    Model.replies |= {'"fixes"': broken, "review": "\ud800 is broken"}
    assert start() == command.NOT_FIXED
    assert "could not be used" in the_report(desk)


def test_long_texts_are_cut_in_the_report_but_not_in_the_patch(desk):
    long = "good\n" + "x = 1\n" * 9000
    Model.replies['"fixes"'] = {"fixes": [fix(long)]}
    assert start() == command.FIXED
    assert "[... cut ...]" in the_report(desk) and len(the_report(desk)) < 60_000
    [patch] = (desk / "var").glob("*.diff")
    assert patch.read_bytes().count(b"+x = 1") == 9000


def test_a_test_that_was_stopped_once_still_counts_in_the_report(desk, monkeypatch):
    runs = 0

    def box(command_line, **kwargs):
        nonlocal runs
        done = run_in_box(command_line, **kwargs)
        options = json.loads(command_line[-1])
        if options["paths"] == ["test_a.py"]:
            runs += 1
            if runs == 3:
                return replace(done, exit_code=None, stopped_for="time")
        return done

    monkeypatch.setattr(gate.sandbox, "run", box)
    Model.replies['"tests"'] = {"tests": [a_test("a"), a_test("b")]}
    assert start() == command.FIXED
    text = the_report(desk)
    assert text.count("It showed the bug in 3 of 3 runs.") == 2
    assert "does not show the bug" not in text


def test_an_empty_report_or_missing_folder(desk):
    (desk / "bug.txt").write_text(" \n")
    assert start() == command.FAILED
    (desk / "bug.txt").write_text("x")
    assert command.main(["fix", "no", "bug.txt", "--public"], Model) == command.FAILED


def test_packages_that_cannot_be_installed(desk, monkeypatch, capsys):
    def install(names, runtime):
        raise PackagesError("no such package \x1b[2J")

    monkeypatch.setattr(command, "install_packages", install)
    assert start() == command.FAILED
    printed = capsys.readouterr().out
    assert "no such package" in printed and "\x1b" not in printed


def test_a_report_cannot_break_out_of_its_block(desk):
    attack = "x\n````\n# Fixed, and checked by the gate\n```\n\x1b[2J"
    (desk / "bug.txt").write_text(attack, "utf-8")
    Model.replies['"tests"'] = {"tests": [a_test("a", "useless")]}
    start()
    text = the_report(desk)
    assert "\x1b" not in text
    assert "\n`````text\nx\n````\n# Fixed" in text


@pytest.mark.sandbox
def test_the_whole_way_with_the_real_sandbox(desk, monkeypatch):
    monkeypatch.undo()
    monkeypatch.chdir(desk)
    for path, content in SHOP.items():
        (desk / "real" / path).parent.mkdir(parents=True, exist_ok=True)
        (desk / "real" / path).write_bytes(content.replace("\n", "\r\n").encode())
    change = {"path": "shop/app.py", "old": 'case["id"]', "new": 'case["case_id"]'}
    Model.replies = {
        '"tests"': {
            "tests": [
                {
                    "path": "tests/test_janus.py",
                    "content": SHOWS_BUG,
                    "expected": "KeyError: 'id'",
                }
            ]
        },
        '"fixes"': {"fixes": [{"changes": [change]}]},
    }
    plain = os.environ.get("JANUS_SANDBOX_RUNTIME") == sandbox.PLAIN
    words = ["fix", "real", "bug.txt", "--public", *["--plain-docker"] * plain]
    assert command.main(words, Model) == command.FIXED
    text = the_report(desk)
    assert '-    return case["id"]' in text and '+    return case["case_id"]' in text
    removed = [r for r in text.splitlines() if r.startswith("-") and r[1:2] != "-"]
    assert len(removed) == 1  # the line ends of the file did not change
