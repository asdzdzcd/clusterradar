"""AWS Lambda entry points. One container image, two handlers:

- app.handlers.api_handler     API Gateway HTTP API -> FastAPI (through Mangum)
- app.handlers.ingest_handler  EventBridge schedule, or an async invoke from POST /api/ingest
"""

from __future__ import annotations

import logging
from dataclasses import asdict
from functools import lru_cache
from typing import Any

from . import ingestion
from .config import get_settings
from .db import connect
from .edgar import EdgarClient

logging.getLogger().setLevel(logging.INFO)
log = logging.getLogger(__name__)


def run_ingestion(run_id: str | None = None, trigger: str = "schedule") -> dict[str, Any]:
    settings = get_settings()
    with connect(autocommit=True) as connection:
        run_id = run_id or ingestion.create_run(connection, trigger)
        client = EdgarClient(settings.sec_user_agent)
        try:
            result = ingestion.ingest(
                connection,
                client,
                run_id,
                max_filings=settings.max_filings_per_run,
                backfill_days=settings.backfill_days,
            )
        finally:
            client.close()
    summary = asdict(result)
    log.info("Ingestion finished: %s", {key: value for key, value in summary.items() if key != "errors"})
    return summary


def ingest_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    run_id = event.get("runId") if isinstance(event, dict) else None
    return run_ingestion(run_id=run_id)


def migrate_handler(event: dict[str, Any], context: Any) -> dict[str, str]:
    """Apply schema.sql. Invoke once after each deploy (see infra/README.md)."""
    from .db import apply_schema

    with connect() as connection:
        apply_schema(connection)
    return {"status": "schema applied"}


@lru_cache
def _mangum():
    from mangum import Mangum

    from .main import app

    return Mangum(app, lifespan="off")


def api_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    return _mangum()(event, context)
