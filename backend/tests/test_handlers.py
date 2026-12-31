"""The ingest Lambda: Form 4 results must survive any problem in the filing text step."""

import pytest

from app import corpus, handlers, ingestion


class Context:
    def __init__(self, seconds: int):
        self.seconds = seconds

    def get_remaining_time_in_millis(self) -> int:
        return self.seconds * 1000


@pytest.fixture
def ingested(db_url, monkeypatch):
    monkeypatch.setenv("SEC_USER_AGENT", "Test/1.0 (test@example.com)")
    handlers.get_settings.cache_clear()
    result = ingestion.RunResult(run_id="r", status="success")
    monkeypatch.setattr(ingestion, "ingest", lambda *args, **kwargs: result)
    return result


def test_text_sync_gets_the_time_left_before_the_lambda_timeout(ingested, monkeypatch):
    limits = []

    def sync(*args, max_seconds, **kwargs):
        limits.append(max_seconds)
        return corpus.SyncResult(documents=2)

    monkeypatch.setattr(corpus, "sync", sync)
    summary = handlers.ingest_handler({}, Context(900))
    handlers.ingest_handler({}, Context(160))
    assert summary["status"] == "success" and summary["text"]["documents"] == 2
    assert limits == [300, 40]


def test_text_sync_failure_does_not_fail_ingestion(ingested, monkeypatch):
    def sync(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(corpus, "sync", sync)
    summary = handlers.ingest_handler({}, Context(900))
    assert summary["status"] == "success"
    assert summary["text"] == {"status": "failed", "errors": ["boom"]}


def test_skipped_ingestion_does_not_sync(ingested, monkeypatch):
    ingested.status = "skipped"
    monkeypatch.setattr(corpus, "sync", lambda *args, **kwargs: pytest.fail("sync should not run"))
    assert handlers.ingest_handler({}, Context(900))["text"] == {"status": "skipped"}


def test_backfill_event_runs_the_backfill(monkeypatch):
    monkeypatch.setattr(handlers, "run_backfill", lambda: {"documents": 3})
    assert handlers.ingest_handler({"task": "backfill"}, Context(900)) == {"documents": 3}
