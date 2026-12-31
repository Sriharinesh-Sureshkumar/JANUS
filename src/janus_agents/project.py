"""Reads a project from disk, so that its files can be copied into the sandbox.

The project is untrusted. Links are never followed, because one could point at a private
file outside the project. Files that usually hold secrets stay out too, but only by
their names, so a secret under an unusual name is not noticed. Whatever is left out is
listed, never dropped silently.
"""

import json
import os
import stat
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path

from janus_agents.models import sha256

MAX_FILES = 20_000
MAX_BYTES = 64 * 1024 * 1024

# Never the project's own code. Virtual environments are found by their contents.
_SKIP = {
    ".git", ".hg", ".svn", "node_modules", "__pycache__", ".tox", ".nox",
    ".pytest_cache", ".mypy_cache", ".ruff_cache",
}  # fmt: skip
_SECRETS = (
    ".env", ".env[-._~]*", ".envrc", ".envs", ".flaskenv", ".npmrc", ".pypirc",
    ".netrc", "_netrc", ".pgpass", ".my.cnf", ".htpasswd", ".git-credentials",
    ".secrets.*", ".vault-token", ".boto", ".s3cfg", ".dockercfg", "kubeconfig",
    ".aws", ".azure", ".docker", ".gcloud", ".gnupg", ".kube", ".ssh",
    "id_rsa*", "id_dsa*", "id_ecdsa*", "id_ed25519*", "*.ppk", "*.kdbx",
    "*.tfstate", "*.tfvars",
)  # fmt: skip
# These are normal in a folder for tests, and may also be a code folder's name.
_SECRETS_OUTSIDE_TESTS = (
    "*.env", "credentials", "*credentials*.json", "secrets.json", "secrets.toml",
    "secrets.y*ml", "client_secret*.json", "service[-_]account*.json", "token.json",
    "*.key", "*.p12", "*.pfx", "*.jks", "*.keystore",
)  # fmt: skip
_TEST_FOLDERS = {"test", "tests", "testing", "testdata", "fixtures"}
_EXAMPLES = (".example", ".sample", ".template", ".dist")
_CLOUD = 0x9000001A  # a OneDrive file, which is not a link


class ProjectError(RuntimeError):
    """The project could not be read, or is too large."""


@dataclass(frozen=True)
class Project:
    files: dict[str, bytes]  # paths use forward slashes
    skipped: tuple[str, ...]  # folders end with a slash


def read_project(folder: Path) -> Project:
    files: dict[str, bytes] = {}
    skipped: list[str] = []
    room = MAX_BYTES
    try:
        for name, path in _walk(folder, skipped):
            with open(path, "rb") as file:
                data = file.read(room + 1)  # it may have grown since it was found
            if _is_private_key(name, data):
                skipped.append(name)
                continue
            files[name] = data
            room -= len(data)
            if len(files) > MAX_FILES or room < 0:
                raise ProjectError(
                    f"The project has over {MAX_FILES} files or {MAX_BYTES} bytes"
                )
    except OSError as error:
        raise ProjectError(f"The project could not be read: {error}") from error
    if not files:
        raise ProjectError(f"No project files in {folder}")
    return Project(dict(sorted(files.items())), tuple(sorted(skipped)))


def _walk(root: Path, skipped: list[str]) -> Iterator[tuple[str, Path]]:
    folders = [("", root)]
    while folders:
        prefix, folder = folders.pop()
        with os.scandir(folder) as found:
            entries = list(found)
        if not entries and prefix:
            skipped.append(prefix)  # only files are copied, so an empty folder is lost
        for entry in entries:
            name, path = prefix + entry.name, Path(entry.path)
            is_folder = entry.is_dir(follow_symlinks=False)
            if _is_link(entry) or not (is_folder or entry.is_file()):
                skipped.append(_printable(name))
            elif _leave_out(name, is_folder) or (path / "pyvenv.cfg").exists():
                skipped.append(_printable(name) + "/" * is_folder)
            elif is_folder:
                folders.append((f"{name}/", path))
            else:
                yield name, path


def _is_link(entry: os.DirEntry) -> bool:
    """True for every kind of link that Windows knows, also those made by WSL."""
    facts = entry.stat(follow_symlinks=False)
    attributes = getattr(facts, "st_file_attributes", 0)
    is_special = attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
    return entry.is_symlink() or bool(
        is_special and facts.st_reparse_tag & 0xFFFF0FFF != _CLOUD
    )


def _in_tests(path: str) -> bool:
    return not _TEST_FOLDERS.isdisjoint(path.lower().split("/")[:-1])


def _leave_out(path: str, is_folder: bool) -> bool:
    name = path.split("/")[-1].lower()
    try:
        if len(name.encode()) > 255:  # longer than Linux allows
            return True
    except UnicodeEncodeError:
        return True
    patterns = _SECRETS
    if not is_folder and not _in_tests(path):
        patterns += _SECRETS_OUTSIDE_TESTS
    is_secret = any(fnmatchcase(name, pattern) for pattern in patterns)
    return name in _SKIP or (is_secret and not name.endswith(_EXAMPLES))


def _is_private_key(path: str, data: bytes) -> bool:
    """Most .pem files are public certificates, which programs need."""
    is_pem = path.lower().endswith(".pem") and not _in_tests(path)
    return is_pem and b"PRIVATE KEY" in data


def _printable(name: str) -> str:
    return name.encode("utf-8", "replace").decode()


def fingerprint(files: Mapping[str, bytes]) -> str:
    """The same names and contents always give the same fingerprint."""
    facts = sorted((name, sha256(data)) for name, data in files.items())
    return sha256(json.dumps(facts).encode())
