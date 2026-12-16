# Spec Kit

Source: [github/spec-kit](https://github.com/github/spec-kit), commit `a5f53678`, 15 December 2026, copyright GitHub, Inc., [MIT licence](LICENSE).

`original` holds unchanged copies of its specification template and of the instructions of its `specify` command. They are a reference and are not read when the platform runs.

The Requirement Generator follows them in `backend/src/aep/requirements/document.py`: the same sections in the same order, prioritised user stories with Given/When/Then scenarios, numbered requirements, measurable success criteria, documented assumptions, and at most three questions. The instructions for the model are in `backend/src/aep/agents/roles.py`, role `requirements_writer`.

Left out, because they belong to an assistant that works in a repository: branches, files, hooks and slash commands.
