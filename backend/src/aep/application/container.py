"""Dependency wiring. The only place where concrete implementations are chosen."""

from dataclasses import dataclass, field
from functools import partial

from aep.agents.registry import AgentRegistry
from aep.agents.runner import AgentRunner
from aep.config import Settings
from aep.database.session import Database
from aep.documents.reader import DocumentReader
from aep.execution.broker import ExecutionBroker
from aep.git_integration.github import GitHubConnection
from aep.model_evaluation.runner import EvaluationRunner
from aep.model_runtime.connections import CloudConnections
from aep.model_runtime.gateway import ModelGateway
from aep.model_runtime.keystore import KeyStore
from aep.model_runtime.library import OllamaLibrary
from aep.model_runtime.llamacpp import LlamaCppProvider
from aep.model_runtime.ollama import OllamaProvider
from aep.model_runtime.registry import ModelRegistry
from aep.model_runtime.scheduler import InferenceScheduler
from aep.model_runtime.store import ModelStore
from aep.model_runtime.types import ModelProvider
from aep.observability.events import EventLog
from aep.orchestration.runner import WorkflowRunner
from aep.orchestration.services import Services
from aep.orchestration.tasks import TaskService
from aep.orchestration.verification import Verifier
from aep.project_management.live import LiveRuns
from aep.project_management.projects import ProjectService
from aep.project_management.pull_requests import PullRequests
from aep.requirements.service import RequirementService


def default_providers(settings: Settings) -> dict[str, ModelProvider]:
    providers: dict[str, ModelProvider] = {"ollama": OllamaProvider(settings.ollama_url, settings.inference_timeout_s)}
    if settings.llamacpp_url:
        providers["llamacpp"] = LlamaCppProvider(settings.llamacpp_url, settings.inference_timeout_s)
    return providers


@dataclass
class Container:
    settings: Settings
    providers: dict[str, ModelProvider] | None = None
    db: Database = field(init=False)

    def __post_init__(self) -> None:
        s = self.settings
        self.db = Database(s.database_url)
        self.events = EventLog(self.db)
        self.broker = ExecutionBroker(s, self.db, self.events)
        self.github = GitHubConnection(s.secrets_dir)
        self.projects = ProjectService(s, self.db, self.events, self.broker, self.github)
        self.live = LiveRuns(self.db, self.broker, self.projects)
        self.pull_requests = PullRequests(self.db, self.events, self.projects, self.github)
        self.models = ModelRegistry(self.db, self.providers or default_providers(s), s.ram_reserve_mb)
        self.cloud = CloudConnections(self.models, KeyStore(s.secrets_dir), s.inference_timeout_s)
        self.scheduler = InferenceScheduler(s.max_parallel_agents, s.max_inference_queue)
        self.store = ModelStore(self.db, self.events, self.models, self.scheduler, OllamaLibrary(), s.ram_reserve_mb)
        self.gateway = ModelGateway(s, self.models, self.scheduler)
        self.roles = AgentRegistry(self.db)
        self.agents = AgentRunner(s, self.db, self.events, self.gateway, self.roles)
        make_services = partial(
            Services,
            db=self.db,
            events=self.events,
            projects=self.projects,
            broker=self.broker,
            agents=self.agents,
            tasks=TaskService(self.events),
            verifier=Verifier(self.db, self.broker),
            live=self.live,
            logs_dir=s.logs_dir,
            max_repair_attempts=s.max_repair_attempts,
            agent_max_steps=s.agent_max_steps,
            max_parallel_agents=s.max_parallel_agents,
        )
        self.workflows = WorkflowRunner(s, self.db, self.events, make_services)
        self.evaluations = EvaluationRunner(s, self.db, self.events, self.gateway, self.broker)
        reader = DocumentReader(s, self.broker)
        self.requirements = RequirementService(s, self.db, self.events, self.gateway, self.roles, reader)

    def start(self) -> dict[str, str]:
        """Start background services. Returns the errors of model providers that could not be reached."""
        self.roles.sync_builtin()
        self.cloud.restore()
        errors = self.models.refresh()
        self.workflows.start()
        self.evaluations.recover()
        self.requirements.recover()
        return errors

    def stop(self) -> None:
        self.live.stop()
        self.github.cancel()
        self.store.stop()
        self.requirements.stop()
        self.evaluations.stop()
        self.workflows.stop()
        self.broker.close()
        self.db.dispose()
