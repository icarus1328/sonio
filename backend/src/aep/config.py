"""Application configuration, read from the environment and the repository's .env file."""

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AEP_", env_file=REPO_ROOT / ".env", extra="ignore")

    # Contain the database password, so they are kept out of reprs and therefore out of logs and tracebacks.
    database_url: str = Field(repr=False)
    test_database_url: str | None = Field(None, repr=False)

    api_host: str = "127.0.0.1"
    api_port: int = 8400
    frontend_origins: list[str] = ["http://localhost:3400", "http://127.0.0.1:3400"]

    projects_dir: Path = REPO_ROOT / "projects"
    logs_dir: Path = REPO_ROOT / "logs"
    runs_dir: Path = REPO_ROOT / "runs"  # temporary copies in which project code runs
    sandboxes_dir: Path = REPO_ROOT / "sandboxes"  # lasting ones, for projects whose tools the agents choose

    worktrees_dir: Path = REPO_ROOT / "worktrees"  # where agents work that work at the same time

    programs_dir: Path = REPO_ROOT / "tools" / "programs"  # copies of programs that a container could not open

    docling_dir: Path = REPO_ROOT / "tools" / "docling"  # its own Python environment, see scripts/docling.ps1
    uploads_dir: Path = REPO_ROOT / "uploads"
    upload_max_mb: int = Field(20, ge=1, le=200)
    document_max_pages: int = Field(60, ge=1)
    document_timeout_s: float = 600
    document_memory_mb: int = 8192

    secrets_dir: Path = REPO_ROOT / "secrets"  # API keys of cloud providers, encrypted

    ollama_url: str = "http://127.0.0.1:11434"
    llamacpp_url: str | None = None
    inference_timeout_s: float = 900
    inference_retry_delay_s: float = 5
    # The most agents that can work at the same time in a project, and calls that a model answers at the same time.
    max_parallel_agents: int = Field(4, ge=1, le=8)
    max_inference_queue: int = Field(64, ge=1)
    ram_reserve_mb: int = 6144
    model_keep_alive: str = "10m"

    max_active_workflows: int = Field(2, ge=1, le=16)
    # A design with at most this many modules gets one task for each, without asking a model for a plan.
    simple_plan_modules: int = Field(4, ge=0, le=14)
    # Up to this size one main engineer writes, runs and fixes everything. Larger work is split among the team.
    main_agent_modules: int = Field(8, ge=0, le=14)
    max_repair_attempts: int = Field(4, ge=0, le=20)
    agent_max_steps: int = Field(24, ge=2, le=200)
    auto_resume: bool = True

    command_timeout_s: float = 180
    # For agents' own commands, which can download packages and compile.
    long_command_timeout_s: float = 900
    command_memory_mb: int = 4096
    install_timeout_s: float = 900
    # Ask the developer before installing packages that are not in shared/approved-*-packages.txt.
    ask_for_packages: bool = False
    command_max_processes: int = 64
    command_max_output_bytes: int = 2_000_000
    # Weaker isolation, only for computers on which Windows cannot make containers.
    allow_low_integrity: bool = False
    allow_unisolated: bool = False


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
