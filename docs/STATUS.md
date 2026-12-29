# Status

Read this first in every session. Updated 2026-12-29.

**Phase:** 0, setup. The sandbox is the only product code so far.

| Task | State |
|---|---|
| T0.1 Git guard | Done, pushed to `build` |
| T0.2 Repository skeleton | Done, pushed to `build` |
| T0.3 Reference clones, run by the user | Done. REPO_ASTRA left out by the user |
| T0.4 Reference audit | Approved by the user |
| T0.5 Close the phase | Sandbox built and tested. Waiting for commit and push, then the pull request to `main` |

**Blocked:** nothing.

**Open decisions**

- D-006: which jobs become agents. Due in the full build plan.
- What happens when the reviewer objects to a verified fix, and when an unproven bug is rejected rather than escalated. Due in the full build plan.

**Postponed by the user until the whole pipeline works with real projects**

- Run real projects, with their packages, in the sandbox.
- Run `sandbox/setup.py` from nothing.
- Look again at the risk of Linux kernel flaws.

**Questions waiting for the user**

| Question | Needed before |
|---|---|
| Solo or teammate | Full build plan |
| Weekly hours and deadline | Full build plan |
| Which OpenRouter, Groq or NVIDIA accounts exist (never paste keys) | Phase 2 |
