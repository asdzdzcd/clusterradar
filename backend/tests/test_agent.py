"""The agent, driven through the real SDK tool runner against a simulated Claude API. Nothing is billed."""

from __future__ import annotations

import json
from datetime import date
from decimal import Decimal

import anthropic
import httpx2
import psycopg
import pytest

from app import agent, demo, questions
from app.corpus import store_text
from app.tools import ClusterNotFound, ClusterTools, ToolInputError, _split

URL = "https://www.sec.gov/Archives/edgar/data/1/a-8k.htm"
USAGE = {"input_tokens": 1000, "output_tokens": 100, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}


def reply(content: list[dict], stop: str = "end_turn", model: str = "claude-opus-5-6") -> dict:
    return {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": model,
        "content": content,
        "stop_reason": stop,
        "stop_sequence": None,
        "usage": USAGE,
    }


def call(name: str, arguments: dict, call_id: str = "toolu_1") -> dict:
    return reply([{"type": "tool_use", "id": call_id, "name": name, "input": arguments}], "tool_use")


def cited(text: str, source: str, quote: str) -> dict:
    location = {
        "type": "search_result_location",
        "source": source,
        "title": "8-K filed 2026-05-01 | Item 2.02",
        "cited_text": quote,
        "search_result_index": 0,
        "start_block_index": 0,
        "end_block_index": 1,
    }
    return {"type": "text", "text": text, "citations": [location]}


class FakeClaude:
    """Returns the given replies in order (the last one repeats) and keeps every request body."""

    def __init__(self, *replies: dict | int | Exception) -> None:
        self.replies = replies
        self.requests: list[dict] = []
        self.betas: list[str] = []
        transport = httpx2.MockTransport(self._handle)
        self.client = anthropic.Anthropic(
            api_key="test", max_retries=0, http_client=anthropic.DefaultHttpxClient(transport=transport)
        )

    def _handle(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(json.loads(request.content))
        self.betas.append(request.headers.get("anthropic-beta", ""))
        answer = self.replies[min(len(self.requests), len(self.replies)) - 1]
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, int):
            error = {"type": "error", "error": {"type": "api_error", "message": "secret detail"}}
            return httpx2.Response(answer, json=error)
        return httpx2.Response(200, json=answer)

    def tool_result(self, request: int = -1) -> dict:
        return self.requests[request]["messages"][-1]["content"][0]


@pytest.fixture
def cluster(conn) -> dict:
    demo.seed(conn)
    row = conn.execute(
        """select c.id::text as id, c.company_id::text as company from clusters c
           join companies co on co.id = c.company_id where co.ticker = 'DEMOA'"""
    ).fetchone()
    store_text(
        conn,
        company_id=row["company"],
        accession_number="A-8k",
        form_type="8-K",
        filed_at=date(2026, 5, 1),
        source_url=URL,
        text="Item 2.02 Results of Operations\nRevenue fell 12 percent because a customer delayed its orders.",
    )
    return row


def queue(conn, cluster: dict, text: str = "What happened to revenue?") -> str:
    return questions.create(conn, "me", cluster["id"], text, 20).id


def answer(conn, cluster: dict, claude: FakeClaude) -> dict:
    question_id = queue(conn, cluster)
    agent.answer_question(question_id, claude.client)
    return questions.get(conn, "me", question_id)


def test_searches_then_answers_with_citations(conn, cluster):
    quote = "Revenue fell 12 percent because a customer delayed its orders."
    claude = FakeClaude(
        call("search_filings", {"query": "revenue", "form_types": ["8-K"], "date_from": "2026-01-01"}),
        reply([cited("Revenue fell 12 percent.", URL, quote), {"type": "text", "text": " The filing gives no more."}]),
    )
    result = answer(conn, cluster, claude)
    assert result["status"] == "answered" and result["error"] is None
    assert result["answer"] == [
        {"text": "Revenue fell 12 percent.", "citations": [1]},
        {"text": " The filing gives no more.", "citations": []},
    ]
    assert result["citations"] == [
        {"number": 1, "title": "8-K filed 2026-05-01 | Item 2.02", "url": URL, "quote": quote}
    ]
    assert [(step["tool"], step["results"], step["failed"]) for step in result["steps"]] == [
        ("search_filings", 1, False)
    ]
    assert result["steps"][0]["input"] == {"query": "revenue", "form_types": ["8-K"], "date_from": "2026-01-01"}
    sent = claude.tool_result()["content"]
    assert sent[0]["type"] == "search_result" and quote in sent[0]["content"][-1]["text"]
    assert result["costUsd"] == pytest.approx((2000 * 4 + 200 * 20) / 1_000_000)


def test_request_carries_the_cluster_facts_and_limits(conn, cluster):
    claude = FakeClaude(reply([{"type": "text", "text": "Hello."}]))
    answer(conn, cluster, claude)
    request = claude.requests[0]
    content = request["messages"][0]["content"]
    facts = " ".join(block["text"] for result in content[:-1] for block in result["content"])
    assert "Harbor Lane Robotics" in facts and "Dana Whitfield" in facts and "8-K filed 2026-05-01" in facts
    assert content[-1]["text"] == "Question: What happened to revenue?"
    assert request["max_tokens"] == agent.MAX_TOKENS and request["fallbacks"] == "default"
    assert "thread" not in request and agent.FALLBACK_BETA in claude.betas[0]
    assert {tool["name"] for tool in request["tools"]} == {"search_filings", "read_section", "get_insider_history"}


def test_a_bad_tool_input_goes_back_to_claude(conn, cluster):
    claude = FakeClaude(
        call("get_insider_history", {"insider_name": "Nobody"}), reply([{"type": "text", "text": "No such insider."}])
    )
    result = answer(conn, cluster, claude)
    sent = claude.tool_result()
    assert sent["is_error"] and "Dana Whitfield" in json.dumps(sent["content"])
    assert result["status"] == "answered" and result["steps"][0]["failed"]


def test_a_broken_tool_hides_its_details_from_claude(conn, cluster, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("password in here")

    monkeypatch.setattr(ClusterTools, "search_filings", broken)
    claude = FakeClaude(call("search_filings", {"query": "x"}), reply([{"type": "text", "text": "I could not look."}]))
    result = answer(conn, cluster, claude)
    assert claude.tool_result()["is_error"] and "password" not in json.dumps(claude.requests)
    assert result["status"] == "answered"
    assert "password" in conn.execute("select error from question_steps").fetchone()["error"]


def test_an_empty_search_is_reported_as_text(conn, cluster):
    claude = FakeClaude(call("search_filings", {"query": "zeppelin"}), reply([{"type": "text", "text": "Not found."}]))
    answer(conn, cluster, claude)
    assert "No results found." in json.dumps(claude.tool_result()["content"])


def test_stops_at_the_turn_limit_and_still_stores_the_cost(conn, cluster):
    claude = FakeClaude(call("search_filings", {"query": "revenue"}))
    result = answer(conn, cluster, claude)
    assert len(claude.requests) == agent.MAX_TURNS
    assert result["status"] == "failed" and "too many steps" in result["error"] and result["answer"] is None
    assert result["costUsd"] > 0


def test_stops_when_time_runs_out(conn, cluster, monkeypatch):
    monkeypatch.setattr(agent, "MAX_SECONDS", 0)
    claude = FakeClaude(call("search_filings", {"query": "revenue"}))
    result = answer(conn, cluster, claude)
    assert len(claude.requests) == 1 and "too long" in result["error"]
    assert [step["failed"] for step in result["steps"]] == [True]  # the tool is not run either


def test_slow_queries_are_stopped(db_url, monkeypatch):
    monkeypatch.setattr(agent, "TOOL_QUERY_SECONDS", 1)
    with psycopg.connect(db_url, autocommit=True) as reader:
        agent._limit_reader(reader)
        with pytest.raises(psycopg.errors.QueryCanceled):
            reader.execute("select pg_sleep(5)")


def test_a_transaction_of_the_reader_sees_one_state(conn, cluster, db_url):
    with psycopg.connect(db_url, autocommit=True) as reader:
        agent._limit_reader(reader)
        count = "select count(*) from transactions"
        with reader.transaction():
            before = reader.execute(count).fetchone()
            conn.execute("delete from transactions")
            assert reader.execute(count).fetchone() == before
        assert reader.execute(count).fetchone() == (0,)


def test_a_lost_request_is_not_repeated_and_its_cost_is_unknown(conn, cluster):
    claude = FakeClaude(call("search_filings", {"query": "revenue"}), httpx2.ReadTimeout("slow"))
    result = answer(conn, cluster, claude)
    assert len(claude.requests) == 2 and "took too long to reply" in result["error"]
    assert result["costUsd"] is None
    assert conn.execute("select input_tokens as n from questions").fetchone()["n"] == 1000


def test_usage_is_saved_after_every_reply(conn, cluster, monkeypatch):
    saved = []
    search = ClusterTools.search_filings

    def spy(self, **kwargs):
        saved.append(conn.execute("select cost_usd as cost from questions").fetchone()["cost"])
        return search(self, **kwargs)

    monkeypatch.setattr(ClusterTools, "search_filings", spy)
    claude = FakeClaude(call("search_filings", {"query": "revenue"}), reply([{"type": "text", "text": "Hi."}]))
    result = answer(conn, cluster, claude)
    assert saved == [Decimal("0.006000")] and result["costUsd"] == pytest.approx(0.012)


def test_the_real_client_never_retries(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    agent._client.cache_clear()
    client = agent._client()
    agent._client.cache_clear()
    assert client.max_retries == 0 and agent.MAX_SECONDS + agent.REQUEST_SECONDS < 600 - 60


@pytest.mark.parametrize(
    ("stop", "message"), [("refusal", "declined"), ("max_tokens", "too long to finish"), ("stop_sequence", "stopped")]
)
def test_unfinished_answers_are_not_shown(conn, cluster, stop, message):
    result = answer(conn, cluster, FakeClaude(reply([{"type": "text", "text": "Half an ans"}], stop)))
    assert result["status"] == "failed" and message in result["error"] and result["answer"] is None


@pytest.mark.parametrize(
    ("code", "message"), [(429, "busy"), (529, "busy"), (500, "Something went wrong"), (401, "Something went")]
)
def test_api_errors_are_explained_without_details(conn, cluster, code, message):
    result = answer(conn, cluster, FakeClaude(code))
    assert result["status"] == "failed" and message in result["error"] and "secret" not in result["error"]


def test_an_empty_answer_fails(conn, cluster):
    assert answer(conn, cluster, FakeClaude(reply([])))["status"] == "failed"


def test_cost_is_unknown_when_a_fallback_model_answered(conn, cluster):
    result = answer(conn, cluster, FakeClaude(reply([{"type": "text", "text": "Hi."}], model="claude-opus-5")))
    assert result["status"] == "answered" and result["costUsd"] is None


def test_only_sec_links_become_urls(conn, cluster):
    claude = FakeClaude(reply([cited("A", "javascript:alert(1)", "q"), cited("B", "clusterradar:database", "q")]))
    assert [citation["url"] for citation in answer(conn, cluster, claude)["citations"]] == [None, None]


def test_a_repeated_event_is_not_billed_twice(conn, cluster):
    claude = FakeClaude(reply([{"type": "text", "text": "Hi."}]))
    question_id = queue(conn, cluster)
    assert agent.answer_question(question_id, claude.client) == "answered"
    assert agent.answer_question(question_id, claude.client) == "skipped"
    assert len(claude.requests) == 1


def test_a_deleted_cluster_fails_without_calling_claude(conn, cluster):
    claude = FakeClaude(reply([]))
    question_id = queue(conn, cluster)
    demo.clear(conn)
    assert agent.answer_question(question_id, claude.client) == "failed"
    assert claude.requests == [] and questions.used_today(conn, "me") == 1


def test_tools_run_in_a_read_only_session(conn, cluster, monkeypatch):
    def write(self, **kwargs):
        self._connection.execute("delete from companies")

    monkeypatch.setattr(ClusterTools, "search_filings", write)
    claude = FakeClaude(call("search_filings", {"query": "x"}), reply([{"type": "text", "text": "Hi."}]))
    answer(conn, cluster, claude)
    assert "read-only transaction" in conn.execute("select error from question_steps").fetchone()["error"]
    assert conn.execute("select count(*) as n from companies").fetchone()["n"] > 0


def test_cache_tokens_are_priced():
    usage = agent.Usage("claude-opus-5-6", 1_000_000, 1_000_000, 1_000_000, 1_000_000)
    assert usage.cost == Decimal("29.20")
    assert agent.Usage("another-model", 1).cost is None


# --- tools ---------------------------------------------------------------------------------------


def test_history_covers_trades_outside_the_cluster(conn, cluster):
    results = ClusterTools(conn, cluster["id"]).get_insider_history("priya raman")
    summary = " ".join(block["text"] for block in results[0]["content"])
    assert "Code P (acquired): 1 trades, 5,000 shares, $94,750.00" in summary
    assert "Code S (disposed): 1 trades, 2,000 shares" in summary and "not the insider's full history" in summary
    assert len(results) == 3


def test_history_says_when_trades_are_not_listed(conn, cluster, monkeypatch):
    monkeypatch.setattr("app.tools.MAX_HISTORY", 1)
    results = ClusterTools(conn, cluster["id"]).get_insider_history("Priya Raman")
    assert "Only the newest 1 of these 2 trades are listed" in json.dumps(results[0]) and len(results) == 2


def test_history_says_when_a_value_is_missing(conn, cluster):
    conn.execute("update transactions set value = null, price = null where transaction_code = 'S'")
    results = ClusterTools(conn, cluster["id"]).get_insider_history("Priya Raman")
    assert "leaves out 1 trades with no reported value" in json.dumps(results[0])


def test_read_section_returns_only_that_section(conn, cluster):
    tools = ClusterTools(conn, cluster["id"])
    section = conn.execute("select section from chunks").fetchone()["section"]
    (result,) = tools.read_section(URL, section.upper())
    assert "Revenue fell" in result["content"][-1]["text"] and result["source"] == URL
    with pytest.raises(ToolInputError, match="Item 2.02"):
        tools.read_section(URL, "Item 9")


def test_tools_cannot_reach_another_company(conn, cluster):
    other = conn.execute(
        """select c.id::text as id from clusters c join companies co on co.id = c.company_id
           where co.ticker = 'DEMOB'"""
    ).fetchone()["id"]
    tools = ClusterTools(conn, other)
    assert tools.search_filings("revenue") == []
    with pytest.raises(ToolInputError, match="Unknown source"):
        tools.read_section(URL, "Item 2.02")


def test_long_sections_are_cut_and_say_so(conn, cluster):
    store_text(
        conn,
        company_id=cluster["company"],
        accession_number="long",
        form_type="10-K",
        filed_at=date(2026, 5, 2),
        source_url=f"{URL}?long",
        text="Item 1. Business\n" + "We sell many anvils. " * 2000,
    )
    (result,) = ClusterTools(conn, cluster["id"]).read_section(f"{URL}?long", "Item 1. Business")
    texts = [block["text"] for block in result["content"]]
    assert "cut the section here" in texts[-1] and sum(map(len, texts)) < 21_000


def test_split_keeps_all_text_in_short_blocks():
    text = "First line.\n\n" + "A sentence that is here. " * 60 + "\n" + "x" * 1200
    blocks = _split(text)
    assert max(map(len, blocks)) <= 500 and all(blocks)
    assert "".join("".join(blocks).split()) == "".join(text.split())


def test_unknown_cluster(conn):
    with pytest.raises(ClusterNotFound):
        ClusterTools(conn, "00000000-0000-0000-0000-000000000000")


def test_the_reader_session_blocks_writes(db_url):
    from app.db import connect

    with connect(db_url, autocommit=True) as reader:
        agent._limit_reader(reader)
        with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
            reader.execute("delete from companies")
