# Implementation status

Last updated 2026-12-16. Read this first when you continue the work. Update it at the end of every session.

## What works

| Area | State | Checked by |
|---|---|---|
| Setup and start on Windows without Docker | Works from a clean copy, also in a folder with spaces | Run by hand |
| New project from a request to a verified result | Works for small Python modules | Real run, `qwen2.5:14b`: 6 of 6 criteria |
| Change in an existing Git repository | Works for a small change; the source folder stays untouched | Real run, `qwen2.5:14b`: 5 of 5 criteria |
| A project from several GitHub repositories or local folders | Works; repositories without Python are read-only | Tests; real run with `gpt-oss:20b` on `hukkin/tomli` and `octocat/Hello-World`: verified in 9 minutes, 35 of 36 tests passed, 1 skipped by tomli itself. Not tried with a private repository |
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

**Conclusion:** `qwen3.8:27b` handles medium requests that the smaller models could not. It is slow on a 16 GB GPU, because half of it runs on the CPU: about 95% of the time is waiting for the model.

## Not yet confirmed by a real build

- The completeness check with `qwen3.8:27b`. It worked in a build with `gpt-oss:20b`: all five features were specified.
- The check that a finished program starts.

## Tests

Last complete run, 2026-12-16, all passing: 313 backend tests, 19 component tests, 4 browser tests. Lint, types and the production build were clean.

Cloud models and the model library were added after it. Their own tests pass, and so do all 21 component tests and the 6 browser tests. The complete backend suite has not finished on this version.

Least covered: the benchmark runner (39%, exercised by real benchmarks instead), the workflow and event routes of the API (44% and 50%, exercised by the browser tests), and the llama.cpp client (70%).

Run them with `scripts\test.ps1 -Live -E2E`.

## Known defects and limits

- Only Python is written and tested. A repository without Python can be part of a project with several repositories, but only to be read.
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
- Acceptance tests called the functions of a command line program instead of starting it. Since then engineers and QA are told to start it, and a program without a start is sent back. No build has run with this yet.
- A very large project makes every command slower, because it is copied each time: about 20 seconds at 20,000 files.
- A planning case of the benchmark can fail because of a length limit that the model is not told.

## Not started

Parallel work in worktrees, symbol graph, engineering memory, impact analysis, AppContainer and other isolation adapters, agent control room, project health, replay, maintenance mode, backup, installer. See the [roadmap](ROADMAP.md).

## Continue here

1. Reduce the time per build further: fewer model calls for small projects.
2. Continue with phase 4 of the roadmap.
