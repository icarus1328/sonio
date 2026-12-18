# Progress

What was done, how it was tested, what failed, what is next. Newest session first.

## 18 December 2026: Phase 0

### Done

- **Work protected.** Everything is committed on `wip/current-design` and pushed to GitHub (`9a2ffe3`). Nothing went to `main`.
- **[AUDIT.md](AUDIT.md)** and **[ARCHITECTURE_DECISION.md](ARCHITECTURE_DECISION.md)** are written. The decision is open: I recommend keeping Sonio's own agent loop.
- **First run with a real model.**

### The run

| | |
|---|---|
| Task | "Add a GET /health endpoint to this notes service that answers 200 with the JSON {"status": "ok", "notes": <number of stored notes>}. Add a test for it." |
| Project | A notes service of 45 lines on Python's standard library with one test, imported from a local folder |
| Model | `claude-fable-5-1` for every agent, as set on the Models screen. The brief names Fable 5.2 as an example; I did not change your setting |
| Result | Completed, **Verified**, in 1 minute 40 seconds |
| Cost | At most **$0.96**: 66,469 input and 5,902 output tokens in 11 model calls, at $10 and $50 for a million. Cached input is counted at the full price here, so the real cost is lower |
| Limit | Sonio has no budget yet. A script outside Sonio added up the tokens and would have cancelled the run at $4.50. It was not needed |

**Lead (56 seconds, 6 model calls, 16 tool calls).** Read `app.py` and the test. Wrote `specs/health-endpoint/spec.md`, `plan.md` and `tasks.md`. Recorded five acceptance criteria, among them that `/notes` and the 404 for unknown paths stay as they were. Changed `app.py` (2 lines) and the test file with exact replacements, updated the README and wrote `sonio.json`. Ran the tests, tried the endpoints with a script, found that its own test left a response open, fixed that, ran the tests again, and finished. It handed out no task, which fits work of this size.

**Verify agent (36 seconds, 5 model calls, 7 tool calls).** Read both files, ran the tests, tried every criterion with a script against a server inside the test process, then started `python app.py` as a user would and called it over HTTP. Confirmed all five, each with what it ran and saw.

**Checked by me afterwards:** the branch has the change (`app.py` +2 lines, the test +19), and `python -m unittest discover tests` on it passes with 3 tests. The working folder is clean.

### What the run showed

1. **The flow holds for a small task.** The lead followed the Spec Kit order without being forced, kept the change small, and tested before finishing. The verify agent did not trust the tests and started the program itself.
2. **A command was refused without need.** The verify agent started the server in the background and wanted to end it with `taskkill`. The policy refuses `taskkill` as something that acts on the computer. It worked around that with a Python script. Agents need a proper way to start and stop background processes (section 4.1 of the brief).
3. **A program can listen and call itself inside the sandbox.** The server on port 8000 and the request to it were in the same container. Reaching Ollama or PostgreSQL outside it is a different matter and still not possible.
4. **Spec documents for a two-line change are too much.** Three files and five criteria for one route. The lead's instructions ask for this order always; they should leave the size to the lead.
5. **Nothing was shown while it ran** except finished tool calls. No model text, no todo list.
6. **Not learned from this run:** how the lead hands out tasks with a real model, how merging goes, whether the verify agent rejects bad work, anything about long jobs, web applications or local models.

### Not done

- The evaluation suite (`evals/`) is not started.
- Sonio's own browser tests are still the old ones and were not run.
- No local model was tried.

### Next

Waiting for your answers to the questions of this session. Then Phase 1: agent tools and models.
