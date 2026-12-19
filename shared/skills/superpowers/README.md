# Superpowers skills

Source: the [Superpowers](https://github.com/obra/superpowers) plugin, version 7.0.2, copyright (c) 2025 Jesse Vincent, [MIT licence](LICENSE).

`original` holds unchanged copies of the files that were used. They are a reference and are **not read when the platform runs**. What agents really get is in `backend/src/aep/agents/skills.py`, shortened and adapted, and is shown on the Taskforce screen. Every model gets these methods unless they are turned off for it on the Models screen.

The plugin is written for an interactive assistant that has a shell, Git, subagents and a person to talk to. Agents here have none of these, so the originals cannot be passed on as they are. "Delete it. Start over", for example, would make an agent destroy working code in an existing project.

| Skill | Who gets it |
|---|---|
| `brainstorming` | Lead and architect: what is wanted and why, two or three ways to build it, assumptions written down. The conversation with a person is the Requirement Generator |
| `writing-plans` | Lead and architect: the parts and their responsibilities before any code, tasks that can be tested on their own |
| `dispatching-parallel-agents`, `subagent-driven-development` | Lead: which tasks can be handed out at the same time, what an agent has to be told, and reading its report as a claim |
| `executing-plans` | Lead and engineers: follow the plan, and say what is wrong with it instead of guessing around it |
| `test-driven-development` | Engineers and QA engineer: the test first, and tests that would fail if the code were wrong |
| `systematic-debugging` | Debugging engineer: the cause before the fix |
| `requesting-code-review`, `receiving-code-review` | Code reviewer |
| `verification-before-completion` | Everybody who claims that something works, and above all the verify agent |
| `using-git-worktrees`, `finishing-a-development-branch` | Not given to agents. The platform makes the working copies, and you decide about merging |
| `using-superpowers` | Not needed: code selects the skill, not the model |
| `writing-skills`, `diagnosing-superpowers` | Not related to building software projects |

## Updating

Replace the files in `original`, compare them with the previous version, and carry over what matters to `skills.py` by hand. Skills are instructions, so treat a change like a change of code.
