# Reference audit

Date: 2026-12-29. Task: T0.4. **Waiting for the user's approval.**

The code was read, never run. Stored tests were parsed as text to see whether they are valid Python. Nothing has been copied into JANUS.

## What was audited

| Repository | Branch | Result |
|---|---|---|
| JANUS-Lite | default | Audited |
| sahayak-janus-demo | `master` and `janus-demo-target` | Audited |
| REPO_ASTRA | | Left out. The user says it holds nothing useful. It was not cloned or checked |

Paths below use these short names:

- `PV` = `process_verification.py`
- `PB` = `process_bug_report.py`
- `VF` = `janus-lite/agents/verifier-fixer/instruction.md`
- `TR` = `janus-lite/agents/triager/instruction.md`
- `DATA` = `janus-lite/site/data/bugs.json`

## Summary

- **All 11 known failures are confirmed**, with the caveats given in the table. Twelve more were found.
- Copy nothing word for word. Rewrite three small ideas. Drop the rest.
- Neither row marked "fixed" has usable proof. One stores no test, and the other stores a test that is not valid Python.
- The demo repository suits the first end-to-end run in Phase 2, with the limits listed below.

## The 11 known failures

The tests named here are PLANNED. None exists yet.

| # | Failure | Evidence | Test that will prevent it |
|---|---|---|---|
| 1 | The verifier graded itself | `PV:357` takes the agent's JSON, and `PV:371-374` saves it unchanged. No code runs a test. `README.md:28` says a false claim is structurally impossible | An agent reply claiming `verified_fixed` changes nothing. Only the gate can write a final status |
| 2 | Evidence was attached to the wrong bug | `DATA:68-81`: row `9313aa35` is about iOS sessions, but its test is about an LLM timeout. The cause is not proven, but two gaps allow it. `PV:306-307` takes the bug ID and the hypothesis as separate arguments and never compares them with the stored row. `VF:36` also names a fixed target repository, and that is the one the log says was cloned (`DATA:81`), though the row has no repository | Evidence with a different bug ID or run ID is rejected |
| 3 | A "fixed" row was entered by hand | `DATA:26-45`: row `4bb34ce9` has no test, and its patch has no file names or line positions. `update.json:1` holds a near-identical payload. **Caveat:** this fits a manual update but does not prove one | A fixed status needs a complete gate record. A patch that does not apply is rejected |
| 4 | Stored evidence was corrupted | `PV:52-75` and `PB:31-54` turn wrapped terminal lines into spaces. The test for `d2095c19` (`DATA:15`) fails to parse at its line 13 | Stored evidence is byte-for-byte identical when read back, including long lines, tabs and non-English text |
| 5 | The PR did not contain the fix | `PV:399-406` hard-codes the repo, base `main` and head `janus-demo-target`. The user says the default branch is `master`, and that head holds the planted bug. No code applies or commits the patch. **Caveat:** this comes from the code. Row `d2095c19` records pull request 1 (`DATA:19`), which was not inspected | The PR branch contains exactly the verified patch and test. Base and head come from the run |
| 6 | Tests checked text, not behaviour | `VF:13` and `VF:18` make reading the source the default, "not a fallback". Two of the three stored tests only read source text. The third, for `d2095c19`, does call the code | A test that never runs the target code is rejected as proof |
| 7 | Search silently dropped results | `PV:197` splits from the right. On the 70 non-blank lines of `tools_data.py`, that logic loses 19, including all 9 `def` lines. It applies only when `rg` is missing (`PV:168`) | Lines containing colons, and Windows paths, are all found |
| 8 | It cloned the default branch | `PV:266` clones with no branch. If the default is `master`, a pre-search for the planted bug reads code that does not contain it | A run records the requested commit SHA and refuses to continue on any other |
| 9 | Sources were guessed | `TR:15` says to use "best judgment". The table allows only github, slack and email (`tables/bugs/bugs.json:8-9`), so chat became `email` (`DATA:9-10`, `DATA:30-31`) | Only the connector sets `source`. Pasted text is `manual` |
| 10 | Fields nobody filled | `confidence`, `confidence_reason` and `release_note` are empty in 7 of 7 rows. Neither agent is asked for them (`TR:23-33`, `VF:52-60`), though `README.md:75` says triage gives a confidence | Every field has a named owner, and a finished run with an empty required field fails |
| 11 | No tests for the pipeline | 0 test files. `_test_locator.py` has no checks and needs the network | The test suite runs without a network or a live model |

## Twelve more problems

| # | Problem | Evidence | What JANUS must do |
|---|---|---|---|
| 12 | Any field the agent returns is written to the row, not only the expected ones | `PV:371-374`, `PB:109-110` | Validate against a strict schema and reject unknown fields |
| 13 | A failed clone looks the same as no search results, and the run continues | `PV:269-270`, `PV:327-328`. A clone that times out crashes the script instead (`PV:265-268`) | A failed step stops the run and is recorded |
| 14 | Text from outside reached an agent with shell access, with nothing marking it as untrusted | The report goes to the triager (`PB:72-79`). Its hypothesis then goes to the verifier (`PV:279-296`), which has the `WORKSPACE_CLI` tool (`verifier-fixer.json:7`) | Treat it as data, keep shell access out of agents, and test with attacks |
| 15 | "Fixed" never meant the full suite was run, although the agent's description says it was | `verifier-fixer.json:3` against `VF:36-38` | Record "no test suite" exactly, never "suite passed" |
| 16 | A bug was marked fixed with a wrong description. Row `4bb34ce9` says `update_case` fails silently. The code raises `KeyError`, because cases have no `id` | `DATA:32`, `tools_data.py:59` in the demo, `crew_runner.py:154-168` | Compare the observed failure with the reported one, and show any difference to the user |
| 17 | A stored test cannot be run again elsewhere, because it contains the agent's own sandbox path | `DATA:57`, row `fb0d4b75` | Tests may use only paths inside the repository |
| 18 | Personal details were published: the user's email address, another person's email address, and a username | `DATA:10`, `DATA:31`, line 24 of all three pages in `janus-lite/site/`, and `triager_test_output.txt` | Remove personal data before anything is stored for display or published |
| 19 | A reporter could forge the triage result. The script keeps the first JSON block it finds, and the saved output shows the report is printed before the agent's reply | `PB:60`, `PB:82`, `triager_test_output.txt`. Read in the code, not tried | Agent replies arrive separately from the report, never from mixed text |
| 20 | The verifier could be fooled in a similar way. It keeps the last block, so text copied from a report could count if the agent writes none | `PV:85-88`. Suspected, not tried | Same as 19. A missing reply is a failure |
| 21 | The repository address is passed to the clone command without any check, so a crafted value could be read as an option | `PV:266`. Suspected, not tried | Accept only valid repository addresses, and separate options from values |
| 22 | Badly formed JSON crashes both scripts | `PV:89`, `PB:64` | Record invalid output as a failed try, with the reason |
| 23 | A failed PR still ends as a success, and the row stays "fixed" | `PV:408-414` | Fixing and shipping have separate states. A failed PR is shown as failed |

Two of these matter most for the design:

- **Problem 16.** A test can fail and then pass while the report is still misunderstood. The gate cannot detect that. The planned protection is the user's approval and hidden tests.
- **Problem 19.** Structured data has to stay structured from the model's reply to the database. Text from outside must never share a channel with an agent's answer.

## Reuse, rewrite or drop

**Reuse word for word:** nothing. Every part is tied to Lemma, untested, or affected by a failure above.

**Rewrite the idea, with tests**

| Idea | Where | Why, and what changes |
|---|---|---|
| Find code names in a report | `PV:106-136` | Useful, and needs no model. Add tests and match names against the real symbol map |
| Search with `rg --json`, then show nearby lines | `PV:173-189`, `PV:219-256` | Structured output fixes the colon problem in failure 7. It still stops at 15 hits without saying so (`PV:188`) and ignores `rg` errors (`PV:174`), so report both. Pin the commit, and drop the `grep` route |
| Prompt rules: explain why a bug did not reproduce, feed failures into the next try, stop at 3 | `VF:26-40` | Good rules, but code must enforce them, not the prompt |

**Drop**

| Part | Where | Why |
|---|---|---|
| Terminal scraping and JSON repair | `PV:52-89`, `PB:31-64` | Cause of failure 4 |
| Everything that uses Lemma: agents, tables, scripts, `pod.json`, `AGENTS.md` | `janus-lite/` | Not allowed in the new system |
| PR creation | `PV:386-436` | Cause of failure 5 |
| `grep` route and the `os.walk` fallback | `PV:139-162`, `PV:190-211` | One tested search route is enough |
| Dashboard | `janus-lite/site/` | Shows a saved snapshot and stored claims. Design options come in Phase 9 |
| Stored bug rows as benchmark data | `DATA` | Unreliable. Useful only as examples of bad evidence for the gate's tests |

## The demo repository

- The two branches differ in one line. `sahayak_package/tools_data.py:59` uses `c["id"]` where `master` uses `c["case_id"]`.
- When at least one case is stored, `update_case` therefore raises `KeyError`. With no stored cases it raises nothing, and it creates or rewrites `cases.json` with an empty list (`tools_data.py:40-47`). Tests must therefore point `CASES_PATH` at a temporary file.
- No other file calls `update_case`, so the planted bug never appears when using the app. A test must call the function directly.

**Good for Phase 2:** the bug is real and small, the correct fix is known, and the file needs only `portalocker` and `python-dotenv`.

**Limits**

- It has no test suite, so it can never show that a fix avoids regressions. The gate's tests need other sample repositories.
- A Windows virtual environment is committed: 1,476 of its 1,496 files. Scans must skip such folders.
- The full `requirements.txt` includes `crewai`, `streamlit` and `pandas`, which are heavy to install.
- The bug is planted, so it counts as synthetic in the benchmark.
- It is already used in development, so it cannot be in the held-out set.

## Needs the user

1. Approve the table above: copy nothing, rewrite three ideas, drop the rest.
2. The personal details in problem 18 are in the JANUS-Lite repository. Removing them is the user's choice, because Claude makes no changes there. Deleting them from the files does not remove them from the git history.
