# Troubleshooting

Start with **System health** in the Command Centre. Detailed logs are in `logs\`; the database log is `database\postgres.log`.

| Problem | Cause and solution |
|---|---|
| `running scripts is disabled on this system` | Start scripts as shown in the README, with `powershell -ExecutionPolicy Bypass -File ...` |
| `PostgreSQL 15 or newer was not found` | Install it, or set the environment variable `AEP_PG_BIN` to its `bin` folder |
| `.env exists but the cluster does not` | `.env` belongs to a database that is gone. Rename `.env` and run setup again |
| Port 5433 is in use | `scripts\db.ps1 init -Port 5434`, before the first setup |
| Port 8400 is in use | Set `AEP_API_PORT` in `.env` and run setup again, because the address is part of the frontend build |
| `The backend is not responding` | Run `scripts\start.ps1`. If it stops at once, its message names the reason |
| Another backend already runs | Only one may use the database. Close the other window |
| No models found | Start Ollama, then download one under **Neural Core** → **Get more models** |
| "The list on ollama.com could not be read" | The website changed and the platform needs an update. Until then, use `ollama pull <name>` in a terminal, then **Find installed models** |
| A model is too large although it fits according to its size | Close programs that use memory, then open the page again |
| "The document reader is not installed" | Run `scripts\docling.ps1`. It downloads about 2 GB and can be repeated |
| A picture is read but not understood | Only its words are read without a model that can see. Install one, for example `qwen3-vl:8b-instruct` |
| A model is refused because of memory | Close programs, choose a smaller model, or lower its context length together with its longest answer |
| The first start after an update takes minutes | Existing projects get new permissions once. Later starts are fast |
| A cloud provider rejected the key | Choose the provider in **Neural Core**, then **Replace key**. Check that the key is active and the account has credit |
| A cloud provider is busy | The platform waits and tries again a few times. If it stays, your limit at the provider is too low for a build |
| A model is missing in the pop-up | Models that cannot chat are left out. For **Another service**, type the exact name under **Find a model** and add it |
| The key "was not stored" | The platform must be on an NTFS drive, because others cannot protect the file |
| The model is very slow | Check **Memory** in **Neural Core**. *Partly on CPU* means it does not fit in GPU memory |
| Project code is refused because isolation is unavailable | The project folder must be on an NTFS drive. Network drives and exFAT cannot store the labels |
| A GitHub repository was not found | Check the link. If it is private, connect an account that can read it in **Protocols**. GitHub gives the same answer for private and missing repositories |
| A project cannot be deleted because its folder is in use | Close the editor, terminal or Explorer window that has it open |
| JavaScript tests only show `npm test` as one result | The project uses a test tool whose report Sonio cannot read. Success or failure still counts, but single criteria cannot be proven with it |
| npm packages that need an install script do not work | These scripts are switched off on purpose. Choose a package without one |
| Tests of an imported repository fail from the start | They run from the top of the project, with its Python folders on the import path. Settings in a subfolder's `pyproject.toml` or `pytest.ini` are not used. These failures are recorded as older than the work |
| Work failed | The **Plan** tab shows each task's last error, **Execution** the full output. **Retry from the last step** gives it new attempts. A clearer request often helps more |
| Work failed because the specification was wrong | Cancel or leave it, and start new work with the expected result stated exactly |
| Work waits for approval | It needs a package that is not on the approved list, or you asked to approve the plan |
| Merge is refused | The main branch changed or files are uncommitted. Commit or stash your changes, then merge the branch shown in **Changes** with Git |
| Local changes disappeared from a project folder | Pause work before you edit. Uncommitted changes that the platform finds are set aside; see `git stash list` |
| A test cannot find a file or the Git repository | Project code runs in a copy without `.git`, `.venv`, `node_modules` and links. Files it creates are discarded |

## Start again from nothing

This deletes all recorded history. Project folders stay.

1. Stop the platform, then run `scripts\db.ps1 stop`.
2. Delete `database\pgdata` and `.env`.
3. Run `scripts\setup.ps1`.
