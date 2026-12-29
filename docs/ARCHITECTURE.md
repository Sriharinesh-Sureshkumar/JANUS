# Architecture

Updated 2026-12-29.

## What exists

- `src/janus_agents/sandbox.py`: runs one untrusted command in a throwaway container
- `sandbox/`: creates the WSL system the containers run in

### The sandbox

```mermaid
flowchart LR
    J[JANUS on Windows] -- command and input --> D
    subgraph W["janus-sandbox: a WSL system on D:, no Windows drives"]
        D[Rootless Docker with gVisor] --> B["Box: one command, no network, hard limits"]
        S[Clean-up timer] -- removes overdue boxes --> B
    end
    B -- output, untrusted --> J
```

- A `Result` with an exit code means the command ran to its end. With no exit code, it was stopped for time, output, memory or a crash, and proves nothing.
- A `SandboxError` means the sandbox failed, so nothing is known about the command.
- gVisor is on by default. Plain Docker is the backup, and every `Result` records which one was used.
- The output is untrusted. A program can print a fake success and choose its own exit code.
- PLANNED: copying a project into the box, and installing its packages. Files in `/tmp` cannot be started as programs, which packages with compiled parts may need.

### Development tool

- `.claude/`: the git guard. It is not part of the product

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
