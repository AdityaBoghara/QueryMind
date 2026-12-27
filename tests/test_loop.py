"""answer() with a scripted model in place of Groq. Needs the local MySQL."""

import mysql.connector
import pytest
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage

from querymind.db import QueryError, execute
from querymind.harness import loop
from querymind.models import Message

COUNT_SHIPPERS = "SELECT COUNT(*) FROM Shippers"


class ScriptedModel(FakeMessagesListChatModel):
    seen: list  # the messages of every call

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, *args, **kwargs):
        self.seen.append(messages)
        return super()._generate(messages, *args, **kwargs)


def query(sql: str) -> AIMessage:
    return AIMessage(
        content="", tool_calls=[{"name": "sql_db_query", "args": {"query": sql}, "id": "call"}]
    )


@pytest.fixture(autouse=True)
def mysql_available():
    try:
        execute("SELECT 1", max_rows=1, timeout_s=5)
    except QueryError as error:
        pytest.skip(f"MySQL not ready: {error}")


def ask(monkeypatch, *replies, question="q", history=()):
    model = ScriptedModel(responses=list(replies), seen=[])
    monkeypatch.setattr(loop, "make_llm", lambda: model)
    return loop.answer(question, list(history)), model


def last_tool_output(model: ScriptedModel) -> str:
    return [m.content for m in model.seen[-1] if m.type == "tool"][-1]


def test_answer_carries_the_guarded_result(monkeypatch):
    reply, _ = ask(monkeypatch, query(COUNT_SHIPPERS), AIMessage(content="There are 3."))
    assert (reply.kind, reply.text) == ("answer", "There are 3.")
    assert (reply.result.sql, reply.result.rows) == (COUNT_SHIPPERS, [[3]])


def test_agent_cannot_write(monkeypatch):
    before = execute(COUNT_SHIPPERS, max_rows=1, timeout_s=5).rows
    reply, model = ask(monkeypatch, query("DELETE FROM Shippers"), AIMessage(content="I cannot."))
    assert "Only a single SELECT" in last_tool_output(model)
    assert (reply.kind, reply.result) == ("refuse", None)
    assert execute(COUNT_SHIPPERS, max_rows=1, timeout_s=5).rows == before


def test_model_is_told_when_it_sees_only_some_rows(monkeypatch):
    reply, model = ask(
        monkeypatch, query("SELECT * FROM `Order Details`"), AIMessage(content="Many.")
    )
    assert "Only 50 rows shown" in last_tool_output(model)
    assert (reply.result.row_count, reply.result.truncated) == (200, True)


def test_history_reaches_the_model(monkeypatch):
    history = [Message(role="user", content="Germany?"), Message(role="assistant", content="11")]
    reply, model = ask(
        monkeypatch, AIMessage(content="Which country?"), question="And?", history=history
    )
    assert [m.content for m in model.seen[0]][1:4] == ["Germany?", "11", "And?"]
    assert reply.kind == "clarify"


def test_database_outage_is_not_handed_to_the_model(monkeypatch):
    def down(*args, **kwargs):
        raise QueryError("unavailable", "The database is unavailable.")

    monkeypatch.setattr(loop, "execute", down)
    with pytest.raises(QueryError, match="unavailable"):
        ask(monkeypatch, query(COUNT_SHIPPERS), AIMessage(content="unused"))


def test_unreachable_database_is_reported_without_server_details(monkeypatch):
    monkeypatch.setenv("MYSQL_PORT", "1")
    loop._engine.cache_clear()
    with pytest.raises(QueryError) as error:
        ask(monkeypatch, AIMessage(content="unused"))
    loop._engine.cache_clear()
    assert error.value.kind == "unavailable"
    assert "127.0.0.1" not in str(error.value)


def test_reader_is_the_account_in_use():
    """The library reads table definitions through its own engine; that must not be an admin."""
    with loop._engine().connect() as connection:
        user = connection.exec_driver_sql("SELECT CURRENT_USER()").scalar()
    assert user.startswith("querymind_reader@")
    with pytest.raises(mysql.connector.Error, match="command denied"):
        loop._engine().raw_connection().cursor().execute("DELETE FROM Shippers WHERE 1 = 0")
