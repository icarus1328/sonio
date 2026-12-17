# Architecture

One backend process, one frontend, one database, and a local model runtime. The reasons are in the [decision records](adr/README.md).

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

## Who decides what

Code decides the workflow. A model only fills in content: a specification, a plan, a file, a diagnosis. Every answer is validated, and no answer can change the state of a task.

```
prepare > requirements > architecture > environment > plan > approve_plan
   > [ dispatch > implement > verify (> repair > verify)* ]*
   > review (> address_review) > final_verify > report
```

- **Crash safety.** LangGraph saves a checkpoint in PostgreSQL after each stage. A stage that was interrupted runs again, and each stage tolerates that. An advisory lock stops a second backend from running the same work.
- **Pause and cancel** take effect between stages; cancel also stops a running command or model call.
- **States.** Every task state change goes through one transition table (`domain/states.py`) and is stored with its reason.

## Evidence

A specification that leaves something out would make every later check meaningless. The request is therefore split into exact quotes, code checks that the quotes cover it, and a quote without a criterion sends the specification back. After two attempts it becomes a criterion in the original words. Every agent also sees the original request.

An agent that says it is finished only moves its task to *review required*. The verifier then builds the project and runs the tests itself. The database refuses a completed task without an evidence record.

Acceptance criteria are numbered. An independent QA agent writes tests named `test_ac_<number>_...`. (In JavaScript, the names start with `AC <number>:`.) The final verification reads the report of the test tool and maps each result to its criterion. Tests that cannot fail are rejected by inspecting their syntax tree. The verdict is calculated from these facts:

| Verdict | Meaning |
|---|---|
| Verified | Every criterion has a passing test, all tests pass, every task is complete, no serious finding is open |
| Partially verified | Some criteria are proven |
| Not verified, Failed, Blocked | As named. The report lists why |

Failures that existed before the work began are recorded first and are not blamed on it.

## Agents

Twelve roles are defined in `agents/roles.py` and stored, with versions, in the database. Each is named after a philosopher whose thinking fits the job: Socrates (requirements writer), Aristotle (product analyst), Plato (software architect), Confucius (project manager), Hypatia (main engineer), Leibniz (backend), Diderot (database), Spinoza (integration), Popper (QA), Descartes (debugging), William James (user tester) and Kant (code reviewer). The names are for people only; models are not told them. The interface repeats them in `frontend/lib/agents.ts`. They differ in instructions, tools and the paths they may write. A task's agent may write only the files its task owns. QA cannot change product code; the reviewer cannot write at all.

**One or several.** A design with at most 8 modules (`AEP_MAIN_AGENT_MODULES`) becomes a single task for the main engineer, who writes code and acceptance tests, runs them, and gets failures back directly, without a separate diagnosis or model review. Its tests are inspected like those of the QA agent, the security scan still runs, and the user tester still tries the program from the request alone. The report says that one agent wrote both. Larger work, or a project with the setting `team`, is split among the other roles.

**At the same time.** With the setting `parallel` above 1, every module becomes a task, and a task waits only for the modules that its own imports (`orchestration/team.py`). Each agent works in its own Git worktree under `worktrees/`, with its own container, so nobody sees half-finished files or changes what another agent is testing. Installed packages are shared through links. Finished work goes into the project one task at a time: it first takes over what others finished, and is tested again together with that. If two agents changed the same lines, the version of the agent whose task owns the file stays, and the activity log says so. The state of every task is in the database and its files are in the worktree, so pause, approval and a restart work as before. Languages without built-in support still have one engineer at a time, because their downloaded tools are in one shared folder. See [ADR 011](adr/011-parallel-agents.md).

If the model has skills turned on, code adds one short working method to the instructions, chosen by the activity (`agents/skills.py`). The methods are adapted from the Superpowers plugin; [its sources and the reasons for leaving parts out](../shared/skills/superpowers/README.md) are in the repository. A method never changes tools or permissions, and the model cannot choose one. Each run records which method it used.

## Languages

Agents can use any language. Python, JavaScript and TypeScript have built-in support, with a [profile](../shared/languages/README.md): how to recognise it, its programs, the commands that build and test, and what agents are told. An *engine* (`testing/python_toolchain.py`, `testing/node_toolchain.py`) installs packages and reads test reports. A project uses a `Stack` of one or more languages, for example Python and TypeScript in two folders.

| | Python | JavaScript and TypeScript |
|---|---|---|
| Build | `compileall` | Every file is parsed; `tsc`; `npm run build` if there is one |
| Tests | pytest | vitest, jest, `node --test`, or the project's own `npm test`, of which only success or failure is known |
| Packages | Wheels only | npm without install scripts, confined, away from the project |

For all others, the platform knows nothing about the language (`testing/any_toolchain.py`):

1. If the request does not clearly name a built-in language, the model chooses one (`LanguageChoice`).
2. The setup engineer installs tools and packages, creates the project files, and writes `sonio.json` with the commands that set up, build, test and start the project. It is finished when the platform has run them and seen a small test by name. If that fails, a second attempt starts from scratch.
3. One main engineer does all the work.
4. The final verification runs these commands in a new copy. A test belongs to criterion 3 if its name contains `AC3_` and the first characters of the request's id. The platform looks for these names in the output of the test command. If the command succeeds, the tests it names have passed; if it fails, only those count whose line says so. A criterion whose test is never named stays unverified.

This is weaker than a test report: the platform cannot recognise a test that checks nothing.

Agents have a general tool, `run_command`, which runs any command line under the isolation described below. What a command prints helps the agent but proves nothing. In Python and JavaScript projects, `npm install <name>` and `pip install <name>` are handed to the platform, which installs the packages, and asks you first if `AEP_ASK_FOR_PACKAGES` is on.

## Running project code

Project code never runs in the project folder. For every command, the broker copies the project without Git repository, environment and links to `runs\`, runs the command there, takes back the test report, and deletes the copy. The project folder is not writable for that code. Copying costs time: about 20 seconds for a project with 20,000 files.

Projects in other languages have a lasting copy in `sandboxes\` (`execution/sandbox.py`), because package managers and compilers need what they downloaded and built. Before each command it is made equal to the project, except for files that Git ignores. New and changed files of an agent's command are then taken over into the project, as plain files. The final verification uses a new copy and only the downloads from there. The sandbox is deleted with the project and after a merge.

The play button uses the same isolation (`project_management/live.py`), with these differences: the copy stays until the window is closed, the program gets input, and it may use the internet. Several programs can run together in one copy. Servers and pages in different folders are started together and reach each other by the ports in their code. `testing/launch.py` finds what can be started. While programs run, other commands of the same project wait. Other projects go on.

Everything runs in a Windows container (AppContainer) that belongs to the project ([decision 010](adr/010-container-per-project.md)):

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
- **Built-in support for a language:** add a profile in `shared/languages`. If no engine fits its tools, implement `Toolchain` (`testing/profile.py`) and add it in `testing/toolchains.py`.
