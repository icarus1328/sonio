# Audit of Sonio against the build brief

18 December 2026, commit `9a2ffe3` on `wip/current-design`. Read from the code. Where something was only read and not run, it says so.

## Summary

The design of the brief is in place: a lead agent, eight helpers in Git worktrees, a verify agent, stages, and nothing in the platform that decides about the software. What is missing is most of what makes a harness usable for real work: asking the user, memory across long jobs, a browser, background processes, budgets, permissions and undo. The agent tools are simpler than those of Claude Code. Nothing has run with a real model before the Phase 0 run recorded in `PROGRESS.md`.

## What exists and works

Checked by tests with a scripted model and real Windows isolation, unless stated.

| Part | Where | State |
|---|---|---|
| Steps of a piece of work: prepare, lead, verify, report | `orchestration/graph.py`, `lead.py` | Works |
| Lead agent with file tools, commands, `hand_out_tasks`, `set_criteria` | `lead.py`, `tools/toolbox.py` | Works |
| Helpers in worktrees, up to 4 at once, merged as they finish | `lead.py`, `places.py` | Works with two agents |
| Verify agent whose report is the verdict; unconfirmed work goes back to the lead | `lead.py` | Works |
| Stages, one user story after the other, merged in between | `stages.py`, `runner.py` | Works for two stories |
| Mid-run messages reach an agent before its next step | `agents/runner.py`, `dialogue.py` | Works. They cannot pause or stop; the buttons do that |
| Pause, cancel, resume after a restart | `orchestration/runner.py` | Works at the level of steps, see gaps |
| Sandbox: an AppContainer for each project and each working copy | `execution/` | Works. Tested with batch files and, in earlier versions, Python, Node and .NET |
| Models: Ollama, llama.cpp, Anthropic, OpenAI-compatible providers | `model_runtime/` | Works. Streaming from the provider, tool calls, images in, token counts, retries with backoff, prompt caching for Anthropic |
| A model for each role | `model_runtime/registry.py`, Models screen | Works, for the whole installation, not per project |
| Blueprint (requirement chat with PDFs and images) | `requirements/` | Works |
| Projects from a request or from repositories | `project_management/` | Works |
| Play button, diff, file browser, merge, pull request, proof and delivery report | `project_management/live.py`, `api/`, frontend | Play button works for projects with `sonio.json` and for earlier Python and Node projects. Pull request was only simulated |
| Copies of agents with own instructions, project principles | `agents/registry.py`, `services.py` | Works |
| Spec Kit order and Superpowers methods | `agents/roles.py`, `agents/skills.py` | Instructions only. Whether a real model follows them is unknown |

## Corrections to section 2 of the brief

- **Step limits exist.** A helper gets 60 steps for a task (`AEP_AGENT_MAX_STEPS`), the lead 240 for each run, the verify agent 120. The size limits that were removed are those on lists that a model writes. The step limits are in `lead.py` and are a count, not a budget.
- **Model per agent is global**, not per project.
- **Resume is coarse.** State is saved after each of the four steps. If Sonio stops while the lead works, the lead starts again from its first message. The files it wrote are still there, its conversation is not.

## Gaps against section 4

### 4.1 Agent loop and tools

| Required | State |
|---|---|
| Streaming to the live view | Missing. Providers stream, but the interface shows a tool call only when it is finished, and no model text |
| Read with line numbers and partial reads | Missing. `read_file` returns up to 16,000 characters, without line numbers |
| Edit by exact unique replacement | Exists (`replace_in_file`) |
| Glob and grep with limits | Partly. `list_files` lists everything; `search_text` finds plain text, 40 matches, no patterns |
| Persistent shell for each agent | Missing. Every command is a new `cmd` process in the project root. Only cmd, not PowerShell |
| Timeouts, truncated output with the full output saved, exit codes | Exists |
| Background processes with tools to read and stop them | Missing. Agents are told not to start servers |
| Web fetch, web search | Missing |
| Todo list for each agent | Missing |
| Delete files | Only files made in the same task |

### 4.2 Talking to the user

| Required | State |
|---|---|
| Ask-user tool that waits and survives restarts | Missing. The table `approvals` and the status `AWAITING_APPROVAL` exist from plan approval and can carry it |
| Messages can change direction, pause or stop | Partly: they change direction |
| Blueprint requirement in the lead's context | Exists: it is the request |

### 4.3 Long jobs and memory

| Required | State |
|---|---|
| Budgets in money and time | Missing. Tokens are counted for each agent run; no prices, no limit |
| Context compaction | Missing. `fit_context` cuts old tool results to 150 characters. Nothing is summarised |
| Project memory file | Missing |
| Notes between stages | Missing. A stage knows the files and the requirement |
| Resume with pending questions, todo lists, background processes | Missing, see above |

### 4.4 Checking work

| Required | State |
|---|---|
| Browser tool | Missing as a tool. `testing/browser.py` drives Edge or Chrome over CDP (open, click, type, read text and console, screenshots) and was used by the removed browser check. It can become the tool. Playwright is not a dependency of the backend |
| Run-the-program tool | Missing. `LiveRuns.serving` starts the servers of a project and can become the tool |
| Verify agent as an agent | Exists |
| Proof report from the logs | Partly. It shows criteria and the verify agent's words. Commands and their output are in the database but not in the report. No screenshots |
| Sonio's own browser tests | Outdated: `frontend/e2e/platform.spec.ts` and `backend/tests/e2e_server.py` describe the old pipeline. Not run |

### 4.5 Safety, sandbox and undo

| Required | State |
|---|---|
| Reach Ollama and cloud APIs from the sandbox | Cloud: the container has the internet. Ollama: **no**. A container cannot reach programs that listen on this computer |
| PostgreSQL test database | **Not possible today**, for the same reason. Whether a server can be installed and started inside the container is untried |
| Packages from approved registries | Any registry: the container has the whole internet. No allow-list of hosts |
| Dev servers that the browser tool can open | The play button does this through a tunnel (`execution/tunnel.py`, `relay.py`). Not available to agents |
| Permission modes, allow and deny rules | Missing. Everything inside the sandbox is allowed. A static policy refuses some command lines (`execution/policy.py`) |
| Approval for destructive commands | Missing |
| Checkpoints with rollback from the UI | Missing. There are Git commits at the end of each agent run and each task |
| Secrets out of files, logs and prompts | API keys are encrypted in `secrets/` and never given to agents or the sandbox. Not checked: whether an agent could print something secret from the environment. Needs a test |

### 4.6 Helpers and merging

Exists as required. The lead decides everything. Helpers return a report of up to 2,000 characters. Merging is automatic when a helper finishes; there is no separate merge tool, and the lead cannot refuse a merge.

### 4.7 Models

| Required | State |
|---|---|
| One interface for Anthropic, OpenAI-compatible, Ollama | Exists |
| Model per agent, per project | Global only |
| Tell the user when a model cannot use a tool | Partly: models without tool calling are marked |
| Pause on repeated failure instead of switching | Fails the work instead of pausing. No automatic switching |
| "Local models only" for a project | Missing |
| Prompt caching for Anthropic | Exists, one cache point. Not measured |
| Cost tracking and hard limits | Missing |

### 4.8 Extensibility and Git

MCP: missing. Hooks: missing. Spec Kit, Superpowers, principles, custom agents: exist as instructions. Diffs, commits, branches: work. Pull request: only simulated so far.

### Section 7, evaluation suite

Missing. `model_evaluation/` compares models on five small fixed tasks of the old pipeline and is not what the brief asks for.

## Leftover code

Unused by the new flow. **State on 19 December 2026:** everything in this table is deleted except the tables and columns (they hold data of earlier projects, see PROGRESS.md), the part of the built-in languages that the play button needs, and the old browser tests. Lines are approximate.

| What | Lines | Note |
|---|---|---|
| `agents/schemas.py` | 430 | Plans of the old pipeline. `model_evaluation` still imports one class |
| `orchestration/verification.py`: build, tests, trial, start checks | 300 of 380 | The platform's own checking. `command` and `script` are used and stay |
| `orchestration/quality.py`, `testing/acceptance.py`, `testing/impact.py`, `testing/junit.py`, `testing/trial.py` | 700 | Inspecting tests and code |
| `testing/python_toolchain.py`, `node_toolchain.py`, `node_source.py`, `profile.py`, parts of `toolchains.py`, `shared/languages/` | 1,500 | Built-in languages. The play button of earlier projects needs `launch.py` and a part of these |
| `model_evaluation/` | 575 | Replaced by `evals/` |
| Tables `milestones`, `task_dependencies`, `findings`, `lessons`, `test_runs`, `test_results`, columns `crew`, `race`, `trial` | - | Empty for new work |
| `security/static_scan.py` | 150 | The removed security scan |
| Tests of the above | 2,500 | `test_quality.py`, parts of `test_agents_tools.py`, `test_node.py`, `test_any_language.py` |
| `frontend/e2e/platform.spec.ts`, `backend/tests/e2e_server.py` | 600 | To be rewritten in Phase 4 |
| Old documents: ADRs 001 to 012, most of `IMPLEMENTATION_STATUS.md`, `ROADMAP.md` | - | Describe the pipeline. Keep as history or remove |

## What can be reused

- `approvals` and `AWAITING_APPROVAL` for the ask-user tool.
- `testing/browser.py` for the browser tool, if CDP is acceptable instead of Playwright.
- `LiveRuns.serving`, `tunnel.py` and `relay.py` for background servers and for letting agents open what they started.
- `agent_runs` token counts for budgets.
- Transcripts in `logs/agents/` for replay and for the proof report.
