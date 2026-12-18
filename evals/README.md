# Evaluation tasks

Small software tasks that are given to a running Sonio, to see what it can do with a model and what that costs.

    python evals/run.py <label> [--budget DOLLARS] [--minutes N] [task ...]

Sonio must be running (`scripts\start.ps1`). The model that the agents use is the one set in Neural Core, so set it
before a run and name it in the label. Both scripts refuse to start while an agent is set to a cloud model, unless `--cloud` is given: a cloud model costs money with every task. Results go to `evals/results/<label>.jsonl`, one line for each task.

## What a task is

A folder under `tasks/`:

| Part | What it is |
|---|---|
| `project/` | The files of a small project. Sonio gets a copy as a Git repository. |
| `task.json` | The request in the words of a user, and the command that runs the tests of the project. |
| `check.py` | The hidden check. It runs in the finished project and is never copied into it, so no agent sees it. |

A task passes only if all three hold: the verify agent confirmed the work, the tests of the project pass, and the hidden
check passes. The first alone is what Sonio says about itself; the other two are measured from outside.

## The tasks so far

| Task | What is asked |
|---|---|
| `fix-failing-tests` | Two functions with defects that their tests show. |
| `add-feature` | A new command and a changed one, across a command line, a store and a report. |
| `fix-from-stack-trace` | A crash that users reported, given as a stack trace, with a test to add. |
| `add-route` | One more route in a small web service, with a test. |
| `split-across-helpers` | Three independent converters, with a request that asks the lead to hand each one to a helper and merge their work. |

The first three are the acceptance tasks of Phase 1. The build brief asks for 20 to 30 tasks and a comparison with
Claude Code on the same tasks; both are still to do.
