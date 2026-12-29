# Status

Read this first in every session. Updated 2026-12-29.

**Phase:** 0, setup. No product code exists yet.

| Task | State |
|---|---|
| T0.1 Git guard | Done, pushed to `build` |
| T0.2 Repository skeleton | Done, pushed to `build` |
| T0.3 Reference clones, run by the user | Done. REPO_ASTRA left out by the user |
| T0.4 Reference audit | Written and checked. Waiting for the user's approval, commit and push |
| T0.5 Close the phase | Next |

**Blocked:** nothing.

**Open decisions**

- D-006: which jobs become agents. Due in the full build plan.
- What happens when the reviewer objects to a verified fix, and when an unproven bug is rejected rather than escalated. Due in the full build plan.
- Sandbox runtime: Docker Desktop, or Docker Engine inside WSL2. Due in T0.5.

**Questions waiting for the user**

| Question | Needed before |
|---|---|
| Approval of the reference audit | T0.5 |
| Solo or teammate | Full build plan |
| May a container runtime be installed? | T0.5 |
| Weekly hours and deadline | Full build plan |
| Which OpenRouter, Groq or NVIDIA accounts exist (never paste keys) | Phase 2 |
