# 004: Low-integrity token plus Job Object

**Changed by [008](008-disposable-run-folders.md):** the writable folder is now a temporary copy, not the workspace.

**Replaced by [010](010-container-per-project.md),** except for the Job Object. The low integrity token is only used if the developer allows it.

**Context.** Model-written code must run, without Docker. Windows Sandbox is not present on the target machine and Hyper-V cannot be assumed.

**Decision.** All project code runs through the execution broker:
1. Structured argument lists only, never a shell string, checked against a policy.
2. A **low integrity** token. The workspace is labelled low; everything else keeps its default medium label, so Windows refuses writes outside the workspace. `.git` and `.venv` are relabelled medium.
3. A **Job Object**: memory and process-count limits, whole-tree kill on timeout or cancel.
4. A scrubbed environment with no inherited secrets.

Verified by experiment before adoption, and by `tests/test_broker.py`.

**What this does not do.** It does not block *reading* files the user can read, nor network access. The mode is therefore labelled `low-integrity` in the interface, never "sandboxed" without qualification. If the token cannot be created the broker refuses to run unless `AEP_ALLOW_UNISOLATED=true`.

**Alternatives.** Path checks only (not a security boundary); AppContainer (blocks reads and network too, but needs ACL grants on the Python runtime: the planned next adapter); Windows Sandbox and Hyper-V adapters (planned, where available).
