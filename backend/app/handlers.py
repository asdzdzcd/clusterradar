"""AWS Lambda entry points. One container image, several handlers:

- app.handlers.api_handler     API Gateway HTTP API -> FastAPI (through Mangum)
- app.handlers.ingest_handler  EventBridge schedule, or an async invoke from POST /api/ingest
- app.handlers.ask_handler     async invoke from POST /api/questions
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import asdict
from functools import lru_cache
from typing import Any

from . import corpus, ingestion
from .config import get_settings
from .db import connect
from .edgar import EdgarClient
from .embeddings import get_embedder

logging.getLogger().setLevel(logging.INFO)
log = logging.getLogger(__name__)

MAX_SYNC_SECONDS = 300
SHUTDOWN_SECONDS = 120  # left unused before the Lambda timeout: one SEC request can take 90 s with its retries


def _sync_corpus(connection, client: EdgarClient, seconds: float) -> dict[str, Any]:
    """Collect filing text. Never raises: the Form 4 run before it has already succeeded."""
    settings = get_settings()
    try:
        result = corpus.sync(
            connection,
            client,
            get_embedder(settings),
            max_documents=settings.max_documents_per_run,
            max_seconds=min(MAX_SYNC_SECONDS, seconds),
        )
    except Exception as exc:
        log.exception("Filing text sync failed")
        return {"status": "failed", "errors": [str(exc)[:1000]]}
    if result.errors:
        log.warning("Filing text sync had %d errors, first: %s", len(result.errors), result.errors[0])
    return asdict(result)


def run_ingestion(
    run_id: str | None = None,
    trigger: str = "schedule",
    seconds_left: Callable[[], float] = lambda: MAX_SYNC_SECONDS,
) -> dict[str, Any]:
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
            skipped = result.status == "skipped"
            text = {"status": "skipped"} if skipped else _sync_corpus(connection, client, seconds_left())
        finally:
            client.close()
    summary = {**asdict(result), "text": text}
    log.info("Ingestion finished: %s", {key: value for key, value in summary.items() if key != "errors"})
    return summary


def run_backfill() -> dict[str, Any]:
    with connect(autocommit=True) as connection:
        client = EdgarClient(get_settings().sec_user_agent)
        try:
            return asdict(corpus.backfill_notes(connection, client))
        finally:
            client.close()


def ingest_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    event = event if isinstance(event, dict) else {}
    if event.get("task") == "backfill":
        return run_backfill()
    return run_ingestion(
        run_id=event.get("runId"),
        seconds_left=lambda: context.get_remaining_time_in_millis() / 1000 - SHUTDOWN_SECONDS,
    )


def ask_handler(event: dict[str, Any], context: Any) -> dict[str, str]:
    from .agent import answer_question  # imported here so the other functions start without the Claude SDK

    return {"status": answer_question(event["questionId"])}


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
