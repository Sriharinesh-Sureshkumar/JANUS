# Architecture

Updated 2026-12-29.

## What exists

- `src/janus_agents`: an empty package
- `.claude/`: the git guard, a development tool that is not part of the product

## PLANNED

Nothing below is built. It records decisions D-002 to D-005 and may change in the full build plan.

```mermaid
flowchart TD
    A[Receive a report] --> B[Clean it up: model]
    B --> M[Map the repo, find its test command]
    N[Start a scan, no report needed] --> M
    M -- reported bug --> T[Write a failing test: model]
    M -- scan --> S[Scan for possible bugs]
    S --> R[Rank candidates: model]
    R --> T
    T --> C{Fails for the right reason?}
    C -- no, retry --> T
    C -- yes --> F[Write a fix: model]
    F --> G{Verification gate}
    G -- rejected, retry --> F
    G -- verified --> V[Independent review: model]
    V --> H{User approves?}
    H -- yes --> P[Open the pull request]
    C -- out of tries --> E[Reject or escalate, with evidence]
    G -- out of tries --> E
    H -- no --> E
```

- Steps marked "model" use an LLM. All other steps are plain code, except the user's approval.
- The gate is plain code and the only part that can set `verified_fixed`.
- LangGraph moves work between steps and saves progress in SQLite. Retry limits are set by our own code.
- The evidence store holds raw results. Every record links to one bug ID and one run ID.
- Not drawn: reviewing pull requests written by humans, and scoring. Both are planned.
- Still open: what happens when the reviewer objects to a verified fix, and when an unproven bug is rejected rather than escalated. Both are due in the full build plan.
- Which steps become agents is still open. See D-006 in [DECISIONS.md](DECISIONS.md).
