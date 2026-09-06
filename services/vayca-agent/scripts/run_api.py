"""Start the API with payload-free logging before settings or application loading."""

import uvicorn

from vayca_agent.config import get_settings
from vayca_agent.logging import run_process


async def run():
    settings = get_settings()
    server = uvicorn.Server(
        uvicorn.Config(
            "vayca_agent.main:app",
            host=settings.host,
            port=settings.port,
            log_config=None,
            access_log=False,
        )
    )
    await server.serve()
    if not server.started:
        raise RuntimeError("API startup failed")


if __name__ == "__main__":
    run_process(run())
