"""Self-check for API logic that needs no Postgres/Chroma/LLM: storage and the
Chroma write are stubbed. Run: python tests/test_api.py
"""
import os
import tempfile
from contextlib import contextmanager
from unittest.mock import patch

from fastapi.testclient import TestClient

from querypilot_v2.api import main
from querypilot_v2.core import agent
from querypilot_v2.core.db import is_sqlite_db


def test_only_thumbs_up_on_a_successful_query_is_indexed():
    indexed = []
    rows = {
        1: {"db_name": "fintech.db", "question": "q1", "sql": "SELECT 1", "error": None},
        2: {"db_name": "fintech.db", "question": "q2", "sql": "SELEC", "error": "syntax error"},
    }
    main.storage.save_feedback = lambda *a: None
    main.storage.get_query = rows.get
    main.index_query = lambda *a, **kw: indexed.append((a, kw))

    main.feedback(main.FeedbackRequest(query_id=1, rating=-1))
    assert indexed == [], "thumbs-down must not index"
    main.feedback(main.FeedbackRequest(query_id=2, rating=1))
    assert indexed == [], "a query that errored must not index"
    main.feedback(main.FeedbackRequest(query_id=1, rating=1))
    assert indexed == [(("fintech.db", "q1", "SELECT 1"), {"doc_id": "query-1"})]


def test_upload_gate_accepts_only_intact_sqlite():
    good = open("data/fintech.db", "rb").read()
    corrupt = bytearray(good)
    corrupt[60000:62000] = b"\xff" * 2000  # garbage inside a b-tree page; header intact
    cases = {"good": (good, True), "empty": (b"", False), "text": (b"not a db\n" * 100, False),
             "corrupt": (bytes(corrupt), False)}
    with tempfile.TemporaryDirectory() as d:
        for name, (data, expected) in cases.items():
            path = os.path.join(d, name + ".db")
            with open(path, "wb") as f:
                f.write(data)
            assert is_sqlite_db(path) is expected, name


@contextmanager
def _model(*answers):
    """A model that writes `answers` one after the other, a few characters at a time."""
    remaining, saved = list(answers), []

    def stream(messages):
        text = remaining.pop(0)
        for i in range(0, len(text), 9):
            yield text[i:i + 9]

    schema = [{"table": "customers", "text": "customers(id)"}]
    with (patch.object(agent, "retrieve_schema", lambda *a, **kw: schema),
          patch.object(agent, "retrieve_similar_queries", lambda *a, **kw: []),
          patch.object(agent, "has_llm_backend", lambda: True),
          patch.object(agent, "chat_stream", stream),
          patch.object(agent, "chat", lambda messages: "One customer count."),
          patch.object(agent, "layer3_llm_self_check", lambda *a: None),
          patch.object(main.storage, "save_query", lambda *a: saved.append(a) or 7)):
        yield saved


def _ask_streaming(message):
    events = []
    with TestClient(main.app).websocket_connect("/query/stream") as ws:
        ws.send_text(message)
        while not events or events[-1]["event"] not in ("result", "error"):
            events.append(ws.receive_json())
    return events


GOOD = "```sql\nSELECT COUNT(*) AS n FROM customers\n```"
QUESTION = '{"question": "how many customers?"}'


def test_stream_shows_the_sql_then_the_rows_then_the_answer():
    with _model(GOOD) as saved:
        events = _ask_streaming(QUESTION)
    kinds = [e["event"] for e in events]
    assert kinds == ["retrieved_schemas"] + ["token"] * kinds.count("token") + ["rows", "result"]
    assert kinds.count("token") > 1
    assert "".join(e["text"] for e in events if e["event"] == "token") == GOOD
    rows, result = events[-2:]
    assert rows["sql"] == result["sql"] and rows["results"] == result["results"]
    assert (result["query_id"], result["explanation"]) == (7, "One customer count.")
    assert len(saved) == 1


def test_stream_and_query_give_the_same_answer():
    with _model(GOOD):
        streamed = _ask_streaming(QUESTION)[-1]
    with (_model(), patch.object(agent, "chat", lambda messages: GOOD),
          patch.object(agent, "_summarise", lambda *a: "One customer count.")):
        plain = main.query(main.QueryRequest(question="how many customers?"))
    for body in (streamed, plain):
        body.pop("latency_ms")
    assert streamed.pop("event") == "result"
    assert streamed == plain


def test_stream_retries_once_and_reports_a_second_failure():
    with _model("SELECT nope FROM customers", GOOD):
        kinds = [e["event"] for e in _ask_streaming(QUESTION)]
    assert kinds.index("retry") < kinds.index("rows") and kinds[-1] == "result"

    with _model("SELECT nope FROM customers", "DROP TABLE customers") as saved:
        events = _ask_streaming(QUESTION)
    assert events[-1]["event"] == "error" and "rows" not in [e["event"] for e in events]
    assert len(saved) == 1, "a failed question belongs in the history too"


def test_stream_rejects_a_bad_message_and_hides_unexpected_errors():
    for message in ("not json", "{}", "[]"):
        assert _ask_streaming(message) == [{"event": "error", "detail": 'send {"question": "..."}'}]
    with (_model(GOOD), patch.object(main, "ask", side_effect=RuntimeError("password=hunter2")),
          patch.object(main, "log")):
        assert _ask_streaming(QUESTION) == [{"event": "error", "detail": "query failed"}]


if __name__ == "__main__":
    test_only_thumbs_up_on_a_successful_query_is_indexed()
    test_upload_gate_accepts_only_intact_sqlite()
    test_stream_shows_the_sql_then_the_rows_then_the_answer()
    test_stream_and_query_give_the_same_answer()
    test_stream_retries_once_and_reports_a_second_failure()
    test_stream_rejects_a_bad_message_and_hides_unexpected_errors()
    print("all api checks passed")
