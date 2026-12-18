# 009: Code chooses the working method of an agent

**Context.** The Superpowers plugin should be available to agents on local models. Its skills are written for an interactive assistant that loads them itself and has a shell, Git, subagents and a person to ask.

**Decision.** The orchestrator knows the activity, so it adds one short, adapted text to the system prompt: at most 1,700 characters, kept in reviewed source code. There is no tool for loading skills. A switch on each model turns them on.

**Alternatives.** An index and a loading tool, as in the original: a local model often ignores it, pays a step for each load, and loses the text when older tool results are shortened. The original texts: they demand commands that do not exist here, and some would do harm, such as deleting code that was written before its test.

**Consequences.** Skills cannot widen permissions. An update of the plugin has to be carried over by hand. Whether the methods help has to be measured for each model; see [MODEL_SETUP.md](../MODEL_SETUP.md).
