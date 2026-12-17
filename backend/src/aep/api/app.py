"""The HTTP application."""

import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

from aep import __version__
from aep.api import events, github, live, models, projects, requirements, system, workflows
from aep.application.container import Container
from aep.config import Settings, get_settings
from aep.domain.errors import AepError
from aep.observability.logging import configure_logging

log = logging.getLogger(__name__)


def create_app(settings: Settings | None = None, container: Container | None = None) -> FastAPI:
    settings = settings or (container.settings if container else get_settings())

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        configure_logging(settings.logs_dir)
        app.state.container = container or Container(settings)
        for provider, error in app.state.container.start().items():
            log.warning("model provider unavailable", extra={"provider": provider, "error": error})
        yield
        app.state.container.stop()

    app = FastAPI(title="Sonio", version=__version__, lifespan=lifespan)

    @app.middleware("http")
    async def same_origin_writes(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        """This API starts programs. A web page the developer happens to visit must not be able to use it."""
        origin = request.headers.get("origin")
        if request.method not in ("GET", "HEAD", "OPTIONS") and origin and origin not in settings.frontend_origins:
            return JSONResponse({"error": {"code": "forbidden_origin", "message": "Origin not allowed."}}, 403)
        return await call_next(request)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.frontend_origins,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["content-type", "last-event-id"],
    )
    # Rejects requests that reach this server through DNS rebinding.
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])

    @app.exception_handler(AepError)
    async def handle_error(_: Request, exc: AepError) -> JSONResponse:
        return JSONResponse({"error": {"code": exc.code, "message": exc.message}}, exc.http_status)

    for module in (system, projects, workflows, models, requirements, github, live, events):
        app.include_router(module.router, prefix="/api")
    return app
