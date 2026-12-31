"""Reading an untrusted project from disk."""

import _winapi
import io
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from janus_agents import project
from janus_agents.project import ProjectError, fingerprint, read_project


def write(folder, *names, data=b"x"):
    for name in names:
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def test_files_come_back_exactly(tmp_path):
    raw = bytes(range(256)) + b"\r\n\t"
    write(tmp_path, "a.py", "src/pkg/b.py", "ü/नमस्ते.txt", "empty/.keep", data=raw)
    found = read_project(tmp_path)
    assert found.files == dict.fromkeys(
        ["a.py", "empty/.keep", "src/pkg/b.py", "ü/नमस्ते.txt"], raw
    )
    assert found.skipped == ()


def test_what_is_left_out_is_listed(tmp_path):
    write(tmp_path, "app.py", ".git/config", "node_modules/x.js", "a/__pycache__/x.pyc")
    write(tmp_path, "env1/pyvenv.cfg", "env1/Lib/x.py", "module/.git")
    found = read_project(tmp_path)
    assert list(found.files) == ["app.py"]
    assert found.skipped == (
        ".git/", "a/__pycache__/", "env1/", "module/.git", "node_modules/",
    )  # fmt: skip


SECRETS = [
    ".env", "sub/.ENV", ".env.local", ".env-local", ".env~", "prod.env", ".envrc",
    ".flaskenv", ".npmrc", ".pypirc", ".netrc", "id_rsa", "id_rsa.bak", "server.KEY",
    "credentials.json", "google-credentials.json", ".streamlit/secrets.toml",
    "conf/secrets.yml", ".git-credentials", ".secrets.toml", "main.tfstate",
    "deploy/credentials", "token.json", "tests/.env", "tests/id_ed25519",
]  # fmt: skip
NORMAL = [
    "app.py", ".env.example", "sub/.env.sample", "environment.py", "secrets.py",
    "credentials.py", "keys/a.py", ".environment.yml", "src/credentials/main.py",
    "certifi/cacert.pem", "tests/certs/server.key", "tests/certs/server.pem",
    "tests/data/service_account.json", "pkg/Tests/fixtures/test.env", "latest/x.py",
]  # fmt: skip


def test_secrets_are_left_out_and_normal_files_are_not(tmp_path):
    write(tmp_path, *SECRETS, *NORMAL)
    write(tmp_path, "b/.env/x.txt", ".envs/.production/.django", ".aws/config")
    write(tmp_path, ".ssh/x", ".docker/config.json")
    found = read_project(tmp_path)
    assert set(found.files) == set(NORMAL)
    folders = {"b/.env/", ".envs/", ".aws/", ".ssh/", ".docker/"}
    assert set(found.skipped) == {*SECRETS} | folders


def test_a_private_key_in_a_pem_file_is_left_out(tmp_path):
    key = b"-----BEGIN RSA PRIVATE KEY-----"
    write(tmp_path, "site.pem", "tests/site.pem", "app.py", data=key)
    found = read_project(tmp_path)
    assert set(found.files) == {"tests/site.pem", "app.py"}
    assert found.skipped == ("site.pem",)


def test_an_empty_folder_is_listed(tmp_path):
    write(tmp_path, "app.py")
    (tmp_path / "logs" / "old").mkdir(parents=True)
    assert read_project(tmp_path).skipped == ("logs/old/",)


def test_names_that_linux_cannot_hold_are_listed(tmp_path):
    write(tmp_path, "app.py", "\u0928" * 90, "\ud800x")
    found = read_project(tmp_path)
    assert list(found.files) == ["app.py"]
    assert found.skipped == ("?x", "\u0928" * 90)


class FakeEntry:
    """A kind of file that a test may not create on Windows."""

    name = "odd"

    def __init__(self, path, tag, is_link=False) -> None:
        self.path, self.is_link = str(path), is_link
        special = 0x400 if tag else 0
        self.facts = SimpleNamespace(st_file_attributes=special, st_reparse_tag=tag)

    def stat(self, follow_symlinks):
        return self.facts

    def is_symlink(self):
        return self.is_link

    def is_dir(self, follow_symlinks):
        return False

    def is_file(self):
        return True


@pytest.mark.parametrize(
    ("tag", "is_link", "copied"),
    [
        (0xA000001D, False, False),  # a link made by WSL
        (0xA000000C, True, False),  # a normal link
        (0, True, False),  # a link on Linux
        (0, False, True),
        (0x9000001A, False, True),  # OneDrive
        (0x9000601A, False, True),
    ],
)
def test_every_kind_of_link_is_listed(tmp_path, monkeypatch, tag, is_link, copied):
    write(tmp_path, "odd")
    entries = [FakeEntry(tmp_path / "odd", tag, is_link)]
    monkeypatch.setattr(project.os, "scandir", lambda _: nullcontext(entries))
    if copied:
        assert read_project(tmp_path).files == {"odd": b"x"}
    else:
        skipped = []
        assert list(project._walk(tmp_path, skipped)) == []
        assert skipped == ["odd"]


def test_links_are_not_followed(tmp_path):
    write(tmp_path, "private/key.txt", "project/app.py")
    link = tmp_path / "project" / "link"
    _winapi.CreateJunction(str(tmp_path / "private"), str(link))
    assert (link / "key.txt").read_bytes() == b"x"  # the link works
    found = read_project(tmp_path / "project")
    assert (list(found.files), found.skipped) == (["app.py"], ("link",))


def test_a_project_that_is_too_large_is_refused(tmp_path, monkeypatch):
    write(tmp_path, "a", "b", "c", data=b"12345")
    monkeypatch.setattr(project, "MAX_FILES", 3)
    monkeypatch.setattr(project, "MAX_BYTES", 15)
    assert len(read_project(tmp_path).files) == 3
    monkeypatch.setattr(project, "MAX_FILES", 2)
    with pytest.raises(ProjectError, match="over 2 files"):
        read_project(tmp_path)
    monkeypatch.setattr(project, "MAX_FILES", 3)
    monkeypatch.setattr(project, "MAX_BYTES", 14)
    with pytest.raises(ProjectError, match="14 bytes"):
        read_project(tmp_path)


def test_a_file_that_grows_while_it_is_read_is_still_limited(tmp_path, monkeypatch):
    write(tmp_path, "log", data=b"x" * 1000)
    asked = []

    class Growing(io.BytesIO):
        def read(self, size=-1):
            asked.append(size)
            return super().read(size)

    monkeypatch.setattr(project, "MAX_BYTES", 10)
    monkeypatch.setattr(
        project, "open", lambda *_: Growing(b"x" * 10**6), raising=False
    )
    with pytest.raises(ProjectError, match="10 bytes"):
        read_project(tmp_path)
    assert asked == [11]


def test_a_missing_or_empty_project_is_refused(tmp_path):
    with pytest.raises(ProjectError, match="could not be read"):
        read_project(tmp_path / "missing")
    with pytest.raises(ProjectError, match="No project files"):
        read_project(tmp_path)


def test_the_fingerprint_changes_with_any_name_or_content():
    files = {"a": b"1", "b": b"2"}
    same = fingerprint({"b": b"2", "a": b"1"})
    assert fingerprint(files) == same
    others = [
        {"a": b"1"},
        {"a": b"2", "b": b"1"},
        {"a": b"1", "c": b"2"},
        {"ab": b"12"},
    ]
    assert len({same, *map(fingerprint, others)}) == 5
