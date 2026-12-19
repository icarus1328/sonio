# 012. The developer can choose the team, and agents can compete

**Status:** Accepted, 2026-12-17. Extends [006](006-model-selection.md) and [011](011-parallel-agents.md).

**Context.** A small model often fails at a task that a second attempt, another model or a hint would have solved. The developer knows things that the platform does not: which model is good at what, or that a decision in the middle of the work was wrong.

**Decision.**

- A task has a *crew*. If it is empty, whoever has the role of the task does it, so nobody has to choose. The developer can change it until the task starts.
- Several agents in a crew compete. Each has its own worktree and container, as in 011, so two agents never edit the same files. The first that passes every check wins and the others stop. If none does, the most passed tests decide, and the winner's work is repaired as usual. The platform's own test run decides, never a model.
- Copies of agents differ from the original in their name and in what the developer tells them. Tools and write permissions always come from the original.
- Changing the model is code as well: the first repair uses the same model, later ones climb to larger local models that fit on this computer. A cloud model only follows if the developer named it for this project.
- What the developer says during the work is stored and shown to the agents at their next step. For parts that were finished before, an engineer makes the change before the review. If it breaks a check, it is taken back and reported as not done.
- Lessons come from what really happened: a diagnosis, the repair, and whether the checks passed afterwards. They stay within the project.

**Alternatives.** Let a model pick the best solution: small models judge badly, and tests are there anyway. Let agents share a folder on one task: they break each other's test runs. One memory for all projects: it would carry private information from one project to another.

**Consequences.** A race costs about as much computing as there are agents, and models of different size take turns on one GPU. Acceptance tests cannot be raced, because whoever tests the least would win. Languages without built-in support cannot race either, since they have one engineer at a time.
