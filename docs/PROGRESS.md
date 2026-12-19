# Progress

What was done, how it was tested, what failed, what is next. Newest session first.

## 19 December 2026, afternoon: what makes the verify agent reject a page that does not work

Your instructions: show tool-reported problems in the report; then three changes for the verify agent, with a check run after each on a copy of the board that still has the person-filter bug; qwen3.8:27b only if it still confirms. The decision-buttons project is deleted.

### Tool-reported problems in the report

What a tool itself said was wrong (for now: what the browser reports about a page, such as a choice that the page undid, an error in the page's code, a request that failed) is stored with the call. Both reports and the workflow page print it beside the judgement that names the call, and list the rest under "Problems that tools reported and no judgement names". Sonio shows it and changes no status.

### The check runs

Target: project "Task board with the person-filter bug (check target)" (`0d5c8f5f`), the board at commit `154dc9c`, before the fix. Request as before: check the three criteria of stage 3, change nothing. All on gpt-oss:20b. What counts is the first verification round; after a rejection Sonio's repair loop let the lead fix the filter on the work's branch (nothing was merged, so the target kept its bug), and later rounds judged the repaired page.

| Change | Run | First round: person filter | Time of that round | Whole run |
|---|---|---|---|---|
| Before (three runs earlier today) | | confirmed, three times | | about 2 min |
| 1. judge with `expected`, `observed`, `verdict` | `68963c15` | **not confirmed**. Observed: the tool's own sentence that the page put the list back to "All" | 23 s | 137 s |
| 1. again | `4154c36a` | **not confirmed**: "selection remained All. No tasks were filtered" | 43 s | 795 s, four rounds |
| 1 + 2. browser before code, the page is the truth | `78d606df` | **not confirmed**: "board still displays all tasks" | 46 s | 144 s |
| Final code, effort back at medium | `d09017e1` | **not confirmed**: "after selecting Mia still shows all tasks" | 62 s | 351 s, four rounds |
| 1 + 2 + 3. reasoning effort high for the verify agent | `7fcc6e78` | no judgement: stopped after reading the same file again and again | 846 s | **58 min**, five rounds, ended partly verified |

- **Change 1 is what made the verify agent reject it**, in every run at medium effort (four of four, against none of three before). Having to quote what it saw next to what the criterion expects was enough; it quoted the browser's answer and concluded from that.
- **Change 2** kept the rejection and changed nothing that these runs can show: the verify agent already used the browser before any code in the runs with change 1 alone.
- **Change 3 takes effect and made things worse.** Ollama accepts the level: the same question got 310 characters of reasoning at low, 498 at medium and 1,246 to 2,235 at high, and the run is recorded with `reasoning_effort: high`. With it, the verify agent wrote 12 to 25 times as many tokens for each round, read code before the browser in every round, stalled once, and in round 2 rejected the filter four times in a form that the judge tool refused, so nothing was recorded. It is a setting for each project (`agent_efforts`) and is **off**; gpt-oss:20b stays at medium for the lead and the verify agent, as before. There is no field for it in the interface yet.
- **qwen3.8:27b was not tried**: your condition was that the verify agent still confirms after 1 to 3, and it does not.
- One run each (two for change 1) is little. The direction is clear for change 1 against the three earlier runs; between 1 and 2 these runs show no difference.

### Found on the way

- In every run the first `judge` call was refused, because gpt-oss gives each named call as an object instead of one text. At high effort that cost a whole round its judgement. The judge tool now understands both; the first version of that fix did not work, as the final run showed, and was corrected afterwards (covered by a test, not by another run). A name without the word "browser" or with quotation marks is matched too.
- **The repair loop ignores "change nothing".** The request said to check only; after the rejection the lead was asked to fix what the verify agent found, and did. Nothing reaches the project without a merge, but a check-only request has no way to say so. Open.

### Tests

389 backend tests passed before the last small fix to the argument check; after it the tool, agent and lead tests were run again (68 passed), not the whole suite; ruff and mypy clean (102 source files). 33 interface tests pass, tsc clean. New tests: tool-reported problems in a tool's answer and in both reports, a call named as an object.

## 19 December 2026, midday: old tables dropped, a browser for the agents

Your instructions: back up and drop the old tables, a browser tool for every agent, no test data in delivered apps, fix the person filter through Sonio, show the decision buttons, report the Anthropic calls and check for the key.

### The tables

- **Backup:** `docs/history/db-backup-2026-12-19/`, made with pg_dump 18 before anything was dropped. `tables.sql` (1.9 MB) holds `milestones`, `task_dependencies`, `findings`, `lessons`, `test_runs`, `test_results`, `model_evaluations` and `model_evaluation_cases` with their data. `tasks_milestone_crew_race.csv` and `workflows_trial.csv` hold the dropped columns with the ids of their rows. The folder is **not in Git**: the test output in it contains paths of this computer and code of earlier projects. No key-shaped text is in it.
- **Migration 0017** dropped the eight tables (`lessons` was empty) and the columns `tasks.milestone_id`, `tasks.crew`, `tasks.race` and `workflows.trial`. It ran on your database at the restart; the tables and columns are gone.
- **Pages:** the sections "Review findings", "Open serious findings" and "Trial run", the grouping of tasks by milestone, and the routes for lessons and test results are removed. The Plan tab now lists every task; before, it only listed tasks that had a milestone, so the tasks that the lead hands out today never showed there. An old project page was opened afterwards and loads.
- To bring the data back: `psql -f docs/history/db-backup-2026-12-19/tables.sql` into the database, after `alembic downgrade 0016`.

### Browser tool

`browser`, for every agent that may run commands (`tools/browsing.py`, on `testing/browser.py`): open, look, click, fill, press. Edge or Chrome of this computer, without a window, with an empty profile that is deleted afterwards. The agent's server runs in the sandbox, so the same tunnel as for the play button carries the connections there. The browser can load from nothing else. Every answer is the text of the page, its numbered buttons, fields and choices, and what went wrong on it. A list of choices shows which entry is chosen, and when a page undoes a choice the answer says so in a sentence. A browser step can be named as evidence ("browser fill 4 Mia").

Test: `test_an_agent_uses_a_page_of_its_server_in_a_browser` (a page served in the sandbox: empty form, two entries, a choice that works, a choice that the page undoes, an address outside the project refused).

### Instructions

- All agents: a page is tried with the browser; trials run on a copy of the store or a new one, and nothing from trials stays in the project.
- Lead: what a user does on a page is done on the page before finishing; the store is handed in as a new user should find it.
- Verify agent: a criterion about a page is checked on that page, not by reading files, calling routes or a script of its own; say what the page must and must not show before each step; test data in the delivered store is a defect to report.

### Stage 3 of the task board again: the bug was **not** caught

Three check runs on the unchanged task board (request: check only, change nothing), gpt-oss:20b. All three ended "verified" although the person filter did not work.

| Run | What the verify agent did | Its judgement on the person filter |
|---|---|---|
| 1 (`8645b76d`) | The lead set no criteria, so there was one for everything. Chose "Mia" in the browser, the board still showed everybody | confirmed, "JS filtering applies correctly" |
| 2 (`58246d6f`), three criteria, the tool now shows `chosen now: "All"` | Chose "Mia", saw the list still on "All" | confirmed, "UI select change was not performed due to tool limitation" |
| 3 (`363ef44c`), the tool now says: "Mia" was chosen, and the page then put the list back to "All" ... for its user this choice does nothing | Read that sentence | confirmed, "No evidence of malfunction" |

So the browser tool works and was used, and the search criteria are now really checked on the page with browser steps as evidence. But gpt-oss:20b does not draw the conclusion when the page contradicts the code it has read: it trusts the code. Sonio did not change the verdict. What a reader of the report sees for that criterion is evidence that does not show the choice at all, which is the weak spot made visible, not removed.

What could help, for you to decide: a stronger model for the verify agent only; or showing in the report, beside the agent's judgement, the sentences in which a tool itself reported a problem during verification (a fact from the record, not a verdict of Sonio).

### Person filter fixed through Sonio

Request to the lead (`4a01c162`): choosing a person does nothing, fix it; and the board must start empty. The lead changed 8 lines in `public/script.js` (it now keeps the choice when the list of persons is rebuilt) and emptied `data/tasks.json`. The verify agent checked it on the page with 12 browser steps as evidence, and its own test tasks did not end up in the project. My check in a copy, in the browser: with "Mia" chosen the board shows only Mia's tasks in all columns and the choice stays; with "PAINT" searched as well, only "Order paint" is left; the delivered store is `[]`. Merged into the project's main branch.

### Decision buttons

Seen in the browser on a made-up stage: project "Test stage for the decision buttons" (`91f1fae4`), with one workflow written straight into the database as finished and partly verified. The page shows "Stage 1 is finished but was not merged...", the unconfirmed criterion with the verify agent's words, and the buttons "Merge stage 1 as it is" and "Build stage 1 again". I did not click them: nothing was built in that project. Delete the project when you have seen it.

### Anthropic

- **Calls:** [history/anthropic-usage.md](history/anthropic-usage.md) lists every agent run on an Anthropic model: 17 runs, 182 calls, **$15.21 at list prices**. Eight early runs were recorded without cached input and are priced in full there ($5.52), so the real charge was lower. Not in the total because Sonio records no tokens for them: one answer in the Requirement Generator, failed calls that were retried, and the checks when a key was connected. Your Anthropic account page has the number that counts.
- **Key:** searched for `sk-ant-` followed by ten or more key characters in every file of the folder (without `.venv`, `node_modules`, the database files and `tools`), in every object of the Git repository (1,046 objects, 20 commits, also unreachable ones), in `logs/` (20 MB) and the database log, and in all 253 text and JSON columns of the database. **Nothing found.** No Anthropic variable in `.env` or the environment, and no provider is connected in Sonio. Not searched: the binary files of the database itself, and anything outside `D:\AI_AGENTS`.

### Tests

385 backend tests passed after the tables were dropped, and 387 on the final code with the browser tool. Ruff and mypy clean (102 source files). 33 interface tests pass, tsc clean.

## 19 December 2026, morning: leftover code removed, task board built again

You said: remove the rest of item 8 and build the task board again.

### Leftover code

Removed, about 3,900 lines in 45 files (commit `aeb5b8a`):

- The model benchmark: `model_evaluation/`, its three routes, the Score and Speed columns, the Benchmark button and the results list in Neural Core, and the recommendation by score. Models are compared with `evals/` now.
- The plans of the old pipeline in `agents/schemas.py`. What the Requirement Generator uses stayed.
- Of the built-in languages, everything except what the play button needs to start projects of earlier versions: where the Python and JavaScript parts are, and how their programs start. Gone: installing packages, builds, test commands, reading test reports, inspecting tests, guides, the static scan, `orchestration/quality.py`, `testing/acceptance.py`, `testing/junit.py`, `security/static_scan.py`, the files in `shared/languages` and the two lists of approved packages. `testing/` went from about 2,700 to 870 lines, of which 414 are `browser.py`.
- Methods without callers in `services.py`, `context.py`, `tasks.py`, `repository.py`, `broker.py`, and the tests of all of the above.

Kept on purpose: `testing/browser.py` (for the browser tool of the verify agent), approvals, `LiveRuns.serving`, and the old browser tests, which `scripts/test.ps1 -E2E` still starts.

**Not done: the tables.** `milestones` (35 rows), `task_dependencies` (50), `findings` (26), `test_runs` (281), `test_results` (3,733), `model_evaluations` (9) and `model_evaluation_cases` (80) hold data of your earlier projects, and the pages of those projects still show the first five. Dropping them cannot be undone, so no migration was written. `lessons` is empty. The columns `crew`, `race` and `trial` are still there too.

Tests: 385 backend tests passed with 1 failure, a test of the removed JavaScript check; it is removed and its file passes (12). Ruff and mypy clean (101 source files). 34 interface tests pass, tsc clean.

### Task board on gpt-oss:20b, third build

`evals/results/gpt-oss-20b-task-board-3.jsonl`. All four stages built, verified and merged in 20 minutes (the first build took 30 and stopped in stage 4). Two repair rounds. No stage waited, so the decision buttons were again not seen in the browser.

What I checked myself, in a copy of the result with an empty store, in the browser and over /api:

| Check | Result |
|---|---|
| Add a task, it shows in "To do" with the person | works |
| Form without a title | "Title is required", nothing added |
| Title of 201 characters | refused with 400, nothing stored |
| `<b>bold</b>` as a title | shown as text |
| Move forward, back; counts in the headings | works |
| Delete a task in "Done" | works |
| Search "PAINT" | finds both paint tasks, not "Call Ben" |
| Search that finds nothing | says so, Clear brings the board back |
| Tasks after a restart of the server | still there |
| **Choose a person** | **does nothing.** The page rebuilds the list of persons before it reads the choice, so the choice is always "All" |
| Store as delivered | `data/tasks.json` is committed with 6 tasks that the agents added while testing |

**The verify agent confirmed the person filter although it does not work.** The evidence in the delivery report shows why: for all three criteria of stage 3 it ran a Python script that filters `data/tasks.json` by itself, and never used the page. This is what the cited evidence is for: the weak proof is visible in the report. Sonio did not change the verdict, as decided. It is the strongest argument so far for giving the verify agent a browser.

**The Unix shell is used.** Of 158 `run_command` calls, 111 named `shell=bash` (93 ended well), and 16 of 28 `start_process` calls. The first build stopped in stage 4 because Ollama could not read a curl command with cmd quoting; nothing like it happened this time. `apply_patch`: 17 worked, 4 were refused.

## 19 December 2026, last: a Unix shell for agents

You said: download busybox.

- Downloaded `busybox-w64u-FRP-6354-g5f09fb446.exe` (683,520 bytes) from frippery.org, the site of its author, into `tools/busybox/busybox.exe`. Its SHA-256 matches the list on the site. `tools/` is not in Git, so the program is not committed. `scripts/busybox.ps1` gets the same file again on another computer and refuses any file with another SHA-256; `scripts/setup.ps1` calls it.
- It starts inside the sandbox, where the shell of Git for Windows cannot.
- Agents can now give `shell=bash` to `run_command` and `start_process`. ls, cat, grep, sed, awk, find, `;`, `$?`, `/dev/null` and here-documents work there. The folder and the variables carry over between cmd, PowerShell and this shell. The choice is only named to the model where the program is installed; elsewhere the hints still point to PowerShell.
- It is busybox's shell (ash), not GNU bash: arrays and a few other forms of bash do not exist there. The tool description says that it is a small Unix shell.
- Test: `test_a_unix_shell_runs_in_the_sandbox` (listing, pipe, exit code, a here-document with an empty line, variables across shells, `exit 7`, starting python from it, a refused command, a program that keeps running, and a computer without busybox). It is skipped where busybox is missing.
- Not done: no real run of an agent with it yet, so whether gpt-oss:20b chooses it is not known.

## 19 December 2026, later: Phase 1, fourth session

Your decisions at the start: gpt-oss:20b is the default for all agents, qwen3-vl:8b for anything that needs images, qwen3.8:27b is no default. Everything in this session ran on local models.

### Done

| Item | State |
|---|---|
| Defaults | gpt-oss:20b is the default and no role or project points to another model. Images are read by the installed vision model that fits the GPU (qwen3-vl:8b-instruct). The "better model" hint on the Models page now only names a model that fits the GPU, so it no longer suggests qwen3.8:27b |
| Data loss when the sandbox copy is synced | **Fixed**, with a test in which a server writes a data file between two commands |
| Partly verified stages | **Never merged by themselves any more.** The build waits, shows what was not confirmed, and you choose: merge as it is, or build the stage again |
| Evidence for judgements | **Done.** `judge` takes the commands behind a judgement; both reports print them with the output that Sonio recorded, or say "no evidence". The verdict stays the verify agent's |
| Tools for gpt-oss | `apply_patch` in OpenAI's patch format, offered by model. `read_file` takes a range such as 120-200. `set_criteria` is not offered in stages. `dir` works in the sandbox. Bash from Git for Windows cannot run there, see below |
| A real run with helpers | **Done on the third attempt**: three helpers at the same time, three merges, four criteria, every judgement with evidence, my own check passed. The first two attempts each showed a defect of Sonio, both fixed |
| Item 2, live view | **Done**: what every agent is doing right now, seen in the browser during the helper run |
| Secrets | **A leak found and closed**: `.env` and key files of a project were copied into the sandbox, where an agent could print them. New test that an agent cannot read or print secrets |
| Access violation lines in the tests | **Cause found**, see below. Harmless |
| Item 8, leftover code | **Partly**: the old checker, three unreachable modules and their tests are gone (about 800 lines), old documents are in `docs/history/`. The larger part is still there, see "Not done" |

**Data loss.** Before every command Sonio made the sandbox copy equal to the project. A file that a running server had written there, such as its data file, was put back to the project's version, and a restart of the server lost it as well. Now Sonio remembers, for the shell of one agent, what each file looked like in the project and in the copy after the last command. A file that changed only in the copy is left alone. A file that changed in the project is copied again, so the agent's own edits still win. The next agent starts from the project again. For an agent that may write, such data reaches the project after its next command, as before.

**Partly verified stages.** The old rule merged a partly verified stage of a new project and went on. Now only a stage in which everything was confirmed is merged automatically. For any other stage the page shows the criteria that were not confirmed, with what the verify agent said, and two buttons.

**Evidence.** The verify agent names the commands, addresses or files that it gave to its tools. Sonio looks them up among the calls it recorded for that agent and stores the input and the recorded output with the criterion. A command that it never ran is not shown, and the agent is told so and can call `judge` again. A judgement without any evidence keeps its verdict and is printed with "no evidence".

**Verdict without criteria.** Found by the second helper run: when the lead recorded no criteria, Sonio read the verdict out of the words of the report, and "the tests cannot run" came out as verified. Now the request itself is the one criterion in that case, and only a recorded judgement of the verify agent confirms it. Sonio reads nothing into a report any more.

**Why the lead did not hand out work before.** Found by the first helper run. Ollama shows gpt-oss a list of objects only as "any[]", so the model did not know what a task looks like and wrote everything itself. Tool descriptions now say in words what the items of a list look like. With that, the lead handed out three tasks in both later runs.

**Bash in the sandbox.** Bash and the other Unix tools of Git for Windows (ls, cat, grep, sed) cannot start inside the sandbox: they end at once with exit code 0xC0000142 and print nothing. Their runtime needs shared objects that Windows does not give to a program in a container. Changing that would mean weakening the sandbox, so I did not. Instead: when such a program fails this way, or a command is not known, the agent is told to use PowerShell, where ls, cat, rm, cp and mv exist. A real alternative is a single native program that brings a Unix shell (busybox for Windows, about 700 KB). It would have to be downloaded, which needs your yes.

**`dir`.** In the command prompt `dir` asks Windows for the name of the drive, which a program in a container may not read. Sonio now lists the folder with PowerShell when an agent writes `dir`, with /b, /s and /a.

### The helper runs (gpt-oss:20b, task `split-across-helpers`)

Three independent converters for a unit kit, with a request that asks the lead to hand each one to a helper. I ran the project's tests and the hidden check on every result myself.

| Run | Helpers | Verify agent | My check | Time | What it showed |
|---|---|---|---|---|---|
| 1 | none | verified | passed | 116 s | The lead did not know the shape of a task and wrote everything itself. It wrote a file `criteria.py` instead of calling `set_criteria` |
| 2 | 3, all merged | verified | **failed** | 272 s | The lead then moved the tests into a folder that hides the package, and was stopped after repeating itself. The verify agent reported that the tests cannot run, and Sonio's own rule still made it "verified" |
| 3 | 3, all merged | verified, 4 criteria, all with evidence | passed | 111 s | Everything worked together. 15 tests pass, the command line gives the right values |

In run 3 the lead called `merge_task` once with a wrong value, was told the allowed ones, and then merged all three. `apply_patch` was used in every run and accepted nearly every time.

### Access violation lines in the tests

They come from Windows itself, inside the call that starts a program in a container (`CreateProcessW` with an AppContainer). Measured in a small script: exactly two such lines for every start in a container, in any thread, with or without network, with a small or a large environment; none for an ordinary start. Windows handles them itself and the program starts normally. They show only because pytest turns on Python's fault handler, which prints every access violation, also handled ones. Sonio itself does not turn it on. Running the tests with `-p no:faulthandler` hides them.

### Tests

- Backend, full suite: **496 passed** after the first five items, and **472 passed** on the final code. The number is lower only because the tests of the removed code went with it (the command translation and the old verdict rules); nothing failed in either run. Ruff and mypy are clean.
- Interface: types clean, 34 component tests passed. Seen in the browser: the live view during a helper run, and the new setting of a model. The decision buttons of a waiting stage have a component test but were not seen in the browser, because no build was waiting. The browser tests (Playwright) are still the old ones and were not run.

### Not done

- **Most of the leftover code.** Still there: the plans of the old pipeline in `agents/schemas.py`, the built-in languages (`testing/python_toolchain.py`, `node_toolchain.py` and what belongs to them, about 1,500 lines), `model_evaluation/` with its page, the unused tables, and their tests. They hang together and the play button of earlier projects uses a part, so this needs a session of its own. No migration for the unused tables yet.
- **A browser for the verify agent**, and reading screenshots with qwen3-vl:8b.
- The web app (task board) was not built again after the fixes.

### Next

1. Build the task board again on gpt-oss:20b and check the app and the evidence myself, now that data files survive and partly verified stages wait.
2. The rest of the leftover code, with the migration.
3. Item 6 is done as far as `apply_patch`; measure whether gpt-oss does better with it than without.
4. More evaluation tasks, towards 20 to 30.

## 19 December 2026: Phase 1, third session

Decisions from you during the session: **no Anthropic API any more** (the credit is used up), local models through Ollama only, no run on any cloud model unless you say so (DeepSeek included), and the web app run on local models without a time cap.

### Done

| Item | State |
|---|---|
| Full backend suite first | **486 passed** on the code as pushed. On the final code of this session: **491 passed** |
| Prompt caching on Fable 5.2 | **It takes effect.** Measured on three reruns, see below |
| Rest of item 4: budget fields, live cost, prices you can edit | **Done**, checked in the browser |
| Item 5: model for each agent in each project, local only, pause on model errors | **Done** |
| Merge tool for the lead | **Done** |
| A list that arrives as text | **Refused with a clear error**, for every tool of an agent |
| Git: exactly what the agent staged | **Done**, including files it removed with the commit |
| Hidden checks moved into `evals/` | **Done**: four tasks, a runner, and a script for whole applications |
| Qwen slowdown, Ollama context and GPU memory | **Measured**, see below |
| Anthropic removed from Sonio | **Done**: default model local, key deleted, no cloud provider connected |
| gpt-oss:20b on the three acceptance tasks | **3 of 3 passed**, about one minute each |
| Web app with three stories on Fable 5.2 | **Stopped at your word** after stage 1 of 4. $7.76 spent |
| Web app on local models (gpt-oss:20b) | **All four stages built and merged in about 30 minutes**; one scenario of stage 1 not confirmed |

**Cost and caching.** Every model call is a row in `model_calls` with input, cache-read, cache-write and output tokens (`GET /workflows/{id}/usage`). Cost is worked out with four prices for each model: input, output, cache read, cache write. The list prices are in `model_runtime/prices.py`; in Neural Core you can set each of the four for a cloud model, and a model without a known price shows "price unknown" instead of $0. The project page shows cost, budget, tokens and the cached share while agents work, and has a panel "Budget and models of this project".

**Models for a project.** `agent_models` in the settings of a project gives a role its own model there (`default` for all agents of the project). `local_only` refuses cloud models for the project: work pauses with a message naming the agent and the model, and nothing is sent. A model that keeps failing (after the three tries the gateway already makes), a rejected key or an empty account now **pauses** the work with the reason on the project page, where it failed the work before. Resume continues the same conversations.

**Merge tool.** The work of a helper is no longer merged for the lead. Its report names the commit and the files; the lead looks at it (`git show` works in its shell) and calls `merge_task`. Where the task and the project changed the same lines nothing is merged, and the lead says what happens to those files: both versions between Git's markers for it to edit, the project's version, or the task's version.

**Tool arguments.** Every tool of an agent is now checked against what it declares: a list must be a list, an object an object, required values must be there. The error says what was sent and what is wanted, so the model can call again. Both local models did exactly that in the runs below. The lenient reading of lists from the last session is gone.

**Commits of agents.** Sonio still runs no Git in the copy's repository. It reads the commit, its folders and its files as plain files, and builds the same tree in the project. The result is compared with the tree the agent made; only if they are equal is it committed. What the agent did not stage stays uncommitted. If the objects cannot be read (after `git gc` in the copy), it falls back to committing everything.

### Prompt caching and real cost (Fable 5.2, before Anthropic was removed)

The three acceptance tasks again, with every call recorded. All three passed.

| Task | Time | Real cost | Same tokens without the cache | Input read from the cache |
|---|---|---|---|---|
| Failing tests | 66 s | $0.35 | $0.75 | 81% |
| Feature in three files | 182 s | $1.16 | $2.65 | 82% |
| Bug from a stack trace | 71 s | $0.43 | $1.17 | 86% |
| Total | | **$1.94** | $4.57 | |

- Every call reads the whole earlier conversation from the cache and writes only what the last step added. Uncached input was 22 to 36 tokens for a whole task.
- The cost of the last session's runs was reported as at most $4.56. With caching the real cost of such runs is about 40% of that.
- **Size of the fixed part**, measured (it is what the first call of an agent reads from the cache in a new project): lead **4,864 tokens** (instructions, working methods and 17 tools), verify agent **2,628 tokens**, helpers about 2,400 by size of text. This is small next to a conversation of 10,000 to 90,000 tokens, so shortening it saves little.
- What would save more, in order: (1) fewer and larger steps of the verify agent, which made as many calls as the lead; (2) not sending the file tree and README in the first message when the agent reads them anyway; (3) `run_command` has the longest description (1,100 characters), half of it Windows hints that only local models need.
- **Found and changed:** when a conversation outgrew the window, Sonio shortened a little of the oldest part before every call. That changes the beginning each time, so nothing is read from the cache any more (and a local runtime reads the whole conversation again). It now shortens down to half of the window in one go and then leaves the beginning alone for many steps.

### Local models: GPU memory and speed

The GPU has 16 GB (NVIDIA RTX PRO 4000 Blackwell laptop). Measured with Ollama 0.40.22 at the context size Sonio sends (`num_ctx`), nothing else loaded. Ollama runs here with `OLLAMA_NUM_PARALLEL=4`, flash attention and an 8-bit KV cache.

| Model | Context | Size in memory | Where it runs | Writes | Reads a prompt | Images |
|---|---|---|---|---|---|---|
| qwen3.8:27b | 32,768 | 21 GB | **47% CPU**, 53% GPU | 16 tokens/s | 690 tokens/s | yes |
| qwen3.8:27b | 16,384 | 19 GB | 37% CPU, 63% GPU | 19 tokens/s | 750 tokens/s | yes |
| qwen3.8:27b | 8,192 | 18 GB | 31% CPU, 69% GPU | 28 tokens/s | | yes |
| **gpt-oss:20b** | 32,768 | 13 GB | **100% GPU** | **121 tokens/s** | 6,700 tokens/s | no |
| qwen2.5:14b | 16,384 | 16 GB | 11% CPU, 89% GPU | 40 tokens/s | 1,800 tokens/s | no |
| qwen3-vl:8b-instruct | 16,384 | 10 GB | 100% GPU | 92 tokens/s | 3,800 tokens/s | yes |
| qwen2.5:7b | 16,384 | 7 GB | 100% GPU | 103 tokens/s | 4,300 tokens/s | no |
| qwen2.5:3b | 16,384 | 3.6 GB | 100% GPU | 199 tokens/s | 9,000 tokens/s | no |

- **Qwen 3.8 27B does not fit this GPU at any context.** Its weights alone are 16.5 GB. A smaller context only moves the share on the CPU from 47% to 31%.
- **Why its steps got slow:** reading a conversation of 17,600 tokens took 26 to 38 seconds when its beginning had changed, and 1.8 seconds when it had not. Sonio's shortening changed the beginning with every step once the conversation passed 17,400 tokens (see above; fixed). Writing an answer with reasoning at 16 tokens a second adds a minute or two.
- Of the models not installed, Sonio's library rates these as fitting the GPU with tool support: qwen3 14b, qwen2.5-coder 14b, deepseek-r1 14b, mistral-small 22b, gemma4 12b (images), qwen3.5 9b (images), ministral-3 14b (images). None was downloaded.

### gpt-oss:20b against Qwen 3.8 27B

The three acceptance tasks. "Passed" means verified by the verify agent, the tests of the project pass, and the hidden check passes.

| Task | gpt-oss:20b | Qwen 3.8 27B |
|---|---|---|
| Failing tests | Passed, 76 s, 25 steps, 3 s a step | Passed, 773 s, 12 steps, 64 s a step |
| Feature in three files | Passed, 71 s, 22 steps, 3 s a step | Passed at the second attempt, 1,342 s, 26 steps, 52 s a step |
| Bug from a stack trace | Passed, 51 s, 28 steps, 2 s a step | Passed, 314 s, 15 steps, 21 s a step |
| Pass rate | 3 of 3 at the first attempt | 3 of 3, one of them at the second attempt |

What gpt-oss:20b did that is worth knowing:
- It writes commands as on Linux (`python - <<'PY'`, `cat <<EOF`, `sed`, `/tmp`), which fail here. It reads the error and goes on another way, at the cost of steps.
- It called tools that do not exist (`apply_patch`, `edit_file`) and recovered from the error.
- It sent criteria as objects, was told that each must be one text, and sent them again correctly.
- In the feature task its lead recorded no criteria, so the verify agent judged by the request alone.
- Its verify agent tried to **change the code** in one task. It has no tools for that and its commands failed, but its final summary says it modified a function. Nothing was modified. A verify agent that reports things it did not do is a risk with this model.

**Recommendation.** gpt-oss:20b for the lead, the helpers and the verify agent: it is the only strong model that runs fully on the GPU, and it is 10 to 25 times faster a step. Qwen 3.8 27B only where its judgement is worth the wait. For screenshots the verify agent needs a model that reads images: of the installed ones that is qwen3.8:27b (slow) and qwen3-vl:8b (fits the GPU, 92 tokens/s). gpt-oss:20b cannot read images. Two ways when the browser tool exists (Phase 4): the verify agent on gpt-oss:20b with qwen3-vl:8b describing the screenshots to it, or the verify agent on a model with images. Both models do not fit the GPU together, so each change of model costs about 6 seconds of loading.

### Web app run on Fable 5.2 (stopped)

Requirement: `evals/apps/task-board.md`, three user stories plus edge cases, built in four stages.

- **Stage 1** (add tasks and see them): verified and merged. $5.08, lead 38 calls, verify agent 36 calls.
- **Stage 2** was cancelled after 17 calls of the lead ($2.68) when you stopped the Anthropic API. Total **$7.76**.
- **Helpers: not used.** The lead wrote the specification, the plan, the server, the page and the tests alone, in both stages. So the merge tool was not exercised by a real model.
- **The verify agent rejected nothing.** It restarted the server five times with a fresh database, sent forms and read the HTML with scripts, and confirmed all three scenarios.
- **Both agents looked for a browser.** The verify agent searched for Edge and Chrome, the lead tried to download Playwright. They checked the page by reading HTML with regular expressions, which says nothing about what a user sees or can click. A browser tool would have replaced about 15 scripts of the verify agent.
- **A bug of Sonio stopped the run for 47 minutes.** The lead started its server and called `run_script`, which waited for the turn of the project that the lead's own server held. Fixed: scripts run in the agent's shell. Nothing was spent while it hung, and after the restart the lead went on from its saved conversation.
- **Smaller findings:** `dir` in cmd answers "Access is denied" in the sandbox (PowerShell's `Get-ChildItem` works). A port stayed busy for a moment after `stop_process`. The lead tried `set_criteria` in a stage and was refused, as intended.

### Web app run on local models

The same requirement, every agent on gpt-oss:20b, no time cap. **All four stages were built and merged in about 30 minutes.** No story came near two hours. I did not check the application myself: what follows is what Sonio and its agents did.

| Stage | Result | Time | Rounds back to the lead | Steps (lead / verify agent) |
|---|---|---|---|---|
| 1. Add tasks and see them | Partly verified (2 of 3), merged | 15 min | 4 | 160 / 169 |
| 2. Move through the columns | Verified, merged | 7 min | 2 | 85 / 81 |
| 3. Find by person and text | Verified, merged | 3 min | 0 | 30 / 16 |
| 4. Edge cases and requirements | Verified, merged after one Resume | 4 min | 0 | 9 / 41 |

- **Helpers: not used**, in any stage, as with Fable. The lead built everything itself, so no real model has called `hand_out_tasks` or `merge_task` yet. They are covered by the scripted tests only.
- **The verify agent did reject work.** Stage 1 went back to the lead four times and stage 2 twice. In stage 2 it found that the page showed only one column although the interface for moving tasks existed, and the lead then built the three columns.
- **Stage 1 stayed partly verified:** "the tasks are still there after a restart" was never confirmed. **This is most likely Sonio's fault and not the model's.** The app keeps its tasks in `tasks.json` in the project. Before every command of an agent Sonio makes the sandbox copy equal to the project again, which puts the old `tasks.json` back over what the running server wrote. I read this from the code and the transcripts and have not tested it yet. Fable avoided it by chance, by keeping its data in a folder that `.gitignore` names. It has to be fixed before applications are run in earnest (Phase 5).
- **The pause on model errors worked as built.** In stage 4 gpt-oss:20b wrote a tool call three times that Ollama could not read (Python inside JSON). The work paused with that message on the project page. One Resume, and the stage finished verified.
- **Steps wasted on the wrong form of a call:** `read_file` with `lines: "1-200"` was refused more than 25 times ("start and lines are whole numbers"), Linux commands (`cat`, `sleep`, `jq`, here-documents) about ten times, tools that do not exist (`open_file`, `list_files`, `run_file`) four times. The model recovered each time.
- **Both models tried `set_criteria` in every stage** and were refused, because the scenarios of a stage are its criteria. The tool should not be offered there.
- A new project is merged when it is partly verified. That rule is the platform's, from before the build brief, and it let stage 1 through with one scenario open.

### Anthropic removed

- The default model is local. No role and no project had a model of its own.
- The Anthropic connection is removed in Sonio, which deletes the stored key. No cloud provider is connected, and Sonio reads no key from the environment.
- Tests: the cloud tests use a fake transport and never open a connection. Evals: `evals/run.py` and `evals/build.py` refuse to start while an agent is set to a cloud model, unless `--cloud` is given.
- Anthropic spending in this session before the stop: $1.94 for the caching measurement and $7.76 for the web app run.

### Tests

- Backend, whole suite, final code: 491 passed. Since then two small changes with their own tests passing: `run_script` in the agent's shell, and the guard in the eval scripts.
- New tests: the merge tool with and without a clash, pause when a model keeps failing, models of a project and local only, cost with cached input, argument checks, a commit that holds only what was staged, a script while the agent's own program runs.
- Interface component tests: 34 passed. The browser tests are still the old ones.
- The test output shows "Windows fatal exception: access violation" lines from the sandbox code on every run. The tests pass; the cause is not looked into yet.

### Next

First what the runs showed, because local work depends on it: (1) data that a running program writes into the project is lost at the agent's next command; (2) `read_file` should take a range such as 1-200; (3) `dir` answers "Access is denied" in the sandbox; (4) `set_criteria` is offered in stages where it is always refused; (5) no model has used helpers yet, so `hand_out_tasks` and `merge_task` need a real run in which the lead is asked to hand out work. Then item 2 (live view), item 6 (edit format for each model), item 8 (delete leftover code) and the test that agents cannot read secrets.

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
