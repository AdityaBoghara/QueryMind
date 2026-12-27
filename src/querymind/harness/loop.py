"""answer(): the one entry point for database questions.

Phase 1 stub: it wraps the prototype's LangChain agent. Phase 3 replaces the agent with our
own loop and adds validation, retries and explicit clarify/refuse actions.
"""

from functools import lru_cache

from langchain_community.agent_toolkits.sql.base import create_sql_agent
from langchain_community.agent_toolkits.sql.prompt import SQL_FUNCTIONS_SUFFIX
from langchain_community.agent_toolkits.sql.toolkit import SQLDatabaseToolkit
from langchain_community.utilities import SQLDatabase
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.prompts import (
    ChatPromptTemplate,
    HumanMessagePromptTemplate,
    MessagesPlaceholder,
)
from sqlalchemy import URL, Engine, create_engine
from sqlalchemy.exc import SQLAlchemyError

from querymind.config import Settings
from querymind.db import QueryError, execute
from querymind.harness.prompts import agent_prefix
from querymind.llm import make_llm
from querymind.models import Answer, Message, QueryResult

ROWS_SHOWN_TO_MODEL = 50  # the Answer keeps every row up to max_rows; this only saves tokens
HISTORY_MESSAGES = 10


class GuardedDatabase(SQLDatabase):
    """The agent's database. Every SQL string it is given goes through db.execute()."""

    def __init__(self, engine: Engine, settings: Settings):
        super().__init__(engine, view_support=False)  # base tables only
        self.settings = settings
        self.last_result: QueryResult | None = None

    # SQLDatabase.run() and run_no_throw() both end here. The library's version would send the
    # SQL straight to MySQL.
    def _execute(self, command, fetch="all", **_):
        result = execute(
            command, max_rows=self.settings.max_rows, timeout_s=self.settings.query_timeout_s
        )
        self.last_result = result
        rows = result.rows[:ROWS_SHOWN_TO_MODEL]
        return [dict(zip(result.columns, row, strict=True)) for row in rows]

    def run_no_throw(self, command, *args, **kwargs):
        """What the agent's query tool calls: errors come back as text it can react to."""
        try:
            shown = self.run(command)
        except QueryError as error:
            if error.kind == "unavailable":
                raise  # a new query cannot fix this
            return f"Error: {error}"
        result = self.last_result
        if result.truncated or result.row_count > ROWS_SHOWN_TO_MODEL:
            shown += f"\n(Only {min(result.row_count, ROWS_SHOWN_TO_MODEL)} rows shown of more.)"
        return shown


@lru_cache(maxsize=1)
def _engine() -> Engine:
    """Used by the library to read table definitions and sample rows, as the SELECT-only user."""
    settings = Settings()
    url = URL.create(
        "mysql+mysqlconnector",
        username=settings.mysql_user,
        password=settings.mysql_password,
        host=settings.mysql_host,
        port=settings.mysql_port,
        database=settings.mysql_database,
    )
    return create_engine(url, pool_pre_ping=True)


def answer(question: str, history: list[Message]) -> Answer:
    llm = make_llm()
    try:  # one per call, because it holds this call's result; it reads the table list at once
        database = GuardedDatabase(_engine(), Settings())
    except SQLAlchemyError as error:
        raise QueryError("unavailable", "The database is unavailable.") from error
    prompt = ChatPromptTemplate.from_messages(
        [
            SystemMessage(content=agent_prefix(sorted(database.get_usable_table_names()))),
            MessagesPlaceholder("chat_history", optional=True),
            HumanMessagePromptTemplate.from_template("{input}"),
            AIMessage(content=SQL_FUNCTIONS_SUFFIX),
            MessagesPlaceholder("agent_scratchpad"),
        ]
    )
    agent = create_sql_agent(
        llm=llm,
        toolkit=SQLDatabaseToolkit(db=database, llm=llm),
        agent_type="tool-calling",
        prompt=prompt,
        max_iterations=15,
        verbose=False,  # it would print questions and SQL, which logs must never contain
        agent_executor_kwargs={"handle_parsing_errors": True},
    )
    roles = {"user": HumanMessage, "assistant": AIMessage}
    text = agent.invoke(
        {
            "input": question,
            "chat_history": [roles[m.role](content=m.content) for m in history[-HISTORY_MESSAGES:]],
        }
    )["output"]

    result = database.last_result
    # shortcut: the old agent only returns text, so the kind is guessed from it. Phase 3's
    # structured output states it. The Phase 2 baseline is measured with this guess.
    if result is not None:
        kind = "answer"
    else:
        kind = "clarify" if text.rstrip().endswith("?") else "refuse"
    return Answer(
        text=text,
        kind=kind,
        result=result,
        validation=None,  # Phase 3
        explanation=None,  # Phase 5
        citations=[],
        retries=0,
        trace_id=None,
    )
