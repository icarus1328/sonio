# Model setup

The platform uses any local model that supports tool calls. It finds models installed in Ollama by itself.

## Ollama

Install a model, then choose **Find installed models** in **Neural Core**.

```powershell
ollama pull qwen3.8:27b
```

| Model | Download | Notes |
|---|---|---|
| `qwen3.8:27b` | 17 GB | Best results so far. A reasoning model. With 16 GB of GPU memory, about half of it runs on the CPU, and it needs about 10 GB of system memory |
| `qwen3-vl:8b-instruct` | 6.2 GB | Much faster and weaker. Fits completely in GPU memory |
| `gpt-oss:20b` | 13.8 GB | Six times faster than `qwen3.8:27b` and less careful. Fits completely in 16 GB GPU memory |

The page shows an estimate of whether each model fits. Weights that do not fit in GPU memory run on the CPU, which is much slower. A model that would leave too little system memory is refused.

## Choosing by measurement

**Benchmark** runs ten fixed cases: structured output, planning, three coding problems, debugging, an edit across files, tool choice, recovery from a wrong path, and recall from a long text. Code is judged by running it. The page then recommends the best measured model; you decide.

Measured on 2026-12-16 with an RTX PRO 4000 Blackwell (16 GB) and 64 GB of memory, one run each:

| Model | Passed | Tokens per second | Time per answer | Highest GPU memory in use |
|---|---|---|---|---|
| `qwen3.8:27b`, low reasoning, context 32768 | 10 of 10 | 14 | 27.9 s | 14.9 GB |
| `qwen3.8:27b`, medium reasoning, context 32768 | 9 of 10 | 14 | 37.5 s | 14.9 GB |
| `gpt-oss:20b`, low reasoning, context 32768 | 8 of 10 | 85 | 2.0 s | 14.8 GB |
| `gpt-oss:20b`, medium reasoning, context 32768 | 7 of 10 | 59 | 8.7 s | 14.8 GB |
| `qwen3-vl:8b-instruct`, context 16384 | 6 of 10 | 86 | 1.4 s | 12.0 GB |
| `qwen2.5:7b`, context 16384 | 5 of 10 | 95 | 1.6 s | 7.6 GB |
| `qwen2.5:14b`, context 16384 | 4 of 10 | 37 | 10.5 s | 14.6 GB |

GPU memory includes what other programs used. Only `qwen3.8:27b` and `gpt-oss:20b` passed the multi-file case, and both passed the debugging case only with low reasoning. The difference between its two reasoning levels is a single case in a single run, so it says little; low was a quarter faster.

Ten cases show large differences, not small ones. Temperature makes results vary between runs.

You can also give one role its own model on the **Agents** page. Changing models costs time, because each must be loaded.

## Settings

| Setting | Effect |
|---|---|
| Context length | How much the model can consider. More context uses more memory. Below 8192, agents lose track of larger files |
| Longest answer | A file must fit in one answer. Reasoning counts too, so reasoning models start with 12,288. At most half of the context length |
| Temperature | Low values suit code, except on reasoning models: they tend to go round in circles then. They start with the value that their publisher recommends |
| Reasoning effort | Only for models that support it. The levels come from the model |
| Superpowers working methods | Adds a short working method to the instructions of each agent. See below |

`AEP_MAX_PARALLEL_AGENTS` in `.env` (4) sets how many agents can work at the same time in a project, and how many model calls run at once. Calls run together only if they use the same model, because loading another local model could push the first one out of memory.

For real overlap, Ollama has to answer several calls at once as well. That is its own setting, `OLLAMA_NUM_PARALLEL`. If it is 1, the calls wait in Ollama. Every call needs memory for its own conversation, so with a large model, a smaller context length can be necessary.

## Superpowers working methods

Parts of the [Superpowers](../shared/skills/superpowers/README.md) plugin are available to agents as short working methods, for example "write the tests first" or "state one hypothesis and test it". Turn them on for a model under **Settings** in **Neural Core**. **Taskforce** shows the exact texts. The benchmark runs without them.

So far there is no sign that they help. In the only comparison, `qwen3.8:27b` built the same task store with and without them. Both were verified without repairs; with them it took 22 minutes instead of 15, and more model calls (32 instead of 18). One comparison proves little. Turn them off if you want faster builds.

## Finding, downloading and deleting models

**Neural Core** → **Get more models** shows the models on ollama.com. The list is read from its public pages when you open it and kept for an hour, so new models appear by themselves. **Check for new models** reads it again at once.

| Shown | Meaning |
|---|---|
| Runs well | Should fit in GPU memory |
| Runs slowly | Partly or completely on the CPU |
| Too large | More than the GPU and the free memory can hold. You can still download it after a warning |

This is an estimate: from the number of parameters in the list, and from the real size when you open a model. It depends on how much memory other programs use at the moment. After the download the memory column shows a more exact value, and a benchmark shows the real speed.

- The list starts with models that run here and can use tools, which agents need. Remove the ticks to see all. Embedding models, models that run only in Ollama's own cloud, and versions for Apple computers are left out.
- Downloads run one after the other, in the background. A cancelled or interrupted one continues where it stopped when you start it again. Restarting the platform interrupts downloads.
- **Update** appears when ollama.com has a newer version of a model you have.
- **Delete** removes a model from Ollama, also for other programs. Agents that used it return to the default; if it was the default, another installed model takes its place. A model at work cannot be deleted. Copies that share files free no space until the last one is gone.

## Cloud models

Optional. Local models stay the default, and a cloud model is never chosen for you.

1. Open **Neural Core** and choose a provider under **Cloud models**.
2. Enter the API key in the pop-up. The key is checked with the provider before it is stored.
3. Tick the models you want. They then appear in the list of available models, marked *Cloud*.
4. Choose **Make default**, or give a model to single agents in **Taskforce**.

| Provider | Connection |
|---|---|
| Anthropic | Its own format, through the official SDK |
| OpenAI, Google, xAI, DeepSeek, Mistral, Groq, OpenRouter | The chat format of OpenAI |
| Another service | Any address that speaks the chat format of OpenAI, with or without a key. It must use `https://`, except on this computer |

What to know before you use one:

- **Your data leaves this computer.** Agents on a cloud model send it the request, project code, documents and test output. Agents on a local model do not. [SECURITY.md](SECURITY.md) has the details.
- **The provider may charge you.** A build makes dozens of calls, and each sends the conversation so far again. The platform does not show or limit the cost, so set a spending limit at the provider. A benchmark costs money too, and asks first.
- The context length is set to at most 131,072 tokens and the longest answer to at most 32,768. You can change both under **Settings**. The temperature is left to the provider.
- Most providers only tell the names of their models. Whether a model reasons or sees images is then judged by its name. If a model refuses an option, the request is repeated without it.
- Cloud and local models share one queue. `AEP_MAX_PARALLEL_AGENTS` sets how many calls run at once.

**Remove** in the pop-up deletes the key and the models. Agents that used them return to the default, and the default to a local model.

## llama.cpp

For a GGUF file, start `llama-server` yourself with tool support:

```powershell
llama-server -m D:\models\model.gguf --jinja -c 16384 -ngl 99 --port 8080
```

Then set `AEP_LLAMACPP_URL=http://127.0.0.1:8080` in `.env` and restart. For models whose chat template has `enable_thinking`, the levels *off* and *on* are offered. This connection is tested against simulated responses only, not yet against a real server.

Model files do not belong in this repository; Git ignores `*.gguf` and `*.safetensors`.
