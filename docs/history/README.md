# History

These documents describe Sonio before the rework of 18 December 2026, when it was a fixed pipeline with its own checks. They are kept as history and no longer describe how Sonio works. The current state is in [PROGRESS.md](../PROGRESS.md), the design in [ARCHITECTURE.md](../ARCHITECTURE.md), and the audit that led to the rework in [AUDIT.md](../AUDIT.md).

Also here: [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md) and [ROADMAP.md](ROADMAP.md), the plans of that time.

## Architecture decision records of that time

Status of every record below: **Accepted**, 2026-12-16, and 010 to 012 on 2026-12-17. Supersede a record by adding a new one; do not rewrite history.

| # | Decision | Why it matters |
|---|---|---|
| [001](001-modular-monolith.md) | Modular monolith, synchronous Python core | Simplicity and Windows compatibility |
| [002](002-project-local-postgres.md) | Project-local PostgreSQL cluster on port 5433 | No admin password, no effect on an existing server |
| [003](003-durable-workflow.md) | LangGraph with PostgreSQL checkpoints; LLM never sets state | Restart safety, trustworthy status |
| [004](004-execution-isolation.md) | Low-integrity token + Job Object broker | Model-written code must not run with full user rights |
| [005](005-evidence-based-completion.md) | Completion requires evidence, enforced by the database | "Done" means verified |
| [006](006-model-selection.md) | Models selected by measurement | No model is hardcoded |
| [007](007-git-strategy.md) | One branch per workflow, developer merges | Existing work is never overwritten |
| [008](008-disposable-run-folders.md) | Project code runs in a disposable copy | Code must not be able to change the project or its tests |
| [009](009-skills-chosen-by-code.md) | Code, not the model, chooses working methods | Superpowers without a person, shell or subagents |
| [010](010-container-per-project.md) | A Windows container for each project | Code must not read the developer's files or sign-ins, or touch other projects |
| [011](011-parallel-agents.md) | A Git worktree and a container for each parallel agent | Agents must not see or change each other's unfinished work |
| [012](012-own-team-and-races.md) | The developer can choose the team, and agents can compete | Tests pick the best solution, not a model |
