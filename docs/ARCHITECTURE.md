# Architecture

One backend process, one frontend, one database, and a local model runtime. The decision records of the first version are kept in [history](history/README.md).

```
Browser (Next.js, port 3400)
   |  HTTP and server-sent events
Backend (FastAPI, port 8400, 127.0.0.1 only)
   |-- orchestration   LangGraph workflow, one thread per running workflow
   |-- agents          role definitions, tool loop, structured output
   |-- tools           what an agent can ask for; checks permissions
   |-- execution       broker: policy, isolation, limits, output capture
   |-- model runtime   providers, scheduler, retries, fit estimates
   |-- git, testing, security scan, projects
   |
PostgreSQL (port 5433): all state and the workflow checkpoints
Ollama (port 11434) or llama-server: inference; cloud providers only if connected
```

## How a piece of work is done

There is no fixed pipeline. A piece of work has four steps (`orchestration/graph.py`), and what happens inside them is decided by the agents (`orchestration/lead.py`):

1. **Prepare.** The work gets its own Git branch.
2. **Lead.** A lead agent reads the request and the project and decides everything: what to build first, the languages, frameworks and database, the folders, the tests, and what it does itself or hands out. It writes files, runs commands and hands tasks to other agents with the tool `hand_out_tasks`.
3. **Verify.** A verify agent builds, starts and uses the result and reports on every acceptance criterion. What it does not confirm goes back to the lead, up to `AEP_MAX_REPAIR_ATTEMPTS` times. Its report is the verdict. A criterion that it does not mention counts as not confirmed.
4. **Report.** What was done is written to `docs/delivery/` in the project, from the record.

**The platform decides nothing about the software.** It chooses no technology, plans no tasks, runs no test of its own, inspects no code and refuses no "finished". It gives the agents a place to work that is closed off from the computer, runs them at the same time, merges their work and keeps the record.

## Agents

Eleven roles are defined in `agents/roles.py` and stored, with versions, in the database. Each is named after a philosopher whose thinking fits the job: Socrates (requirements writer), Marcus Aurelius (lead), Plato (software architect), Leibniz (backend), Berkeley (frontend), Diderot (database), Spinoza (integration), Popper (QA), Descartes (debugging), Hume (verifier) and Kant (code reviewer). The names are for people only; models are not told them. The interface repeats them in `frontend/lib/agents.ts`. The texts say who an agent is and how it works with the others, not what code to write.

**Handing out tasks.** The lead gives a list of tasks, each with a title, an agent and instructions. Each agent gets a working copy of the project as it is at that moment (a Git worktree under `worktrees/`, `orchestration/places.py`) and a container of its own, so nobody sees half-finished files of another. Up to `parallel` agents work at the same time (project setting, at most `AEP_MAX_PARALLEL_AGENTS`). When an agent finishes, its work is kept as a commit, and the lead gets its report with the list of files it changed. Nothing is merged for the lead: it brings each task in with its `merge_task` tool when it has looked at it. If the task and the project changed the same lines, nothing is merged and the lead is told which files clash; it then says whether those files get both versions between Git's markers for it to edit, the project's version or the task's version. Each task is a row in `tasks`, so the Plan tab shows them.

**Your own agents.** The developer can make copies of the agents that the lead can give tasks to, with a name and wishes of their own. The lead sees them in its list.

**Spec Kit.** The lead is told to work in the order of GitHub's Spec Kit and to keep its documents in `specs/` of the project: `spec.md`, `plan.md`, `data-model.md`, `contracts.md` and `tasks.md`. It records the acceptance criteria with the tool `set_criteria`. The project setting `principles` is the constitution: it comes first in what every agent is told. The Requirement Generator is the specify and clarify step for people. See `shared/spec-kit`.

**Superpowers.** Each agent gets the working methods of the Superpowers skills that fit its work (`agents/skills.py`): the lead gets brainstorming, writing-plans, dispatching-parallel-agents, subagent-driven-development, executing-plans and verification-before-completion; engineers get test-driven-development; the debugging engineer systematic-debugging; the reviewer the two review skills; the verify agent verification-before-completion. They are on for every model unless turned off on the Models screen. See `shared/skills/superpowers`.

**Stages.** A requirement with several user stories is built one story after the other (`orchestration/stages.py`, table `stages`). Each story is a piece of work of its own, with its own lead and verify agent, on top of the stories before it. The most important stories come first. Edge cases and the numbered requirements are the last stage. The scenarios of a story are its acceptance criteria, word for word, and the lead cannot replace them. The lead sees the whole requirement, so that names, data and interfaces fit later stages. A verified stage is merged and the next one starts by itself. In a new project a partly verified stage is merged too, and the stage list says so. Any other result waits for the developer, who merges it or builds the stage again. The setting `stages: false` builds everything in one piece of work.

**Messages.** What the developer says during the work is stored. An agent at work reads it before its next step (`orchestration/dialogue.py`).

**No size limits and no step counts.** No list that a model writes has a limit, and nothing counts the steps of an agent. What ends work that goes wrong is the budget of the developer: the project settings `budget_usd` and `budget_minutes` hold for one piece of work, and when one is used up the work pauses and says so (`LeadNodes._may_go_on`). Prices are in `model_runtime/prices.py`. An agent that repeats the same call five times without a different result is stopped.

**Tools of an agent** (`tools/`): `read_file` with line numbers and ranges, `find_files`, `search` with regular expressions, `write_file`, `replace_in_file` (the old text must occur exactly once), `delete_file`, `run_command` in cmd, PowerShell or, where `scripts/busybox.ps1` installed it, a small Unix shell (`shell=bash`, busybox for Windows), with a shell that remembers its folder and variables across all three (`tools/shell.py`), `start_process`, `read_process` and `stop_process` for programs that keep running, `browser` to use a page of such a program as a person would (`tools/browsing.py`: open, look, click, fill, press; every answer is the text of the page, its numbered buttons, fields and choices, and what went wrong on it), `todo`, `web_fetch`, `run_script`, and `finish`. Models that were trained on OpenAI's patch format, such as gpt-oss, also get `apply_patch` (`tools/patch.py`); which models is set for each model and otherwise follows its name. The lead also has `hand_out_tasks`, `merge_task` and, outside stages, `set_criteria`. The verify agent has `judge`: it names the calls behind each judgement, and Sonio stores what it recorded for them with the criterion (`cited`). The verdict is only ever what the verify agent recorded; where the lead set no criteria, the request is the one criterion.

**Conversations are kept.** After every model call and every tool result the conversation of an agent is stored with its run (`agent_runs.conversation`). If the work is paused, runs out of budget, or Sonio stops, the same agent goes on from there, carries out the tool calls it had asked for, and is told that its programs and its shell's state are gone. Tasks that the lead had handed out are found again by the content of that call: finished ones return their report, the others go on.

**Git for agents.** The copy of a project in which commands run has a repository of its own (`Sandbox.repository`). It reads the history of the project but cannot change it, so `git status`, `diff`, `log` and `commit` work. When an agent commits there, the platform makes the same commit in the project with the agent's message. The repository of the project itself is never given to code in a container, and the platform never runs Git in the copy's repository: the settings and hooks of a repository decide which programs Git starts.

## Technology

The agents choose every technology. Commands run in the sandbox of the project, which has the internet, so agents install tools and packages there themselves (`ExecutionBroker.shell`). The lead writes `sonio.json` with the commands that set up, build, test and start the software; the play button uses its `start` commands. The working copy of each agent has a sandbox of its own, and all of them use the tools that were downloaded for the project (`ExecutionBroker._project_tools`).

Projects made by earlier versions with built-in Python, JavaScript or TypeScript support keep their play button (`testing/launch.py`). New work in them is done like all other work.

## Running project code

Project code never runs in the project folder. For every command, the broker copies the project without Git repository, environment and links to `runs\`, runs the command there, takes back the test report, and deletes the copy. The project folder is not writable for that code. Copying costs time: about 20 seconds for a project with 20,000 files.

Projects in other languages have a lasting copy in `sandboxes\` (`execution/sandbox.py`), because package managers and compilers need what they downloaded and built. Before each command it is made equal to the project, except for files that Git ignores and for what programs of the same agent wrote there since its last command, such as the data file of a server that it started: only files that changed in the project are copied again. Another agent starts from the project. Files that hold credentials, such as `.env`, are never copied. New and changed files of an agent's command are then taken over into the project, as plain files. The final verification uses a new copy and only the downloads from there. The sandbox is deleted with the project and after a merge.

The play button uses the same isolation (`project_management/live.py`), with these differences: the copy stays until the window is closed, the program gets input, and it may use the internet. Several programs can run together in one copy. Servers and pages in different folders are started together and reach each other by the ports in their code. `testing/launch.py` finds what can be started. While programs run, other commands of the same project wait. Other projects go on.

Everything runs in a Windows container (AppContainer) that belongs to the project ([decision 010](history/010-container-per-project.md)):

| File in `execution/` | Task |
|---|---|
| `appcontainer.py` | Makes containers and starts processes in them |
| `isolation.py` | Chooses the mode, opens folders for one project, limits time, memory and processes |
| `access.py` | Permissions of files, and copies of programs that a container cannot use where they are |
| `in_container/` | Files of Sonio that run in a container: what Node.js and Python load first, so that ordinary programs work there, and the check of JavaScript |
| `drive.py` | The drive letter that Java needs |
| `relay.py`, `tunnel.py` | Connect the browser with a server in a container, which nothing outside can reach directly |

## Blueprint, the requirement generator

A conversation that turns a wish into a requirement (`requirements/`). It only writes text. The developer takes the text to the Command Centre and starts the work there.

1. [docling](https://github.com/docling-project/docling) turns attached PDFs and images into text with tables. It runs in its own Python environment (`tools\docling`), because it is large, and confined like project code, because a file can be hostile.
2. For images, an installed model that can see describes the picture. docling reads only the words in it.
3. The default model writes a document with the sections of [Spec Kit](../shared/spec-kit/README.md). It first lists the goals, and code requires a user story for each of them.
4. The result is compared with what the person wrote. Gaps are added once.

Conversations are in the database, attachments in `uploads\`. Deleting a conversation deletes both.

## Models

A provider implements `ModelProvider` (`model_runtime/types.py`). Product code names no model. The scheduler limits how many run at once, estimates memory before loading, and refuses a model that would exhaust system memory.

`OllamaLibrary` (`library.py`) reads the pages of ollama.com, because there is no public interface for the list and the site asks programs not to use its `/api/`. It looks at links and texts only, so a new design rarely breaks it; if it does, the page says so and everything else keeps working. `ModelStore` (`store.py`) downloads and deletes through Ollama.

Cloud providers (`cloud.py`, `claude.py`) implement the same protocol, so agents do not know the difference. `CloudConnections` checks a key, stores it through `KeyStore` and registers the provider; only models the developer ticks are stored. `Message.state` carries what a provider wants back unchanged, such as signed thoughts. It is dropped as soon as the conversation is shortened, because it is only valid for the exact text before it. See [MODEL_SETUP.md](MODEL_SETUP.md).

## Where things are

| Path | Content |
|---|---|
| `backend/src/aep` | The modules above; `application/container.py` connects them |
| `backend/migrations` | Alembic migrations |
| `backend/tests` | Tests. `scripted.py` is a test-only model that returns prepared answers |
| `frontend/app`, `components`, `lib` | Pages, views, and the API client |
| `scripts` | Setup, start, database, tests |
| `shared` | Approved package list, example requests, sources of the working methods |
| `sandboxes` | Downloads and compiled files of projects in other languages. Not committed, can be deleted while Sonio is not running |
| `projects` | Generated and imported projects, each its own Git repository. Not committed |

## Extending

- **A model runtime:** implement `ModelProvider` and add it in `application/container.py`.
- **A role:** add a `RoleTemplate` in `agents/roles.py`, and name it in the plan schema if the planner may use it.
- **A working method:** add a `Guide` for an `Activity` in `agents/skills.py`.
- **Languages:** agents choose them and write the project's commands to `sonio.json`; nothing has to be added to Sonio for a new one. `testing/` only keeps what the play button needs to start projects of earlier versions that have no `sonio.json`: where the Python and JavaScript parts of a project are and how their programs start.
