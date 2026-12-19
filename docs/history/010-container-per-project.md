# 010: A Windows container for each project

**Context.** With the low integrity token ([004](004-execution-isolation.md)), project code could not write elsewhere, but it could read every file of the developer, use the network and the GitHub sign-in stored in Windows, and change the downloads of other projects. Agents install packages of any language, so this code is not only the model's.

**Decision.** All project code runs in an AppContainer. Every project has its own, with an identity that Windows checks for each file. Only the folders of that project are opened for it. The network is a separate permission, given to commands that install packages, commands in projects of other languages, and programs that the developer starts. The Job Object stays.

AppContainer needs no administrator and is a part of every Windows 10 and 11, so this is not a step back behind "no Docker".

**Consequences.**
- Ordinary programs expect things that a container refuses. Node.js and Python run from copies that are adapted, and Java sees the platform through a drive letter.
- Nothing outside can connect to a server in a container. The play button passes connections through the input and output of a helper process in it.
- If a container cannot be made, nothing runs. Weaker modes must be allowed in `.env`.

Verified by attempts to break out in `tests/test_container.py`.

**Alternatives.** Windows Sandbox and Hyper-V are stronger, but not available on every computer, slow to start, and need an administrator to be turned on. A second Windows account needs an administrator and does not block the network.
