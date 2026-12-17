# Security

The platform runs code written by a language model. Treat that code as untrusted.

## What protects you

| Risk | Protection | Enforced by |
|---|---|---|
| Generated code changes your files | Runs with a *low integrity* token. Windows refuses writes outside a temporary folder | Windows kernel |
| It changes the project, its tests, Git repository or environment behind your back | Runs in a temporary copy that is deleted afterwards. Only the test report is taken from there | Windows kernel |
| Code of one project changes or forges the results of another | Commands run one at a time, each in a new folder | Broker |
| An attached PDF or image attacks the program that reads it | The type is judged by content. docling runs confined on a copy, like project code, with limits on time and memory | Windows kernel |
| It runs forever or uses all memory | Job Object: 2 GB, 32 processes, 180 s by default. The whole process tree is ended | Windows kernel |
| The model runs arbitrary commands | There is no shell. Only the programs in the [language profile](../shared/languages/README.md) start, in a temporary copy. An agent can run the scripts of a project with npm, but not install with it | Broker |
| The model writes outside its task | Each tool call is checked against the task's files. Links and Windows path tricks are resolved first | Toolbox |
| Secrets leak through environment variables | Commands get a small, constructed environment | Broker |
| Unknown packages are installed | Only approved [Python](../shared/approved-python-packages.txt) and [npm](../shared/approved-npm-packages.txt) packages install without asking | Workflow approval |
| An npm package runs a program while it is installed | Install scripts are switched off. npm runs confined in an empty folder, with a cleaned `package.json`, from the official registry only. Only `node_modules` is taken from there | npm option, Windows kernel |
| Project code reads the API keys of cloud providers | They are encrypted for your Windows account, in `secrets\`. Only that account can open the folder, and Windows refuses it to low-integrity programs | Windows kernel |
| A wrong name downloads something else | Only models that the library on ollama.com lists can be downloaded, by Ollama, which checks the files | Backend |
| A website you visit calls the API | The API listens on 127.0.0.1 and checks the Host and Origin headers | Backend |
| An imported repository runs Git hooks | Hooks are disabled for every Git command | Git options |
| A repository link makes Git do something else | Only `github.com` links are accepted, and they are rebuilt from their parts. Links with a password are refused. Git may use HTTPS only and does not fetch submodules | Import, Git options |
| Agents change a repository that cannot be tested | A repository without a language that Sonio knows is read-only: plans that change it are sent back and no agent gets write access | Plan check, toolbox |
| Your work is overwritten | Imports are copies without a remote; each request has its own branch; you merge | Git strategy |

If Windows cannot create the restricted token, the platform refuses to run project code. `AEP_ALLOW_UNISOLATED=true` overrides this. Leave it false.

Until 2026-12-16, project code ran in the project folder. It could replace the Git folder there and so start programs outside the restriction. Projects from before that date are protected when the backend starts.

## What does not protect you

- **Generated code can read** any file your Windows account can read. The same is true for docling if a hostile PDF or image takes it over. Attach only files from people you trust.
- **Generated code can reach sign-ins stored in Windows,** such as the one for GitHub, because it runs under your account. This was checked on 2026-12-17. It is true whether or not you connect GitHub in Sonio, as soon as Git on this computer is signed in. To avoid it, sign out with `git credential-manager github logout <account>` before you run code you do not trust.
- **Generated code can use the network.** Together with the point above, it could send your files elsewhere. The model has no such goal, but a malicious repository or package could try. Do not import repositories you do not trust.
- **Text in a repository can mislead the model.** Files it reads are data, yet a local model may follow instructions inside them. The limits above still apply.
- **The code reviewer is a model.** It may withdraw its own serious findings as mistaken, which can turn a result into *verified*. The reason is shown with the finding and in the report. Findings of the security scan are never withdrawn by a model.
- **Installed packages run later,** in the restricted process, with the abilities above. `pip` itself runs with your normal rights, but only with prebuilt wheels, so no setup code runs. Approving a package also approves everything it depends on.
- **Cloud models see your work.** If you choose one, the provider receives the request, project code, documents and test output of the agents that use it, under its own terms. Without a cloud model nothing of this leaves the computer.
- **Other programs under your account can get the API keys.** Encryption protects against other accounts and copied files, not against a program that runs as you. The same is true for project code if you set `AEP_ALLOW_UNISOLATED=true`. Use keys with a spending limit.
- **The API has no login.** Any program running under your account can use it.
- **The security scan is small.** It finds obvious mistakes, such as `eval` or SQL built from text. It is not an audit.

Closing the first two gaps needs an AppContainer, Windows Sandbox or Hyper-V adapter. See the [roadmap](ROADMAP.md).

## Credentials

`setup.ps1` generates the database password and stores it only in `.env`, which Git ignores. Configuration objects hide connection strings, so they do not reach logs. To change the password, change it in PostgreSQL for the role `aep` and edit `.env`.

**GitHub.** You sign in on GitHub's own page. Git Credential Manager, a part of Git for Windows, keeps the access in Windows. Sonio stores only the account name, in `secrets\github.json`, asks for the token when it lists repositories, and sends it only to GitHub. It never pushes. **Disconnect** makes Sonio forget the account; to sign out of the computer as well, run `git credential-manager github logout <account>`.

API keys are entered in **Neural Core** and stored encrypted, not in the database or `.env`. The interface only ever gets the last four characters back. Keys do not appear in logs, transcripts or error messages. A key is sent only to the address it was entered for.

Model prompts, answers, commands and output are stored in the local database. The platform itself contacts the internet only to download packages from PyPI and npm, the list of models from ollama.com when you open **Neural Core**, repositories from GitHub when you give a link, and cloud models if you connect them. For GitHub, Git uses the GitHub sign-in stored on this computer; the platform never sees or stores it. Ollama and Next.js have their own settings; the scripts turn off Next.js telemetry.
