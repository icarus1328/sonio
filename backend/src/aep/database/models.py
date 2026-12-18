"""Relational schema. Large content (source, logs, transcripts) lives on disk; rows hold paths."""

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    MetaData,
    Text,
    UniqueConstraint,
    false,
    text,
    true,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from aep.domain.states import TaskState, Verdict, WorkflowStatus


def new_id() -> str:
    return uuid.uuid4().hex


def utcnow() -> datetime:
    return datetime.now(UTC)


def _in(column: str, values: Any) -> str:
    return f"{column} IN ({', '.join(repr(str(v)) for v in values)})"


class Base(DeclarativeBase):
    metadata = MetaData(
        naming_convention={
            "ix": "ix_%(column_0_label)s",
            "uq": "uq_%(table_name)s_%(column_0_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
            "pk": "pk_%(table_name)s",
        }
    )
    type_annotation_map = {  # noqa: RUF012
        str: Text,
        datetime: DateTime(timezone=True),
        dict[str, Any]: JSONB,
        list[Any]: JSONB,
    }


class _Id:
    id: Mapped[str] = mapped_column(primary_key=True, default=new_id)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


def _fk(target: str, *, index: bool = True, ondelete: str = "CASCADE") -> Any:
    return mapped_column(ForeignKey(target, ondelete=ondelete), index=index)


class Project(_Id, Base):
    __tablename__ = "projects"
    name: Mapped[str]
    slug: Mapped[str] = mapped_column(unique=True)
    objective: Mapped[str] = mapped_column(default="")
    origin: Mapped[str] = mapped_column(default="new")
    source_path: Mapped[str | None]  # projects imported before there could be several sources
    sources: Mapped[list[Any]] = mapped_column(default=list, server_default=text("'[]'::jsonb"))
    base_branch: Mapped[str] = mapped_column(default="main")
    toolchain: Mapped[str | None]
    settings: Mapped[dict[str, Any]] = mapped_column(default=dict)
    archived_at: Mapped[datetime | None]
    __table_args__ = (CheckConstraint(_in("origin", ["new", "imported"]), name="origin"),)


class Workflow(_Id, Base):
    __tablename__ = "workflows"
    project_id: Mapped[str] = _fk("projects.id")
    request: Mapped[str]
    status: Mapped[str] = mapped_column(default=WorkflowStatus.QUEUED)
    stage: Mapped[str] = mapped_column(default="queued")
    verdict: Mapped[str | None]
    control_request: Mapped[str | None]
    branch: Mapped[str | None]
    base_commit: Mapped[str | None]
    toolchain: Mapped[str | None]
    merged_commit: Mapped[str | None]
    error: Mapped[str | None]
    architecture: Mapped[dict[str, Any] | None]
    pull_request: Mapped[str | None]  # its address on GitHub
    trial: Mapped[dict[str, Any] | None]  # how the finished program was tried out, see orchestration/trial.py
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]
    __table_args__ = (
        CheckConstraint(_in("status", WorkflowStatus), name="status"),
        CheckConstraint(f"verdict IS NULL OR {_in('verdict', Verdict)}", name="verdict"),
        # One active workflow per project: two would fight over one working tree.
        Index(
            "uq_workflows_one_active_per_project",
            "project_id",
            unique=True,
            postgresql_where=text("status NOT IN ('COMPLETED', 'FAILED', 'CANCELLED')"),
        ),
    )


class Stage(_Id, Base):
    """One user story of an application that is built story by story, see orchestration/stages.py."""

    __tablename__ = "stages"
    project_id: Mapped[str] = _fk("projects.id")
    number: Mapped[int]
    title: Mapped[str]
    description: Mapped[str]
    request: Mapped[str]  # what its workflow is asked for
    criteria: Mapped[list[Any]] = mapped_column(default=list)
    notes: Mapped[list[Any]] = mapped_column(default=list)
    document: Mapped[str]  # the whole requirement that it is a part of
    workflow_id: Mapped[str | None]  # the latest piece of work that builds it


class Requirement(_Id, Base):
    __tablename__ = "requirements"
    workflow_id: Mapped[str] = _fk("workflows.id")
    number: Mapped[int]
    kind: Mapped[str]
    title: Mapped[str]
    description: Mapped[str]
    __table_args__ = (
        UniqueConstraint("workflow_id", "number"),
        CheckConstraint(_in("kind", ["functional", "non_functional", "assumption", "question"]), name="kind"),
    )


class AcceptanceCriterion(_Id, Base):
    __tablename__ = "acceptance_criteria"
    workflow_id: Mapped[str] = _fk("workflows.id")
    requirement_id: Mapped[str] = _fk("requirements.id")
    number: Mapped[int]
    statement: Mapped[str]
    status: Mapped[str] = mapped_column(default=Verdict.NOT_VERIFIED)
    evidence: Mapped[str | None]
    # The tool calls that the verify agent named for its judgement, as they were recorded: tool, input, output, ok.
    cited: Mapped[list[Any]] = mapped_column(default=list, server_default=text("'[]'::jsonb"))
    __table_args__ = (
        UniqueConstraint("workflow_id", "number"),
        CheckConstraint(_in("status", Verdict), name="status"),
    )


class ArchitectureDecision(_Id, Base):
    __tablename__ = "architecture_decisions"
    project_id: Mapped[str] = _fk("projects.id")
    workflow_id: Mapped[str] = _fk("workflows.id")
    number: Mapped[int]
    title: Mapped[str]
    context: Mapped[str]
    decision: Mapped[str]
    alternatives: Mapped[list[Any]] = mapped_column(default=list)
    consequences: Mapped[str]
    status: Mapped[str] = mapped_column(default="accepted")
    __table_args__ = (
        UniqueConstraint("project_id", "number"),
        CheckConstraint(_in("status", ["proposed", "accepted", "superseded", "rejected"]), name="status"),
    )


class Milestone(_Id, Base):
    __tablename__ = "milestones"
    workflow_id: Mapped[str] = _fk("workflows.id")
    number: Mapped[int]
    title: Mapped[str]
    __table_args__ = (UniqueConstraint("workflow_id", "number"),)


class Task(_Id, Base):
    __tablename__ = "tasks"
    workflow_id: Mapped[str] = _fk("workflows.id")
    milestone_id: Mapped[str | None] = _fk("milestones.id")
    number: Mapped[int]
    kind: Mapped[str]
    title: Mapped[str]
    description: Mapped[str]
    role: Mapped[str]
    owned_paths: Mapped[list[Any]] = mapped_column(default=list)
    # Who does it, as {"agent", "model_id"}. Several compete. Empty means whoever has the role.
    crew: Mapped[list[Any]] = mapped_column(default=list, server_default=text("'[]'::jsonb"))
    race: Mapped[list[Any] | None]  # how those who competed did, in the order of the crew
    batch: Mapped[str | None]  # which call of the lead handed it out
    state: Mapped[str] = mapped_column(default=TaskState.CREATED)
    attempts: Mapped[int] = mapped_column(default=0)
    last_error: Mapped[str | None]
    evidence_id: Mapped[str | None] = mapped_column(
        ForeignKey("evidence.id", use_alter=True, name="fk_tasks_evidence_id_evidence")
    )
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)
    __table_args__ = (
        UniqueConstraint("workflow_id", "number"),
        CheckConstraint(_in("state", TaskState), name="state"),
        CheckConstraint(_in("kind", ["implementation", "acceptance_tests"]), name="kind"),
        CheckConstraint("state <> 'COMPLETED' OR evidence_id IS NOT NULL", name="completed_needs_evidence"),
    )


class TaskDependency(Base):
    __tablename__ = "task_dependencies"
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.id", ondelete="CASCADE"), primary_key=True)
    depends_on_id: Mapped[str] = mapped_column(ForeignKey("tasks.id", ondelete="CASCADE"), primary_key=True)
    __table_args__ = (CheckConstraint("task_id <> depends_on_id", name="not_self"),)


class TaskTransition(Base):
    __tablename__ = "task_transitions"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    task_id: Mapped[str] = _fk("tasks.id")
    from_state: Mapped[str]
    to_state: Mapped[str]
    actor: Mapped[str]
    reason: Mapped[str] = mapped_column(default="")
    at: Mapped[datetime] = mapped_column(default=utcnow)


class Evidence(_Id, Base):
    """What was actually observed when a task was verified."""

    __tablename__ = "evidence"
    workflow_id: Mapped[str] = _fk("workflows.id")
    task_id: Mapped[str | None] = _fk("tasks.id")
    passed: Mapped[bool]
    summary: Mapped[str]
    checks: Mapped[list[Any]] = mapped_column(default=list)
    commit_sha: Mapped[str | None]


class AgentDefinition(_Id, Base):
    __tablename__ = "agent_definitions"
    role: Mapped[str]
    version: Mapped[int]
    title: Mapped[str]
    description: Mapped[str]
    instructions: Mapped[str]
    tools: Mapped[list[Any]] = mapped_column(default=list)
    write_globs: Mapped[list[Any]] = mapped_column(default=list)
    active: Mapped[bool] = mapped_column(default=True)
    base_role: Mapped[str | None]  # for agents that the developer made: the shipped role that they are copies of
    extra: Mapped[str | None]  # and what they are told in addition
    __table_args__ = (UniqueConstraint("role", "version"),)


class AgentRun(_Id, Base):
    __tablename__ = "agent_runs"
    project_id: Mapped[str] = _fk("projects.id")
    workflow_id: Mapped[str] = _fk("workflows.id")
    task_id: Mapped[str | None] = _fk("tasks.id")
    role: Mapped[str]
    definition_version: Mapped[int]
    purpose: Mapped[str]
    status: Mapped[str] = mapped_column(default="RUNNING")
    model_ref: Mapped[str | None]
    model_options: Mapped[dict[str, Any]] = mapped_column(default=dict)
    skills: Mapped[list[Any]] = mapped_column(default=list, server_default=text("'[]'::jsonb"))
    todo: Mapped[list[Any]] = mapped_column(default=list, server_default=text("'[]'::jsonb"))  # the agent's own list
    conversation: Mapped[list[Any] | None]  # its messages so far, so that it can go on after a stop
    summary: Mapped[str | None]
    error: Mapped[str | None]
    inference_calls: Mapped[int] = mapped_column(default=0)
    prompt_tokens: Mapped[int] = mapped_column(default=0)
    completion_tokens: Mapped[int] = mapped_column(default=0)
    # Parts of prompt_tokens that the provider read from its cache or wrote to it: they have other prices.
    cache_read_tokens: Mapped[int] = mapped_column(default=0, server_default=text("0"))
    cache_write_tokens: Mapped[int] = mapped_column(default=0, server_default=text("0"))
    inference_ms: Mapped[int] = mapped_column(BigInteger, default=0)
    transcript_path: Mapped[str | None]
    finished_at: Mapped[datetime | None]
    __table_args__ = (
        CheckConstraint(_in("status", ["RUNNING", "FINISHED", "FAILED", "CANCELLED", "INTERRUPTED"]), name="status"),
    )


class ModelCall(_Id, Base):
    """One call of a model by an agent, with what it used."""

    __tablename__ = "model_calls"
    agent_run_id: Mapped[str] = _fk("agent_runs.id")
    workflow_id: Mapped[str | None] = _fk("workflows.id")
    sequence: Mapped[int]
    model_ref: Mapped[str]
    prompt_tokens: Mapped[int]  # everything that was sent, cached or not
    cache_read_tokens: Mapped[int]
    cache_write_tokens: Mapped[int]
    completion_tokens: Mapped[int]
    duration_ms: Mapped[int]


class ToolCall(_Id, Base):
    __tablename__ = "tool_calls"
    agent_run_id: Mapped[str] = _fk("agent_runs.id")
    sequence: Mapped[int]
    tool: Mapped[str]
    arguments: Mapped[dict[str, Any]] = mapped_column(default=dict)
    ok: Mapped[bool]
    result: Mapped[str]
    duration_ms: Mapped[int]


class CommandRun(_Id, Base):
    __tablename__ = "command_runs"
    project_id: Mapped[str] = _fk("projects.id")
    workflow_id: Mapped[str | None] = _fk("workflows.id")
    task_id: Mapped[str | None] = _fk("tasks.id")
    purpose: Mapped[str]
    argv: Mapped[list[Any]]
    decision: Mapped[str]
    decision_reason: Mapped[str] = mapped_column(default="")
    isolation: Mapped[str | None]
    exit_code: Mapped[int | None] = mapped_column(BigInteger)
    outcome: Mapped[str | None]
    duration_ms: Mapped[int | None]
    output_bytes: Mapped[int | None] = mapped_column(BigInteger)
    truncated: Mapped[bool] = mapped_column(default=False)
    log_path: Mapped[str | None]
    __table_args__ = (CheckConstraint(_in("decision", ["allowed", "denied"]), name="decision"),)


class TestRun(_Id, Base):
    __tablename__ = "test_runs"
    __test__ = False
    workflow_id: Mapped[str] = _fk("workflows.id")
    task_id: Mapped[str | None] = _fk("tasks.id")
    command_run_id: Mapped[str] = _fk("command_runs.id")
    scope: Mapped[str]
    commit_sha: Mapped[str | None]
    total: Mapped[int]
    passed: Mapped[int]
    failed: Mapped[int]
    skipped: Mapped[int]


class TestResult(_Id, Base):
    __tablename__ = "test_results"
    __test__ = False
    test_run_id: Mapped[str] = _fk("test_runs.id")
    name: Mapped[str]
    outcome: Mapped[str]
    duration_s: Mapped[float] = mapped_column(Float, default=0.0)
    message: Mapped[str | None]
    __table_args__ = (CheckConstraint(_in("outcome", ["passed", "failed", "error", "skipped"]), name="outcome"),)


class ChangeSet(_Id, Base):
    __tablename__ = "change_sets"
    workflow_id: Mapped[str] = _fk("workflows.id")
    task_id: Mapped[str | None] = _fk("tasks.id")
    commit_sha: Mapped[str]
    message: Mapped[str]
    files: Mapped[list[Any]] = mapped_column(default=list)
    verified: Mapped[bool]


class Finding(_Id, Base):
    __tablename__ = "findings"
    workflow_id: Mapped[str] = _fk("workflows.id")
    source: Mapped[str]
    severity: Mapped[str]
    category: Mapped[str]
    path: Mapped[str | None]
    line: Mapped[int | None]
    message: Mapped[str]
    status: Mapped[str] = mapped_column(default="open")
    resolution: Mapped[str | None]  # why it was closed
    __table_args__ = (
        CheckConstraint(_in("severity", ["info", "low", "medium", "high", "critical"]), name="severity"),
        CheckConstraint(_in("status", ["open", "resolved", "dismissed"]), name="status"),
    )


class Approval(_Id, Base):
    __tablename__ = "approvals"
    project_id: Mapped[str] = _fk("projects.id")
    workflow_id: Mapped[str] = _fk("workflows.id")
    kind: Mapped[str]
    title: Mapped[str]
    details: Mapped[dict[str, Any]] = mapped_column(default=dict)
    status: Mapped[str] = mapped_column(default="pending")
    comment: Mapped[str | None]
    decided_at: Mapped[datetime | None]
    __table_args__ = (
        CheckConstraint(_in("status", ["pending", "approved", "rejected"]), name="status"),
        UniqueConstraint("workflow_id", "kind"),
    )


class Instruction(_Id, Base):
    """What the developer told the agents while they were working."""

    __tablename__ = "instructions"
    workflow_id: Mapped[str] = _fk("workflows.id")
    task_id: Mapped[str | None] = _fk("tasks.id")  # None is for everybody
    text: Mapped[str]
    done: Mapped[bool | None]  # None until it is known
    outcome: Mapped[str | None]


class Lesson(_Id, Base):
    """What went wrong in a project, and what helped. Never shown to agents of another project."""

    __tablename__ = "lessons"
    project_id: Mapped[str] = _fk("projects.id")
    workflow_id: Mapped[str] = _fk("workflows.id")
    task_id: Mapped[str | None] = _fk("tasks.id")
    problem: Mapped[str]
    cause: Mapped[str] = mapped_column(default="")
    remedy: Mapped[str]
    files: Mapped[list[Any]] = mapped_column(default=list)
    solved: Mapped[bool | None]  # None until it is known
    times: Mapped[int] = mapped_column(default=1)


class Deliverable(_Id, Base):
    __tablename__ = "deliverables"
    workflow_id: Mapped[str] = _fk("workflows.id")
    verdict: Mapped[str]
    report: Mapped[dict[str, Any]]
    path: Mapped[str]


class ModelConfiguration(_Id, Base):
    __tablename__ = "model_configurations"
    provider: Mapped[str]
    model_ref: Mapped[str]
    family: Mapped[str | None]
    parameter_size: Mapped[str | None]
    quantization: Mapped[str | None]
    weights_bytes: Mapped[int | None] = mapped_column(BigInteger)
    kv_bytes_per_token: Mapped[int | None] = mapped_column(BigInteger)
    max_context: Mapped[int | None]
    context_length: Mapped[int] = mapped_column(default=16384)
    max_output_tokens: Mapped[int] = mapped_column(default=4096)
    temperature: Mapped[float] = mapped_column(Float, default=0.2)
    top_p: Mapped[float] = mapped_column(Float, default=0.9)
    reasoning_effort: Mapped[str | None]
    # For steps where a mistake spoils what follows, see CAREFUL in agents/skills.py. None means the same as above.
    careful_effort: Mapped[str | None]
    gpu_layers: Mapped[int | None]
    supports_tools: Mapped[bool] = mapped_column(default=False)
    supports_structured: Mapped[bool] = mapped_column(default=False)
    supports_thinking: Mapped[bool] = mapped_column(default=False)
    supports_vision: Mapped[bool] = mapped_column(default=False, server_default=false())
    thinking_levels: Mapped[list[Any]] = mapped_column(default=list)
    # Whether agents on this model get the working methods in agents/skills.py.
    use_skills: Mapped[bool] = mapped_column(default=True, server_default=true())
    chat_template: Mapped[str | None]
    # US dollars for a million tokens, as the developer set them. None: the list price in model_runtime/prices.py.
    price_input: Mapped[float | None] = mapped_column(Float)
    price_output: Mapped[float | None] = mapped_column(Float)
    price_cache_read: Mapped[float | None] = mapped_column(Float)
    price_cache_write: Mapped[float | None] = mapped_column(Float)
    edit_format: Mapped[str | None]  # replace | patch: how it changes files. None: by its name, see registry
    installed: Mapped[bool] = mapped_column(default=True)
    __table_args__ = (UniqueConstraint("provider", "model_ref"),)


class RoleModel(Base):
    """Which model a role uses. The role 'default' applies to every role without its own row."""

    __tablename__ = "role_models"
    role: Mapped[str] = mapped_column(primary_key=True)
    model_id: Mapped[str] = _fk("model_configurations.id")
    provisional: Mapped[bool] = mapped_column(default=False)
    reason: Mapped[str] = mapped_column(default="")


class ModelEvaluation(_Id, Base):
    __tablename__ = "model_evaluations"
    model_id: Mapped[str] = _fk("model_configurations.id")
    suite_version: Mapped[str]
    status: Mapped[str] = mapped_column(default="RUNNING")
    options: Mapped[dict[str, Any]] = mapped_column(default=dict)
    score: Mapped[float | None] = mapped_column(Float)
    tokens_per_second: Mapped[float | None] = mapped_column(Float)
    mean_latency_ms: Mapped[float | None] = mapped_column(Float)
    peak_gpu_mb: Mapped[int | None]
    peak_ram_mb: Mapped[int | None]
    error: Mapped[str | None]
    finished_at: Mapped[datetime | None]


class ModelEvaluationCase(_Id, Base):
    __tablename__ = "model_evaluation_cases"
    evaluation_id: Mapped[str] = _fk("model_evaluations.id")
    category: Mapped[str]
    name: Mapped[str]
    passed: Mapped[bool]
    detail: Mapped[str]
    duration_ms: Mapped[int]
    completion_tokens: Mapped[int] = mapped_column(default=0)


class RequirementChat(_Id, Base):
    """A conversation in the Requirement Generator."""

    __tablename__ = "requirement_chats"
    title: Mapped[str] = mapped_column(default="New requirement")


class RequirementMessage(_Id, Base):
    """What the developer wrote, or the requirement that was written for them."""

    __tablename__ = "requirement_messages"
    chat_id: Mapped[str] = _fk("requirement_chats.id")
    number: Mapped[int]
    role: Mapped[str]
    status: Mapped[str] = mapped_column(default="DONE")
    stage: Mapped[str | None]  # what is happening while it runs
    text: Mapped[str] = mapped_column(default="")  # the request, or the requirement as Markdown
    document: Mapped[dict[str, Any] | None]  # the requirement in its parts, see requirements/document.py
    model_ref: Mapped[str | None]
    error: Mapped[str | None]
    __table_args__ = (
        UniqueConstraint("chat_id", "number"),
        CheckConstraint(_in("role", ["user", "assistant"]), name="role"),
        CheckConstraint(_in("status", ["RUNNING", "DONE", "FAILED", "CANCELLED"]), name="status"),
    )


class RequirementAttachment(_Id, Base):
    __tablename__ = "requirement_attachments"
    message_id: Mapped[str] = _fk("requirement_messages.id")
    name: Mapped[str]
    media_type: Mapped[str]
    size: Mapped[int]
    path: Mapped[str]
    text: Mapped[str | None]  # what docling read
    description: Mapped[str | None]  # what a vision model saw
    note: Mapped[str | None]
    read_again: Mapped[bool] = mapped_column(default=False, server_default=false())  # the failure can pass


class Event(Base):
    """Append-only activity and audit stream. The interface shows nothing that is not recorded here."""

    __tablename__ = "events"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    at: Mapped[datetime] = mapped_column(default=utcnow)
    type: Mapped[str] = mapped_column(index=True)
    message: Mapped[str]
    level: Mapped[str] = mapped_column(default="info")
    project_id: Mapped[str | None] = _fk("projects.id")
    workflow_id: Mapped[str | None] = _fk("workflows.id")
    task_id: Mapped[str | None]
    agent_run_id: Mapped[str | None]
    data: Mapped[dict[str, Any]] = mapped_column(default=dict)
