# Implementation status

Last updated 2026-12-17. Read this first when you continue the work. Update it at the end of every session.

## The rework of 18 December 2026

The fixed pipeline and the platform's own checking were removed. A piece of work is now done by a lead agent, the agents it hands tasks to, and a verify agent, see [ARCHITECTURE.md](ARCHITECTURE.md).

| Area | State | Checked by |
|---|---|---|
| A lead agent does a piece of work alone | Works with a scripted model: it records criteria, writes a file, runs it in the sandbox, and the result can be merged | Test with real isolation |
| The lead hands out tasks, agents work at the same time, their work is merged | Works with a scripted model and two agents | Test: fails unless both are at work at once |
| The verify agent decides, and what it does not confirm goes back to the lead | Works with a scripted model, also when something stays unconfirmed | Tests |
| An application built in stages, one user story after the other | Works with a scripted model for two stories | Test |
| The agents choose every technology | Nothing is given to them. **No real model has built anything in this version**, and no framework, database server or web application was tried | - |
| Superpowers methods for every agent, Spec Kit order and documents for the lead | In the instructions. Whether a real model follows them was not tried | Tests of the texts |

**Removed with the pipeline:** the analyst, the project manager, the setup engineer, the main engineer and the user tester as roles; plan approval; choosing an agent and a model for each task; agents that compete; changing to a larger model after failures; the memory of mistakes; trying web pages in a browser; the security scan; the approved-package list; the built-in support for Python, JavaScript and TypeScript in new work; every check, test run and verdict of the platform itself.

**Still in the code, unused:** the modules of the built-in languages in `backend/src/aep/testing`, the schemas of the old plans in `backend/src/aep/agents/schemas.py`, the checks in `backend/src/aep/orchestration/verification.py` and `quality.py`, and the tables of the removed steps. Projects of earlier versions need some of them for the play button. The browser tests in `frontend/e2e` still describe the old pipeline and were not run.

The rest of this file describes the versions before the rework.

## What works

| Area | State | Checked by |
|---|---|---|
| Setup and start on Windows without Docker | Works from a clean copy, also in a folder with spaces | Run by hand |
| New project from a request to a verified result | Works for small Python modules | Real run, `qwen2.5:14b`: 6 of 6 criteria |
| The agents choose every technology, and several work at the same time | Default for new projects. Works with a scripted model and batch files, with two engineers at once. **Not tried with a real model, a real framework or a database server** | Test with real isolation |
| A verify agent judges the finished work instead of the platform | Default. Works with a scripted model: it rejects wrong code, an engineer fixes it, and the second check confirms it. **Not tried with a real model** | Tests |
| An application built in stages, one user story after the other, each merged before the next starts | Works with a scripted model for two stories in Python. **No application has been built this way with a real model, and none with a server and pages** | Test with two stages |
| An application with a server, pages and tables: `backend/`, `frontend/` and `database/`, each with its own engineer | Planned this way for every new project in Python with JavaScript or TypeScript. Works up to the finished plan with a scripted model. **No such application has been built yet, with a scripted or a real model** | Tests |
| JavaScript and TypeScript, besides Python | Works for a small command line program. Each language is described by a file in `shared/languages` | Tests; real run in TypeScript with `gpt-oss:20b`: 14 of 14 criteria. No web interface or existing JavaScript repository has been built for real yet |
| Any other language: an agent chooses the tools, installs packages and writes the commands to `sonio.json` | The path works with a scripted model and batch files. **No real build has succeeded yet.** Four attempts in C# with `gpt-oss:20b`: in the first, the isolation blocked `dotnet` (fixed); two installed packages, built and ran tests, but the model did not get the project layout right, and they were stopped; one failed at the requirements because of a check that was too strict (fixed). The setup was improved after that and not tried again with a real model | Tests with real isolation; `dotnet` (new project, NuGet packages, build, test, run) by hand in the sandbox |
| Agents run commands: `run_command` and `run_script` | Works with any program on the computer, confined | Tests and real runs |
| Small work is done by one main engineer, larger work by the team | Works, up to 8 modules (`AEP_MAIN_AGENT_MODULES`). The whole team can be chosen for each project | Tests and a real run |
| Several agents work at the same time, each in its own copy of the project | Works in Python, JavaScript and TypeScript, for parts that do not import each other; only Python was tried. Chosen when work starts, on by default in the interface. Other languages: one engineer at a time | Tests that only pass if two agents overlap; real runs with `qwen2.5:3b`, see below |
| Choose the team: other agents, copies with your own wishes, a model for each task; agents that compete | Works with a scripted model in Python. **Not tried with a real model** | Tests with two competing agents, component tests |
| Change the model: a small one for easy tasks, a larger local one after failures, a cloud model if you allow it | Going on with a larger model works with scripted models. The small model for easy tasks and the cloud step were **not tried** | Tests |
| Tell agents something while they work | Works with a scripted model, for agents at work, those that start later, and finished parts | Tests, component test |
| Memory of mistakes in a project | Works with a scripted model. **Whether it helps a real one is not known** | Tests |
| Find the files and tests that a change affects | Works for imports in Python, JavaScript and TypeScript | Tests |
| Try out web pages in Edge or Chrome and repair what is wrong | Works for a plain page with a scripted model, from the server in the container to the browser. **Vite, server frameworks and a real model were not tried** | Tests with the real browser |
| Proof report | Works | Tests |
| Pull request on GitHub | **Only simulated.** Nothing was sent to GitHub | Tests, component test |
| Isolation: each project runs in its own Windows container, without access to your files, stored sign-ins, other projects or programs on this computer | Works. Node.js, TypeScript with Vite, Python, C#, Java and Maven were tried by hand in it. **No agent has built a project in it yet** | Tests that try to break out |
| Play button: use the program before merging it | Works for command line programs, Node servers, plain web pages, Vite, and a server and its pages together. FastAPI, Flask and Django are recognised, but **have not been started for real**. Programs with their own desktop window were not tried | Tests with real isolation, browser test |
| Delete a project, with its folder and history | Works. Refused while work is running | Tests, browser test, real projects |
| Connect a GitHub account on the Protocols screen | Finds the accounts that are signed in on this computer. **Signing in, private repositories and the list of repositories were only simulated** | Tests |
| Change in an existing Git repository | Works for a small change; the source folder stays untouched | Real run, `qwen2.5:14b`: 5 of 5 criteria |
| A project from several GitHub repositories or local folders | Works. Repositories in other languages can be changed too, but that has not been tried with a real model | Tests; real run with `gpt-oss:20b` on `hukkin/tomli` and `octocat/Hello-World`: verified in 9 minutes, 35 of 36 tests passed, 1 skipped by tomli itself. Not tried with a private repository |
| Continue after the backend is killed | Works | Test, and by hand during a repair |
| Pause, resume, cancel, plan approval, package approval | Works | Tests |
| Diagnosis and repair with a limit | Works | Tests and real runs |
| Reporting failure honestly | Works. Unproven criteria are never shown as verified | Tests and real runs |
| Project code cannot change the project, its tests or other files | Works. It runs in a temporary copy, one command at a time | Tests that try to escape; two independent reviews with real attacks |
| Nothing of the request is lost in the specification | The request is compared with the criteria, and gaps are sent back. What stays open becomes a criterion in your own words | **Not confirmed.** Unit tests pass; no real build has finished with it |
| Reasoning models: levels, room for reasoning, recommended sampling | Works with Ollama | Tests and real runs with `qwen3.8:27b` |
| Superpowers working methods, switched on for each model | Works. Not shown to help yet, see [MODEL_SETUP.md](MODEL_SETUP.md) | Tests and real runs |
| Blueprint, the requirement generator: conversation, PDFs and images, hand-over to the Command Centre | Works | Tests, browser test, real runs with `gpt-oss:20b`: 1.5 to 3 minutes for each answer |
| Small designs are planned by code instead of a model | Works, up to 4 modules (`AEP_SIMPLE_PLAN_MODULES`) | Tests |
| Model discovery, memory estimate, benchmark, choice per role | Works with Ollama | Tests and real benchmarks |
| Model library: current list from ollama.com, what runs here, download, update, delete | Works. The list, deleting, and a download of an already installed model were tried with the real Ollama. A complete new download was only simulated | Tests, browser test, real Ollama |
| Cloud models with your own key: Anthropic, OpenAI, Google, xAI, DeepSeek, Mistral, Groq, OpenRouter, any compatible address | **Not tested with a real key.** The providers' addresses and their refusal of a wrong key are checked for real, answers only with simulated servers and with Ollama in the same format | Tests, browser test |
| Interface: Command Centre, project workspace, Blueprint, Taskforce, Neural Core, Protocols | Works, with live updates, dark only, phone width | Component and browser tests |

## Real runs

| Request | Model | Result |
|---|---|---|
| Text statistics (small) | `qwen2.5:14b` | Verified after 1 repair, 9.5 minutes. An earlier run failed on a wrong expectation in a test |
| Limit `Inventory.remove` in an existing repository (small) | `qwen2.5:14b` | Verified, 6 minutes. It also left a `print` and dropped a docstring; a check for both was added afterwards |
| Task store with SQLite (medium) | `qwen3-vl:8b-instruct` | Failed once, not verified once. Three other attempts were stopped after they showed faults in the platform, since fixed |
| Task store with SQLite (medium) | `qwen2.5:14b` | Not verified, after 38 minutes. The only implementation task still failed after 4 repairs |
| Task store with SQLite (medium) | `qwen3.8:27b` with skills | Verified, 11 of 11, no repair, 22 minutes. Checked by hand |
| Task store with SQLite (medium) | `qwen3.8:27b` without skills | Verified, 9 of 9, no repair, 15 minutes. Checked by hand |
| Expense tracker, command line (larger) | `qwen3.8:27b` with skills | **Wrongly called verified** after 35 minutes. The specification contained one of five features. The completeness check was added because of this |
| Expense tracker, command line (larger) | `gpt-oss:20b` without skills | Partially verified after 35 minutes, 4 repairs. All 21 criteria passed and 33 of 34 tests, but **the program does not start** with `python -m`: the call of `main` is missing. Called directly, it passes 25 of 26 independent checks; `OVER BUDGET` is missing with `--month` |
| Shopping list in TypeScript, command line (small) | `gpt-oss:20b`, main engineer | Verified, 14 of 14, after 2 repairs and 2 corrections that came from using the program. Four earlier attempts were stopped or failed and showed faults in the platform, since fixed. Read by hand: it only accepts `--file` after the command, which the request did not settle |
| Four unit converters, only to measure parallel work (tiny) | `qwen2.5:3b` | Twice. In the first run, four agents were at work together for 61 seconds, and Ollama answered four calls at once for 38. 289 seconds of agent work took 86. The programs were not judged, and both runs were stopped after or during the building step. Most parts failed on Python errors of this small model; in the second run, two parts passed and were merged |

**Conclusion:** `qwen3.8:27b` handles medium requests that the smaller models could not. It is slow on a 16 GB GPU, because half of it runs on the CPU: about 95% of the time is waiting for the model.

## Not yet confirmed by a real build

- The completeness check with `qwen3.8:27b`. It worked in a build with `gpt-oss:20b`: all five features were specified.

## Tests

Last run of all backend tests except those with a real model, 2026-12-17, with every project in its own container: 473 of 475 passed, and the tests of containers and of the play button, run separately, passed. One failure was an outdated test. The other was real: the check of JavaScript could not be opened in a container. Both were fixed, and the tests that the fixes touch (138) pass; the rest was not repeated. All 27 component tests pass. Of the 7 browser tests, 6 passed in one run and the new one after its test data was corrected. Lint and types are clean.

After the team choice, races, messages, memory, browser check, proof report and pull requests were added: the new tests and those of the parts that changed pass (152 in one run, and the 3 of `test_pages.py` in another), and all 34 component tests. The rest of the backend tests was not repeated. Of the browser tests, only the main one and the one for phones were run again.

Least covered: the benchmark runner (39%, exercised by real benchmarks instead), the workflow and event routes of the API (44% and 50%, exercised by the browser tests), and the llama.cpp client (70%).

Run them with `scripts\test.ps1 -Live -E2E`.

## Known defects and limits

- "Verified" now means that the verify agent said so. Nothing independent of the models checks it, unless `AEP_PLATFORM_CHECKS=true` is set.
- The agents choose the database. Whether a database server such as PostgreSQL can be downloaded and started inside the container has not been tried.
- Where the agents chose the tools, the platform cannot recognise a test that checks nothing, packages are installed without the approved list, and the container has the internet while it builds.
- The pages of an application expect their server on port 8000. If another program uses that port, the play button gives the server another one and the pages do not find it.
- Lists that a model writes have no size limit any more. One design or one file must still fit into one answer of the model.
- A stage that is not verified stops the build until the developer merges it or builds it again. In a new project a partly verified stage is merged automatically.
- An agent takes at most 60 steps for a task (`AEP_AGENT_MAX_STEPS`), and a failed task is repaired at most 4 times (`AEP_MAX_REPAIR_ATTEMPTS`). Both can be raised.
- A Python server whose `create_app` needs arguments is not offered by the play button. Engineers are told to give every parameter a default.
- Python, JavaScript and TypeScript have built-in support. In other languages, results are found by the names of tests in the output. The platform cannot recognise a test there that checks nothing, and a small model may fail to set the project up.
- A project with one repository in another language is built as a whole by one main engineer.
- Package managers of other languages install without asking, also with `AEP_ASK_FOR_PACKAGES=true`.
- In a container, programs that you installed only for your account are mostly not available, and neither are programs over 300 MB that Windows does not open for it.
- A page that calls `http://127.0.0.1:<port>` instead of `localhost` may not reach a server that the play button started, if that server listens on exactly 127.0.0.1.
- Node programs that make named pipes with names of their own fail in a container.
- In a project with several repositories, pytest settings of the single repositories are not used, and they all share one environment.
- Files kept in Git LFS are not downloaded; their small placeholders are copied.
- An import cannot be cancelled and shows no progress. It ends after 30 minutes for each repository.
- A project keeps the state that was copied. There is no button to fetch newer commits from GitHub.
- Commands that install packages, agents in other languages, and programs started by the play button can use the internet. See [SECURITY.md](SECURITY.md).
- Work runs one task at a time within a project.
- Pause takes effect after the current step, which can take minutes.
- Tasks cannot be edited, only given to other agents.
- Agents cannot compete in writing acceptance tests, or in languages without built-in support.
- A pull request needs a project with a single repository from GitHub. New projects and projects from several repositories cannot open one.
- Roles still missing: frontend engineer, security reviewer, documentation engineer.
- The models sometimes add requirements that nobody asked for. Read the criteria, or turn on plan approval. A verified result proves the listed criteria, nothing more.
- The code reviewer of small models reports false findings. They are advice and do not change the verdict, unless their severity is high or critical.
- Cloud models have never done real work here, because no key was available. Expect small gaps with single models.
- The model library reads web pages. If ollama.com changes them a lot, the list stays empty with a message until the platform is updated.
- Whether a model runs is estimated before the download, from its size and usual memory needs.
- The cost of cloud models is neither shown nor limited.
- Cloud and local models wait in the same queue, although they do not use the same hardware.
- llama.cpp is tested with simulated answers only.
- The benchmark has ten cases and no long-running task. One run is a rough indication.
- Acceptance tests called the functions of a command line program instead of starting it. Since then engineers and QA are told to start it, and a program without a start is sent back. The TypeScript build above did this.
- A very large project makes every command slower, because it is copied each time: about 20 seconds at 20,000 files.
- A planning case of the benchmark can fail because of a length limit that the model is not told.

## Not started

Symbol graph, Windows Sandbox and Hyper-V adapters, agent control room, project health, replay, maintenance mode, backup, installer. See the [roadmap](ROADMAP.md).

## Continue here

1. Try the team choice, races and the browser check with a real model, and a pull request in a test repository.
2. Try a web interface and an existing JavaScript repository with a real model.
3. A real build in a language without built-in support, best with a stronger model.
