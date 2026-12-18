# Sonio

Sonio is a coding agent platform that turns a software request into tested code, in the language you want, on your own Windows PC. AI agents plan, write, run and repair the work, using local open models through Ollama or, if you choose, cloud models with your own API key.

**What it does**

- Turns a rough idea, with PDFs or images if you have them, into a clear requirement.
- Chooses the language and tools, installs packages, writes the code, runs the tests and repairs failures.
- Reports what it could prove. You review the changes and decide whether to keep them.
- Opens the web pages it built in a real browser, and repairs what does not work.
- Works on new projects and on copies of your existing Git repositories.
- Shows which open models run on your PC, and downloads or deletes them for you.

This is an early version (0.1). Results depend on the model: a larger one copes with more languages. See [what works and what does not](docs/IMPLEMENTATION_STATUS.md).

## What you need

Windows 10 or 11, and these programs. Install them with their normal installers:

| Program | Version |
|---|---|
| [Python](https://www.python.org/downloads/) | 3.12 or newer. Choose "Add to PATH" if the installer asks |
| [Node.js](https://nodejs.org) | 22 or newer |
| [Git](https://git-scm.com/download/win) | any recent |
| [PostgreSQL](https://www.postgresql.org/download/windows/) | 15 or newer |
| [Ollama](https://ollama.com/download) | any recent. Not needed if you only use cloud models |

For good results with local models, an NVIDIA GPU with 16 GB and 64 GB of memory are recommended. Smaller models run on less, with weaker results. Plan about 5 GB of disk space, plus 5 to 20 GB for each model.

## Install

Open PowerShell in the folder where Sonio should be, then run:

```powershell
git clone https://github.com/icarus1328/sonio.git
```

```powershell
cd sonio
```

```powershell
powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
```

The setup takes several minutes. It installs everything inside this folder and creates its own database there. If it stops with a message, fix what it says and run it again.

## Run

```powershell
powershell -ExecutionPolicy Bypass -File scripts\start.ps1
```

Open http://127.0.0.1:3400 in your browser. Keep the PowerShell window open; **Ctrl+C** stops Sonio. Work in progress continues at the next start.

## First steps

1. **Get a model.** In **Neural Core**, choose **Get more models**, pick one marked *Runs well* and download it. `gpt-oss:20b` is a good start on a 16 GB GPU. Or choose **Add cloud models** and enter your API key.
2. **Describe what you want.** In **Command Centre**, write what to build and start the work. If you only have a rough idea, start in **Blueprint** and choose **Hand to Taskforce** when the requirement is ready. There are [example requests](shared/templates/README.md).
3. **Follow the work** on the project page. You can pause, resume or cancel, and tell the agents something while they work, such as *Use SQLite instead*.
4. **Try it.** The play button before **Merge into main** starts the program. Command line programs take arguments and input in the window that opens; web applications get a link to open them in the browser, and a server and its pages start together. It works on a copy, so the project does not change, and what the program saved is deleted when you close the window.
5. **Review and merge.** *Verified* means that the verify agent built and used the result and confirmed every acceptance criterion. Sonio does not test the code itself. Look at **Changes**, then choose **Merge**. **Proof report** opens one page with every requirement, its test and the result, which you can save and pass on. The finished code is an ordinary Git repository in `projects\`.

## Existing code

To work on code that exists, choose **Existing repositories** and give a GitHub link or the folder of a local repository. Use **Add another repository** if the project is spread over several, such as backend, frontend and database. Each one becomes a folder of the project, with its history. To start from a branch, use its link: `https://github.com/owner/repository/tree/branch`.

- The originals are never changed, and nothing is sent to GitHub unless you choose **Open a pull request**. This is possible for finished work in a project with a single repository from GitHub, if your account may write to it.
- Any language works. The agents find out how the code is built and tested.
- For private repositories, choose **Connect GitHub** in **Protocols** and sign in on GitHub's page. You can then pick from your repositories by typing.
- If the project has several repositories, bring finished work back with `git subtree split --prefix=<folder> -b <branch>` in the project folder. The new branch continues the history of the original repository, and you can push it there yourself.

The code is an ordinary Git repository in `projects\`. To work in it with your own editor, pause running work first and wait until it says *Paused*.

## Who does the work

A **lead agent** reads your request and decides how to build it: the languages, frameworks and database, the folders, the tests, and the order. It writes what it wants to write itself and hands the rest to other agents: an architect, backend, frontend, database and integration engineers, a QA engineer, a debugging engineer and a reviewer. They work **at the same time**, each in a copy of the project. The lead looks at what each one did and merges it, and decides what stays where two of them changed the same lines. You choose how many may work at once when you start.

When the lead says that it is done, a **verify agent** builds and uses the result and reports on every acceptance criterion. What it does not confirm goes back to the lead. *Verified* means that the verify agent confirmed everything. Sonio itself chooses no technology, plans no tasks and tests no code: it gives the agents a place to work that is closed off from your computer, and keeps the record of what they did.

A requirement with several user stories is built **in stages**, one story after the other, and each stage is merged before the next one starts. The project page shows the stages.

In **Taskforce**, you can copy an agent and give the copy wishes of its own. The lead can then give tasks to it. Under **Principles of this project** you can write rules that every agent follows, such as *Use PostgreSQL*.

The agents follow the order of GitHub's Spec Kit and keep `spec.md`, `plan.md`, `data-model.md`, `contracts.md` and `tasks.md` in the folder `specs\` of the project, and they use the working methods of the Superpowers skills.

## Deleting projects

In **Command Centre**, the bin next to a project deletes its folder, its Git history and all records of the work. This cannot be undone. Merged work that you still need has to be copied out of `projects\` first.

## Update

```powershell
git pull
```

Then run `scripts\setup.ps1` again. Your projects and settings stay.

## Safety

Code written by a model runs in a temporary copy of the project, in a Windows container that belongs to this project, with limits on memory, processes and time. It cannot open your files, the sign-ins stored in Windows or other projects. Some commands, such as those that install packages, **can** use the internet. Read [security](docs/SECURITY.md) before using Sonio for sensitive work.

With local models, your requests and code stay on your PC. With a cloud model, they are sent to the provider you connect, which may charge you.

## More

[Troubleshooting](docs/TROUBLESHOOTING.md), [model setup](docs/MODEL_SETUP.md), [architecture](docs/ARCHITECTURE.md), [API](docs/API.md), [dependencies](docs/DEPENDENCIES.md), [roadmap](docs/ROADMAP.md)

For development, start with `scripts\start.ps1 -Dev` and test with `scripts\test.ps1`. Add `-Live` for tests with a local model and `-E2E` for browser tests.

The Python package and the settings are named `aep` and `AEP_...`, from an earlier name of the platform.

## License

[MIT](LICENSE). Included skills and templates from [Superpowers](shared/skills/superpowers/LICENSE) and [Spec Kit](shared/spec-kit/LICENSE) keep their own licenses.
