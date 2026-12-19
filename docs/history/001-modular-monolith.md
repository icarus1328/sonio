# 001: Modular monolith with a synchronous Python core

**Context.** One developer laptop, one user, long-running jobs dominated by a single GPU.

**Decision.** One FastAPI process. Domain code is synchronous (SQLAlchemy + psycopg 3); each workflow runs in a worker thread. Only event streaming is async.

**Alternatives.** Microservices plus a broker: more moving parts, no benefit on one machine. Fully async: psycopg's async mode needs the selector event loop on Windows, which in turn cannot run asyncio subprocesses.

**Consequences.** Simple debugging and transactions. Throughput is bounded by threads, which is far above what one GPU can feed. A second backend process is refused through a PostgreSQL advisory lock.
