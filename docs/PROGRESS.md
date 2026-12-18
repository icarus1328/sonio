# Progress

What was done, how it was tested, what failed, what is next. Newest session first.

## 18 December 2026, night: Phase 1, second session

Decisions from you: relay with a list for each project plus a second PostgreSQL instance for projects (not built yet, Phase 5); $5 for each Fable task and $12 in total; DeepSeek after you add the key; push at the end of every session.

### Done

| Item | State |
|---|---|
| Full backend tests and interface tests rerun | 476 passed before this session's changes; see below for after |
| Task 1 again with Qwen after the verify fix | **Confirmed**: verified in one round, 12 min 53 s instead of 18 min |
| Git inside the sandbox | **Done** |
| 3. Save each conversation, resume mid-conversation | **Done** |
| 4. Budgets | Pausing for a budget now continues the conversation. Still missing: fields in the interface, cost shown live, prices you can edit |
| Acceptance with Fable 5.2 | **3 of 3 passed** |
| Acceptance with Qwen 3.8 27B | **3 of 3 passed**, the third at the second attempt, after two fixes in Sonio |
| Acceptance with DeepSeek | Waiting for your key |

**Git for agents.** `git` was on the sandbox's PATH, but the copy that commands run in had no repository, and the project's own `.git` is outside what a container may touch. It stays outside: a repository's settings and hooks decide which programs Git starts, and Sonio runs Git in the project. Each copy now has a small repository of its own that reads the project's history and cannot change it. `git status`, `diff`, `log` and `commit` work. When an agent commits, Sonio makes the same commit in the project with the agent's message, and never runs Git in the copy's repository. Known limit: Sonio's commit holds all changed files, also if the agent staged only some.

**Conversations.** After every model call and every tool result the conversation is stored with the agent's run. After a pause, a used-up budget or a stop of Sonio, the same agent goes on from there, carries out tool calls that were still open, and is told that its programs and its shell's state are gone. Tasks that the lead handed out are found again: finished ones return their report, the others go on. A pause now takes effect before the next model call, not only between the four steps.

### Acceptance runs

Three tasks on small Python projects (`evals/phase1.py`): fix three failing tests; add a `remove` command and a total line across three files with tests; fix a crash from a stack trace and add a test. "Passed" means that the work ended verified **and** a check of mine, which the agents never see, passes on the result.

| Task | Fable 5.2 | Qwen 3.8 27B | DeepSeek |
|---|---|---|---|
| Failing tests | Passed, 92 s, $1.18 | Passed, 12 min 53 s, free | Not run |
| Feature in three files | Passed, 157 s, $2.60 | First attempt not finished (paused after 60 minutes). **Passed after the fixes below: 22 min 24 s, free** | Not run |
| Bug from a stack trace | Passed, 66 s, $0.78 | Passed, 5 min 17 s, free | Not run |

Fable total: at most $4.56 of the $12. The cost counts input that the provider read from its cache at the full price, so the real cost is lower.

### What failed, and what the runs showed

1. **The feature task with Qwen did not finish, and two bugs of Sonio were the reason.**
   - **Temporary files landed in the project.** Windows gives code in a container a folder for temporary files that does not exist, so Python used the folder it ran in. The tests of the project made dozens of `tmp...` folders there, and the model spent more than half an hour removing them. Fixed: the folder is made before every program starts.
   - **Criteria were garbled.** The model sent its list of criteria as text, and Sonio recorded every character as a criterion: 487 of them. Fixed: a list that arrives as text is read as a list, for criteria, tasks and the todo list.
   - The code it wrote in the first 15 minutes was complete and its tests passed. Repeated after both fixes, the task passed in 22 minutes.
2. **A local model is slow on long conversations.** 25 model calls took 61 minutes, about 2.5 minutes each at the end, because the whole conversation is sent every time. Context compaction (Phase 3) should help.
3. **Fable costs more than expected on small tasks**: $1.18 for a three-line fix. The verify agent alone made 11 model calls there. Prompt caching exists; whether it takes effect was not measured.
4. `start_process` waited a fixed two seconds for a program's first output, which was too short while the PC was busy. It now waits until the program prints something or ends, at most 15 seconds.

### Tests

- Backend, all files except the live-model tests: 478 passed, 1 failed (the `start_process` timing above, fixed and passing since).
- New since then and passing: Git in the copy, temporary files, lists as text, resume after a pause, pause for a budget.
- Interface component tests: 33 passed.
- Not run again after the last fixes: the whole backend suite in one go. The browser tests are still the old ones.

### Next

Item 2 (live view: model text, tool calls, todo lists), the rest of item 4 (budget fields, live cost, prices), item 5 (model for each agent in each project, local only, pause on model errors), item 6 (edit format for each model), item 8 (delete leftover code), the merge tool, and the test that agents cannot read secrets.

## 18 December 2026, later: Phase 1, first session

Decisions from you: keep Sonio's own agent loop; default model `claude-fable-5-2` (set); testing on a local model where possible.

### Done

| Item of Phase 1 | State |
|---|---|
| 1. Agent tools | **Done**, see below |
| 2. Live view with model text, tool calls and todo lists | Not started. The todo list is stored and sent as an event; nothing shows it yet |
| 3. Save each conversation, resume mid-conversation | Not started |
| 4. Remove step counts; budgets | **Step counts removed.** Budgets in money and minutes for a piece of work exist as project settings (`budget_usd`, `budget_minutes`) and pause the work when used up. Still missing: fields in the interface, cost shown live, prices that you can edit, and a pause that continues instead of starting the agent's conversation again (needs item 3) |
| 5. Model per agent per project, local only, pause on model errors | Not started |
| 6. Edit format for each model | Not started |
| 7. Lead decides how much Spec Kit documentation | **Done** in its instructions |
| 8. Delete leftover code, migration, move old documents | Not started |
| Sandbox network comparison | **Done**: [SANDBOX_NETWORK.md](SANDBOX_NETWORK.md). Waiting for your answer |
| Merge tool for the lead | Not started. Work is still merged when a helper finishes |
| Test that agents cannot read secrets | Not started |

**The tools (item 1).** Every agent now has:

- `read_file` with line numbers, a start line and a number of lines; long files come in parts.
- `find_files` (patterns such as `src/**/*.ts`, newest first, limit 300) and `search` (regular expressions, a file pattern, ignore case, a limit).
- `delete_file` for any file of the project.
- `run_command` in cmd or PowerShell. The shell remembers the folder and the variables between commands (`tools/shell.py`).
- `start_process`, `read_process`, `stop_process` for programs that keep running. Commands of the same agent reach them at `127.0.0.1`. They end when the agent's work ends.
- `todo`: the agent's own list, stored with its run.
- `web_fetch`: the platform reads a page and returns its text. It refuses addresses of this computer and its network, also after a redirection, so an agent cannot use it to reach Sonio's own API.
- The verify agent records its judgement of each criterion with a tool (`judge`) instead of in a fixed wording.

### How it was tested

- `backend/tests/test_tools.py`, 8 tests with real Windows isolation: reading in parts, patterns, regular expressions, deleting, the web guard, the shell's folder and variables in cmd and PowerShell, a server in the background that a second command calls and that is gone after `stop_process` and after the agent's work ends.
- `backend/tests/test_lead.py`, 7 tests of the whole flow with a scripted model, pass with the new tools.
- **A real run with the local model** (acceptance task 1, "fix a failing test"):

| | |
|---|---|
| Project | `textstats.py` with two wrong functions and three failing tests |
| Model | `qwen3.8:27b` on Ollama, for every agent |
| Result | **Verified.** All three tests pass; the tests were not changed. Checked by me on the branch |
| Time | 18 minutes. Cost: nothing |

### What failed, and what the run showed

1. **Seven of the 18 minutes were Sonio's fault.** The verify agent confirmed everything, but wrote "All 4 acceptance criteria confirmed. AC 1: ran ..." instead of the wording Sonio looked for. Sonio read that as not confirmed and sent the work back to the lead, which found nothing to do. Fixed: the `judge` tool. Not yet repeated with the local model after the fix.
2. **The local model writes Linux commands**: `cd /root`, `echo $?`, `> /dev/null`, `;`. Each cost a step. The description of `run_command` now says that this is Windows and which forms work.
3. **`git` does not work inside the sandbox**: the copy there has no repository. Both agents tried `git status` and `git diff`. Open.
4. **PowerShell needs the sandbox inside Sonio's own folder.** In a folder elsewhere it does not find its own working folder, because code in a container may not see the folders above. In real use sandboxes are in Sonio's folder, and the test runs there.
5. In the sandbox, `cd` to a full path is refused for the same reason. The shell uses paths from the project root.

### Not done in this session

- The other two acceptance tasks, and the runs with Fable 5.2 and DeepSeek. DeepSeek needs a key that only you can enter (Neural Core, Add cloud models), and the Fable runs need a spending limit from you.
- The evaluation suite.
- Not re-run after this session's changes: the backend tests outside `test_tools.py`, `test_lead.py`, `test_agents_tools.py`, `test_skills.py`, `test_api.py` and `test_model_runtime.py`; the interface tests.

### Next

Item 3 (saving conversations) first, because pausing for a budget or a question is only useful with it. Then 2, the rest of 4, 5, 6, 8, the merge tool and the secrets test.

## 18 December 2026: Phase 0

### Done

- **Work protected.** Everything is committed on `wip/current-design` and pushed to GitHub (`9a2ffe3`). Nothing went to `main`.
- **[AUDIT.md](AUDIT.md)** and **[ARCHITECTURE_DECISION.md](ARCHITECTURE_DECISION.md)** are written. The decision is open: I recommend keeping Sonio's own agent loop.
- **First run with a real model.**

### The run

| | |
|---|---|
| Task | "Add a GET /health endpoint to this notes service that answers 200 with the JSON {"status": "ok", "notes": <number of stored notes>}. Add a test for it." |
| Project | A notes service of 45 lines on Python's standard library with one test, imported from a local folder |
| Model | `claude-fable-5-1` for every agent, as set on the Models screen. The brief names Fable 5.2 as an example; I did not change your setting |
| Result | Completed, **Verified**, in 1 minute 40 seconds |
| Cost | At most **$0.96**: 66,469 input and 5,902 output tokens in 11 model calls, at $10 and $50 for a million. Cached input is counted at the full price here, so the real cost is lower |
| Limit | Sonio has no budget yet. A script outside Sonio added up the tokens and would have cancelled the run at $4.50. It was not needed |

**Lead (56 seconds, 6 model calls, 16 tool calls).** Read `app.py` and the test. Wrote `specs/health-endpoint/spec.md`, `plan.md` and `tasks.md`. Recorded five acceptance criteria, among them that `/notes` and the 404 for unknown paths stay as they were. Changed `app.py` (2 lines) and the test file with exact replacements, updated the README and wrote `sonio.json`. Ran the tests, tried the endpoints with a script, found that its own test left a response open, fixed that, ran the tests again, and finished. It handed out no task, which fits work of this size.

**Verify agent (36 seconds, 5 model calls, 7 tool calls).** Read both files, ran the tests, tried every criterion with a script against a server inside the test process, then started `python app.py` as a user would and called it over HTTP. Confirmed all five, each with what it ran and saw.

**Checked by me afterwards:** the branch has the change (`app.py` +2 lines, the test +19), and `python -m unittest discover tests` on it passes with 3 tests. The working folder is clean.

### What the run showed

1. **The flow holds for a small task.** The lead followed the Spec Kit order without being forced, kept the change small, and tested before finishing. The verify agent did not trust the tests and started the program itself.
2. **A command was refused without need.** The verify agent started the server in the background and wanted to end it with `taskkill`. The policy refuses `taskkill` as something that acts on the computer. It worked around that with a Python script. Agents need a proper way to start and stop background processes (section 4.1 of the brief).
3. **A program can listen and call itself inside the sandbox.** The server on port 8000 and the request to it were in the same container. Reaching Ollama or PostgreSQL outside it is a different matter and still not possible.
4. **Spec documents for a two-line change are too much.** Three files and five criteria for one route. The lead's instructions ask for this order always; they should leave the size to the lead.
5. **Nothing was shown while it ran** except finished tool calls. No model text, no todo list.
6. **Not learned from this run:** how the lead hands out tasks with a real model, how merging goes, whether the verify agent rejects bad work, anything about long jobs, web applications or local models.

### Not done

- The evaluation suite (`evals/`) is not started.
- Sonio's own browser tests are still the old ones and were not run.
- No local model was tried.

### Next

Waiting for your answers to the questions of this session. Then Phase 1: agent tools and models.
