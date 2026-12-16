# 007: One branch per workflow

**Decision.** Each project has its own repository in `projects/`. Each workflow works on `aep/wf-<id>` and commits after each verified task. Only the developer's explicit "accept" merges into the base branch. Importing an existing repository clones it, so the original directory is never modified. Platform git commands disable hooks and set `GIT_CEILING_DIRECTORIES` so a project can never resolve to the platform's own repository.

**Alternatives.** Worktree per agent: needed once coding tasks run in parallel (Phase 4); unnecessary while tasks in a workflow are sequential.
