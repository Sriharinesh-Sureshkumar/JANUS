# Decisions

Entries are never deleted. A changed decision is marked superseded and linked to its replacement.

| ID | Question | Choice | State |
|---|---|---|---|
| D-001 | Repo name and folder | `JANUS` in `D:\JANUS` | Decided |
| D-002 | What controls the flow | LangGraph | Decided |
| D-003 | Which models | Nemotron 3 Ultra plus Qwen3.8-27B, free tiers | Decided, to be confirmed by a test in Phase 2 |
| D-004 | How to handle free limits | Never pay | Decided |
| D-005 | What jobs JANUS needs | 13 jobs, 5 of them using a model | Decided |
| D-006 | Which jobs become agents | | Open, due in the full build plan |
| D-007 | Where untrusted code runs | Rootless Docker in its own WSL Ubuntu, on D: | Decided |
| D-008 | Is gVisor on by default | Yes, with plain Docker as backup | Decided |

In chat, D-004 was called D-003b, and D-005 and D-006 were both discussed as D-004.

---

## D-001: What is the repo called, and where does it live?

Date: 2026-12-29

- **A: `janus` in `D:\JANUS`.** Uses the current empty folder. Common name.
- **B: `janus-agents` in a new folder.** Easier to search for, but needs a move.

**Recommended:** A.
**User's choice:** `JANUS`. Taken to mean the current folder, `D:\JANUS`.
**User's reason:** not given.
**Note:** `janus` and `janus-core` are taken on PyPI, so the Python package will be `janus_agents`.

## D-002: What controls the flow between steps and resumes after a crash?

Date: 2026-12-29

First round:

- **A: Our own state machine.** State and evidence in one SQLite database, easy to explain. We write and test recovery.
- **B: LangGraph 1.3.6.** SQLite checkpoints and approval pauses. A second store to keep in sync with the evidence.
- **C: DBOS 3.9.0.** Strong recovery, but its docs require Postgres.

**Recommended:** A. **The user overruled this** and asked for framework options.

Second round:

- **A: LangGraph 1.3.6.** Loops, SQLite checkpoints and approval pauses. An interrupted step restarts from its beginning.
- **B: Google ADK 2.17.1.** SQLite sessions and resume. Gemini is the main focus, and tools may run twice.
- **C: CrewAI 1.15.56.** Quick start. Telemetry is on by default, and approval routing can use an LLM.
- **D: Pydantic AI 2.85.0.** Excellent typed output. Recovery in the middle of a step needs another engine.
- Checked but not offered: OpenAI Agents SDK (not a workflow engine) and Microsoft Agent Framework (no built-in SQLite storage).

**Recommended:** A.
**User's choice:** A, LangGraph.
**User's reason:** wants to use a framework.
**Conditions we attached:** LangGraph only controls the flow. The gate and evidence store stay plain code. We set our own retry caps, because its default limit is 10,007 steps. Every step must be safe to run twice.
**Would reopen it:** a crash test in Phase 1 shows that resume is unreliable.

## D-003: Which models?

Date: 2026-12-29

First round, on how to pay:

- **A: Free tiers.** No spend, but tight and unclear limits.
- **B: One cheap paid model.** Estimated at $2.50 to $6 per benchmark.
- **C: Two paid tiers.** Estimated at up to about $24 per benchmark.

**Recommended:** C. **The user overruled this:** free tiers only.

Second round, on which free models:

- **A: Nemotron 3 Ultra (OpenRouter) as main, Qwen3.8-27B (Groq) for short tasks.** GLM-5.3 joins the test.
- **B: Nemotron 3 Ultra only.** Simpler, but one shared limit and less independent reviews.
- **C: GLM-5.3 as main.** No published SWE-bench score found.
- Ruled out: gpt-oss-120b (weak score), Mistral (no free API use), GitHub Models (retired), Cerebras (trial needs a payment method), Gemini Flash (limits not published, and free prompts may be used to improve products).

**Recommended:** A.
**User's choice:** A.
**User's reason:** wants free models only, and the best one that fits.
**Unverified:** the benchmark scores come from different test setups. Whether OpenRouter's hosts keep prompts is not confirmed, so only public code is sent.
**Confirmed by:** a test on about five known bugs in Phase 2.

## D-004: How do we handle the free daily limit?

Date: 2026-12-29

OpenRouter allows 50 free requests a day, or 1,000 after buying $10 of credit once.

- **A: Start at $0, decide again in Phase 3.**
- **B: Always $0, with a smaller benchmark.**
- **C: Buy $10 of credit once.**

**Recommended:** A.
**User's choice:** stay completely free, and plan around that. Recorded as B.
**What follows from it:**

- A request budget per bug, enforced in code. Target: 20 or fewer.
- Runs pause at the daily limit and resume the next day.
- Development and automated tests use a fake model or recorded replies.
- A benchmark of about 10 bugs run twice takes about 8 days for each system compared. Scores will be less certain, and reported that way.
- One account per provider. No extra accounts to get around limits.

## D-005: What jobs does JANUS need done?

Date: 2026-12-29

First round, on which parts should be agents:

- **A: Four agents.** RADAR, PULSE, THRUST and a new Reviewer. The rest is plain code.
- **B: Seven agents.** The original five plus Intake and Reviewer.
- **C: The original five.** Intake goes to RADAR and review to PULSE.

**Recommended:** A. **The user deferred this**, to agree on the jobs first. See D-006.

Second round, on the job list:

- **A: Use the list of 13 jobs below.**
- **B: Add or change jobs.**
- **C: A smaller first version** with report, test, fix, verify and PR only.

**Recommended:** A.
**User's choice:** A.
**User's reason:** decide what is needed first, then make agents to match.

| # | Job | Done by |
|---|---|---|
| 1 | Receive a report, record its source, drop exact duplicates | Code |
| 2 | Turn messy text into a clean report | Model, one call |
| 3 | Map the repo and find its test command | Code |
| 4 | Scan for possible bugs | Code |
| 5 | Judge and rank candidates | Model |
| 6 | Write a test that shows the bug | Model, with retries |
| 7 | Run the test and check why it failed | Code |
| 8 | Write the fix | Model, with retries |
| 9 | Verify the fix and set the status | Code, the gate |
| 10 | Review the fix, or a human's PR | Model, separate from job 8 |
| 11 | Approve before anything goes public | User |
| 12 | Open the PR | Code |
| 13 | Score everything | Code |

## D-006: Which jobs become agents?

**Open.** To be decided in the full build plan, after the reference audit. Proposed rule: a job becomes an agent only if it needs its own context, permissions or retry loop.

## D-007: Where does untrusted code run?

Date: 2026-12-29

Every option hides behind one small sandbox interface in JANUS, so it can be replaced later.

- **A: Rootless Docker in its own WSL Ubuntu, stored on D:.** All needed limits are documented. Windows drives and Windows programs are switched off inside it. Most setup work.
- **B: Docker Desktop.** Easiest to install, and free for education. Its requirements page does not list Windows 11 Home.
- **C: `wslc`, the container tool built into WSL 3.0.5.** Nothing to install. Its `run` command has no read-only, process-count or no-new-privileges option.
- **D: Podman.** Podman Desktop's docs cover all Windows 11 editions. Less common than Docker, and its rootless default on Windows is not confirmed.

**Recommended:** A.
**User's choice:** A, then test adding gVisor.
**User's reason:** wants the sandbox to be as strong as possible.
**Would reopen it:** a Docker, gVisor or WSL update makes an attack test fail.
**Known limit:** no container is a perfect wall. All WSL systems on the PC share one Linux kernel.

## D-008: Is gVisor on by default?

Date: 2026-12-29

gVisor stands between the code and the Linux kernel. All 40 attack tests pass with and without it.

- **A: On by default, plain Docker when a project does not work with it.** Each run records which one was used, and a before and after pair must use the same one. Stronger wall. Slower with many small files. Its process limit is approximate, and it does not count threads.
- **B: Off by default, on when asked.** Fewer surprises with packages, exact process limit. Hostile code can reach the shared kernel more directly.
- **C: gVisor only.** Strongest and simplest rule. Projects that do not work with it cannot be tested at all.

**Recommended:** A.
**User's choice:** A.
**User's reason:** not given.
**Would reopen it:** many real projects fail under gVisor in Phase 2. Then B.
**Not built yet:** the rule that switches a project to plain Docker. For now the caller chooses, and every result records which one was used.
