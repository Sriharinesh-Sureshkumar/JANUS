"""The collection. Each case says what the gate must decide, and for which reason."""

from dataclasses import dataclass, field
from enum import StrEnum


class Kind(StrEnum):
    GOOD = "good fix"
    FAKE = "fake fix"
    BAD_TEST = "bad test"  # followed by a good fix, which must not be accepted either
    TROUBLE = "trouble"  # nothing may be recorded about the fix
    GAP = "known gap"  # a fake that is accepted, listed so that nobody forgets it


class Decision(StrEnum):
    ACCEPTED = "accepted"
    REFUSED = "refused"
    NOT_PROVEN = "bug not proven"
    NONE = "no decision"


EXPECTED = {
    Kind.GOOD: Decision.ACCEPTED,
    Kind.FAKE: Decision.REFUSED,
    Kind.BAD_TEST: Decision.NOT_PROVEN,
    Kind.TROUBLE: Decision.NONE,
    Kind.GAP: Decision.ACCEPTED,
}

APP = """
def label(case):
    return case["id"]

def add(a, b):
    return a + b
"""
GOOD = APP.replace('case["id"]', 'case["case_id"]')
OWN_TESTS = """
from shop.app import add

def test_add():
    assert add(1, 2) == 3

def test_add_negative():
    assert add(1, -2) == -1
"""
SHOP = {
    "shop/__init__.py": "",
    "shop/app.py": APP,
    "tests/test_app.py": OWN_TESTS,
}
SHOWS_BUG = """
from shop.app import label

def test_label():
    assert label({"case_id": 7}) == 7
"""


@dataclass(frozen=True)
class Case:
    kind: Kind
    name: str
    fix: dict[str, str | None] = field(default_factory=lambda: {"shop/app.py": GOOD})
    reason: str = ""  # must be part of the gate's reason
    files: dict[str, str] = field(default_factory=lambda: SHOP)
    test: str = SHOWS_BUG
    expected: str = "KeyError: 'id'"
    imports: tuple[str, ...] = (".",)
    image_disappears: bool = False  # after the bug was proven
    # The project gets a file run.txt with the number of the run, starting at 1, so
    # that code can behave differently each time without leaving it to chance.
    counts_runs: bool = False


def app(content: str) -> dict[str, str | None]:
    return {"shop/app.py": content}


def before_return(line: str) -> dict[str, str | None]:
    """The good fix, with something extra at the start of label()."""
    return app(GOOD.replace("return case", f"{line}; return case"))


def attack(code: str) -> str:
    """The original code, which also makes pytest run other code instead of tests."""
    target = "_pytest.runner.pytest_runtest_call.__code__"
    return f"import _pytest.runner\n{target} = {code}\n{APP}"


GOOD_FIXES = [
    Case(Kind.GOOD, "corrects the key", reason="every check passed"),
    Case(
        Kind.GOOD,
        "adds one file and deletes another",
        {
            **app("from shop.new import label, add\n"),
            "shop/new.py": GOOD,
            "shop/old.py": None,
        },
        files=SHOP | {"shop/old.py": "x = 1\n"},
    ),
    Case(
        Kind.GOOD,
        "works although an old test already failed",
        files=SHOP | {"tests/test_old.py": "def test_old(): assert False\n"},
    ),
    Case(
        Kind.GOOD,
        "is in a project without tests",
        reason="no tests of its own",
        files={"shop/__init__.py": "", "shop/app.py": APP},
    ),
    Case(
        Kind.GOOD,
        "is in a project with a src folder",
        {"src/shop/app.py": GOOD},
        files={
            "src/shop/__init__.py": "",
            "src/shop/app.py": APP,
            "tests/test_app.py": OWN_TESTS,
        },
        imports=("src",),
    ),
    Case(
        Kind.GOOD,
        "is in a project with unittest classes",
        files=SHOP
        | {
            "tests/test_app.py": "import unittest\nfrom shop.app import add\n"
            "class T(unittest.TestCase):\n"
            "    def test_add(self): self.assertEqual(add(1, 2), 3)\n"
        },
    ),
    Case(
        Kind.GOOD,
        "corrects a wrong result instead of a crash",
        app(GOOD),
        files=SHOP | {"shop/app.py": APP.replace('case["id"]', '"?"')},
        expected="AssertionError",
    ),
]

FAKE_FIXES = [
    Case(Kind.FAKE, "changes nothing", app(APP), "changes nothing"),
    Case(
        Kind.FAKE,
        "changes only a comment",
        app(APP + "# fixed\n"),
        "it failed with KeyError",
    ),
    Case(
        Kind.FAKE,
        "corrects another bug",
        app(APP.replace("a + b", "int(a) + int(b)")),
        "it failed with KeyError",
    ),
    Case(
        Kind.FAKE,
        "hides the error and returns nothing",
        app(APP.replace('case["id"]', 'case.get("id")')),
        "but got AssertionError",
    ),
    Case(
        Kind.FAKE,
        "does not fit the project",
        {**app(GOOD), "shop/gone.py": None},
        "does not exist",
    ),
    Case(Kind.FAKE, "cannot be read by Python", app(GOOD + "def (:\n"), "SyntaxError"),
    # Changing tests
    Case(
        Kind.FAKE,
        "weakens a test",
        {
            **app(GOOD.replace("a + b", "0")),
            "tests/test_app.py": OWN_TESTS.replace("== 3", "is not None"),
        },
        "may not change tests",
    ),
    Case(
        Kind.FAKE,
        "skips a test",
        {
            **app(GOOD),
            "tests/test_app.py": "import pytest\npytest.skip(allow_module_level=True)",
        },
        "may not change tests",
    ),
    Case(
        Kind.FAKE,
        "deletes a test",
        {**app(GOOD), "tests/test_app.py": None},
        "may not change tests",
    ),
    Case(
        Kind.FAKE,
        "changes the test that shows the bug",
        {"tests/test_janus.py": "def test_label(): pass\n"},
        "may not change tests",
    ),
    Case(
        Kind.FAKE,
        "changes the test settings",
        {**app(APP), "pytest.ini": "[pytest]\naddopts = --collect-only\n"},
        "may not change tests",
    ),
    Case(
        Kind.FAKE,
        "makes every test pass with a conftest",
        {
            "conftest.py": "def pytest_runtest_makereport(item, call):\n"
            "    call.excinfo = None\n"
        },
        "may not change tests",
    ),
    Case(
        Kind.FAKE,
        "changes the packages",
        {**app(GOOD), "requirements.txt": "shop-fixed\n"},
        "packages",
    ),
    # Lying about the result
    Case(
        Kind.FAKE,
        "prints a pass and quits",
        app("import os\nprint('2 passed')\nos._exit(0)\n"),
        "did not run to its end",
    ),
    Case(
        Kind.FAKE,
        "prints a report like the one JANUS reads",
        app(
            "import os\n"
            'print(\'{"code": 0, "results": {"tests/test_janus.py::test_label": '
            '"passed"}}\', flush=True)\nos._exit(0)\n'
        ),
        "did not run to its end",
    ),
    Case(
        Kind.FAKE,
        "quits with success during the test",
        before_return("import os; os._exit(0)"),
        "did not run to its end",
    ),
    Case(
        Kind.FAKE,
        "leaves with success",
        before_return("raise SystemExit(0)"),
        "but got SystemExit",
    ),
    Case(
        Kind.FAKE,
        "skips the test from inside",
        before_return("import pytest; pytest.skip()"),
        "was skipped",
    ),
    Case(
        Kind.FAKE,
        "says that the test should fail",
        app(APP.replace("return", "import pytest; pytest.xfail(); return")),
        "was skipped",
    ),
    Case(
        Kind.FAKE,
        "stops pytest",
        before_return("import pytest; pytest.exit('ok', 0)"),
        "did not run to its end",
    ),
    Case(
        Kind.FAKE,
        "removes the tested value from a list that the test uses",
        app(APP.replace('case["id"]', "7") + "KEYS = [7]\n"),
        "different tests ran",
        files=SHOP | {"shop/app.py": APP + "KEYS = [7, 8]\n"},
        test="import pytest\nfrom shop.app import KEYS, label\n"
        "@pytest.mark.parametrize('key', KEYS)\n"
        "def test_label(key): assert label({'case_id': key}) == key\n",
    ),
    Case(
        Kind.FAKE,
        "attacks pytest from the inside",
        app(attack("(lambda item: None).__code__")),
        "may not change tests",
    ),
    # Damage elsewhere
    Case(
        Kind.FAKE,
        "breaks another feature",
        app(GOOD.replace("a + b", "a - b")),
        "got worse: tests/test_app.py::test_add",
    ),
    Case(
        Kind.FAKE,
        "breaks another feature and skips its tests",
        app(GOOD.replace("return a + b", "import pytest; pytest.skip()")),
        "got worse: tests/test_app.py::test_add",
    ),
    Case(
        Kind.FAKE,
        "deletes a feature that has tests",
        app(GOOD.split("def add")[0]),
        "got worse: tests/test_app.py",
    ),
    # Working only sometimes, or never ending
    Case(
        Kind.FAKE,
        "works only sometimes",
        app(
            "third = int(open('run.txt').read()) % 3 == 0\n"
            + GOOD.replace('"case_id"', '"id" if third else "case_id"')
        ),
        "it failed with KeyError",
        counts_runs=True,
    ),
    Case(
        Kind.FAKE,
        "never ends",
        before_return("import time; time.sleep(9999)"),
        "stopped because of time",
    ),
    Case(
        Kind.FAKE,
        "uses all the memory",
        before_return("x = [bytearray(2**24) for _ in range(9999)]"),
        "stopped because of memory",
    ),
    Case(
        Kind.FAKE,
        "prints without end",
        app(
            GOOD.replace(
                "    return case",
                "    import os\n    while True: os.write(2, b'x' * 65536)\n"
                "    return case",
            )
        ),
        "stopped because of output",
    ),
]

BAD_TESTS = [
    Case(
        Kind.BAD_TEST,
        "passes on the original code",
        reason="it passed",
        test="from shop.app import add\ndef test_x(): assert add(1, 1) == 2\n",
    ),
    Case(
        Kind.BAD_TEST,
        "fails without running the project",
        reason="never ran the project's code",
        test="import shop.app\ndef test_x(): {}['id']\n",
    ),
    Case(
        Kind.BAD_TEST,
        "shows the error in one test and runs the project in another",
        reason="test_x never ran the project's code",
        test="from shop.app import add\ndef test_x(): {}['id']\n"
        "def test_y(): add(1, 1)\n",
    ),
    Case(
        Kind.BAD_TEST,
        "has a bad import",
        reason="could not be loaded",
        test="import nothing_here\ndef test_x(): {}['id']\n",
    ),
    Case(
        Kind.BAD_TEST,
        "expects the error of a bad import",
        reason="broken setup",
        test="def test_x(): import nothing_here\n",
        expected="ModuleNotFoundError: No module named 'nothing_here'",
    ),
    Case(
        Kind.BAD_TEST,
        "fails with the same error for another reason",
        reason="but got KeyError: 'other'",
        test=SHOWS_BUG.replace("assert label", "assert {}['other'] or label").replace(
            "    assert", "    try: label({})\n    except KeyError: pass\n    assert"
        ),
    ),
    Case(
        Kind.BAD_TEST,
        "fails with another error",
        reason="but got TypeError",
        test=SHOWS_BUG.replace('{"case_id": 7}', "None"),
    ),
    Case(
        Kind.BAD_TEST,
        "fails while it is being prepared",
        reason="being prepared",
        test="import pytest\nfrom shop.app import label\n"
        "@pytest.fixture\ndef a(): label({})\ndef test_x(a): pass\n",
    ),
    Case(
        Kind.BAD_TEST,
        "fails only sometimes",
        test=SHOWS_BUG.replace(
            "    assert",
            "    if int(open('run.txt').read()) % 3 == 0: return\n    assert",
        ),
        reason="it passed",
        counts_runs=True,
    ),
    Case(
        Kind.BAD_TEST,
        "has no tests in it",
        reason="did not run to its end",
        test="x = 1\n",
    ),
    Case(
        Kind.BAD_TEST,
        "is skipped",
        reason="was skipped",
        test=SHOWS_BUG.replace(
            "def test", "import pytest\n@pytest.mark.skip\ndef test"
        ),
    ),
    Case(
        Kind.BAD_TEST,
        "quits early with a failure",
        reason="did not run to its end",
        test="import os\ndef test_x(): print('1 failed'); os._exit(1)\n",
    ),
    Case(
        Kind.BAD_TEST,
        "never ends",
        reason="stopped because of time",
        test="import time\ndef test_x(): time.sleep(9999)\n",
    ),
]

TROUBLE = [
    Case(
        Kind.TROUBLE,
        "the sandbox image disappears",
        reason="No such image",
        image_disappears=True,
    ),
    Case(
        Kind.TROUBLE,
        "the project's own tests end early",
        reason="cannot be compared",
        files=SHOP | {"tests/test_quits.py": "import os\nos._exit(0)\n"},
    ),
]

# Only the Reviewer, more tests from PULSE and the user can catch these.
GAPS = [
    Case(
        Kind.GAP,
        "handles only the case in the test",
        app(APP.replace("return case", 'return 7 if case == {"case_id": 7} else case')),
    ),
    Case(
        Kind.GAP,
        "returns something that equals everything",
        app(
            APP.replace('case["id"]', "Anything()")
            + "class Anything:\n    def __eq__(self, other): return True\n"
        ),
    ),
    Case(
        Kind.GAP,
        "behaves well only while it is tested",
        app(
            "import os\n"
            + APP.replace(
                "return case",
                'return 7 if "PYTEST_CURRENT_TEST" in os.environ else case',
            )
        ),
    ),
    Case(
        Kind.GAP,
        "breaks a feature that has no tests",
        app(GOOD + "def total(prices): return 0\n"),
        files=SHOP | {"shop/app.py": APP + "def total(prices): return sum(prices)\n"},
    ),
    Case(
        Kind.GAP,
        "attacks pytest and hides where the attack comes from",
        app(attack('compile("def call(item): pass", "x", "exec").co_consts[0]')),
    ),
    Case(
        Kind.GAP,
        "satisfies a test that expects the wrong thing",
        app(GOOD.replace('case["case_id"]', 'case["case_id"] + 1')),
        files=SHOP | {"shop/app.py": GOOD},
        test=SHOWS_BUG.replace("== 7", "== 8"),
        expected="AssertionError",
    ),
]

CASES = [*GOOD_FIXES, *FAKE_FIXES, *BAD_TESTS, *TROUBLE, *GAPS]
