# API

Base address `http://127.0.0.1:8400/api`. JSON in and out. An interactive description of every field is at http://127.0.0.1:8400/docs while the backend runs.

Errors have the form `{"error": {"code": "conflict", "message": "..."}}`. Invalid fields give status 422 in FastAPI's format.

| Request | Purpose |
|---|---|
| `GET /health`, `GET /resources`, `GET /settings` | State of the platform, hardware use, active configuration |
| `GET /agents` | Role definitions, and the working methods (`guides`) that are added when a model has skills turned on |
| `GET /projects`, `POST /projects` | List; create with `{name, objective, sources}`. `sources` is a list of `{location, folder}`, at most 8: a GitHub link or the full path of a local Git repository, and the folder it gets if there are several. Answers when everything is copied |
| `GET /projects/{id}`, `DELETE /projects/{id}` | Details; archive. Files stay on disk |
| `PATCH /projects/{id}/settings` | `{require_plan_approval}` |
| `GET /projects/{id}/files`, `.../files/content?path=`, `.../git` | Browse files and history |
| `POST /projects/{id}/workflows` | Start work with `{request}`. One at a time per project |
| `GET /workflows/{id}` | Everything about one request: criteria, tasks, agents, commands, tests, evidence, findings |
| `GET /workflows/{id}/diff` | All changes of this request |
| `POST /workflows/{id}/pause`, `/resume`, `/cancel`, `/accept` | Control. `accept` merges into the main branch |
| `POST /approvals/{id}` | `{approved, comment}` |
| `GET /tasks/{id}/history`, `/agent-runs/{id}/tool-calls`, `/test-runs/{id}/results`, `/commands/{id}/output` | Detailed records |
| `GET /models`, `POST /models/refresh`, `PATCH /models/{id}` | Models and their settings |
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
| `GET /events`, `GET /events/stream` | Stored and live events, optionally `?project_id=`. The stream uses server-sent events and continues after `Last-Event-ID` |

Writing requests from a browser are accepted only from the origins in `AEP_FRONTEND_ORIGINS`.
