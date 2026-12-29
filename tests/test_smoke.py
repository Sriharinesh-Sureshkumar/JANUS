"""Checks that the project installs and that its example settings hold no secrets."""

import tomllib
from importlib.metadata import version
from pathlib import Path

import janus_agents

ROOT = Path(__file__).resolve().parents[1]


def test_package_is_installed_from_src():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"]
    assert version("janus-agents") == project["version"]
    assert Path(janus_agents.__file__).parent == ROOT / "src" / "janus_agents"


def test_env_example_has_names_but_no_values():
    names, names_with_values = [], []
    for line in (ROOT / ".env.example").read_text("utf-8").splitlines():
        # Commented-out settings count too, because a key could hide there.
        name, separator, value = line.lstrip("# ").partition("=")
        if separator:
            names.append(name.strip())
            if value.strip():
                names_with_values.append(name.strip())
    assert names
    # Compare names only. Pytest prints what it compares, so a key must not be in it.
    assert names_with_values == []
