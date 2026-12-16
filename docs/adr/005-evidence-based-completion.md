# 005: Evidence-based completion

**Context.** A model saying "all tests pass" is not evidence.

**Decision.** An agent finishing moves its task only to `REVIEW_REQUIRED`. The orchestrator then runs the checks itself. `COMPLETED` requires an evidence row, enforced by a database CHECK constraint. Acceptance tests are written by a QA agent that cannot edit product code; engineers cannot edit acceptance tests. Every acceptance criterion maps to tests named `test_ac_<n>_*`, and its status comes from parsed JUnit XML. A criterion with no executed test is `NOT_VERIFIED`, never passed.

**Consequences.** Some correct work will be reported as only partially verified. That is the intended direction of error. All roles may share one model, so the review is independent in context and permissions, not in weights.
