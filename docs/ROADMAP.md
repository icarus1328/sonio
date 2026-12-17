# Roadmap

Phases follow the project brief. The current state is in [IMPLEMENTATION_STATUS.md](IMPLEMENTATION_STATUS.md).

| Phase | Content | State |
|---|---|---|
| 0 | Inspection, architecture, decisions | Done |
| 1 | Backend, database, project management, interface, live events | Done |
| 2 | Local model runtime, scheduler, benchmark | Done, except that llama.cpp is not tested against a real server |
| 3 | One complete autonomous workflow | Done for Python, JavaScript and TypeScript |
| 4 | Multi-agent orchestration | Partly: roles, dependencies, ownership, review, parallel work. Next: more roles |
| 5 | Project intelligence and memory | Not started |
| 6 | Execution security | Mostly: a container for each project, temporary copies and limits. Next: permission levels |
| 7 | Advanced developer experience | Not started |
| 8 | Hardening and release | Not started |

## Next, in this order

1. **Faster builds** on the models in use, by needing fewer model calls for small projects.
2. **Phase 4.** Independent tasks in parallel: done, except for languages without built-in support. Frontend, security review and documentation roles. Roles created for one project. Explicit handoff records. Editing and reassigning tasks.
   *Done when* two independent tasks run at the same time, a conflict between them is resolved or reported, and one role can be replaced in the interface.
3. **Phase 6, isolation.** A choice of addresses that installing may reach; Windows Sandbox and Hyper-V where available; permission levels per project.
   *Done when* a test shows that a command that installs packages cannot connect to an address outside the list.
4. **Phase 5.** Symbol and dependency graph with Tree-sitter, search, impact analysis before a change, and memory of decisions and past failures, separate for each project.
   *Done when* the platform names the tests and modules affected by a change before making it, and a recorded failure prevents its repetition.
5. **More languages**: Go, Java and C# with the same command tool, and tests of web pages in a real browser.
6. **Phase 7.** Agent control room, project health, replay of a run, maintenance mode.
7. **Phase 8.** Load and recovery tests, backup and restore, accessibility audit, upgrade path, installer.
