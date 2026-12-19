# 008: Project code runs in a disposable copy

**Context.** Under [004](004-execution-isolation.md), the project folder was writable for confined code, except `.git` and `.venv`. A review showed that this was not enough. Because the code could delete entries of the project folder, it could replace `.git` completely, and the platform's next Git command then ran a planted program with the user's full rights. An agent could also change files that its tools refuse to change, such as the independent acceptance tests.

**Decision.** Every command runs in a fresh copy of the project under `runs\`, which is deleted afterwards. The copy leaves out `.git`, `.venv`, compiled files and links. The project folder has no low integrity label any more, so Windows refuses all writes to it. The platform takes back only named files, such as the test report.

**Alternatives.** Comparing and restoring files after each run: built first, and a review found nine ways around it (hard links, planted `.gitignore` files, bytecode, nested repositories, names that differ in case). It could also undo edits that the developer made meanwhile. Git worktrees: they share the repository.

**Consequences.** Files that project code creates are lost, which agents are told. Each command pays for the copy: about 20 seconds at 20,000 files, not noticeable in small projects. Confined processes could reach each other's copies, so commands run one at a time across all projects.
