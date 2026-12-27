"""Internal testing UI. Run with: uv run streamlit run ui/app.py

It calls answer() and explain_concepts() directly and keeps the chat in this browser session.
"""

import groq
import pandas as pd
import streamlit as st

from querymind.db import QueryError
from querymind.harness.loop import answer
from querymind.models import Answer, Citation, Message, QueryResult
from querymind.textbook.rag import explain_concepts

DATABASE = "Ask the database"
TEXTBOOK = "Ask the textbook"
EXAMPLES = {
    DATABASE: ["How many customers are in Germany?", "Top 5 products by total revenue."],
    TEXTBOOK: ["What is third normal form?", "Summarize chapter 3"],
}


def say(text: str) -> None:
    st.markdown(text.replace("$", "\\$"))  # otherwise two prices render as a maths formula


def show_table(result: QueryResult) -> None:
    names = result.columns  # a join can return the same name twice, which st.dataframe rejects
    columns = [n if names.count(n) == 1 else f"{n} ({i})" for i, n in enumerate(names, 1)]
    st.dataframe(pd.DataFrame(result.rows, columns=columns))
    if result.truncated:
        st.caption(f"Only the first {result.row_count} rows are shown.")


def show_answer(reply: Answer) -> None:
    say(reply.text)
    if reply.result:
        with st.expander("SQL"):
            st.code(reply.result.sql, language="sql")
        show_table(reply.result)
    st.caption(f"kind: {reply.kind}")


def show_citations(citations: list[Citation]) -> None:
    if citations:
        with st.expander("Passages from the book"):
            for c in citations:
                say(f"**p. {c.page}**, {c.section}: {c.snippet}")


def history_from(chat: list[tuple[str, Answer]]) -> list[Message]:
    history = []
    for asked, reply in chat:
        # The SQL goes along so follow-ups like "and in France?" can reuse it.
        sql = f"\nSQL: {reply.result.sql}" if reply.result else ""
        history.append(Message(role="user", content=asked))
        history.append(Message(role="assistant", content=reply.text + sql))
    return history


def show(reply: Answer | tuple[str, list[Citation]]) -> None:
    if isinstance(reply, Answer):
        show_answer(reply)
    else:
        text, citations = reply
        say(text)
        show_citations(citations)


st.set_page_config(page_title="QueryMind (testing)")
st.title("QueryMind")

mode = st.sidebar.radio("Mode", [DATABASE, TEXTBOOK])
st.sidebar.markdown("**Try:**\n" + "\n".join(f"- {example}" for example in EXAMPLES[mode]))

chats = st.session_state.setdefault("chats", {DATABASE: [], TEXTBOOK: []})
if st.sidebar.button("Clear chat"):
    chats[mode] = []

for question, reply in chats[mode]:
    st.chat_message("user").markdown(question)
    with st.chat_message("assistant"):
        show(reply)

if question := st.chat_input(mode):
    st.chat_message("user").markdown(question)
    with st.chat_message("assistant"):
        try:
            with st.spinner("Working..."):
                if mode == DATABASE:
                    reply = answer(question, history_from(chats[mode]))
                else:
                    reply = explain_concepts("", question)
        except (QueryError, RuntimeError, FileNotFoundError, groq.APIError) as error:
            st.error(str(error))
        else:
            chats[mode].append((question, reply))
            show(reply)
