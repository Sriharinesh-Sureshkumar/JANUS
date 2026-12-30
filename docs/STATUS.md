# Status

Read this first in every session. Updated 2026-12-30.

**Phase:** 1, the trusted core. Phase 0 is merged into `main`.

| Task | State |
|---|---|
| T1.1 Typed records and evidence store | Done, pushed to `build` |
| T1.2 Whole projects in the sandbox | Built, tested and reviewed. Waiting for commit and push |
| T1.3 Verification gate | Next |
| T1.4 Fake fixes the gate must refuse | Planned |
| T1.5 Flow that survives a crash | Planned |
| T1.6 Close the phase | Planned |

**Blocked:** nothing.

**Working style:** solo build, no deadline.

**Rules the gate must follow (T1.3)**

- Use the same image from `install_packages` before and after the fix, and store its fingerprint.
- Create each execution ID before the command runs.
- Refuse fixes that touch tests or test settings. The store only protects the proving tests themselves.
- Leave skipped tests out of the per-test results.
- Never record sandbox trouble as a refused fix. A fix gets one verdict per run.
- A test that showed the bug cannot be withdrawn during a run. If the test itself is wrong, escalate or start a new run.
- End a run with a fixed reason text, so the step can be repeated after a crash.

**Decisions still to come**

| Before | Decision |
|---|---|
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
