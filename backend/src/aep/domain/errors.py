"""Structured errors. Every expected failure carries a stable code and an actionable message."""


class AepError(Exception):
    code = "internal_error"
    http_status = 500

    def __init__(self, message: str, **details: object) -> None:
        super().__init__(message)
        self.message = message
        self.details = details


class NotFoundError(AepError):
    code = "not_found"
    http_status = 404


class ConflictError(AepError):
    code = "conflict"
    http_status = 409


class InvalidInputError(AepError):
    code = "invalid_input"
    http_status = 422


class InvalidTransitionError(ConflictError):
    code = "invalid_transition"


class PolicyViolationError(AepError):
    code = "policy_violation"
    http_status = 403


class IsolationUnavailableError(AepError):
    code = "isolation_unavailable"
    http_status = 503


class ProviderError(AepError):
    code = "model_provider_error"
    http_status = 502


class ProviderUnavailableError(ProviderError):
    """The runtime could not be reached or dropped the connection. Often temporary."""

    code = "model_provider_unavailable"


class DegenerateOutputError(ProviderError):
    """The runtime could not use what the model generated, for example endless repetition or a malformed tool call.

    Different sampling usually helps."""

    code = "degenerate_output"


class ResourceError(AepError):
    code = "insufficient_resources"
    http_status = 503


class ModelOutputError(AepError):
    """The model kept producing output that failed validation."""

    code = "invalid_model_output"
    http_status = 502


class WaitsForDeveloper(AepError):
    """Work cannot go on until the developer does something. It is paused, and every agent keeps its place."""

    code = "waits_for_developer"
    http_status = 409
    pauses = True  # the agent goes on from where it was


class BudgetUsedUp(WaitsForDeveloper):
    """The money or the time that the developer allowed for a piece of work is used up."""

    code = "budget_used_up"


class ModelKeepsFailing(WaitsForDeveloper):
    """A model failed again and again, or cannot be used at all."""

    code = "model_keeps_failing"


class ApprovalRequired(Exception):
    """Stops a workflow before the current step takes effect, until the developer decides."""


class OperationCancelled(AepError):
    code = "cancelled"
    http_status = 409
