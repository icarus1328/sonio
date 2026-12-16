# 002: Project-local PostgreSQL cluster

**Context.** PostgreSQL 18 is installed as a service, but its superuser password is not ours to know or reset.

**Decision.** `scripts/setup.ps1` uses the installed binaries to create a separate cluster in `database/pgdata`, on port 5433, listening on localhost only, with a generated password stored in `.env`.

**Alternatives.** Ask every developer for superuser credentials (friction, risk); SQLite (no advisory locks, weaker concurrency and full-text search; the brief requires PostgreSQL).

**Consequences.** The existing server is untouched. To use another server, set `AEP_DATABASE_URL`.
