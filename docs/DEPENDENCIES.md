# Dependencies

Direct dependencies, at the pinned versions, with the license each package declares.

## Backend

| Package | Version | License |
|---|---|---|
| fastapi | 0.168.1 | MIT |
| uvicorn | 0.57.0 | BSD-3-Clause |
| pydantic | 2.14.4 | MIT |
| pydantic-settings | 2.16.4 | MIT |
| sqlalchemy | 2.1.10 | MIT |
| psycopg | 3.3.10 | LGPL-3.0-only |
| alembic | 1.20.1 | MIT |
| langgraph | 1.3.3 | MIT |
| langgraph-checkpoint-postgres | 3.3.0 | MIT |
| python-multipart | 0.0.34 | Apache-2.0 |
| httpx | 0.29.0 | BSD-3-Clause |
| anthropic | 2.22.0 | MIT |
| psutil | 7.2.2 | BSD-3-Clause |
| websockets | 17.4 | BSD-3-Clause |
| pywin32 | 312 | Python Software Foundation License |
| pytest | 9.2.0 | MIT |
| pytest-cov | 7.1.0 | MIT |
| ruff | 0.17.7 | MIT |
| mypy | 2.4.1 | MIT |

With their own dependencies, 74 packages are installed in the backend environment.

## Frontend

| Package | Version | License |
|---|---|---|
| next | 16.5.2 | MIT |
| react | 19.3.1 | MIT |
| react-dom | 19.3.1 | MIT |
| @playwright/test | 1.66.0 | Apache-2.0 |
| @testing-library/jest-dom | 8.0.0 | MIT |
| @testing-library/react | 16.3.3 | MIT |
| @testing-library/user-event | 14.6.15 | MIT |
| @types/node | 26.6.12 | MIT |
| @types/react | 19.3.4 | MIT |
| @types/react-dom | 19.3.0 | MIT |
| @vitejs/plugin-react | 6.3.1 | MIT |
| jsdom | 31.3.0 | MIT |
| typescript | 7.0.2 | Apache-2.0 |
| vitest | 5.1.2 | MIT |

`package-lock.json` pins every indirect package. `backend/constraints.txt` does the same for the backend.

## Document reader

docling 2.159.1 (MIT) with PyTorch and its other packages, about 1.6 GB, in a separate environment. `scripts/docling-requirements.txt` pins all of them. Its models for page layout, tables and text recognition take 0.7 GB more; each has its own licence.

## Included in this repository

Spec Kit, commit `a5f53678`, MIT, copyright GitHub, Inc. Originals and licence in `shared/spec-kit`, adapted in `backend/src/aep/requirements/document.py`.

Superpowers 7.0.2, MIT, copyright (c) 2025 Jesse Vincent. Originals and licence in `shared/skills/superpowers`, adapted texts in `backend/src/aep/agents/skills.py`.

## Installed separately

Python, Node.js, Git, PostgreSQL, Ollama or llama.cpp, and the models, each under its own license. Check a model's license before commercial use.
