"""Block git and GitHub CLI commands that Claude tries to run.

Claude Code starts this script before each command and sends the details as JSON
on stdin. Exit code 0 lets the command continue to the normal permission checks.
Exit code 2 blocks it and shows Claude the message on stderr.

Anything unexpected also blocks. A standalone word "git" blocks too, even in a
search or a folder path, because a wrong block is cheaper than a missed one.

This guard stops mistakes. It cannot see git started inside a script, or a
command name that is assembled while running.
"""

import json
import re
import sys

ALLOW, BLOCK = 0, 2

# The name must stand alone, so .gitignore, github.com and D:\Git\bin do not match.
# cmd accepts "/c" and "/k" with no space after them, so those may come just before.
PROGRAM = re.compile(
    r"(?:(?<![\w.\-])|(?<=/c)|(?<=/k))"
    r"(?:git(?:k|-[a-z][\w\-]*)?|gh)(?:\.(?:exe|cmd|bat))?(?![\w.\-\\/])",
    re.IGNORECASE,
)
# PowerShell accepts any shortened form of -EncodedCommand, and also -ec. Other
# programs use -e too, so what follows must look like encoded text or a variable.
POWERSHELL = re.compile(r"powershell|pwsh", re.IGNORECASE)
ENCODED_NAMES = ["ec"] + ["encodedcommand"[:n] for n in range(1, 15)]
ENCODED = re.compile(
    rf"\s[-/](?:{'|'.join(ENCODED_NAMES)})[\s:]\s*(?:\$|[a-z0-9+/=]{{16}})",
    re.IGNORECASE,
)
LINE_CONTINUATION = re.compile(r"[\\`^]\r?\n")
WRITTEN_WHITESPACE = re.compile(r"[\\`][nrt]")
QUOTES_AND_ESCAPES = re.compile(r"[\"'`^]")


def readings(command: str) -> list[str]:
    """Return the ways a shell might read the text once quoting is removed."""
    joined = LINE_CONTINUATION.sub("", command)
    unquoted = QUOTES_AND_ESCAPES.sub("", joined)
    return [
        command,
        joined,
        # Text such as \n can become a real line break before the command runs.
        # This also blocks a few harmless paths, such as src\git\tests.
        WRITTEN_WHITESPACE.sub(" ", joined),
        unquoted,
        # Backslashes separate folders on Windows but escape letters in Bash.
        unquoted.replace("\\", ""),
    ]


def reason_to_block(command: str) -> str | None:
    for text in readings(command):
        if match := PROGRAM.search(text):
            return f"found '{match.group()}'. The user runs every git and gh command"
        if POWERSHELL.search(text) and ENCODED.search(text):
            return "encoded PowerShell commands cannot be checked"
    return None


def check_event(event: dict) -> str | None:
    if event.get("hook_event_name") == "WorktreeCreate":
        return "making a worktree runs git. The user runs every git command"
    command = event["tool_input"]["command"]
    if not isinstance(command, str) or not command.strip():
        raise ValueError("no command text")
    return reason_to_block(command)


def main() -> int:
    try:
        reason = check_event(json.loads(sys.stdin.buffer.read().decode("utf-8")))
    except Exception as error:
        reason = f"could not check the command ({type(error).__name__})"
    if reason is None:
        return ALLOW
    print(f"Blocked by the git guard: {reason}.", file=sys.stderr)
    return BLOCK


if __name__ == "__main__":
    sys.exit(main())
