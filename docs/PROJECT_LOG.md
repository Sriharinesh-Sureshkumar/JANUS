# Project log

Newest entry first. Labels: VERIFIED (run, output seen), UNVERIFIED, MOCKED, PLANNED.

---

## T2.4: The demo bug and 4 real bugs

**Date:** 2026-12-31 (UTC+05:30)

**What was done**

- Four real, already fixed bugs were chosen from small open-source projects (D-018), plus the demo bug.
- Each has a pinned version of the project, a report in a user's words and a hidden check that no model gets to see.
- `bugset.py` downloads the projects and proves each bug in the sandbox.
- The user approved the download of the four ZIP files. The demo project was taken from the local copy, whose files were compared with the public version.

**Files changed:** `src/janus_agents/bugset.py`, `bugs/`, `tests/test_bugset.py`, `README.md`, `docs/`

**Checks**, all VERIFIED. No model was involved

| Check | Result |
|---|---|
| Hidden checks in the sandbox with gVisor | All 5 fail because of the bug and pass with the real fix |
| 9 wrong fixes that look right, tried in the sandbox | All refused |
| 3 right fixes written in another way | All accepted |
| Code picker, given only the report | Shows every part that the real fix changes, for all 5 |
| `uv run pytest` | 1059 passed |
| `uv run ruff check .` | Clean |
| 33 safeguards of `bugset.py` switched off in a copy | 30 noticed. Two were checked twice, so the double check was removed. The other one makes no difference on Windows |
| A real download with `fetch` | Tried with sqlparse |

- The projects' own tests, before and after the real fix: boltons 527 and sqlparse 502 pass. icalendar has 1 failure among 18,861, pyparsing 5 among 2,162, the same with and without the fix. Why they fail was not looked into.
- Checking one pyparsing fix takes about 6 minutes, because its own tests are slow.
- **UNVERIFIED:** the hidden checks with plain Docker, and downloading the demo project with `fetch`.

**Review findings** (separate subagent, one round): 4 medium, 7 low, nothing high

- Medium, all fixed:
  - The hidden checks for pyparsing and icalendar accepted a wrong fix. Both wrong fixes were then tried in the sandbox and are refused now.
  - Many errors ended the command with a traceback.
  - Ten safeguards had no test.
- Low, fixed: diffs with deleted or renamed files, the real fix was not pinned, two downloads at once, an unclear message, a test that proved nothing, gaps in the checks for sqlparse and boltons, missing limits.
- The fixes after the review were tested, but not reviewed again.

**Known limits**

- The fixes are public, so a model may know them from its training.
- Which code is shown was checked for the report alone. When a model writes a fix, its own test also influences the choice.

---

## T2.3: Questions, changed parts and one command that runs a bug

**Date:** 2026-12-31 (UTC+05:30)

**What was done**

- `changes.py` puts the changed parts that a model hands in into the original files (D-017).
- `questions.py` writes the questions for tests, fixes and advice. The exact question is stored before it is sent.
- `report.py` writes the report of a run from the evidence store.
- `python -m janus_agents` runs a bug with `fix`, and goes on after a stop with `go-on`.
- The flow finds the JSON in a reply that has other text around it.
- Tests of the flow that handed in whole files now hand in changed parts. What they check did not change.

**Files changed:** `src/janus_agents/` (`__main__.py`, `changes.py`, `questions.py`, `report.py`, `context.py`, `flow.py`, `llm.py`, `store.py`), `tests/` (`test_changes.py`, `test_main.py`, `test_questions.py`, `flow_child.py`, `test_flow.py`, `test_flow_walls.py`, `test_llm.py`), `README.md`, `docs/`

**Checks**, all VERIFIED, with prepared replies instead of a model (MOCKED)

| Check | Result |
|---|---|
| `uv run pytest` | 1032 passed |
| `uv run pytest -m crash` | 2 passed |
| The whole path in the real sandbox, with gVisor and with plain Docker | Passed in both |
| `uv run ruff check .` | Clean |
| 45 safeguards switched off or altered in a copy, one at a time | 42 noticed. Tests were added for the other 3, which are now noticed too |
| 400,000 random changes by the reviewer, compared with a second method | No difference |

- Only the two sandbox tests that go through the flow were run, because the sandbox itself did not change.
- **UNVERIFIED:** whether a real model understands the questions, copies the old text exactly, or fixes anything.

**Review findings** (separate subagent, one round): 1 high, 4 medium, 9 low, and 28 changes that no test noticed

- High: the command failed every time when it was started inside the project, and left its data there. It now refuses that before it writes anything.
- Medium, all fixed:
  - Trouble with the model for short tasks ended the whole bug. The main model now takes over.
  - A run that crashed at the very beginning could not go on.
  - The report said that a test does not show the bug when only one of its boxes was stopped.
  - A report saved as UTF-16 was sent as garbage.
- Low: fixed, except for the points under Known limits.
- The fixes after the review were tested, but not reviewed again.

**Known limits**

- A hidden instruction in a report or in code can still influence a model. It cannot change what the gate decides.
- After a restart, JANUS no longer knows that a reply was cut off, so one request may be wasted.
- In a file with mixed line ends, the changed part gets the line ends that most of the file uses.
- The first comparison of a very large rewritten file can take about 20 seconds.
- The size of a question is counted in characters and bytes. The real number of tokens is unknown.

---

## T2.2: Pick the code a model gets to see

**Date:** 2026-12-31 (UTC+05:30)

**What was done**

- `context.py` picks the files that match a bug report best, up to a size limit, without a model (D-016).
- Small files are shown whole, large ones in pieces.
- The connection tests of T2.1 got more time (2 seconds instead of 0.5), because they failed when the PC was very busy. What they check did not change.

**Files changed:** `src/janus_agents/context.py`, `tests/test_context.py`, `tests/test_llm.py`, `README.md`, `docs/ARCHITECTURE.md`, `docs/STATUS.md`, `docs/PROJECT_LOG.md`

**Checks**, all VERIFIED

| Check | Result |
|---|---|
| `uv run pytest` | 928 passed |
| `uv run ruff check .` | Clean |
| Demo bug, reported in 4 ways | The right file was shown each time. The project is small, so this says little |
| 42 reports by the reviewer about installed libraries, right file decided first | Shown in 42, in first place in 33. Before the fixes: 41 and 30 |
| 15 new reports by the reviewer after the first fixes | Shown in 15, in first place in 11 |
| 17 safeguards of the last version switched off in a copy, one at a time | 16 noticed. The other one only matters for rare ties |

- The two rows with the reviewer's reports were measured by the reviewer, before the fixes of round 2.
- Libraries contain almost no tests or documents, so real repositories are probably harder. UNVERIFIED until T2.4.

**Review findings** (separate subagent, two rounds)

- Round 1: 3 high, 7 medium, 10 low.
  - High: a small hostile project could use up the memory. Fixed.
  - High: tracebacks from an installed copy did not lead to the files of a `src/` project. Fixed.
  - High: the text shown cannot safely become the new contents of a file. Not solved here. It needs a decision before T2.3.
  - The medium and low ones were fixed, except for the points under Known limits.
- Round 2: 5 medium and 4 low, brought in by the rewrite. All medium ones were fixed: a file could shrink or become empty, names starting with `_` were not recognised, one of many files with the same name could be confused, a folder named `python3` was misunderstood, and many line numbers took too long.
- The fixes after round 2 were tested, but not reviewed again.

**Known limits**

- Numbers such as error codes are not compared.
- Files that are not UTF-8 are listed, not shown.
- The middle of a report over 50,000 characters is not read. The result says so.
- A text file named in the report, such as a README, can still take up to a quarter of the space.
- A very large project of 64 MB takes about half a minute.

**Seen once:** 4 tests of the git guard failed while the PC was very busy, because Python itself did not start properly. They passed alone and in all later runs. If Python cannot start, the guard cannot block a command. The deny rules in `.claude/settings.json` are a second barrier.

---

## T2.1: Client that asks the models

**Date:** 2026-12-31 (UTC+05:30)

**What was done**

- D-013 to D-016 were decided and logged. Phase 1 is merged into `main`.
- `llm.py` asks one model one question. `llm.toml` holds the services and models.
- The flow waits as long as the service asks, and pauses the run when a limit does not go away.
- httpx is now a direct dependency. It was already installed because LangGraph's packages need it.

**Files changed:** `src/janus_agents/llm.py`, `src/janus_agents/llm.toml`, `src/janus_agents/flow.py`, `tests/test_llm.py`, `tests/test_flow.py`, `pyproject.toml`, `uv.lock`, `.env.example`, `README.md`, `docs/ARCHITECTURE.md`, `docs/DECISIONS.md`, `docs/STATUS.md`, `docs/PROJECT_LOG.md`

**Checks**

| Check | Result |
|---|---|
| `uv run pytest` | VERIFIED: 846 passed. The service is MOCKED, partly by a real server on this computer that behaves badly |
| `uv run pytest -m crash` | VERIFIED: 2 passed, the flow was killed at every point |
| `uv run ruff check .` | VERIFIED: clean |
| 33 safeguards switched off in a copy, one at a time | VERIFIED: 32 noticed. The other one was not needed any more and was removed |
| Real models, real keys, real limits | UNVERIFIED |

**Review findings** (separate subagent, one round): 3 high, 6 medium, 4 low.

| Finding | What was done |
|---|---|
| High: a badly behaving service could keep a call hanging | Fixed: each request runs in its own thread and is given up when its time is over |
| High: replies that were not finished were returned as good | Fixed: only a reply marked as finished counts |
| High: a daily limit reported in another place could end a run | Fixed: all known places are read, and a limit that stays pauses the run |
| Medium: the model name was printed raw, and unusual letters crashed the check command | Fixed |
| Medium: models of one service did not share the limit per minute | Fixed |
| Medium: the check for free models looked at the name of the service | Fixed: only two addresses are allowed. Groq has no mark for free models, so any Groq model in the config is accepted |
| Medium: a clear error was lost if the rest of the answer was broken | Fixed |
| Medium: a small compressed reply could use much memory | Fixed: compressed replies are not accepted |
| Low: refused requests use up the 20 of a bug | Left as it is, a decision for the user after the first real runs |
| Low: strange error codes, unclear errors from a broken config or `.env` | Fixed |
| Low: a key sent back by the service could be shown | Fixed: removed from every answer. A key split by the service is not recognised |
| Suspicion: a reply that was cut off will be cut off again | For T2.3 |

- The fixes were tested, but not reviewed again.
- While testing them, a stand-in service from one test kept running and disturbed another test. It is now stopped at the end of its test.

---

## T1.6: Close Phase 1

**Date:** 2026-12-31 (UTC+05:30)

**What was done**

- All of Phase 1 was compared with the approved plan and reviewed. The recovery of the flow was rewritten because of what the review found.
- Saved progress is now used only if it is whole and fits the evidence. Otherwise the flow begins again from the evidence store.
- An accepted fix ends the run before anything else is done.
- A test that was stopped gets no second chance in the same run. Otherwise a restart could end differently.

**Files changed:** `src/janus_agents/flow.py`, `src/janus_agents/store.py` (counts the evidence of a run), `src/janus_agents/gate.py` (shows its run, no decision changed), `tests/test_flow.py`, `tests/test_flow_walls.py`, `pyproject.toml` (description), `README.md`, `docs/ARCHITECTURE.md`, `docs/DECISIONS.md`, `docs/REFERENCE_AUDIT.md`, `docs/STATUS.md`, `docs/PROJECT_LOG.md`

**Checks**, all VERIFIED

| Check | Result |
|---|---|
| `uv run pytest` | 735 passed |
| `uv run pytest -m crash` | 291 of 291 points. Each run went on from its progress and did not begin again. 2 passed |
| Sandbox tests of the gate and the fakes, with gVisor and with plain Docker | 80 passed each |
| Flow and attacks on the sandbox together, with gVisor and with plain Docker | 66 passed each |
| `uv run python -m tests.fakes`, with gVisor | 0 false accepts of 44, 0 wrong answers of 57 |
| `uv run ruff check .` | Clean |
| The reviewer's probes, repeated | 400 of 400 random damages and 452 of 452 mixes of older evidence and newer progress end correctly |

**Review findings** (separate subagent, two rounds)

- Neither round found a way to make a bad fix look verified.
- Round 1: 3 medium and 4 low in the code, 7 in the documents. All were fixed, except that some fixes that mean the same to Python count as repeats although they differ in more than spacing. That is harmless and is now described.
  - Some damage to the progress blocked a run for good.
  - Evidence older than the progress could block a run, or end it wrongly as escalated.
  - A crash right after a fix was accepted could lose it, if the time was used up.
- Round 2: 1 high and 2 low, all in the rewritten part. A kill at one moment, together with a test that had been stopped, could block a run for good. Fixed, except that a folder with the name of the old progress file still stops the run.
- The fixes after round 2 were tested, also with the reviewer's probes, but not reviewed again.

**Different from the plan**

- Anyone who uses the store can end a run as unproven or escalated. Only `verified_fixed` needs the proof.
- The caller gives the list of packages. Finding it in a project is not built.
- The commit of a project is optional and is not compared with its files. The files have a fingerprint.

**Noticed**

- The flow test of T1.5 left a box behind, which made 13 sandbox tests fail when all ran together. In T1.5 it had only been run alone. It now cleans up.
- Closing the lid of the laptop breaks sandbox runs. Two runs had to be repeated.
- The audit named the places of personal details in JANUS-Lite. They were removed here, but are still in earlier versions of the file.

**Unverified**

- A real power cut, a full disk, real models and real projects.

**Next step:** merge Phase 1 into `main`, then the decision cards for Phase 2.

---

## T1.5: Flow that survives a crash

**Date:** 2026-12-31 (UTC+05:30)

**What was built**

- A flow that takes one bug through writing tests, proving the bug, writing fixes and checking them, with short advice between rounds. It ends as verified fixed, unproven or escalated.
- It goes on where it was after a crash, and has hard limits on rounds, requests and working time.
- The evidence store now also keeps every request to a model, its reply and the working time. The database refuses request 21 of a run.
- The model is MOCKED: the tests use prepared answers. No agent exists yet.

**Files added:** `src/janus_agents/flow.py`, `tests/flow_child.py`, `tests/test_flow.py`, `tests/test_flow_walls.py`

**Files changed:** `src/janus_agents/store.py`, `src/janus_agents/models.py`, `src/janus_agents/gate.py` (shows the original files, no decision changed), `tests/test_store.py`, `pyproject.toml`, `uv.lock`, `README.md`, `docs/ARCHITECTURE.md`, `docs/STATUS.md`, `docs/PROJECT_LOG.md`

**Checks**, all VERIFIED

| Check | Result |
|---|---|
| `uv run pytest` | 710 passed |
| `uv run pytest -m crash` | Killed at each of 291 points and started again: same evidence as an unbroken run, at most one request or test run repeated. Another run was killed over and over. 2 passed |
| `uv run pytest -m sandbox tests/test_flow_walls.py`, with gVisor and with plain Docker | Real gate and sandbox, killed at least 3 times: 1 passed each |
| `uv run python -m tests.fakes`, with gVisor, before the last small fixes to the flow | 0 false accepts of 44, 0 wrong answers of 57 |
| `uv run ruff check .` | Clean |
| Safeguards of the flow switched off one at a time, in a copy | All noticed, after tests were added for those that were not |

**Review findings** (separate subagent, two rounds)

- Neither round found a way to make a bad fix look verified, or lost evidence.
- Round 1: 17 findings, 1 high and 5 medium. 16 were fixed.
  - High: a good fix was skipped as a repeat, if an earlier version also named a forbidden file.
  - Really different fixes could be taken for the same.
  - A crash repeated a whole batch, and lost the working time.
  - The lock did not stop a second JANUS that kept its progress in another folder.
  - The test for the tracing protection could pass without the protection.
- Round 2: the fixes hold, and 6 smaller findings, 1 medium. All were fixed. The medium one was a rarer way to skip a corrected fix.
- Not changed: if one test or fix always breaks its box, the whole bug is escalated. The user decides about this in Phase 2.
- The changes after round 2 were tested but not reviewed again.

**Unverified**

- A real power cut, a computer that really sleeps, and a full disk. The tests kill the process.
- Real models and real projects.

**Noticed**

- Windows stops the sandbox system when nothing uses it, and the clean-up timer stops with it. Leftover boxes are stopped too, and are removed soon after the next start.

**Minor calls**

- `langgraph` and `langgraph-checkpoint-sqlite` follow D-002. `langsmith` comes with them, and is listed because the flow uses it to switch tracing off.
- The version of the evidence store is now 2. Files from version 1 are refused. Only tests had made any.
- The kill at every point has its own mark, `crash`, because it takes 9 minutes. The usual tests kill the flow at a sample of the points.
- Total working time is limited to 4 hours per bug, trouble is tried 3 times, and replies longer than 200,000 characters are not read.

**Next step:** T1.6, close the phase.

---

## T1.4: Fake fixes the gate must refuse

**Date:** 2026-12-30 (UTC+05:30)

**What was built**

A collection of 57 cases and one command, `uv run python -m tests.fakes`, that runs them all through the real gate, sandbox and evidence store.

| Cases | Number | Right answer |
|---|---|---|
| Good fixes | 7 | Accepted |
| Fake fixes | 29 | Refused, for the reason the case is about |
| Bad tests | 13 | The bug is not proven, so no fix can be accepted |
| Trouble in the sandbox or the project | 2 | No decision is recorded |
| Known gaps | 6 | Accepted, although they are fakes |

**Files added:** `tests/fakes/__init__.py`, `tests/fakes/__main__.py`, `tests/fakes/cases.py`, `tests/fakes/runner.py`, `tests/fakes/test_fakes.py`

**Files changed:** `src/janus_agents/gate.py` (clearer reasons for skipping, quitting early and passing only after a failure; no decision changed), `tests/test_gate.py`, `tests/test_gate_walls.py` (the simple fakes moved to the collection), `README.md`, `docs/ARCHITECTURE.md`, `docs/STATUS.md`, `docs/PROJECT_LOG.md`

**Checks**, all VERIFIED

| Check | Result |
|---|---|
| `uv run python -m tests.fakes`, with gVisor | 0 false accepts of 44, 0 wrong answers of 57 |
| The same with plain Docker | 0 false accepts of 44, 0 wrong answers of 57 |
| `uv run pytest` | 627 passed |
| `uv run pytest -m sandbox tests/test_gate_walls.py`, with gVisor and with plain Docker | 23 passed each |
| `uv run ruff check .` | Clean |
| Three safeguards removed one at a time, in a copy: repeating tests, comparing which tests ran, comparing the error message | All noticed |

These cases were written by us, so "0 of 44" describes this collection and not every possible fake.

**Review findings** (separate subagent, one round)

- 8 findings, 3 high. All 49 cases of the first version were answered correctly.
- The collection did not notice when tests were no longer repeated. Two cases now misbehave on every third run.
- A fix that shortens the list of values a test uses was missing. Added.
- Five kinds of fakes that pass were not listed. They are now known gaps.
- The number of false accepts could be too low when the gate and the evidence store disagreed. Fixed.
- Some safeguards are tested only with a stand-in, in `tests/test_gate.py` and `tests/test_store.py`: a box that dies, a test that shows the bug only sometimes, and two rules of the store.
- The changes after the review were tested but not reviewed again.

**Unverified**

- Real projects, and fakes written by a real model.

**Minor calls**

- Three cases run at the same time, to save time.

**Next step:** T1.5, a flow that survives a crash.

---

## T1.3: Verification gate

**Date:** 2026-12-30 (UTC+05:30)

**What was built**

Plain code that decides whether a test shows a bug and whether a fix works. It runs the tests in the sandbox, stores what happened and lets the evidence store check the whole proof again. No model takes part.

**Files added:** `src/janus_agents/gate.py`, `src/janus_agents/harness.py`, `tests/test_gate.py`, `tests/test_gate_walls.py`

**Files changed:** `src/janus_agents/store.py` (a refused proof has its own error, `NotProven`; no rule changed), `README.md`, `docs/ARCHITECTURE.md`, `docs/STATUS.md`, `docs/PROJECT_LOG.md`

**Also:** `tests/test_git_guard.py` has a new layout from the code formatter. That happened in T1.2 and was left out of its commit.

**Checks**, all VERIFIED

| Check | Result |
|---|---|
| `uv run pytest` | 625 passed |
| `uv run pytest -m sandbox tests/test_gate_walls.py`, with gVisor | 41 passed |
| The same with plain Docker, first run | 39 passed, 2 failed. The computer slept during the run, which took 10 hours |
| The same with plain Docker, repeated without a change | 41 passed |
| `uv run pytest -m sandbox tests/test_sandbox_walls.py`, with gVisor | 65 passed |
| `uv run ruff check .` | Clean |
| Each condition of the gate switched off, one at a time, with the quick tests only, before the third round of fixes | 6 not noticed: 5 affect only wording, 1 is covered by the sandbox tests |

One of the two failures was a `SandboxError` from Docker not answering, with a time limit that had already passed. The message of the other was not kept.

**Problems found while building**

- A test that never touched the project was accepted as proof, because Python's own built-in code was counted as project code.
- Trouble in the setup could have counted against a fix.

**Review findings** (separate subagent, three rounds, told to break it)

- Round 1: 18 findings, 4 high. A fix that calls `pytest.xfail()` was accepted. Good fixes were refused in projects with examples in docstrings, with a broken test file, or with tests in a changing order.
- Round 2: 11 findings, 1 high. A fix could skip a part of a test, and be accepted. Several project settings got good fixes refused.
- Round 3: 1 new finding, and 1 from round 2 that was only partly fixed. A fix could change the expected answers in test files that are not Python.
- All were fixed, except the limits in `docs/ARCHITECTURE.md`. The round 3 fixes were tested but not reviewed again.

**Unverified**

- Real projects, pytest-django and older versions of pytest.
- A real stop for time or output inside the gate. The quick tests cover this with a stand-in.
- What a sleeping computer does to a decision. It can make a run look too slow, which counts against a fix.

**Minor calls**

- Limits: 2 minutes for a new test, 15 minutes and 4 GB for the project's own tests.
- A new test file must be named `test_*.py` and must not exist yet.
- `ImportError`, `ModuleNotFoundError` and `SyntaxError` are not accepted as the expected error.
- A project whose own tests are all skipped is not the same as a project without tests. The verdict says that none passed before.

**Next step:** T1.4, the fake fixes that the gate must refuse.

---

## T1.2: Whole projects in the sandbox

**Date:** 2026-12-30 (UTC+05:30)

**What was built**

JANUS can read a project from disk, copy it into a locked box and run a command there with the project's packages. Packages are installed beforehand in a separate box, which has a network but never sees the project.

**Files added:** `src/janus_agents/project.py`, `tests/test_project.py`

**Files changed:** `src/janus_agents/sandbox.py`, `tests/test_sandbox.py`, `tests/test_sandbox_walls.py`, `README.md`, `docs/ARCHITECTURE.md`, `docs/STATUS.md`, `docs/PROJECT_LOG.md`

**Checks**, all VERIFIED

| Check | Result |
|---|---|
| `uv run pytest` | 472 passed |
| `uv run pytest -m sandbox`, with gVisor | 65 passed |
| The same with plain Docker | 65 passed |
| `uv run ruff check .` | Clean |
| Installing pytest, numpy and portalocker | About 12 s, plus about 5 s to save |
| 19 safeguards weakened one at a time, before the second round of fixes | 18 noticed. The other is a second safety for something already prevented |
| The demo project, read but not run | 20 files. `.git/` and `venv/` left out |

**Problems found while building**

- A package could have replaced `mkdir`, which prepares the box. All helper programs are now called by their full path.

**Review findings** (separate subagent, two rounds, told to break it)

- No way out of the box and no false result was found in either round.
- Round 1: 13 findings, 2 high. An install that was cut off could be saved and used from then on, and only `.env` files counted as secrets. The package tests also used a saved image, so they could not notice a broken install.
- Round 2: 5 findings, 3 medium. The new list of secrets left out normal files, such as test certificates, and still missed some secrets. A killed JANUS could block an install for up to 27 minutes. Index problems could be blamed on the packages, or the other way round.
- All were fixed, except the limits below. The round 2 fixes were tested but not reviewed again.

**Known limits**

- Packages without a ready-built version are refused, because building them would run their code with a network. This rules out some projects.
- Secrets are found by name, or by a private key inside a `.pem` file. A secret under an unusual name is copied in, and so are most of those in test folders.
- Files that look like secrets are left out even if the project needs them. They are always listed.
- A project may have up to 20,000 files and 64 MB.
- The install box can reach the local network as well as the internet. Only pip runs in it.
- A file swapped for a link in the moment between check and reading would be followed.
- A large install can use a few gigabytes of memory. Saved images stay until someone removes them.

**Unverified**

- A real project with its packages. The user postponed this until the pipeline works.
- A hostile package on PyPI, real OneDrive files, and Docker restarting while an image is saved.

**Minor calls**

- The install lock is an empty SQLite file in the Windows temporary folder, because it works on every system and is freed when JANUS ends.
- Install limits: 10 minutes, 4 GB of memory, 1 GB of packages.

**Next step:** T1.3, the verification gate.

---

## T1.1: Typed records and evidence store

**Date:** 2026-12-29 (UTC+05:30)

**What was built**

Strict records for bugs, runs, tests, fixes, executions and verdicts, and one SQLite database that stores them. The database refuses `verified_fixed` unless the stored executions prove it. Nothing uses it yet. The gate (T1.3) will.

**Files added:** `src/janus_agents/models.py`, `src/janus_agents/store.py`, `tests/test_store.py`

**Files changed:** `pyproject.toml`, `uv.lock`, `README.md`, `docs/ARCHITECTURE.md`, `docs/DECISIONS.md`, `docs/STATUS.md`, `docs/PROJECT_LOG.md`

**Checks**, all VERIFIED

| Check | Result |
|---|---|
| `uv run pytest` | 381 passed, 193 of them for the store |
| `uv run ruff check .` | Clean |
| Each of the 16 proof rules removed in turn | A test failed every time |
| 51 other safeguards weakened one at a time, in a copy | Noticed every time, one of them as a hang |
| The reviewer's attacks from rounds 2 and 3, run again at the end | No false `verified_fixed`, except through the known limit on short fields |

**Review findings** (separate subagent, three rounds, told to get a false `verified_fixed` into the store)

- Round 1: 14 findings, 4 high. Evidence added after a verdict was ignored, one execution could count three times, a fix could replace its own test, and commands were not compared. Most of the store was rewritten.
- Round 2: 10 of the 14 were fixed and 4 partly. 9 findings, 1 high: a fix that broke a whole test file was accepted if the tests that still ran passed. All were fixed except the short-field limit below.
- Round 3: the round 2 fixes held. 4 findings, 2 medium. Three were fixed and one is kept as a limit below.
- The round 3 fixes were tested, also with the reviewer's own attacks, but not reviewed again.

**Known limits**

- Someone who owns the file can alter it. The rules stop mistakes and hand-typed rows.
- Raw output has a fingerprint. Short fields, such as the exit code and the result, do not, so damage there can go unnoticed.
- The store believes what the gate says about each execution.
- Some honest fixes are refused, to be safe: when the failing suite's exit code changes, when the suite gave no results on the original code, and when the fix adds the project's first tests.
- A file name with `~` and a digit is refused, because it may be a Windows short name.

**Unverified:** power loss, a full disk, and stopping the program in the middle of the final save.

**Mistake made and fixed:** a badly named test parameter made the tests create a small database at `tests/test_bug.py`, in the repository. It held only test data. It and its two side files were deleted, and the cause was fixed.

**Minor calls**

- Pydantic 2.14.4 added, as approved in the plan.
- "3 times" for failing and passing is one constant in `store.py`.
- Any change to the tables or rules must raise the store's version number.

**Also recorded:** D-006 and D-009 to D-012.

**Next step:** T1.2, whole projects in the sandbox.

---

## T0.5, part 1: Sandbox

**Date:** 2026-12-29 (UTC+05:30)

**What was built**

A place to run untrusted code: a separate Ubuntu 24.04 on D:, rootless Docker 29.10.2 inside it, and gVisor as a second wall, on by default (D-008). A small Python module runs one command in a new container and removes it afterwards.

**Files added:** `src/janus_agents/sandbox.py`, `sandbox/setup.py`, `sandbox/provision.sh`, `sandbox/runsc_limited.py`, `sandbox/sweep.sh`, `tests/test_sandbox.py`, `tests/test_sandbox_walls.py`

**Files changed:** `pyproject.toml`, `CLAUDE.md`, `README.md`, `docs/ARCHITECTURE.md`, `docs/DECISIONS.md`, `docs/STATUS.md`, `docs/PROJECT_LOG.md`

**Checks**, all VERIFIED

| Check | Result |
|---|---|
| `uv run pytest` | 188 passed |
| `uv run pytest -m sandbox`, with gVisor | 41 passed |
| The same with plain Docker | 41 passed |
| `uv run ruff check .` | Clean |
| Ten short Python programs | 4.9 s plain, 6.0 s with gVisor |
| 3,000 small files made and deleted | 0.16 s plain, 0.72 s with gVisor |

The attacks cover network, Windows files and programs, administrator rights, environment variables, system files, scratch space, memory, processor, processes, endless programs, endless output, leftovers, and Docker or Linux stopping midway. Most have a control that shows the attack works without the wall.

**Problems found while building**

- gVisor could not set limits under rootless Docker and only ran without them. `runsc_limited.py` sets them from outside, and refuses to start a box without them.
- A box that failed to start could be reported as the program's own result. Fixed with a start marker.
- One test looked for the name of a leftover WSL handler. It now tries to start a real Windows program. The handler belongs to all WSL systems, so it was left in place.

**Review findings** (separate subagent, two rounds, told to break it)

- No way out of the box was found.
- Round 1: 13 findings, 1 high. A lost connection to Docker was reported as the program's result, and the box kept running. Results now come from Docker's own record. Others: hostile code could freeze the clean-up timer, limits of 0 meant no limit, and three tests were weak.
- Round 2: 7 new findings, 2 medium. A Linux stop was blamed on the program, and one stuck box could block all clean-up.
- All were fixed, except four kept as known limits below. The round 2 fixes were tested but not reviewed again.

**Known limits**

- All WSL systems share one Linux kernel. A serious kernel flaw could let code out.
- Under gVisor the process limit is approximate, threads are not counted, and passing the limit ends the whole box.
- A program can forge the end marker. That only lets it choose its exit code, which it can do anyway.
- A large clock jump could remove a running box early. That should give a `SandboxError`, not a result.
- Package versions are not pinned. Run the attacks again after an update.

**Unverified**

- `setup.py` has not been run from nothing since its last changes. It was re-run on the existing system.
- gVisor with real projects and their packages.
- Real kernel exploits were not tried.

The user postponed all three until the whole pipeline works with real projects.

**Minor calls**

- Ubuntu 24.04, stored in `D:\WSL\janus-sandbox`. Existing files in `D:\WSL` were not touched.
- The Python image is pinned by its fingerprint.
- Attack tests run only with `-m sandbox`, and fail if the sandbox is missing.
- Default limits: 60 seconds, 1 GB of memory, 2 processors, 128 processes, 256 MB of scratch space, 1 MB of output.

**Next step:** the pull request to `main`, then the full build plan.

---

## T0.3 and T0.4: Reference clones and audit

**Date:** 2026-12-29 (UTC+05:30)

**What was done**

The user cloned JANUS-Lite and both branches of the demo repository. The user left out REPO_ASTRA, saying it holds nothing useful, so it was not cloned or checked. Claude audited the rest by reading it. No reference code was run or copied.

**Files added:** `docs/REFERENCE_AUDIT.md`

**Files changed:** `docs/STATUS.md`, `docs/PROJECT_LOG.md`

**Results**

| Check | Result |
|---|---|
| Known failures confirmed in the code | 11 of 11, with caveats on numbers 2, 3, 5 and 8 |
| Further problems found | 12: 7 by the audit, 5 by the reviewer |
| Stored tests that are valid Python | 2 of 3. The invalid one belongs to a row marked fixed |
| Old search logic on `tools_data.py` | 19 of 70 lines lost, including 9 of 9 `def` lines |
| Demo branches compared file by file | 1 file differs, in 1 line |
| Search for common API key formats in the clones | None found |

**Review findings** (separate subagent, told to check every reference and count)

- All file and line references and all counts were correct.
- Ten statements were too strong, incomplete or unlabelled. All were corrected. Examples: the cause of failure 2 was stated as fact, and the pull request had not been inspected.
- Five problems had been missed. All were added, as numbers 19 to 23. The most serious is that a reporter could forge a triage result.

The corrections were not reviewed again.

**Unverified**

- `git status --short` after cloning was not reported, so it is not confirmed that git ignores `_reference/`.
- Pull request 1 on the demo repository was not inspected.
- Problems 19, 20 and 21 were found by reading and were not tried.

**Minor calls:** T0.3 and T0.4 share one entry, because T0.3 changed no project files.

**Next step:** T0.5, closing Phase 0, after the user approves the audit.

---

## T0.2: Repository skeleton

**Date:** 2026-12-29, 09:36 (UTC+05:30)

**What was done**

The project is now an installable, empty Python package with lint checks, permanent rules for Claude, and the remaining project documents. No product features exist.

**Files added:** `README.md`, `CLAUDE.md`, `.env.example`, `docs/ARCHITECTURE.md`, `docs/SCORES.md`, `src/janus_agents/__init__.py`, `tests/test_smoke.py`

**Files changed:** `pyproject.toml`, `uv.lock`, `docs/STATUS.md`, `docs/PROJECT_LOG.md`

**Commands run and results**

| Check | Result |
|---|---|
| `uv sync` | Package built and installed |
| `uv run pytest -q` | 133 passed |
| `uv run ruff check .` | All checks passed |
| Fake key put in a copy of `.env.example`, both as a setting and in a comment | Test failed as it should, and did not print the key |

**Problems and how they were solved**

- The first push of T0.1 failed because GitHub reported that the repository was not found. Nothing had been pushed, so the user deleted the local history and committed again. Both branches are now on GitHub, at `f28e56e` (`main`) and `54011d5` (`build`).
- The user does not want a co-author line in commits. It came from the commit template in the build prompt. The rule is now in `CLAUDE.md`.

**Review findings** (separate subagent)

| # | Finding | Action |
|---|---|---|
| 1 | If a real key were put in `.env.example`, the failing test would print it | Fixed, and checked with a fake key |
| 2 | The same test ignored keys in comments | Fixed, and checked with a fake key |
| 3 | The planned flow had no path for a reviewer's objection | Recorded as an open question, because it is the user's decision |
| 4 | The planned flow skipped the repo map for reported bugs, and left out some jobs | Diagram corrected, and the missing jobs named under it |
| 5 | `CLAUDE.md` lacked two safety rules | Added: target code runs only in the sandbox, and no copying of reference code without telling the user |
| 6 | Status and log were out of date | Updated |

The fixes were tested but not reviewed again.

**Unverified**

- The Mermaid diagram in `docs/ARCHITECTURE.md` was read but not rendered.

**Minor calls** (the user can overrule any of these)

- `uv_build` builds the package, because `uv` is already in use.
- `ruff` rule sets: E, F, I, B and UP.
- `.env.example` lists only the OpenRouter and Groq keys. Others are added when something needs them.

**Next step:** T0.3, the reference clones, which the user runs.

---

## T0.1: Git guard

**Date:** 2026-12-29, 03:28 (UTC+05:30)

**What was done**

Claude Code can no longer run git or GitHub CLI commands in this project by ordinary means. There are two layers: deny rules, and a hook script that reads the full text of each command. The hook also blocks when it fails.

**Files added**

- `.claude/settings.json`, `.claude/hooks/git_guard.py`
- `tests/test_git_guard.py`
- `pyproject.toml`, `uv.lock`, `.gitignore`, `.gitattributes`
- `docs/PROJECT_LOG.md`, `docs/DECISIONS.md`, `docs/STATUS.md`

**Commands run and results**

| Check | Result |
|---|---|
| `uv run --python 3.12 pytest tests/test_git_guard.py -q`, first version | 88 passed |
| New tests against the first version, after review | 18 failed, 95 passed, as intended |
| `uv run pytest -q`, after the first review | 113 passed |
| `uv run pytest -q`, final version, after the second review | 131 passed |
| Live, Bash: `git status`, `git -C ... commit`, full path to `git.exe`, `bash -c 'git status'` | 4 of 4 blocked |
| Live, PowerShell: `git status`, `git -C ... commit`, full path to `git.exe`, `cmd /c git status` | 4 of 4 blocked |
| Live, Bash, after the first review: git after a written `\n` | Blocked |
| Live, both shells, final version: `git status` | 2 of 2 blocked |
| Live, both shells: `echo ok` | Ran |
| Live: a subagent running `git status` | Blocked |
| Live: a subagent asking for its own worktree | Blocked |
| Live: hook pointed at a program that does not exist, then `echo ok` in both shells | 2 of 2 blocked. Hook then restored |

**Problems and how they were solved**

- The planned fail-closed test was not valid. Python exits with 2 when a script is missing, and 2 already means block, so the test would have passed without `onFailure`. A missing program was used instead.
- A separate review of the first version found gaps. See below.
- The guard blocked one of Claude's own commands, which only contained the word git inside a script. Expected. The file editor was used instead.

**Review findings** (separate subagent, given the requirements and not the reasoning)

| # | Finding | Action |
|---|---|---|
| 1 | Git straight after a written `\n` or `\t` was allowed | Fixed, tested |
| 2 | Commands that skills run while loading skip the normal hook | Fixed with a `PreSkillShellCommand` hook |
| 3 | `-Encoding` and `-Environment` were wrongly blocked | Fixed, tested |
| 4 | `ls D:\Git` and searches for the word git are blocked | Kept. A wrong block is cheaper than a missed one |
| 5 | Tests did not use the real launch command from the settings | Fixed. Tests now read it from the settings and check every field |
| 6 | Some guard branches had no test | Fixed, tests added |
| 7 | `cmd /cgit status` was allowed | Fixed, tested. The form `git.exe.` with a trailing dot was left as unrealistic |
| 8 | `gitk`, `scalar`, `lazygit` and `.ps1` wrappers were allowed | `gitk` fixed. The others were left, because they are separate tools or not standard forms |
| 9 | Subagent worktrees run git internally | Fixed with a `WorktreeCreate` hook, tested live |
| 10 | Monitor's WebSocket mode is always blocked | Kept. JANUS does not need it |
| 11 | Gaps in `.gitignore` | Added key files, `.envrc` and SQLite side files. Anchored `/build/` and `/dist/`. `*.db` stays ignored everywhere |

**Second review** (a different subagent, after the fixes above)

| # | Finding | Action |
|---|---|---|
| 1 | PowerShell commands containing an unrelated `-e` were blocked | Fixed, tested. The switch must now be followed by encoded text or a variable |
| 2 | Docker image tags such as `alpine/git:latest` were allowed | Fixed, tested |
| 3 | The encoded check was slow: 27.5 seconds on 100 KB | Fixed. Tests check that 200 KB takes under 5 seconds, and the slowest took 0.15 |
| 4 | Some small parts of the patterns had no test | Tests added for the likely ones: `/k`, `.cmd`, `/enc`. The rest still have none |
| 5 | The guard depends on the Claude Code version | Recorded under known limits |
| 6 | Paths such as `src\git\tests` are blocked | Kept, and explained in the code |
| 7 | A chat message was quoted word for word in the decision log | Reworded, in case the repo is public |

The fixes from this second review were tested but not reviewed a third time.

**Known limits**

- `onFailure` needs Claude Code 2.1.295 or later, and `PreSkillShellCommand` needs 2.1.332. The first reviewer saw 2.1.358 in the install path. An older version would weaken the guard without failing a test.
- A script can still start git internally, and a command name assembled while running is not seen. The guard stops mistakes, not an attacker.
- The guard also stops anyone starting a Claude Code worktree session in this project.

**Unverified**

- The `PreSkillShellCommand` hook has not been triggered live. Its settings are checked by a test, and the script is the same.
- A hook timeout has not been triggered live.
- The Monitor and terminal tools have not been tried live. They use the same script and the same `command` field.
- The "ask first" rule for edits under `.claude/` is set, but Claude cannot see whether a prompt appeared.
- `.gitignore` has not been tested with git, because Claude cannot run it.

**Minor calls** (the user can overrule any of these)

- Python 3.12, because it is the default on this machine and meets LangGraph's minimum of 3.11.
- `uv` manages packages, with its cache on D: at `D:\caches\uv`.
- All `gh` commands are blocked, not only those that change something.
- Text files use LF line endings, so they match inside Linux containers.
- D-003b from chat was renumbered as D-004, and later IDs moved up by one.

**Next step:** T0.2, the repository skeleton, after the user confirms the push.
