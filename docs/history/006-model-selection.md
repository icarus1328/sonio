# 006: Models are selected by measurement

**Decision.** Providers implement one `ModelProvider` interface. Installed models are discovered, and a built-in evaluation suite scores each on this machine with executed checks. Roles map to model configurations in the database. Until something has been measured, the default is the largest tool-capable model that fits in GPU memory, shown as **provisional**.

**Consequences.** No model name appears in product code. `gpt-oss:20b` and Qwen3.8-27B become candidates as soon as they are installed.
