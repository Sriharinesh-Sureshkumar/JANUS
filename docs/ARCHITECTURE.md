# Architecture

Updated 2026-12-31.

## What exists

- `src/janus_agents/sandbox.py`: runs one untrusted command in a throwaway container, with a project's files and packages if needed
- `src/janus_agents/project.py`: reads an untrusted project from disk
- `sandbox/`: creates the WSL system the containers run in
- `src/janus_agents/models.py`: strict records. Unknown fields and wrong types are refused
- `src/janus_agents/store.py`: the evidence store
- `src/janus_agents/gate.py`: the verification gate
- `src/janus_agents/harness.py`: runs pytest inside the box and reports each result
- `src/janus_agents/flow.py`: takes one bug from step to step
- `src/janus_agents/context.py`: picks the code a model gets to see for a bug
- `src/janus_agents/llm.py`: asks a model one question. The models are listed in `llm.toml`
- `src/janus_agents/questions.py`: writes the questions for tests, fixes and advice
- `src/janus_agents/changes.py`: puts the changed parts of a fix into the original files
- `src/janus_agents/report.py`: writes the report of a run from the evidence
- `src/janus_agents/__main__.py`: the command that runs a bug
- `src/janus_agents/bugset.py` and `bugs/`: known bugs of real projects, to try out JANUS

### The known bugs

- `bugs/bugs.toml` pins each project to the version before its fix, and the fix itself, by fingerprint.
- `report.txt` is what JANUS gets. `hidden.py` judges a fix afterwards and is never shown to a model.
- The projects are downloaded, never copied into this repository. Their code runs only in the sandbox.

### From a reply to a fix

- A model quotes the old text and gives the new text (D-017). The old text must be in the original file exactly once, or the fix is refused with a reason.
- Everything outside the changed parts stays the same, byte for byte. New text gets the line ends that the file uses.
- The gate and the evidence store still work with complete files.

### Writing the questions

- The complete question is stored before it is sent, and exactly that is sent.
- The report, the code and earlier replies stand between marks with a random name, and the instructions call them data. This lowers the risk of a hidden instruction, but does not remove it. The gate protects the result, because no reply is believed.
- At most 60 files and about 60,000 characters of code. Free space is filled with other small files, so a small project is shown completely.
- The model for short tasks only gives advice after failed fixes. Its question is at most about 9,000 bytes, because of its limit per minute.

### Picking the code for a model

`pick(files, report)` compares the words of the report with the words of each file. No model is asked.

| Clue | Weight |
|---|---|
| The report names the file, such as in a traceback | Strongest, most of all for the last place named |
| The file defines a function or class the report names, such as `save_case` | Strong |
| The file shares words with the report | Rare words count more than words that are everywhere |
| A good match imports the file | A little |
| It is a test file | Counts less, because a fix may not change it |

- At most 60,000 characters of code are shown, about 15,000 tokens. The best code file gets up to half, and more if nothing else needs it.
- A large file is shown in pieces, with a note where lines are missing. `whole` says whether a file is complete.
- `left_out` lists what matched but is not shown. `unreadable` lists code that is too large or not UTF-8. Both can be long, so whoever builds a question must limit them.
- The text shown is for reading only. Line ends are unified, so it must never be written back as a file.
- Numbers such as error codes are not compared, because most numbers in a report are line numbers or dates.

### Asking a model

| What happens | Error | What the flow does |
|---|---|---|
| No answer, a fault of the service, a reply that is empty, cut off or not finished | `AskError` | Tries again, 3 times in all, then escalates |
| A short limit | `AskError` with a waiting time | Waits that long. If the limit is still there after 3 tries, the run is paused |
| The free daily limit | `Paused` | Stops. The run stays open and can go on later |
| A wrong key, an unknown model or a bad setting | `SetupError` | Stops. The run stays open |

- One call sends one request. Nothing is repeated in secret.
- A call comes back when its time is over, whatever the service does. The connection it gave up may stay open in the background until the program ends.
- The key goes only to `openrouter.ai` or `api.groq.com`, over https. It is removed from everything that comes back.
- On OpenRouter only models marked `:free` are accepted. Groq has no such mark, so there it depends on the account having no payment method.
- Every request counts towards the 20 of a bug, also one that was refused because of a limit.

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

### Running a whole project

```mermaid
flowchart LR
    F[Project folder on Windows] -- "files, no links or secrets" --> J[JANUS]
    L["Package list, checked"] --> I["Install box: network, no project code"]
    I --> M["Image with the packages, named by its fingerprint"]
    J -- "files through standard input" --> B["Test box: no network"]
    M --> B
```

- **The caller gives the package list.** Reading it from a project is not built yet.
- **Two boxes.** The install box has network access but never sees the project. The test box sees the project but has no network.
- **The package list is untrusted.** Only names, versions and simple conditions are accepted, always from PyPI.
- **Only ready-built packages.** Building one would run its code with network access. A project that needs such a package cannot be tested yet.
- **The same list gives the same image**, even after newer versions come out.
- Whatever is left out of the project is listed: links, virtual environments, empty folders and files that usually hold secrets. Secrets are found mostly by name, so one under an unusual name is not noticed.
- A copy or an install that arrives only in part is an error, never a result.
- Files in `/tmp` cannot be started as programs. Packages are not affected, because they are part of the image. Python files run as usual.

### The evidence store

One SQLite file that is only ever added to. The database itself enforces the rules, so a mistake in JANUS cannot record a false success.

```mermaid
flowchart LR
    B[Bug] --> R[Run]
    R --> P["Tests and fixes that were proposed"]
    R --> Q["Requests to a model, their replies, and the working time"]
    P --> E["Executions: raw output and result"]
    E --> V["Verdict on one fix"]
    V --> O["Outcome: verified fixed, unproven or escalated"]
```

A run can end as `verified_fixed` only if the stored executions show all of this:

- Each proving test failed 3 times on the original code, for the expected reason, and passed 3 times on this exact fix.
- No proving test was left out, and the fix does not change one. A test that only sometimes showed the bug must also pass 3 times.
- Each of the project's own tests that ran before also ran after, with no new failures. A suite that fails must fail with the same exit code as before. If the project has no tests, that is recorded.
- The commands, the image and the sandbox type stayed the same.

This is checked when the verdict is saved, and again when the run ends.

- A run gets at most 20 requests to a model. Each is counted before it is sent, so a crash cannot hide one.

- A run without an outcome is incomplete.
- Raw output is stored as bytes with a fingerprint, so damage is noticed.
- **Limit:** these rules stop mistakes and hand-typed rows. Someone who owns the file can still alter it.
- **Limit:** the store trusts what the gate says about each execution, such as whether a test failed for the expected reason.
- Anyone who uses the store can end a run as unproven or escalated. Only `verified_fixed` needs the proof.
- **Limit:** the commit of the project is optional and is not compared with the files. The files themselves have a fingerprint, which the gate checks.
- **Limit:** raw output has a fingerprint, but short fields such as the exit code do not.

### The verification gate

Plain code, no model. It decides whether a test shows the bug and whether a fix works.

```mermaid
flowchart TD
    T[New test] --> B{"Fails 3 times on the original code, as expected?"}
    B -- no --> N[Does not show the bug, with the reason]
    B -- yes --> F[Fix]
    F --> P{"Touches tests, test settings or package lists?"}
    P -- yes --> R[Refused, with the reason]
    P -- no --> A{"The same test passes 3 times on the fixed copy?"}
    A -- no --> R
    A -- yes --> S{"The project's own tests: nothing worse?"}
    S -- no --> R
    S -- yes --> E[(Evidence store checks the whole proof again)]
    E --> V[Accepted]
```

- **The output of the tests is not trusted.** The harness reports each test separately from what the tests print. If the report is missing, unfinished or damaged, it is never a pass.
- **A test shows the bug** only if it fails with the expected error while a function of the project ran. A bad import or a failed preparation does not count.
- **Skipping is not passing.** The same goes for a test that is expected to fail, or that needed several tries.
- **Trouble is not a refusal.** If the sandbox breaks, the gate raises an error and records nothing about the fix, so the step can be repeated.
- **A decision about a fix is final** within a run.
- The project's test settings stay in force, except those that choose tests, spread them over processes or demand a coverage level.

**Limits**

- **Accepted does not mean ready to merge.** These fakes pass, and only more tests, the Reviewer or the user can catch them:
  - a fix that handles only the tested input, or returns something that equals everything
  - a fix that behaves well only while it is tested
  - a fix that breaks a feature without tests
  - a fix for a test that expects the wrong thing
  - code that attacks pytest from inside its own process and hides that it does
- A fix can change an example in a docstring, even if the project runs those as tests.
- Bugs that show only while a file is loaded, or only in another process, cannot be proven.
- Projects that must be installed as a package before they can be imported cannot be checked yet.
- Files that are named like tests, such as `ab_test.py`, cannot be fixed.
- If one of the project's own tests fails at random, a good fix can be refused. So can a run that loses time because the computer slept.
- A test that is expected to fail, and is set to complain when it passes, gets the fix refused.

**Proof:** `uv run python -m tests.fakes` runs every good fix, fake fix and bad test through the real gate, sandbox and evidence store. It counts false accepts and shows the known gaps. It takes about 5 minutes.

### The flow

LangGraph decides what comes next and saves the progress after each step. The gate decides what is proven, and the store checks it, so a mistake in the flow cannot make a bad fix look verified.

```mermaid
flowchart TD
    T["Write tests: up to 4"] --> P{"Gate: does one show the bug?"}
    P -- "no, up to 3 rounds" --> T
    P -- "no rounds left" --> U[Unproven]
    P -- yes --> F["Write fixes: up to 3"]
    F --> C{"Gate: does one work? Tried in order"}
    C -- "no, up to 3 rounds" --> X[Short advice]
    X --> F
    C -- "no rounds left" --> E[Escalated]
    C -- yes --> V[Verified fixed]
```

- **The agents are not built yet.** Whoever starts the flow passes a function that answers for them.
- **After a crash, start it again in the same way.** Stored replies, test runs and decisions are used again. At most the request, test run or step that was going on is repeated.
- **The evidence is the truth, the saved progress is only a shortcut.** The progress has a fingerprint and notes how much evidence there was. If it is lost, damaged or newer than the evidence, the flow begins again and uses everything in the evidence store. A test that was stopped, for example because it took too long, gets no second chance in the same run.
- **Hard limits:** rounds, 20 requests and 4 hours of working time. When the computer sleeps, at most one minute of that counts.
- **Trouble** with the sandbox or the model is tried 3 times, then the bug is escalated. It is never held against a fix.
- **Replies are untrusted.** One that cannot be used costs a round and nothing else.
- **A repeated fix is not checked again.** A repeat names the same files, and its Python code means the same to Python: spacing, comments, the kind of quotes and the like do not matter. Everything else is compared exactly.
- **One JANUS per run.** The lock and the progress are files next to the evidence store.
- LangGraph brings LangSmith, which can send data to an outside service. The flow switches that off.

**Limits**

- The time is checked between actions. One long check, or a model that never answers, can pass the limit. The function that asks the model must stop by itself.
- If one test or fix always breaks its box, the whole bug is escalated, even if others are waiting.

### Development tool

- `.claude/`: the git guard. It is not part of the product

## PLANNED

Of this, only the flow without its agents and the gate exist. It follows decisions D-002 to D-012 and the approved build plan.

```mermaid
flowchart TD
    A[Report or scan] --> Q{Exact simple error?}
    Q -- yes --> R1[Short report: place and correction]
    Q -- no --> P[PULSE: up to 4 different failing tests]
    P --> C{At least one fails for the right reason?}
    C -- no, 3 rounds used --> U[Unproven: full report to the user]
    C -- yes --> T[THRUST: up to 3 different fixes, most trusted first]
    T --> G{Gate: try them in order}
    G -- all fail --> X[Reviewer: short context on why]
    X -- up to 2 more rounds --> T
    X -- rounds used up --> U2[Escalate: full report to the user]
    G -- one passes --> V[Reviewer: try to break it]
    V -- proven with a failing test, once --> T
    V -- only a doubt, or nothing --> H{User approves?}
    H -- yes --> N[NOVA: open the pull request]
    H -- no --> E[Closed, with the reason]
```

- PULSE, THRUST and the Reviewer are agents. Intake and RADAR's ranking are model calls. ORBIT, NOVA and the gate are plain code.
- The gate is the only part that may decide a fix is verified.
- The flow exists, but without the agents, the Reviewer's attack on a good fix, and the approval.
- Not drawn: Intake, mapping the project, reviewing pull requests written by people, and scoring.
