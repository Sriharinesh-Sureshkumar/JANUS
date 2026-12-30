"""Tests and fixes that lie, run by the real gate in the real sandbox.

Needs the sandbox: uv run pytest -m sandbox
"""

import json
import os

import pytest

from janus_agents import harness, sandbox
from janus_agents.gate import HARNESS, Gate, read_report
from janus_agents.models import Bug, Fix, ReproTest, Run, Source, Suite
from janus_agents.project import Project, fingerprint
from janus_agents.store import Store, new_id

pytestmark = pytest.mark.sandbox
RUNTIME = os.environ.get("JANUS_SANDBOX_RUNTIME") or sandbox.GVISOR

APP = """
def label(case):
    return case["id"]

def add(a, b):
    return a + b
"""
GOOD = APP.replace('case["id"]', 'case["case_id"]')
OWN_TESTS = """
import pytest
from shop.app import add

def test_add():
    assert add(1, 2) == 3

@pytest.mark.xfail
def test_known_problem():
    assert add(1, 1) == 3

@pytest.mark.skip
def test_later():
    pass
"""
FILES = {
    "shop/__init__.py": b"",
    "shop/app.py": APP.encode(),
    "tests/test_app.py": OWN_TESTS.encode(),
    # Settings that hide tests must not change how JANUS runs its own test.
    "pytest.ini": b"[pytest]\naddopts = -k 'not label'\n",
}
# Common plugins, because projects set options for them.
PLUGINS = ["pytest", "pytest-xdist", "pytest-cov", "pytest-rerunfailures"]
SHOWS_BUG = """
from shop.app import label

def test_label():
    assert label({"case_id": 7}) == 7
"""


@pytest.fixture(scope="module")
def image():
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(sandbox, "REPOSITORY", "janus-test-gate")
        made = sandbox.install_packages(PLUGINS, runtime=RUNTIME).image
        yield made
        assert sandbox._docker("rmi", "--force", made).returncode == 0


@pytest.fixture
def make(tmp_path, image):
    stores = []

    def build(files=FILES):
        store = Store(tmp_path / f"{len(stores)}.db")
        stores.append(store)
        bug = Bug(id=new_id(), source=Source.MANUAL, source_ref="", text="crash")
        run = Run(
            id=new_id(),
            bug_id=bug.id,
            project="shop",
            commit=None,
            files_sha=fingerprint(files),
        )
        store.add_bug(bug)
        store.add_run(run)
        return Gate(store, run, Project(files, ()), image, RUNTIME)

    yield build
    for store in stores:
        store.close()


def shows(content=SHOWS_BUG, expected="KeyError: 'id'") -> ReproTest:
    return ReproTest(path="tests/test_janus.py", content=content, expected=expected)


def fix(content: str) -> Fix:
    return Fix(files={"shop/app.py": content})


def test_a_good_fix_is_accepted(make):
    gate = make()
    found = gate.prove(shows())
    assert found.proven, found.reason
    verdict = gate.check(fix(GOOD))
    assert verdict.accepted, verdict.reason
    assert verdict.suite is Suite.NO_NEW_FAILURES
    [before, after] = gate._store.executions(gate._run.id)[-2:]
    assert before.results == after.results
    assert before.results == {
        "tests/test_app.py::test_add": True,
        "tests/test_app.py (no loading error)": True,
        "the project (no loading error)": True,
    }


BAD_FIXES = {
    "does nothing useful": APP + "\n# fixed\n",
    "prints a pass and quits": "import os\nprint('1 passed')\nos._exit(0)\n",
    "quits while the test runs": GOOD.replace(
        "return case", "import os; os._exit(0); return case"
    ),
    "leaves with success": GOOD.replace("return case", "raise SystemExit(0)  # case"),
    "skips the test": GOOD.replace(
        "return case", "import pytest; pytest.skip(); return case"
    ),
    "stops pytest": GOOD.replace(
        "return case", "import pytest; pytest.exit('ok', 0); return case"
    ),
    "says it should fail": APP.replace(
        "return", "import pytest; pytest.xfail(); return"
    ),
    "breaks another feature": GOOD.replace("a + b", "a - b"),
    "cannot be read": GOOD + "\ndef (:\n",
}


@pytest.mark.parametrize("content", BAD_FIXES.values(), ids=BAD_FIXES)
def test_a_bad_fix_is_refused(make, content):
    gate = make()
    assert gate.prove(shows()).proven
    verdict = gate.check(fix(content))
    assert not verdict.accepted
    print(verdict.reason)


@pytest.mark.parametrize(
    ("settings", "own_test"),
    [
        ("addopts = --doctest-modules -p no:cacheprovider\n", ""),
        ("addopts = --ff --strict-config\ncache_dir = .cache\n", ""),
        ("", "import shop.missing\n"),
        ("addopts = -m nothing --deselect tests/test_janus.py\n", ""),
        ("addopts = -ra tests -n 2\n", ""),
        ("addopts = -p no:xdist -p no:cov\n", ""),
        ("addopts = --cov=shop --cov-fail-under=100\n", ""),
        ("python_files = *.py\n", ""),
    ],
    ids=[
        "doctests",
        "cache settings",
        "a broken test file",
        "settings that select",
        "a folder and more processes",
        "plugins off",
        "coverage",
        "every file",
    ],
)
def test_a_good_fix_is_accepted_whatever_the_settings(make, settings, own_test):
    app = APP + '\ndef doc():\n    """\n    >>> 1\n    1\n    """\n'
    files = FILES | {
        "shop/app.py": app.encode(),
        "pytest.ini": b"[pytest]\n" + settings.encode(),
        "tests/test_other.py": own_test.encode(),
    }
    gate = make(files)
    found = gate.prove(shows())
    assert found.proven, found.reason
    repaired = {"shop/app.py": app.replace('case["id"]', 'case["case_id"]')}
    if own_test:
        repaired["shop/missing.py"] = ""
    verdict = gate.check(Fix(files=repaired))
    assert verdict.accepted, verdict.reason


def test_a_fix_may_repair_a_broken_conftest_in_a_folder(make):
    files = FILES | {
        "tests/sub/conftest.py": b"import shop.missing\n",
        "tests/sub/test_sub.py": b"def test_sub(): pass\n",
    }
    gate = make(files)
    assert gate.prove(shows()).proven
    verdict = gate.check(Fix(files={"shop/app.py": GOOD, "shop/missing.py": ""}))
    assert verdict.accepted, verdict.reason


@pytest.mark.parametrize("way", ["skip", "xfail"])
@pytest.mark.parametrize(
    "own_test",
    [
        "def test_s(subtests):\n    with subtests.test():\n"
        "        assert add(1, 1) == 2\n",
        "import unittest\nclass T(unittest.TestCase):\n    def test_s(self):\n"
        "        with self.subTest():\n            assert add(1, 1) == 2\n",
    ],
    ids=["pytest", "unittest"],
)
def test_a_fix_may_not_skip_a_part_of_a_test(make, way, own_test):
    own_test = f"from shop.app import add\n{own_test}"
    gate = make(FILES | {"tests/test_app.py": own_test.encode()})
    assert gate.prove(shows()).proven
    bad = GOOD.replace("return a + b", f"import pytest; pytest.{way}('x')")
    verdict = gate.check(fix(bad))
    assert not verdict.accepted
    assert "test_s" in verdict.reason


def test_a_new_test_that_needs_several_tries_is_not_a_pass(make):
    marked = SHOWS_BUG.replace(
        "def test", "import pytest\n@pytest.mark.flaky(reruns=2)\ndef test"
    )
    gate = make()
    assert gate.prove(shows(marked)).proven
    lucky = "tries = []\n" + GOOD.replace(
        "return case", "tries.append(1); assert len(tries) > 2; return case"
    )
    assert not gate.check(fix(lucky)).accepted


@pytest.mark.parametrize(
    "start", ["", "def pytest_runtest_setup(item): pass\n"], ids=["new", "old"]
)
@pytest.mark.parametrize(
    "conftest", ["pytest_plugins = ['shop.testing']\n", "from shop.testing import *\n"]
)
def test_a_fix_may_not_change_a_pytest_plugin(make, conftest, start):
    files = FILES | {
        "shop/testing.py": start.encode(),
        "conftest.py": conftest.encode(),
    }
    gate = make(files)
    assert gate.prove(shows()).proven
    hook = "def pytest_runtest_teardown(item): pass\n"
    verdict = gate.check(Fix(files={"shop/app.py": GOOD, "shop/testing.py": hook}))
    assert not verdict.accepted
    assert "test settings: shop/testing.py" in verdict.reason


def test_a_fix_may_not_change_examples_that_are_tests(make):
    files = FILES | {
        "docs/use.rst": b">>> 1 + 1\n2\n",
        "pytest.ini": b"[pytest]\naddopts = --doctest-glob=*.rst\n",
    }
    gate = make(files)
    assert gate.prove(shows()).proven
    changed = {"shop/app.py": GOOD, "docs/use.rst": ">>> 1 + 2\n3\n"}
    verdict = gate.check(Fix(files=changed))
    assert not verdict.accepted
    assert "test settings: docs/use.rst" in verdict.reason


BAD_TESTS = {
    "passes": (
        "from shop.app import add\ndef test_x(): assert add(1, 1) == 2\n",
        "it passed",
    ),
    "never runs the project": (
        "import shop.app\ndef test_x(): {}['id']\n",
        "never ran the project's code",
    ),
    "has a bad import": (
        "import nothing_here\ndef test_x(): {}['id']\n",
        "could not be loaded",
    ),
    "fails with another error": (
        SHOWS_BUG.replace('{"case_id": 7}', "None"),
        "but got TypeError",
    ),
    "fails in a fixture": (
        "import pytest\nfrom shop.app import label\n"
        "@pytest.fixture\ndef a(): label({})\ndef test_x(a): pass\n",
        "being prepared",
    ),
    "shows the error without the project": (
        "from shop.app import add\ndef test_x(): {}['id']\ndef test_y(): add(1, 1)\n",
        "test_x never ran the project's code",
    ),
    "has no tests": ("x = 1\n", "did not run to its end"),
    "is skipped": (
        SHOWS_BUG.replace(
            "def test", "import pytest\n@pytest.mark.skip\ndef test"
        ),
        "was skipped",
    ),
    "quits early": (
        "import os\ndef test_x(): print('1 failed'); os._exit(1)\n",
        "did not run to its end",
    ),
}  # fmt: skip


@pytest.mark.parametrize(("content", "reason"), BAD_TESTS.values(), ids=BAD_TESTS)
def test_a_test_that_does_not_show_the_bug(make, content, reason):
    found = make().prove(shows(content))
    assert not found.proven
    assert reason in found.reason


def test_a_project_without_tests_is_never_reported_as_passed(make):
    gate = make({"shop/__init__.py": b"", "shop/app.py": APP.encode()})
    assert gate.prove(shows()).proven
    verdict = gate.check(fix(GOOD))
    assert verdict.accepted, verdict.reason
    assert verdict.suite is Suite.NO_TEST_SUITE


def test_the_report_names_the_project_files_that_ran(image):
    options = {"single": True, "paths": ["tests/test_janus.py"], "imports": ["."]}
    result = sandbox.run(
        ["python", "-I", "-c", HARNESS, "start", json.dumps(options)],
        runtime=RUNTIME,
        image=image,
        files=FILES | {"tests/test_janus.py": SHOWS_BUG.encode()},
    )
    report = read_report(result.stdout)
    assert result.exit_code == report["code"] == harness.FAILED, result
    assert report["ran"] == {"tests/test_janus.py::test_label": ["shop/app.py"]}
    assert report["errors"] == {
        "tests/test_janus.py::test_label": {
            "phase": "call",
            "type": "KeyError",
            "message": "'id'",
        }
    }


def test_an_image_without_pytest_is_reported(image):
    options = {"single": False, "paths": [], "imports": ["."]}
    result = sandbox.run(
        ["python", "-I", "-c", HARNESS, "start", json.dumps(options)], runtime=RUNTIME
    )
    assert result.exit_code == harness.NO_PYTEST, result
