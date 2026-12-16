"""Run the backend: python -m aep"""

import uvicorn

from aep.config import get_settings


def main() -> None:
    settings = get_settings()
    uvicorn.run(
        "aep.api.app:create_app",
        factory=True,
        host=settings.api_host,
        port=settings.api_port,
        log_config=None,
        timeout_graceful_shutdown=3,  # event streams stay open until they are cut
    )


if __name__ == "__main__":
    main()
