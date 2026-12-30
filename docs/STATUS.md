# Status

Read this first in every session. Updated 2026-12-31.

**Phase:** 1, the trusted core. Phase 0 is merged into `main`.

| Task | State |
|---|---|
| T1.1 Typed records and evidence store | Done, pushed to `build` |
| T1.2 Whole projects in the sandbox | Done, pushed to `build` |
| T1.3 Verification gate | Done, pushed to `build` |
| T1.4 Fake fixes the gate must refuse | Done, pushed to `build` |
| T1.5 Flow that survives a crash | Built, tested and reviewed. Waiting for commit and push |
| T1.6 Close the phase | Next |

**Blocked:** nothing.

**Working style:** solo build, no deadline.

**Rules for the agents (Phase 2)**

- The function that asks a model must stop by itself after a few minutes, and raise `AskError` when it gets no reply.
- A test that showed the bug cannot be withdrawn during a run. If the test itself is wrong, escalate or start a new run.
- To go on after a crash, start the flow with the same image, runtime and import folders.

**Decisions still to come**

| Before | Decision |
|---|---|
| Phase 2 | If one fix always breaks its box: escalate the bug, as now, or set that fix aside and try the others |
| Phase 3 | Benchmark sources and licences, metrics and weights |
| Phase 4 | Which scanners |
| Phases 6 and 8 | How to connect to GitHub, Slack and email |
| Phase 9 | Dashboard design |
| Phase 10 | Free deployment |

**Postponed by the user until the whole pipeline works with real projects**

- Run real projects, with their packages, in the sandbox.
- Run `sandbox/setup.py` from nothing.
- Look again at the risk of Linux kernel flaws.

**Question waiting for the user**

- Which OpenRouter, Groq or NVIDIA accounts exist? Needed before Phase 2. Never paste keys.
