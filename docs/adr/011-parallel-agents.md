# 011. A Git worktree and a container for each parallel agent

**Status:** Accepted, 2026-12-17. Extends [007](007-git-strategy.md).

**Context.** Agents worked one after another for three reasons: the workflow started one task at a time, all tasks shared one folder and branch, and the model queue had one place.

**Decision.** One step of the workflow (`team`) runs every task that can start, up to the number that the developer chose. Each agent gets a Git worktree without a branch. Code, not a model, merges: one task at a time, only forward, and only after the task passed its checks together with everything that was finished before. Each worktree has its own container, because code in a container can write to every folder open to it and could forge the results of another agent. Packages are installed in the project while nothing else of it runs, and worktrees link to them. The queue allows several calls at once if they use the same model.

**Alternatives.** One shared folder with locks for files: tests of one agent fail because of half-written files of another. Parallel branches in the LangGraph graph: it waits for a whole round before it goes on, so a fast agent would be idle. Full copies with their own packages: slow, and large for npm.

**Consequences.** How much runs in parallel depends on the design: modules that import each other still wait. If every agent depends on the same slow model, more agents do not mean proportionally faster work. Projects in languages without built-in support keep one engineer at a time.
