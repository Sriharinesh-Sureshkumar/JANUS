# Decisions

Entries are never deleted. A changed decision is marked superseded and linked to its replacement.

| ID | Question | Choice | State |
|---|---|---|---|
| D-001 | Repo name and folder | `JANUS` in `D:\JANUS` | Decided |
| D-002 | What controls the flow | LangGraph | Decided |
| D-003 | Which models | Nemotron 3 Ultra plus Qwen3.8-27B, free tiers | Decided, to be confirmed by a test in Phase 2 |
| D-004 | How to handle free limits | Never pay | Decided |
| D-005 | What jobs JANUS needs | 13 jobs, 5 of them using a model | Decided |
| D-006 | Which jobs become agents | PULSE, THRUST and the Reviewer | Decided |
| D-007 | Where untrusted code runs | Rootless Docker in its own WSL Ubuntu, on D: | Decided |
| D-008 | Is gVisor on by default | Yes, with plain Docker as backup | Decided |
| D-009 | What happens when a fix fails or the Reviewer objects | Short context for THRUST, no repeated paths, most trusted fix first | Decided |
| D-010 | What happens to unproven bugs | All of them come to the user, with a report | Decided |
| D-011 | Where evidence is stored | One SQLite database | Decided |
| D-012 | What happens to simple typos and errors | A direct report, without the agents | Decided |
| D-013 | Which bugs come first | The demo bug, then 4 real bugs from small open-source projects | Decided |
| D-014 | Which models take the test | Nemotron 3 Ultra, GLM-5.3 and INTELLECT-4 as main model, Qwen for short tasks | Decided |
| D-015 | How JANUS talks to the models | Our own small client | Decided |
| D-016 | Which code a model sees | Code picks the best matching files, up to a size limit | Decided until ORBIT exists |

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
**Result of that test (2026-12-31):** resume works after a kill at every tested point. LangGraph itself cannot go on from damaged progress, so our code notices that and begins again from the evidence store. The choice stays.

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

Date: 2026-12-29

A job becomes an agent only if it needs its own context, permissions or retry loop.

- **A: Three agents.** PULSE, THRUST and the Reviewer. The rest is plain code or single model calls. Fewest requests, but fewer agents than the original design.
- **B: Five agents.** Every job that uses a model, so Intake and RADAR too. More prompts and requests.
- **C: Seven agents.** Adds ORBIT and NOVA. Matches the original story, but neither needs a model. Most requests.

**Recommended:** A.
**User's choice:** matches A.

| Part | Built as |
|---|---|
| Intake | One model call |
| ORBIT | Code |
| RADAR | Code and model calls |
| PULSE | Agent. Writes several different failing tests, up to 4 |
| THRUST | Agent. Writes several fixes, up to 3 per request |
| Reviewer | Agent |
| NOVA | Code |

**User's reason:** not given.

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

## D-009: What happens when a fix fails, or the Reviewer objects?

Date: 2026-12-29

- **A: Proof reopens the fix, doubts go to the user.** A wrong opinion cannot block a good fix. Costs a few more requests.
- **B: Every objection goes to the user.** Simplest and safest, but long runs cannot finish alone.
- **C: Objections are only notes.** Cheapest, but a proven problem could still ship.

**Recommended:** A.
**User's choice:** the user set these rules:

- When a fix fails, the Reviewer gives THRUST enough context to solve it, not a report.
- THRUST may not take the same path again, or any earlier one.
- The fix that THRUST trusts most is tried first.
- The final report lists all of these decisions.

**From A, through the approved plan:** an objection proven by a failing test reopens the fix once. A doubt is shown to the user at approval.
**Limits in the plan:** PULSE gets 3 rounds. THRUST gets up to 2 more rounds after the first. Code refuses a fix that matches an earlier one, ignoring spacing and comments. Each bug stops at 20 model requests.
**Note:** THRUST's trust only sets the order. It never counts as proof.

## D-010: What happens to bugs that cannot be proven?

Date: 2026-12-29

- **A: It depends on who found the bug.** JANUS's own guesses are dropped, reports from people go to the user.
- **B: Always to the user.** Nothing gets lost, but scans could send many false alarms.
- **C: Always reject.** Simple, but real bugs that are hard to reproduce are thrown away.

**Recommended:** A.
**User's choice:** B. Bugs reported by people and bugs found by JANUS both come to the user, with the findings, the tries and the results.
**Agreed detail:** bugs JANUS found itself come as one list per scan.

## D-011: Where is evidence stored?

Date: 2026-12-29

- **A: One SQLite database.** Rules are enforced by the database. No server.
- **B: SQLite, with raw output in files.** Easy to open, but the two can get out of step after a crash.
- **C: JSON files.** Easy to read, no enforced rules.

**Recommended:** A.
**User's choice:** A, by approving the build plan, after asking whether it handles every kind of repository and free deployment.
**Why it is enough:** it stores JANUS's records, not the target project, so the kind of repository does not matter. JANUS runs on one machine at a time.
**Would reopen it:** JANUS has to run on several machines at once.

## D-012: What happens to simple typos and errors?

Date: 2026-12-29

**The user's own idea:** simple errors skip the agents and go straight into a report with the place and the correction.
**Rules in the approved plan:**

- Only what a tool detects exactly, such as a syntax error or an undefined name.
- Code picks the path, never a model. If there is any doubt, the bug takes the full path.
- The label is "suggested, not verified", because no test proved it.

## D-013: Which bugs do we use first?

Date: 2026-12-31

- **A: The demo bug, then 4 real bugs from small open-source projects.** Realistic, but they must be easy to install.
- **B: The demo bug, then 4 bugs we write.** Fast, but too easy, and we would write our own exam.
- **C: A public set of known bugs.** Ready-made, but models may have memorised the answers.

**Recommended:** A. **User's choice:** A.
**Would reopen it:** the open-source projects turn out to be hard to install.

## D-014: Which models take the test?

Date: 2026-12-31. This refines D-003.

- **A: Nemotron 3 Ultra, GLM-5.3 and INTELLECT-4 compete as main model. Qwen3.8-27B does short tasks.** About 60 to 100 requests, estimated.
- **B: Nemotron and GLM-5.3 only**, as agreed in D-003.
- **C: Nemotron without a contest.**

**Recommended:** A. **User's choice:** A.
**Checked on this day:** all three are listed as free by OpenRouter, which allows 50 free requests a day in total. Groq lists Qwen as a preview model, with 8,000 tokens a minute and probably 100 requests a day.
**Unverified:** whether the free services keep prompts or train on them. Only public code is sent.
**Would reopen it:** one of them is no longer free when the test starts.

## D-015: How does JANUS talk to the models?

Date: 2026-12-31

- **A: Our own small client**, on top of httpx. Full control of limits, retries and logging.
- **B: OpenAI's Python package.** Well tested, but its own retries must be switched off, or they use up requests that nobody counts.
- **C: LiteLLM.** Many services, but large.

**Recommended:** A. **User's choice:** A.
**Would reopen it:** many more services are needed.

## D-016: Which code does a model get to see?

Date: 2026-12-31

- **A: The user names the files.**
- **B: Code picks the files that match the report best, up to a size limit.** Uses no requests, but can miss the right file.
- **C: The whole project.** Only possible for small ones, and too big for Qwen.

**Recommended:** B, until ORBIT replaces it in Phase 4. **User's choice:** B.
**Would reopen it:** it often misses the right file.

## D-017: How does a model hand in a fix?

Date: 2026-12-31

- **A: Only the changed parts.** The model quotes the old text and gives the new text. Code puts it into the original file.
- **B: Complete files**, as before. Large files are shown in pieces, so the model could remove what it never saw.
- **C: A patch.** Models often get the line numbers wrong.

**Recommended:** A. **User's choice:** A.
**Would reopen it:** the free models often fail to copy the old text exactly.

**Minor calls in T2.3:** replies are JSON, and text around the JSON is ignored. Each run keeps its settings, report and patch in `var/`. If the model for short tasks fails, the main model gives the advice.

## D-018: Which 4 real bugs do we use?

Date: 2026-12-31. This fills in D-013.

- **A: boltons, sqlparse, icalendar and pyparsing.** From easy to hard, few packages to install.
- **B: humanize instead of pyparsing.** Easier, but it needs a file that is made during the build.
- **C: cattrs instead of one of them.** Needs more packages and special test settings.

**Recommended:** A. **User's choice:** A, and the download of the four projects.
**Checked on this day:** all four were fixed between July and November 2026. A model may still know the fixes, because they are public.
**Would reopen it:** a bug turns out to be unfair or too slow in the live runs.

**Minor calls in T2.4:** the projects are kept in `D:\caches\janus\bugs`, not in this repository. Reports and hidden checks are written by us, so nothing is copied from the projects, except the lines of the demo fix.
