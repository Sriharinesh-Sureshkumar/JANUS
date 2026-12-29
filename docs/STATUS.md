# Status

Read this first in every session. Updated 2026-12-29.

**Phase:** 0, setup. No product code exists yet.

| Task | State |
|---|---|
| T0.1 Git guard | Done, pushed to `build` |
| T0.2 Repository skeleton | Done, pushed to `build` |
| T0.3 Reference clones, run by the user | Done. REPO_ASTRA left out by the user |
| T0.4 Reference audit | Approved by the user |
| T0.5 Close the phase | In progress. Waiting for D-007 |

**Blocked:** nothing.

**Open decisions**

- D-006: which jobs become agents. Due in the full build plan.
- What happens when the reviewer objects to a verified fix, and when an unproven bug is rejected rather than escalated. Due in the full build plan.
- D-007: where untrusted code runs. Due now.

**Questions waiting for the user**

| Question | Needed before |
|---|---|
| Solo or teammate | Full build plan |
| D-007, which also gives permission to install the choice | T0.5 |
| Weekly hours and deadline | Full build plan |
| Which OpenRouter, Groq or NVIDIA accounts exist (never paste keys) | Phase 2 |
