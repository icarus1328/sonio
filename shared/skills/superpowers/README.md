# Superpowers skills

Source: the [Superpowers](https://github.com/obra/superpowers) plugin, version 7.0.2, copyright (c) 2025 Jesse Vincent, [MIT licence](LICENSE).

`original` holds unchanged copies of the files that were used. They are a reference and are **not read when the platform runs**. What agents really get is in `backend/src/aep/agents/skills.py`, shortened and adapted, and is shown on the Taskforce screen.

The plugin is written for an interactive assistant that has a shell, Git, subagents and a person to talk to. Agents here have none of these, so the originals cannot be passed on as they are. "Delete it. Start over", for example, would make an agent destroy working code in an existing project.

| Skill | Use here |
|---|---|
| `writing-plans` | Architect: file structure and matching interfaces. Project manager: size and precision of tasks |
| `test-driven-development` | Engineers: tests first, in one batch. QA engineer: only the rules for good tests |
| `systematic-debugging` | Debugging engineer: one hypothesis, tested with a script |
| `requesting-code-review` | Code reviewer: check requirement by requirement |
| `receiving-code-review` | Engineer who handles review findings: verify each finding before changing code |
| `verification-before-completion` | Main engineer: run it and read the output before claiming that it works. The platform also runs the checks itself and ignores claims |
| `executing-plans`, `subagent-driven-development`, `dispatching-parallel-agents` | Not given to agents. Code distributes the work |
| `using-git-worktrees`, `finishing-a-development-branch` | Not given to agents. Code handles branches, and you decide about merging |
| `brainstorming` | Not usable: it is a conversation with a person |
| `using-superpowers` | Not needed: code selects the skill, not the model |
| `writing-skills`, `diagnosing-superpowers` | Not related to building software projects |

## Updating

Replace the files in `original`, compare them with the previous version, and carry over what matters to `skills.py` by hand. Skills are instructions, so treat a change like a change of code.
