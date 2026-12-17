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

If the model has skills turned on, code adds one short working method to the instructions, chosen by the activity (`agents/skills.py`). The methods are adapted from the Superpowers plugin; [its sources and the reasons for leaving parts out](../shared/skills/superpowers/README.md) are in the repository. A method never changes tools or permissions, and the model cannot choose one. Each run records which method it used.

## Languages

Each language has a [profile](../shared/languages/README.md): how to recognise it, which programs may run, the commands that build and test, and what agents are told. An *engine* (`testing/python_toolchain.py`, `testing/node_toolchain.py`) installs packages and reads test reports. A project uses a `Stack` of one or more languages, for example Python and TypeScript in two folders.

| | Python | JavaScript and TypeScript |
|---|---|---|
| Build | `compileall` | Every file is parsed; `tsc`; `npm run build` if there is one |
| Tests | pytest | vitest, jest, `node --test`, or the project's own `npm test`, of which only success or failure is known |
| Packages | Wheels only | npm without install scripts, confined, away from the project |

Agents have a general tool, `run_command`. It splits a line into arguments without a shell, accepts only programs of the project's languages, and runs them in a temporary copy. What a command prints helps the agent but proves nothing. `npm install <name>` and `pip install <name>` are handed to the platform, which installs approved packages and asks you about others.

## Running project code

Project code never runs in the project folder. For every command, the broker copies the project without Git repository, environment and links to `runs\`, runs the command there, takes back the test report, and deletes the copy. The project folder is not writable for that code. Copying costs time: about 20 seconds for a project with 20,000 files.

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
| `projects` | Generated and imported projects, each its own Git repository. Not committed |

## Extending

- **A model runtime:** implement `ModelProvider` and add it in `application/container.py`.
- **A role:** add a `RoleTemplate` in `agents/roles.py`, and name it in the plan schema if the planner may use it.
- **A working method:** add a `Guide` for an `Activity` in `agents/skills.py`.
- **A language:** add a profile in `shared/languages`. If no engine fits its tools, implement `Toolchain` (`testing/profile.py`) and add it in `testing/toolchains.py`.
