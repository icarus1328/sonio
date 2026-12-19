# Security

The platform runs code written by a language model. Treat that code as untrusted.

## What protects you

| Risk | Protection | Enforced by |
|---|---|---|
| Generated code reads or changes your files, or other projects | Runs in a *Windows container* (AppContainer), one for each project. Windows refuses every file and folder that was not opened for this project. `.env`, the database and the API keys are among them | Windows kernel |
| It uses the sign-ins stored in Windows, such as the one for GitHub | The container has its own, empty store of sign-ins | Windows kernel |
| It attacks programs on this computer, such as the database or Sonio | A container cannot connect to them, or open their processes | Windows kernel |
| It sends data away | No network while agents run code and tests of Python and JavaScript projects. There are exceptions, see below | Windows kernel |
| It changes the project, its tests, Git repository or environment behind your back | Runs in a temporary copy that is deleted afterwards. Only the test report is taken from there | Windows kernel |
| Code of one project changes or forges the results of another | Every project has its own container and its own folders for downloads, which no other project can open. Commands of one project run one at a time, each in a new folder. Agents that work at the same time each have a container of their own | Windows kernel, broker |
| An attached PDF or image attacks the program that reads it | The type is judged by content. docling runs confined on a copy, like project code, with limits on time and memory | Windows kernel |
| It runs forever or uses all memory | Job Object: By default 4 GB, 64 processes and 180 s, or 15 minutes for commands of agents. The whole process tree is ended | Windows kernel |
| The model runs harmful commands | Agents may run any program, but only with the restrictions above: they cannot change anything outside the copy of the project. A short list of programs that act on the computer or on accounts, such as `winget`, `docker` or `git push`, is refused. That list prevents mistakes; it is no boundary | Windows kernel, broker |
| The model writes outside its task | Each tool call is checked against the task's files. Links and Windows path tricks are resolved first | Toolbox |
| Secrets leak through environment variables | Commands get a small, constructed environment | Broker |
| A command plants links or files in the project | Only plain files are taken from the lasting copy of a project in another language, after checking each path. Git folders are never taken | Sandbox |
| An agent uses Git to run a program on this computer | The project's own repository is never writable from a container, and the platform runs no Git command in a repository that code in a container could change. Agents work with a repository of their own in the copy, which only reads the project's history | `test_git_works_in_the_copy_and_a_commit_reaches_the_project` |
| An agent reads a page on this computer through `web_fetch`, such as Sonio's own API | The platform fetches pages itself, so it refuses every address that is not on the internet, also after a redirection | `test_the_web_is_read_as_text_but_never_this_computer` |
| Unknown packages are installed | **Not prevented.** Agents install what they choose, from any registry, inside the container. The container has the internet while they work. What they install cannot reach the rest of this computer | - |
| An npm package runs a program while it is installed | Install scripts are switched off. npm runs confined in an empty folder, with a cleaned `package.json`, from the official registry only. Only `node_modules` is taken from there | npm option, Windows kernel |
| Project code reads the API keys of cloud providers | They are encrypted for your Windows account, in `secrets\`. Only that account can open the folder, and containers cannot | Windows kernel |
| A wrong name downloads something else | Only models that the library on ollama.com lists can be downloaded, by Ollama, which checks the files | Backend |
| A website you visit calls the API | The API listens on 127.0.0.1 and checks the Host and Origin headers | Backend |
| An imported repository runs Git hooks | Hooks are disabled for every Git command | Git options |
| A repository link makes Git do something else | Only `github.com` links are accepted, and they are rebuilt from their parts. Links with a password are refused. Git may use HTTPS only and does not fetch submodules | Import, Git options |
| A page that agents try out attacks the browser, or reaches your files, sign-ins or local services | Edge or Chrome runs with an empty profile of its own, which is deleted afterwards, and its own sandbox. Every request to another address than the servers of this project is refused | Browser |
| Something is published by mistake | Only you can open a pull request, in a window that names the repository, branch and account. One branch is sent, never with force | Interface, Git options |
| Your work is overwritten | Imports are copies without a remote; each request has its own branch; you merge | Git strategy |

If Windows cannot make the container, the platform refuses to run project code. Two settings allow weaker isolation, and **Neural Core** then says so. Leave both false:

- `AEP_ALLOW_LOW_INTEGRITY=true`: Windows only blocks writes outside of the project's copy. Code can read your files, use stored sign-ins and the network, and reach the downloads of other projects.
- `AEP_ALLOW_UNISOLATED=true`: code runs with all rights of your account.

`tests/test_container.py` tries to break out in each of these ways, with the real isolation.

### What Sonio changes on this computer for this

- Windows keeps a small profile for each project's container. It is removed with the project.
- Programs that containers may not open, or that do not work in one, are copied to `tools\programs`: Node.js, Python, Java and Maven, if you have them. The originals stay as they are. In the copy of Node.js, the name of an internal pipe is changed; the copy of Python gets one more file. Programs over 300 MB are not copied, except Python and Java.
- The tool `browser` of the agents starts Microsoft Edge or Chrome of this computer without a window, outside the container, with an empty profile of its own that is deleted afterwards. It knows none of your sign-ins. It can load only from servers that run in the container of the project, through a tunnel; every other address is refused, names of other computers are not looked up, and downloads are refused. What a page of the project does in it stays in that profile.
- `scripts\busybox.ps1` downloads one program, busybox for Windows (under 1 MB), from the site of its author into `tools\busybox`, and accepts only the file with the SHA-256 written in the script. Agents use it as a Unix shell (`shell=bash`). It runs inside the container like every other command of an agent and gets no rights beyond it. Without the file, agents have cmd and PowerShell only.
- Containers may see the names of what is in Sonio's main folder, `tools`, `runs` and `sandboxes`, but not open it. Names in `projects` stay hidden.
- While Java projects are used, a free drive letter, usually `Z:`, shows Sonio's folder. Java needs that to find out where files are. It disappears when Sonio stops, or at the latest when you sign out.

Until 2026-12-16, project code ran in the project folder. It could replace the Git folder there and so start programs outside the restriction. Projects from before that date are protected when the backend starts.

## What does not protect you

- **Some commands can use the internet:** those that install packages, all commands of agents in projects of other languages, because their tools download while they build, and programs that you start with the play button. They cannot read your files, but they could send away the project itself. Do not give Sonio code that must not leave the computer together with packages you do not trust.
- **A web application that you open from the play button runs in your browser,** as any website does. Only its server is confined.
- **The browser that tries out pages runs under your account,** not in the project's container, because it could not start there. It is confined like every page you visit.
- **A cloud model as the last resort sends code away without asking again.** It is off until you choose one for a project. The activity log says when it is used.
- **Agents choose and install packages themselves.** A model can pick a malicious package, or one whose name it made up and somebody else registered. Package managers of other languages may also run install scripts. All of this runs in the container, but with the abilities listed here.
- **Code can read and change its own project's copy,** including what it downloaded, so a malicious package can falsify the tests of the project that uses it.
- **Windows containers are not virtual machines.** They are what the Microsoft Edge browser uses for web pages. An unknown flaw in Windows could let code out. Programs and Windows files that every account may read can be read.
- **Text in a repository can mislead the model.** Files it reads are data, yet a local model may follow instructions inside them. The limits above still apply.
- **The code reviewer is a model.** It may withdraw its own serious findings as mistaken, which can turn a result into *verified*. The reason is shown with the finding and in the report. Findings of the security scan are never withdrawn by a model.
- **`pip` runs with your normal rights** when the platform installs approved or requested packages for Python projects, but only with prebuilt wheels, so no setup code runs. The packages themselves run later, in the container. Approving a package also approves everything it depends on.
- **Cloud models see your work.** If you choose one, the provider receives the request, project code, documents and test output of the agents that use it, under its own terms. Without a cloud model nothing of this leaves the computer.
- **Other programs under your account can get the API keys.** Encryption protects against other accounts and copied files, not against a program that runs as you. The same is true for project code if you set `AEP_ALLOW_UNISOLATED=true`. Use keys with a spending limit.
- **The API has no login.** Any program running under your account can use it.
- **The security scan is small.** It finds obvious mistakes, such as `eval` or SQL built from text. It is not an audit.

## Credentials

`setup.ps1` generates the database password and stores it only in `.env`, which Git ignores. Configuration objects hide connection strings, so they do not reach logs. To change the password, change it in PostgreSQL for the role `aep` and edit `.env`.

**GitHub.** You sign in on GitHub's own page. Git Credential Manager, a part of Git for Windows, keeps the access in Windows. Sonio stores only the account name, in `secrets\github.json`, asks for the token when it lists repositories or opens a pull request, and sends it only to GitHub. It pushes only when you open a pull request. **Disconnect** makes Sonio forget the account; to sign out of the computer as well, run `git credential-manager github logout <account>`.

API keys are entered in **Neural Core** and stored encrypted, not in the database or `.env`. The interface only ever gets the last four characters back. Keys do not appear in logs, transcripts or error messages. A key is sent only to the address it was entered for.

Agents do not get at secrets either. Their file tools refuse files that look like credentials (`.env`, `*.pem`, `*.key`, SSH keys), and such files of a project are not copied into the sandbox where their commands run, so a command cannot print them. Commands get none of the platform's environment variables that could hold a key, and Windows refuses them the platform's own files. `tests/test_secrets.py` tries all of this with real commands. A project whose program needs its `.env` to run does not find it in the sandbox: give agents a `.env.example`.

Model prompts, answers, commands and output are stored in the local database. The platform itself contacts the internet only to download packages from PyPI and npm, whatever the commands of agents download, the list of models from ollama.com when you open **Neural Core**, repositories from GitHub when you give a link, and cloud models if you connect them. For GitHub, Git uses the GitHub sign-in stored on this computer; the platform never sees or stores it. Ollama and Next.js have their own settings; the scripts turn off Next.js telemetry.
