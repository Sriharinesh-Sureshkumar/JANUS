# Status

Read this first in every session. Updated 2026-12-31.

**Phase:** 2, one known bug from report to verified fix. Phases 0 and 1 are merged into `main`.

| Task | State |
|---|---|
| T2.1 Client that asks the models | Done, pushed to `build`. No real model asked yet |
| T2.2 Pick the code a model gets to see | Done, pushed to `build` |
| T2.3 The questions, and one command that runs a bug | Done, pushed to `build`. No real model asked yet |
| T2.4 The demo bug and 4 real bugs | Built, tested and reviewed. Waiting for commit and push |
| T2.5 The single agent to compare with | PLANNED |
| T2.6 Live runs and the test of the models | PLANNED |
| T2.7 Close the phase | PLANNED |

**Blocked:** nothing now.

**Needed from the user before the live runs (T2.6)**

- Both keys in `.env`.

The demo project is public: its page on GitHub opens without signing in (checked 2026-12-31).

**Working style:** solo build, no deadline.

**Rules for the agents (Phase 2)**

- The function that asks a model must always come back, and raise `AskError` when it gets no reply. `llm.py` does.
- What a model sees from `context.py` is for reading only. `changes.py` puts a fix into the original files.
- When the rules of the gate change, change the instructions in `questions.py` too. A model that follows them must not be refused.
- A test that showed the bug cannot be withdrawn during a run. If the test itself is wrong, escalate or start a new run.
- To go on after a stop, use `go-on`. It remembers the image, runtime and import folders.

**Not built yet, needed for real projects**

- Finding a project's packages. For now the caller gives the list.

**Decisions still to come**

| Before | Decision |
|---|---|
| After the first real runs | Whether 4 hours of working time per bug and 3 tries after trouble are right. They are settings of the flow |
| After the first real runs | Whether requests refused by a limit should count towards the 20 of a bug. They do now |
| After the first real runs | If one fix always breaks its box: escalate the bug, as now, or set that fix aside and try the others |
| Phase 3 | Benchmark sources and licences, metrics and weights |
| Phase 4 | Which scanners |
| Phases 6 and 8 | How to connect to GitHub, Slack and email |
| Phase 9 | Dashboard design |
| Phase 10 | Free deployment |

**Postponed by the user until the whole pipeline works with real projects**

- Run real projects, with their packages, in the sandbox.
- Run `sandbox/setup.py` from nothing.
- Look again at the risk of Linux kernel flaws.

**Model accounts for Phase 2**

- The user has OpenRouter and Groq accounts, which cover both models of D-003. No NVIDIA account is used.
- The keys go into `.env`, typed in by the user. Never paste them in chat.
