# 003: Durable workflow with a deterministic state machine

**Context.** Runs last from minutes to hours and must survive restarts. Local models are unreliable narrators.

**Decision.** LangGraph drives the node graph and stores checkpoints in PostgreSQL. Task states change only through one transition function with an explicit table. Models return *proposals* (plans, code, findings) that code validates; a model can never set a task or workflow state.

**Alternatives.** Custom engine (reinvents checkpointing); LLM-driven agent handoffs (unbounded, not auditable).

**Consequences.** Pause and resume work at node boundaries. After a crash the interrupted node runs again, so nodes must be safe to repeat.
