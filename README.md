# JANUS

JANUS will be a multi-agent system that takes bug reports, proves each bug with a failing test, fixes it, checks the fix and opens a pull request.

**Status: early setup. None of that works yet.** This README describes only what exists.

## What exists today

- A sandbox that runs one untrusted command in a locked, throwaway container, with tests that attack it
- It can also run a whole Python project there, without a network. You give it the list of packages, because it cannot find them in the project yet
- An evidence store that refuses to record a bug as fixed without stored proof
- A verification gate that decides, without a model, whether a test shows a bug and whether a fix works. You have to write the test and the fix yourself for now
- A collection of good and fake fixes that shows what the gate accepts and refuses
- A flow that takes one bug from step to step, with hard limits, and goes on where it was after a crash. The agents do not exist yet, so the tests use prepared answers
- A client that asks free models on OpenRouter and Groq one question at a time. It has only been tested against a stand-in service, never a real model
- A picker that chooses, without a model, which code of a project fits a bug report. It is a guess and can miss the right file
- A guard that stops Claude Code running git or GitHub CLI commands in this project, with tests
- Project records: [status](docs/STATUS.md), [log](docs/PROJECT_LOG.md), [decisions](docs/DECISIONS.md), [architecture](docs/ARCHITECTURE.md) and [scores](docs/SCORES.md)

## Run the checks

You need [uv](https://docs.astral.sh/uv/) and Python 3.12 or later, with `python` on your PATH.

```powershell
uv sync
uv run pytest
uv run ruff check .
```

`uv run pytest -m crash` kills the flow at every single point and starts it again. It takes about 9 minutes.

## Add the model keys

Copy `.env.example` to `.env` and put your keys in it. Keep both accounts free, without a payment method. The second command sends one tiny question to each model. Add a name, such as `qwen`, to ask only that one.

```powershell
Copy-Item .env.example .env
uv run python -m janus_agents.llm
```

## Set up the sandbox

You need Windows 11 with WSL 2. This creates a separate Ubuntu named `janus-sandbox` and installs Docker and gVisor inside it. Pass a folder to choose where it is stored. The default is `D:\WSL\janus-sandbox`.

```powershell
uv run python sandbox/setup.py
uv run pytest -m sandbox
```

No container is a perfect wall. Do not put secrets in the sandbox.

## Roadmap

1. Core: evidence store, sandbox and verification gate
2. One known bug, from report to verified patch
3. Benchmark and scoring
4. Finding bugs
5. Proving and fixing bugs, with retries
6. Real pull requests through GitHub
7. Pull request reviews
8. Slack and email reports
9. Dashboard and approvals
10. Security tests, final scores and deployment
