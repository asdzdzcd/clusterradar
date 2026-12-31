"""The question routes: ownership, limits and starting the ask Lambda."""

import json
import sys
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import agent, demo, handlers, questions
from app.config import get_settings
from app.main import app, require_user


@pytest.fixture
def api(conn, monkeypatch):
    monkeypatch.setenv("ASK_ENABLED", "true")
    monkeypatch.setenv("ASK_DAILY_LIMIT", "2")
    get_settings.cache_clear()
    demo.seed(conn)
    started = []
    monkeypatch.setattr(agent, "answer_question", started.append)
    user = {"sub": "me"}
    app.dependency_overrides[require_user] = lambda: user
    cluster = conn.execute("select id::text as id from clusters limit 1").fetchone()["id"]
    yield SimpleNamespace(client=TestClient(app), user=user, cluster=cluster, started=started)
    app.dependency_overrides.clear()


def ask(api, question="Why now?", **extra):
    return api.client.post("/api/questions", json={"clusterId": api.cluster, "question": question, **extra})


def test_ask_queues_the_question_and_starts_it(api):
    response = ask(api, "  Why\n now? ")
    assert response.status_code == 202 and api.started == [response.json()["id"]]
    stored = api.client.get(f"/api/questions/{response.json()['id']}").json()
    assert (stored["question"], stored["status"], stored["steps"]) == ("Why now?", "queued", [])


def test_other_users_cannot_see_a_question(api):
    question_id = ask(api).json()["id"]
    api.user["sub"] = "someone else"
    assert api.client.get(f"/api/questions/{question_id}").status_code == 404
    assert api.client.get(f"/api/clusters/{api.cluster}/questions").json()["questions"] == []


def test_daily_limit_is_per_user(api):
    assert [ask(api, f"Why now, part {n}?").status_code for n in range(3)] == [202, 202, 429]
    assert api.client.get(f"/api/clusters/{api.cluster}/questions").json()["remaining"] == 0
    api.user["sub"] = "someone else"
    assert ask(api).status_code == 202


def test_old_questions_do_not_count(api, conn):
    ask(api)
    conn.execute("update questions set created_at = now() - interval '25 hours'")
    assert questions.used_today(conn, "me") == 0


@pytest.mark.parametrize("question", ["", "  a ", "x" * 501])
def test_bad_questions_are_rejected(api, question):
    assert ask(api, question).status_code == 422 and api.started == []


def test_unknown_fields_and_clusters_are_rejected(api):
    assert ask(api, model="claude-fable-5-2").status_code == 422
    api.cluster = "00000000-0000-0000-0000-000000000000"
    assert ask(api).status_code == 404
    assert api.client.get("/api/questions/not-an-id").json()["detail"] == "Question not found"


def test_off_by_default(api, monkeypatch):
    monkeypatch.delenv("ASK_ENABLED")
    get_settings.cache_clear()
    assert ask(api).status_code == 503
    assert api.client.get(f"/api/clusters/{api.cluster}/questions").json()["enabled"] is False


def test_sign_in_is_required(api):
    app.dependency_overrides.clear()
    assert ask(api).status_code == 503  # Cognito is not configured in tests, so everything is refused
    assert api.client.get(f"/api/clusters/{api.cluster}/questions").status_code == 503


def test_a_stuck_question_is_reported_as_failed(api, conn):
    question_id = ask(api).json()["id"]
    conn.execute("update questions set status = 'running', started_at = now() - interval '13 minutes'")
    stored = api.client.get(f"/api/questions/{question_id}").json()
    assert stored["status"] == "failed" and "too long" in stored["error"]


def test_a_question_that_never_started_is_not_counted(api, conn):
    question_id = ask(api).json()["id"]
    conn.execute("update questions set created_at = now() - interval '13 minutes'")
    assert "not counted" in api.client.get(f"/api/questions/{question_id}").json()["error"]
    assert questions.used_today(conn, "me") == 0


def use_lambda(monkeypatch, invoke):
    monkeypatch.setenv("ASK_FUNCTION_NAME", "ask")
    get_settings.cache_clear()
    monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(client=lambda name: SimpleNamespace(invoke=invoke)))


def test_in_aws_the_ask_lambda_is_invoked(api, monkeypatch):
    calls = []
    use_lambda(monkeypatch, lambda **kwargs: calls.append(kwargs))
    question_id = ask(api).json()["id"]
    assert calls[0]["InvocationType"] == "Event" and json.loads(calls[0]["Payload"]) == {"questionId": question_id}
    assert api.started == []


def test_a_failed_invoke_marks_the_question_failed(api, conn, monkeypatch):
    def invoke(**kwargs):
        raise RuntimeError("no permission")

    use_lambda(monkeypatch, invoke)
    assert ask(api).status_code == 502
    assert conn.execute("select status from questions").fetchone()["status"] == "failed"


def test_a_lost_invoke_reply_does_not_fail_a_running_question(api, conn, monkeypatch):
    def invoke(**kwargs):
        conn.execute("update questions set status = 'running', started_at = now()")
        raise TimeoutError("no reply")

    use_lambda(monkeypatch, invoke)
    assert ask(api).status_code == 202
    assert conn.execute("select status from questions").fetchone()["status"] == "running"


def test_the_same_pending_question_is_stored_once(api, conn):
    first = ask(api).json()["id"]
    assert ask(api).json()["id"] == first
    conn.execute("update questions set status = 'answered'")
    assert ask(api).json()["id"] != first


def test_a_failed_second_invoke_keeps_the_waiting_question(api, conn, monkeypatch):
    use_lambda(monkeypatch, lambda **kwargs: None)
    first = ask(api).json()["id"]

    def invoke(**kwargs):
        raise TimeoutError("no reply")

    use_lambda(monkeypatch, invoke)
    assert ask(api).json()["id"] == first
    assert conn.execute("select status from questions").fetchone()["status"] == "queued"


def test_another_user_never_gets_a_pending_question(api):
    first = ask(api).json()["id"]
    api.user["sub"] = "someone else"
    assert ask(api).json()["id"] != first


def test_unstarted_questions_free_the_limit_without_being_opened(api, conn):
    for n in range(2):
        ask(api, f"Why now, part {n}?")
    conn.execute("update questions set created_at = now() - interval '13 minutes'")
    assert api.client.get(f"/api/clusters/{api.cluster}/questions").json()["remaining"] == 2
    conn.execute("update questions set status = 'queued', finished_at = null")
    assert ask(api).status_code == 202


def test_ask_handler(monkeypatch):
    monkeypatch.setattr(agent, "answer_question", lambda question_id: f"answered {question_id}")
    assert handlers.ask_handler({"questionId": "q"}, None) == {"status": "answered q"}


def test_the_key_comes_from_secrets_manager(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_SECRET_ARN", "arn")
    get_settings.cache_clear()
    client = SimpleNamespace(get_secret_value=lambda SecretId: {"SecretString": f" key-for-{SecretId}\n"})
    monkeypatch.setitem(sys.modules, "boto3", SimpleNamespace(client=lambda name: client))
    assert get_settings().anthropic_api_key() == "key-for-arn"
