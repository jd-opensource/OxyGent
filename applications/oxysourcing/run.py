import os
os.environ.setdefault("OMP_NUM_THREADS", "1")

import logging

import uvicorn

from app.config import get_config

if __name__ == "__main__":
    config = get_config()
    # Make sure application loggers (anything under "oxysourcing.*") are visible
    # at INFO level. uvicorn configures its own loggers but leaves the root
    # at WARNING — without this, INFO-level lifespan / warmup logs from our
    # code go silently into the void.
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    logging.getLogger("oxysourcing").setLevel(logging.INFO)
    uvicorn.run(
        "app.main:app",
        host=config.server.host,
        port=config.server.port,
        reload=True,
        log_level="info",
    )
