# API

Base address `http://127.0.0.1:8400/api`. JSON in and out. An interactive description of every field is at http://127.0.0.1:8400/docs while the backend runs.

Errors have the form `{"error": {"code": "conflict", "message": "..."}}`. Invalid fields give status 422 in FastAPI's format.

| Request | Purpose |
|---|---|
| `GET /health`, `GET /resources`, `GET /settings` | State of the platform, hardware use, active configuration |
| `GET /agents` | Role definitions, and the working methods (`guides`) that are added when a model has skills turned on |
| `POST /agents`, `PUT /agents/{role}`, `DELETE` | Copy an agent that writes code or tests with `{base_role, name, extra}`; change or delete a copy. `extra` is what only this agent is told |
| `GET /projects`, `POST /projects` | List; create with `{name, objective, sources, language}`. `language` is `python`, `javascript`, `typescript`, `any` (another one, as the request says) or `null`, which lets the request decide. `sources` is a list of `{location, folder}`, at most 8: a GitHub link or the full path of a local Git repository, and the folder it gets if there are several. Answers when everything is copied |
| `GET /projects/{id}`, `DELETE /projects/{id}` | Details; delete for good, with files and history. Refused while work is active |
| `PATCH /projects/{id}/settings` | `{parallel, principles, stages, budget_usd, budget_minutes, agent_models, local_only}` and older ones. `budget_usd` and `budget_minutes` are for one piece of work: when one is reached the work pauses before the next model call (0: no limit). `agent_models` is `{role: model id}` for this project, with `default` for agents without their own. `local_only` refuses cloud models for this project: work pauses if an agent has none on this computer. Older: `{require_plan_approval, team, parallel, race, models}`. `race` lets two agents compete for each difficult task. `models` is `{escalate, start, cloud}`: go on with larger local models after failures, a small model for easy tasks, and a cloud model as the last resort. `team` uses several agents for small work too, and `parallel` (1 to 8) is how many work at the same time |
| `GET /projects/{id}/files`, `.../files/content?path=`, `.../git` | Browse files and history |
| `POST /projects/{id}/workflows` | Start work with `{request}`. One at a time per project |
| `GET /projects/{id}/lessons`, `DELETE /projects/{id}/lessons/{lesson}` | What went wrong in this project and what helped; forget one |
| `GET /projects/{id}/run/programs` | What can be started: `{title, web, first}`. The play button starts those with `first`, which belong together |
| `POST /projects/{id}/run`, `GET`, `DELETE` | Start with `{program, arguments}`; output of `?program=` since the character `?since=`, its state and address, and those of all `programs`; stop and delete the copy. Refused while work is active. Ends by itself when nobody has asked for the state for 5 minutes |
| `POST /projects/{id}/run/input`, `/run/stop` | Send a line with `{program, text}`; stop `{program}`, or all with `null`, but keep what they saved |
| `GET /workflows/{id}` | Everything about one request: criteria, tasks, agents, commands, tests, evidence, findings |
| `GET /workflows/{id}/diff` | All changes of this request |
| `POST /workflows/{id}/pause`, `/resume`, `/cancel`, `/accept` | Control. `accept` merges into the main branch and, in an application that is built in stages, starts the next stage |
| `POST /projects/{id}/stages/continue` | Build the next stage, or again the one whose work failed or was stopped. With `?again=true` also a stage that is finished but was not merged. `GET /projects/{id}` lists `stages`; a finished stage that waits for your decision has `unconfirmed`, the criteria that were not confirmed. Merge it with `POST /workflows/{id}/accept` |
| `POST /workflows/{id}/messages` | Tell the agents `{text, task_id}` while they work. `null` is for everybody |
| `PUT /tasks/{id}/crew` | `{crew: [{agent, model_id}]}` for a task that has not started. Several compete; an empty list leaves it to Sonio |
| `GET /workflows/{id}/proof` | The proof report, one HTML page. `?download=true` saves it |
| `GET /workflows/{id}/picture` | The last picture of the pages that were tried in a browser |
| `GET /workflows/{id}/pull-request`, `POST` | What would be published, or why that is not possible; publish it with `{title, body}` |
| `POST /approvals/{id}` | `{approved, comment}` |
| `GET /tasks/{id}/history`, `/agent-runs/{id}/tool-calls`, `/test-runs/{id}/results`, `/commands/{id}/output` | Detailed records |
| `GET /models`, `POST /models/refresh`, `PATCH /models/{id}` | Models and their settings. For a cloud model also its prices in US dollars for a million tokens: `price_input`, `price_output`, `price_cache_read`, `price_cache_write` (null: the list price in `list_price`). `edit_format` is `replace` or `patch`: whether agents on this model also get `apply_patch` (null: by the name of the model, shown in `edits_with`) |
| `GET /workflows/{id}/live` | What every agent of this work is doing right now: the answer its model is writing, the tool call that runs, its todo list and its last calls. Empty when nobody is at work |
| `GET /workflows/{id}/usage` | Every model call of a piece of work with its input, cached input and output tokens, and the cost so far |
| `POST /models/{id}/check`, `/evaluate`, `/unload` | Try, benchmark, free memory |
| `PUT /models/roles/{role}` | `{model_id}`. The role `default` applies to all others; `null` removes a choice |
| `GET /models/library`, `GET /models/library/{name}` | Open models on ollama.com with an estimate of what runs here; the versions of one. `?fresh=true` skips the stored copy |
| `GET` and `POST /models/downloads`, `DELETE /models/downloads/{model}` | Progress; `{model}` starts one; cancel or dismiss |
| `DELETE /models/{id}` | Delete a local model from Ollama |
| `GET /models/cloud` | Cloud providers, without their keys |
| `PUT /models/cloud/{provider}`, `DELETE` | `{key, url}`: check and store a key, answer with the models it offers; remove both |
| `GET` and `PUT /models/cloud/{provider}/models` | What the provider offers; `{models: [...]}` chooses |
| `GET /models/evaluations`, `POST /models/evaluations/cancel` | Benchmark results; stop |
| `GET /requirements/chats`, `POST`, `DELETE /requirements/chats/{id}` | Conversations of Blueprint, the requirement generator |
| `GET /requirements/chats/{id}/messages`, `POST` | Read; send a form with `text` and up to five `files`. The answer is written in the background |
| `GET /requirements/messages/{id}`, `POST .../cancel` | One requirement; stop writing it. `POST .../retry` writes a failed or stopped one again |
| `GET /github`, `PUT`, `DELETE` | Accounts that are signed in on this computer; choose one with `{account}`; forget the choice |
| `POST /github/sign-in`, `DELETE` | Open GitHub's sign-in page in the browser; stop waiting for it. `GET /github` shows the progress |
| `GET /github/repositories` | The repositories of the chosen account, up to 500 |
| `GET /events`, `GET /events/stream` | Stored and live events, optionally `?project_id=`. The stream uses server-sent events and continues after `Last-Event-ID` |

Writing requests from a browser are accepted only from the origins in `AEP_FRONTEND_ORIGINS`.
