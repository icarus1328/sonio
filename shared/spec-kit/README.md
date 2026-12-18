# Spec Kit

Source: [github/spec-kit](https://github.com/github/spec-kit), commit `a5f53678`, 15 December 2026, copyright GitHub, Inc., [MIT licence](LICENSE).

`original` holds unchanged copies of its specification template and of the instructions of its `specify` command. They are a reference and are not read when the platform runs.

The Requirement Generator follows them in `backend/src/aep/requirements/document.py`: the same sections in the same order, prioritised user stories with Given/When/Then scenarios, numbered requirements, measurable success criteria, documented assumptions, and at most three questions. The instructions for the model are in `backend/src/aep/agents/roles.py`, role `requirements_writer`.

The designer follows the plan step of Spec Kit in `backend/src/aep/orchestration/planning.py` (`_application`) and in the role `software_architect`: decide the kind of project first, and give a web application a backend and a frontend of their own, with the contracts between them written down before the code. This was written from the idea of its plan template; no copy of that template is kept here, and its files `research.md`, `data-model.md`, `quickstart.md` and `contracts/` are not written. The routes are in the overview of the design instead.

Its tasks and implement steps are in `backend/src/aep/orchestration/stages.py`: one stage for each user story, the most important first, each built and tested on its own. `specs/<number>-<story>/spec.md` and `plan.md` are written into every project.

The plan step also writes `research.md`, `data-model.md`, `contracts.md` and `quickstart.md` where the designer has something to say there, and the tasks step writes `tasks.md`. Engineers and QA see the data model and the contracts. The constitution is the project setting `principles`: it is written to `specs/constitution.md` and comes first in what every agent is told. Clarify is the Requirement Generator, which asks at most three questions.

Not followed: the analyze command.

Left out, because they belong to an assistant that works in a repository: branches, files, hooks and slash commands.
