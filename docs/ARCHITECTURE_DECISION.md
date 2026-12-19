# Architecture decision: Sonio's own agent loop, or the Claude Agent SDK

18 December 2026. This is a recommendation. The choice is yours.

What follows about the Claude Agent SDK and the other harnesses is from what I know of them, not from reading their current code or documentation for this file. Before building on any detail, it should be checked against their documentation.

## The two options

**A. Keep and improve Sonio's loop.** Sonio calls the model, hands it tools, runs the tool calls in the sandbox and repeats (`agents/loop.py`, `agents/runner.py`, 420 lines). The gaps of the audit are filled in this code.

**B. Run each Sonio agent on the Claude Agent SDK.** The SDK is Claude Code as a library. It brings the loop, file and shell tools, context compaction, sub-agents, hooks, permission modes and MCP. Sonio would start one SDK session for the lead, the helpers and the verify agent, and keep its own projects, worktrees, stages, interface and record.

## Comparison

| Question | A. Sonio's loop | B. Claude Agent SDK |
|---|---|---|
| **Models** | Ollama, llama.cpp, Anthropic and OpenAI-compatible providers work today, with a model for each agent | Made for Claude models. Other models only through a gateway that imitates the Anthropic API. Tool calling, compaction and caching of local models through such a gateway would be on us to make work, for a product whose reason to exist is running on local models as well |
| **Your first brief** | Fits it | It said that Sonio "must not depend on Claude subscriptions, Anthropic APIs" and that Claude Code "must not become a runtime dependency of the finished product". Option B makes it one. You can lift that rule, but it is yours to lift |
| **Sandbox** | Every tool call already runs in an AppContainer for each project and each working copy | The SDK's tools run as the SDK process. To keep the AppContainer, either the whole SDK process runs inside a container (it then cannot reach the model server on this computer and needs its files and Node inside), or its file and shell tools are switched off and replaced by Sonio's own tools, which gives up most of what the SDK brings |
| **Lead and helpers** | Exists: worktrees, four at once, merge, reports to the lead | The SDK has sub-agents, but they share the working folder of their parent. Sonio's worktrees and merging would stay Sonio's code and wrap SDK sessions |
| **Missing capabilities** (compaction, todo list, ask-user, hooks, permissions, MCP, memory file) | Have to be built. They are well understood, and each is small: the largest are compaction and MCP | Come with the SDK, as they are in Claude Code |
| **Record and replay** | Every model and tool call is already in the database and in transcripts | The SDK reports messages as they happen, so the record can be kept, in its format |
| **Risk** | We carry the quality of the loop ourselves | We depend on a product that changes fast, and on how it behaves on Windows |
| **Work** | About the phases of the brief | Less for Phases 1 to 3 with Claude models; more for local models and for the sandbox |

## Patterns worth taking

Ideas only, no code.

- **Claude Code:** read with line numbers and ranges; edit by exact unique replacement; grep and glob as separate tools with limits; a todo list the model keeps itself; a question tool with choices; sub-agents that return only a report; compaction that keeps the task, the todo list and recent turns; a project memory file loaded at the start; hooks before and after tools; permission modes; checkpoints before edits.
- **Codex CLI:** approval modes separate from the sandbox policy (what may run, and where it may write and connect); edits as patches; `AGENTS.md` as the memory file, which Sonio should also read.
- **OpenHands:** everything that happens is an event in one stream, which makes replay, the live view and resume the same mechanism; pluggable "condensers" for context; the place where commands run is separate from the agent.
- **Aider:** a map of the repository (files with their top-level names) in the context, so the model finds things without reading everything; an edit format chosen for each model, because weaker models cannot produce exact replacements; a commit for each change, so that undo is one step.

## Recommendation

**Option A: keep Sonio's loop and build the missing capabilities into it, after the patterns above.**

Reasons, in order of weight:

1. **Local models.** Sonio's reason to exist, from your first brief on, is that it works with models on your own computer and with any provider. Option B puts a layer made for one provider under everything.
2. **The sandbox.** It is Sonio's main safety feature and already works for each agent. Option B would either weaken it or throw away the SDK's own tools.
3. **What remains is known work.** The audit's gaps are the features of a harness. None is research. With option A they also work the same way for every model.

What option A costs: we have to get compaction, the shell session and the tool designs right ourselves, and Claude models will at first work less well in Sonio than in Claude Code. The evaluation suite of section 7, run through both, will show how large that gap is.

A middle way, if you want it later: an optional "Claude Code agent" beside Sonio's own, for users who only use Claude models and accept that it runs outside the AppContainer or in a looser one. I would not start with it.
