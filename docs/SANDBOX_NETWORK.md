# How programs in the sandbox can reach Ollama and PostgreSQL on this PC

18 December 2026. A comparison and a recommendation. Nothing is built yet: the choice is yours.

## The situation

An agent's commands, and the programs it builds, run in a Windows AppContainer. A container has the internet if Sonio allows it, but Windows does not let it connect to programs that listen on this computer. So an application that an agent builds cannot call Ollama (port 11434) or use PostgreSQL (port 5433) while the agent tests it. A program inside a container can listen and call itself: the Phase 0 run did that.

Sonio already has a relay (`execution/relay.py`, `tunnel.py`). It carries connections **into** a container, so that your browser reaches a server that the play button started. The relay's code can also carry connections the other way; that direction is switched off today.

## The options

### (a) Forward only those ports through the relay

A small relay process runs in the container and listens there on `127.0.0.1:11434` and `127.0.0.1:5432`. What connects to it is carried over a pipe to Sonio, and Sonio itself connects to the real service.

- **What a program in the container can reach:** exactly the addresses on Sonio's list, and nothing else on the PC.
- **Control:** Sonio makes the connection, so it can look at it. For Ollama it can let through only what an application needs (chat, generate, embeddings, list of models) and refuse what changes the PC: downloading, deleting, creating and uploading models. Ollama has no login, so without this a built program could delete your models or fill the disk.
- **Changes to Windows:** none. No administrator rights.
- **Cost:** the reverse direction has to be finished and tested, and a relay has to run beside every command and background program that needs it. Everything goes through Python, which is slower than a direct connection; for a test database and a model server that does not matter.
- **Risk:** a mistake in the list or in the filter. Both are a few lines and can be tested.

### (b) Windows' loopback exemption for the container

Windows can be told that one AppContainer may connect to this computer (`CheckNetIsolation LoopbackExempt`, or the function behind it).

- **What a program in the container can reach:** **every** port that listens on this PC. That includes Sonio's own API on 8400, which has no login because it only listens locally; Sonio's own database; Ollama with everything it can do; and whatever else runs here, such as other development servers.
- **Control:** none. Windows only knows "all local ports" or "none".
- **Changes to Windows:** a system-wide setting for each container, made with administrator rights. Sonio makes a container for each project and each working copy, so the list grows and has to be cleaned up. Microsoft describes the exemption as a tool for development and testing.
- **Cost:** almost no code.
- **Risk:** this removes the main thing the sandbox protects against. Code that a model wrote could call Sonio's API and, for example, start or merge work, or read other projects.

### (c) A database and a login for each project on the PC's PostgreSQL

This is about what a program may do once it is connected, not about how it connects. It needs (a) or (b) for the connection.

- Each project gets its own database and its own login that owns only that database: no superuser, no right to create logins or databases, a limit on connections. The address goes to the agents as `DATABASE_URL`.
- **Risk:** today there is one PostgreSQL on this PC, on port 5433, and it holds Sonio's own data. A login for a project on the same server depends on PostgreSQL's separation between databases being set up without a mistake, and a program could still slow the server down for Sonio.
- **Safer variant:** a second PostgreSQL instance, only for projects, with its own data folder and port, started by Sonio from the PostgreSQL that is already installed. A program of a project then cannot reach Sonio's data at all. It costs a few hundred megabytes of disk and a second server process.

## Comparison

| | (a) Relay with a list | (b) Loopback exemption | (c) Login for each project |
|---|---|---|---|
| Reaches | Only listed ports | Every local port | Only its own database, once connected |
| Can Sonio filter requests | Yes | No | Not applicable |
| Administrator rights | No | Yes | No |
| Protects Sonio's own API and data | Yes | No | Only with a second instance |
| Work | Medium | Small | Small, plus the second instance |
| Stands alone | Yes | Yes | No |

## Recommendation

**(a) together with (c) in its safer variant.**

1. Finish the relay's other direction with a list for each project. By default the list is empty.
2. For Ollama: a filter that lets through chat, generate, embeddings and the list of models, and nothing that changes models.
3. For PostgreSQL: a second instance only for projects, and a database and a login for each project in it.
4. Both are switched on for a project by you, in its settings, and the project page shows what is open.

Not (b): it is the least work, but it lets code written by a model reach everything that listens on this PC, including Sonio itself.

## What I need from you

- Whether to go with this recommendation.
- Whether a second PostgreSQL instance for projects is acceptable (disk and memory), or whether the projects should share the existing server with their own logins.
