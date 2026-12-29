"""Tests for the hook that stops Claude running git or GitHub CLI commands.

The hook is started as a real process, using the exact command written in
.claude/settings.json, because its exit code is what allows (0) or blocks (2).
"""

import json
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SETTINGS = json.loads((ROOT / ".claude" / "settings.json").read_text("utf-8"))
GUARD_HOOK = {
    "type": "command",
    "command": "python",
    "args": ["-I", "${CLAUDE_PROJECT_DIR}/.claude/hooks/git_guard.py"],
    "timeout": 15,
    "onFailure": "block",
}
ALLOW, BLOCK = 0, 2


def run_guard(raw: bytes) -> subprocess.CompletedProcess:
    hook = SETTINGS["hooks"]["PreToolUse"][0]["hooks"][0]
    args = [a.replace("${CLAUDE_PROJECT_DIR}", str(ROOT)) for a in hook["args"]]
    return subprocess.run(
        [hook["command"], *args], input=raw, capture_output=True, timeout=30
    )


def check(command, tool="Bash", **extra) -> subprocess.CompletedProcess:
    event = {"tool_name": tool, "tool_input": {"command": command, **extra}}
    return run_guard(json.dumps(event).encode("utf-8"))


BLOCKED = [
    "git",
    "git status",
    "GIT STATUS",
    r"git -C D:\JANUS commit -m x",
    "git -c user.name=x push",
    "git.exe status",
    r'& "D:\Git\cmd\git.exe" status',
    r"D:\Git\cmd\git.exe status",
    "/usr/bin/git status",
    "cmd /c git status",
    "cmd /cgit status",
    "bash -c 'git status'",
    'bash -c"git status"',
    'wsl -- bash -lc "git push"',
    "echo ok && git push",
    "echo ok;git push",
    "echo ok\ngit push",
    "echo $(git rev-parse HEAD)",
    "FOO=1 git commit",
    "g'i't status",
    'g"i"t status',
    r"g\it status",
    "g`it status",
    "g^it status",
    "gi\\\nt status",
    "gi`\r\nt status",
    'bash -c"gi\\\nt status"',
    # An escaped line break or tab, written as text, directly before the name.
    r"bash -c $'echo ok\ngit push'",
    r"bash -c $'cd x\n\tgit push'",
    r"printf 'cd x\ngit push\n' | bash",
    'powershell -Command "echo ok`ngit push"',
    'Invoke-Expression "cd x`r`ngit push"',
    "Start-Process git -ArgumentList status",
    "git-upload-pack .",
    "git clone https://github.com/a/b",
    "gitk --all",
    "gh pr create",
    "gh.exe repo delete x",
    "cmd /kgit status",
    "git.cmd status",
    "docker run --rm alpine/git:latest status",
    # The encoded text says "git status".
    "powershell -EncodedCommand ZwBpAHQAIABzAHQAYQB0AHUAcwA=",
    "powershell.exe -NoProfile -enc ZwBpAHQAIABzAHQAYQB0AHUAcwA=",
    "powershell /enc ZwBpAHQAIABzAHQAYQB0AHUAcwA=",
    "pwsh -e 'ZwBpAHQAIABzAHQAYQB0AHUAcwA='",
    "pwsh -ec ZwBpAHQAIABzAHQAYQB0AHUAcwA=",
    "pwsh -enc $text",
]

ALLOWED = [
    "echo ok",
    "uv run pytest tests/test_git_guard.py -v",
    "cat .gitignore",
    "ls .git",
    "cat .github/workflows/ci.yml",
    "curl https://github.com/a/b.git",
    r'& "D:\Git\bin\bash.exe" --version',
    r"type D:\notes\readme.txt",
    "echo digit legit",
    "echo high through",
    "powershell -NoProfile -ExecutionPolicy Bypass -File x.ps1",
    'powershell -Command "Get-Content x.txt -Encoding utf8"',
    "powershell -File x.ps1 -Environment prod",
    'powershell -NoProfile -Command "uv pip install -e ."',
    'powershell -Command "docker run -e FOO=1 img"',
    'powershell -Command "robocopy a b /e"',
]


@pytest.mark.parametrize("tool", ["Bash", "PowerShell"])
@pytest.mark.parametrize("command", BLOCKED)
def test_blocks(command, tool):
    result = check(command, tool)
    assert result.returncode == BLOCK
    assert b"git guard" in result.stderr


@pytest.mark.parametrize("command", ALLOWED)
def test_allows(command):
    result = check(command)
    assert result.returncode == ALLOW, result.stderr


@pytest.mark.parametrize("text", ["powershell ", "powershell -e ", "g", "\\n", "git-"])
def test_long_commands_are_checked_quickly(text):
    # The hook has 15 seconds. A slow pattern would block harmless long commands.
    started = time.monotonic()
    check(text * (200_000 // len(text)))
    assert time.monotonic() - started < 5


def test_description_is_not_treated_as_a_command():
    assert check("echo ok", description="Check the git guard").returncode == ALLOW


def test_non_ascii_command_is_handled():
    assert check("echo வணக்கம்").returncode == ALLOW


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"not json",
        b"[]",
        b"null",
        b"\xff\xfe\x00",
        b"{}",
        b'{"tool_name": "Bash"}',
        b'{"tool_name": "Bash", "tool_input": {}}',
        b'{"tool_name": "Bash", "tool_input": {"command": ""}}',
        b'{"tool_name": "Bash", "tool_input": {"command": 5}}',
        b'{"tool_name": "Bash", "tool_input": {"command": ["git", "status"]}}',
    ],
)
def test_unreadable_input_blocks(raw):
    result = run_guard(raw)
    assert result.returncode == BLOCK
    assert b"could not check" in result.stderr


def test_worktree_creation_is_blocked():
    # Claude Code runs git itself to make a worktree, without a shell command.
    event = {"hook_event_name": "WorktreeCreate", "name": "bold-oak"}
    result = run_guard(json.dumps(event).encode("utf-8"))
    assert result.returncode == BLOCK
    assert b"worktree" in result.stderr


def test_settings_run_the_guard_on_every_route():
    assert SETTINGS["hooks"] == {
        "PreToolUse": [
            {
                "matcher": "Bash|PowerShell|Monitor|mcp__terminal__run_in_terminal",
                "hooks": [GUARD_HOOK],
            }
        ],
        "PreSkillShellCommand": [
            {"matcher": "Bash|PowerShell", "hooks": [GUARD_HOOK]}
        ],
        "WorktreeCreate": [{"hooks": [GUARD_HOOK]}],
    }


def test_settings_keep_the_permission_rules():
    permissions = SETTINGS["permissions"]
    assert {
        "Bash(git *)",
        "PowerShell(git *)",
        "Bash(gh *)",
        "PowerShell(gh *)",
        "EnterWorktree",
        "mcp__ccd_pr__set_auto_merge",
    } <= set(permissions["deny"])
    assert "Edit(/.claude/**)" in permissions["ask"]
