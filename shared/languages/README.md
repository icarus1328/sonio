# Languages

One file for each language that Sonio can build, run and test. It tells the platform how to recognise a project, which programs agents may run, and which commands install, build, test and start it. `guide` is what agents are told.

| Part | Meaning |
|---|---|
| `engine` | The code that installs packages and reads test reports: `python` or `node`. A language with other tools needs a new one in `backend/src/aep/testing` |
| `keywords` | Words in a request that choose this language for a new project. Those with a capital letter are only found like that |
| `suggests` | Words that choose it if no keyword of any language occurs |
| `programs` | What agents may start with `run_command`. With `subcommands`, only those |
| `commands` | The commands that decide whether something works |
| `companions` | Packages that another package needs for building and testing |

Agents never run these on the computer itself, only in a temporary copy of the project under the limits in [SECURITY.md](../../docs/SECURITY.md).
