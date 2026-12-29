# Status

Read this first in every session. Updated 2026-12-29.

**Phase:** 0, setup. No product code exists yet.

| Task | State |
|---|---|
| T0.1 Git guard | Done, pushed to `build` |
| T0.2 Repository skeleton | Built and tested. Waiting for the user to commit and push |
| T0.3 Reference clones, run by the user | Next |
| T0.4 Reference audit | Not started |
| T0.5 Close the phase | Not started |

**Blocked:** nothing.

**Open decisions**

- D-006: which jobs become agents. Due in the full build plan.
- What happens when the reviewer objects to a verified fix, and when an unproven bug is rejected rather than escalated. Due in the full build plan.
- Sandbox runtime: Docker Desktop, or Docker Engine inside WSL2. Due in T0.5.

**Questions waiting for the user**

| Question | Needed before |
|---|---|
| Will the user run the reference clones? | T0.3 |
| Solo or teammate, and does the ASTRA owner agree to code reuse? | T0.4 |
| May a container runtime be installed? | T0.5 |
| Weekly hours and deadline | Full build plan |
| Which OpenRouter, Groq or NVIDIA accounts exist (never paste keys) | Phase 2 |
