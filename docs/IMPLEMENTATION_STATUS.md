# Implementation status

Last updated 2026-12-17. Read this first when you continue the work. Update it at the end of every session.

## What works

| Area | State | Checked by |
|---|---|---|
| Setup and start on Windows without Docker | Works from a clean copy, also in a folder with spaces | Run by hand |
| New project from a request to a verified result | Works for small Python modules | Real run, `qwen2.5:14b`: 6 of 6 criteria |
| JavaScript and TypeScript, besides Python | Works for a small command line program. Each language is described by a file in `shared/languages` | Tests; real run in TypeScript with `gpt-oss:20b`: 14 of 14 criteria. No web interface or existing JavaScript repository has been built for real yet |
| Agents run commands: `run_command` and `run_script` | Works. No shell, only the programs of the project's languages, in a temporary copy | Tests and real runs |
| Small work is done by one main engineer, larger work by the team | Works, up to 8 modules (`AEP_MAIN_AGENT_MODULES`). The whole team can be chosen for each project | Tests and a real run |
| Delete a project, with its folder and history | Works. Refused while work is running | Tests, browser test, real projects |
| Connect a GitHub account on the Protocols screen | Finds the accounts that are signed in on this computer. **Signing in, private repositories and the list of repositories were only simulated** | Tests |
| Change in an existing Git repository | Works for a small change; the source folder stays untouched | Real run, `qwen2.5:14b`: 5 of 5 criteria |
| A project from several GitHub repositories or local folders | Works; repositories in other languages are read-only | Tests; real run with `gpt-oss:20b` on `hukkin/tomli` and `octocat/Hello-World`: verified in 9 minutes, 35 of 36 tests passed, 1 skipped by tomli itself. Not tried with a private repository |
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

**Conclusion:** `qwen3.8:27b` handles medium requests that the smaller models could not. It is slow on a 16 GB GPU, because half of it runs on the CPU: about 95% of the time is waiting for the model.

## Not yet confirmed by a real build

- The completeness check with `qwen3.8:27b`. It worked in a build with `gpt-oss:20b`: all five features were specified.

## Tests

Last complete backend run, 2026-12-17: 446 tests, all passing. After it the workflow, the agents' tools and deletion were changed again. The tests of those parts (206) pass on the final version, the others were not repeated. All 24 component tests and the 6 browser tests pass. Lint and types are clean, and the production build works.

Least covered: the benchmark runner (39%, exercised by real benchmarks instead), the workflow and event routes of the API (44% and 50%, exercised by the browser tests), and the llama.cpp client (70%).

Run them with `scripts\test.ps1 -Live -E2E`.

## Known defects and limits

- Python, JavaScript and TypeScript are written and tested. A repository in another language can be part of a project with several repositories, but only to be read. Other languages need a profile and usually some code that reads their test reports.
- Generated code can reach the Windows Credential Manager, where Git keeps its GitHub sign-in. Only a stronger isolation (AppContainer, phase 6) prevents that. See [SECURITY.md](SECURITY.md).
- In a project with several repositories, pytest settings of the single repositories are not used, and they all share one environment.
- Files kept in Git LFS are not downloaded; their small placeholders are copied.
- An import cannot be cancelled and shows no progress. It ends after 30 minutes for each repository.
- A project keeps the state that was copied. There is no button to fetch newer commits from GitHub.
- Generated code can read your files and use the network. See [SECURITY.md](SECURITY.md).
- Work runs one task at a time within a project.
- Pause takes effect after the current step, which can take minutes.
- Tasks cannot be edited or given to another role in the interface.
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

Parallel work in worktrees, symbol graph, engineering memory, impact analysis, AppContainer and other isolation adapters, agent control room, project health, replay, maintenance mode, backup, installer. See the [roadmap](ROADMAP.md).

## Continue here

1. Stronger isolation with AppContainer (phase 6), before more languages whose installers run their own scripts.
2. Try a web interface and an existing JavaScript repository with a real model.
3. Add the next language as a profile in `shared/languages`.
