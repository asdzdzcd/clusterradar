"""Storage for questions: daily limits, ownership and progress."""

from __future__ import annotations

from typing import Any

import psycopg

from .dashboard import to_json

STALE_MINUTES = 12  # longer than the ask Lambda's 10 minute timeout
RECENT = 5
NOT_STARTED_ERROR = "The service was too busy to start this question. It was not counted, so try again."
STALE_ERROR = "This question took too long and was stopped. Try again."


class DailyLimitReached(Exception):
    pass


def used_today(connection: psycopg.Connection, user_sub: str) -> int:
    """Questions in the last 24 hours, without those that failed before they started and so cost nothing."""
    row = connection.execute(
        """select count(*) as n from questions
           where user_sub = %s and created_at > now() - interval '24 hours'
             and not (status = 'failed' and started_at is null)""",
        (user_sub,),
    ).fetchone()
    return row["n"]


def create(connection: psycopg.Connection, user_sub: str, cluster_id: str, question: str, daily_limit: int) -> str:
    """Store a question. Call inside a transaction: the lock makes parallel requests count correctly."""
    connection.execute("select pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"questions:{user_sub}",))
    if used_today(connection, user_sub) >= daily_limit:
        raise DailyLimitReached
    row = connection.execute(
        "insert into questions (user_sub, cluster_id, question) values (%s, %s, %s) returning id::text",
        (user_sub, cluster_id, question),
    ).fetchone()
    return row["id"]


def fail(connection: psycopg.Connection, question_id: str, error: str) -> None:
    connection.execute(
        """update questions set status = 'failed', error = %s, finished_at = now()
           where id = %s and status in ('queued', 'running')""",
        (error, question_id),
    )


def _fail_stale(connection: psycopg.Connection, user_sub: str) -> None:
    """A Lambda that is killed cannot report it, so the next read does."""
    connection.execute(
        """update questions set status = 'failed', finished_at = now(),
                  error = case when started_at is null then %s else %s end
           where user_sub = %s and status in ('queued', 'running')
             and coalesce(started_at, created_at) < now() - make_interval(mins => %s)""",
        (NOT_STARTED_ERROR, STALE_ERROR, user_sub, STALE_MINUTES),
    )


def get(connection: psycopg.Connection, user_sub: str, question_id: str) -> dict[str, Any] | None:
    """One question with its steps, or None if it does not exist or belongs to someone else."""
    _fail_stale(connection, user_sub)
    row = connection.execute(
        """select id::text as id, cluster_id::text as "clusterId", question, status, answer, citations, error,
                  model, cost_usd as "costUsd", latency_ms as "latencyMs", created_at as "createdAt"
           from questions where id = %s and user_sub = %s""",
        (question_id, user_sub),
    ).fetchone()
    if row is None:
        return None
    steps = connection.execute(
        """select tool, input, results, error is not null as failed, duration_ms as "durationMs"
           from question_steps where question_id = %s order by id""",
        (question_id,),
    ).fetchall()
    return to_json({**row, "steps": steps})


def recent(connection: psycopg.Connection, user_sub: str, cluster_id: str) -> list[dict[str, Any]]:
    """This user's latest questions about one cluster, newest first."""
    rows = connection.execute(
        """select id::text as id from questions where user_sub = %s and cluster_id = %s
           order by created_at desc limit %s""",
        (user_sub, cluster_id, RECENT),
    ).fetchall()
    return [question for row in rows if (question := get(connection, user_sub, row["id"]))]
