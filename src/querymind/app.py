import ast
import sqlite3

import pandas as pd
import streamlit as st
from langchain_community.agent_toolkits.sql.base import create_sql_agent
from langchain_community.agent_toolkits.sql.toolkit import SQLDatabaseToolkit
from langchain_community.callbacks.streamlit import StreamlitCallbackHandler
from langchain_community.utilities import SQLDatabase
from langchain_groq import ChatGroq
from sqlalchemy import create_engine
from sqlalchemy.exc import SQLAlchemyError

from querymind.config import Settings
from querymind.rag.service import render_book_qa

st.set_page_config(page_title="LangChain: SQL DB + Course Book", page_icon="🦜")
st.title("🦜 LangChain: SQL DB + Course Book Assistant")

LOCALDB = "USE_LOCALDB"
MYSQL = "USE_MYSQL"

settings = Settings.from_env()
REACT_MODEL = settings.groq_model

# ---- Mode selection + shared LLM setup (used by both modes) ----
app_mode = st.sidebar.radio(
    label="What do you want to do?",
    options=["Chat with SQL DB", "Ask the Course Book"],
)

st.sidebar.subheader("LLM settings")
st.sidebar.success(f"Using model: {REACT_MODEL}")

api_key = st.sidebar.text_input(label="Groq API Key", type="password")
groq_api_key = settings.groq_api_key or api_key

if not groq_api_key:
    st.info("Please add the groq api key")
    st.stop()

## LLM model
llm = ChatGroq(
    groq_api_key=groq_api_key,
    model_name=REACT_MODEL,
    temperature=0,
    streaming=True,
)

# ---- Course Book Q&A mode: hand off to the RAG module, then stop ----
if app_mode == "Ask the Course Book":
    render_book_qa(llm)
    st.stop()

# ================== SQL DB mode (everything below) ==================
st.sidebar.markdown("---")
radio_opt = ["Use SQLite 3 Database - northwind.db", "Connect to you MySQL Database"]

selected_opt = st.sidebar.radio(label="Choose the DB which you want to chat", options=radio_opt)

if radio_opt.index(selected_opt) == 1:
    db_uri = MYSQL
    mysql_host = st.sidebar.text_input("Provide MySQL Host")
    mysql_user = st.sidebar.text_input("MYSQL User")
    mysql_password = st.sidebar.text_input("MYSQL password", type="password")
    mysql_db = st.sidebar.text_input("MySQL database")
else:
    db_uri = LOCALDB

if not db_uri:
    st.info("Please enter the database information and uri")


@st.cache_resource(ttl="2h")
def configure_db(db_uri, mysql_host=None, mysql_user=None, mysql_password=None, mysql_db=None):
    if db_uri == LOCALDB:
        dbfilepath = settings.northwind_database.absolute()

        def creator():
            return sqlite3.connect(f"file:{dbfilepath}?mode=ro", uri=True)

        return SQLDatabase(create_engine("sqlite:///", creator=creator))

    elif db_uri == MYSQL:
        if not (mysql_host and mysql_user and mysql_password and mysql_db):
            st.error("Please provide all MySQL connection details.")
            st.stop()
        return SQLDatabase(
            create_engine(
                f"mysql+mysqlconnector://{mysql_user}:{mysql_password}@{mysql_host}/{mysql_db}"
            )
        )


if db_uri == MYSQL:
    db = configure_db(db_uri, mysql_host, mysql_user, mysql_password, mysql_db)
else:
    db = configure_db(db_uri)

available_tables = db.get_usable_table_names()


## toolkit
toolkit = SQLDatabaseToolkit(db=db, llm=llm)

SCHEMA_HINT = """
Key tables and columns (Northwind, SQLite):
- Customers(CustomerID, CompanyName, ContactName, City, Region, Country)
- Orders(OrderID, CustomerID, EmployeeID, OrderDate, ShipVia, Freight, ShipCountry)
- "Order Details"(OrderID, ProductID, UnitPrice, Quantity, Discount)
- Products(ProductID, ProductName, SupplierID, CategoryID, UnitPrice, UnitsInStock, Discontinued)
- Categories(CategoryID, CategoryName)
- Employees(EmployeeID, LastName, FirstName, Title, ReportsTo)
- Suppliers(SupplierID, CompanyName, Country)
- Shippers(ShipperID, CompanyName)
Note: the table "Order Details" has a space, so ALWAYS quote it as "Order Details".
Line-item revenue = UnitPrice * Quantity * (1 - Discount).
"""

FEW_SHOT = """
Examples of correct SQL:
Q: How many customers are in Germany?
A: SELECT COUNT(*) FROM Customers WHERE Country = 'Germany';

Q: Top 5 products by total revenue.
A: SELECT p.ProductName, SUM(od.UnitPrice * od.Quantity * (1 - od.Discount)) AS Revenue
   FROM "Order Details" od JOIN Products p ON od.ProductID = p.ProductID
   GROUP BY p.ProductName ORDER BY Revenue DESC LIMIT 5;

Q: Which category has the most products?
A: SELECT c.CategoryName, COUNT(*) AS ProductCount
   FROM Products p JOIN Categories c ON p.CategoryID = c.CategoryID
   GROUP BY c.CategoryName ORDER BY ProductCount DESC LIMIT 1;
"""

agent = create_sql_agent(
    llm=llm,
    toolkit=toolkit,
    verbose=True,
    agent_type="tool-calling",
    max_iterations=15,
    agent_executor_kwargs={
        "return_intermediate_steps": True,
        "handle_parsing_errors": True,
    },
    prefix=(
        "You are a precise SQL assistant for the Northwind SQLite database. "
        "Translate the user's request into a single correct SQLite query, then execute it and answer in plain English. "
        f"Use these exact table names: {', '.join(available_tables)}. "
        + SCHEMA_HINT
        + "Before running any query with sql_db_query, FIRST validate it with sql_db_query_checker. "
        "If unsure about a table's columns, call sql_db_schema on that table before writing the query. "
        "Never invent column names. Add LIMIT 20 to queries that could return many rows unless the user asks for a count or an exact number. "
        "Do not repeat an identical tool call. If the request is genuinely ambiguous, ask one short clarifying question instead of guessing. "
        + FEW_SHOT
    ),
)


def extract_generated_sql(intermediate_steps):
    for action, _observation in reversed(intermediate_steps or []):
        if getattr(action, "tool", "") == "sql_db_query":
            tool_input = getattr(action, "tool_input", None)
            # tool-calling agents pass a dict like {"query": "SELECT ..."}
            if isinstance(tool_input, dict):
                return tool_input.get("query") or tool_input.get("__arg1")
            return tool_input
    return None


def extract_sql_rows(intermediate_steps):
    for action, observation in reversed(intermediate_steps or []):
        if getattr(action, "tool", "") == "sql_db_query":
            return observation
    return None


def render_table(generated_sql, raw_rows):
    """Show results as a table with real column names.

    Preferred path: re-run the generated SQL through pandas so column names
    are preserved. Fallback: display the raw tuple rows (headers will be 0,1,2...).
    """
    # Preferred: re-run the SQL to recover column names.
    if generated_sql:
        try:
            df = pd.read_sql_query(generated_sql, db._engine)
            if not df.empty:
                st.dataframe(df, use_container_width=True)
                return True
        except (SQLAlchemyError, ValueError, TypeError):  # ValueError: duplicate column names
            pass  # fall back to raw rows below

    # Fallback: parse the tuple string the agent returned.
    if raw_rows is None:
        return False
    parsed_rows = raw_rows
    if isinstance(raw_rows, str):
        try:
            parsed_rows = ast.literal_eval(raw_rows)
        except (ValueError, SyntaxError):
            return False
    if (
        isinstance(parsed_rows, list)
        and parsed_rows
        and all(isinstance(row, (tuple, dict)) for row in parsed_rows)
    ):
        st.table(parsed_rows)
        return True

    return False


if "messages" not in st.session_state or st.sidebar.button("Clear message history"):
    st.session_state["messages"] = [{"role": "assistant", "content": "How can I help you?"}]

for msg in st.session_state.messages:
    st.chat_message(msg["role"]).write(msg["content"])

user_query = st.chat_input(placeholder="Ask anything from the database")

st.sidebar.markdown("### Example prompts")
st.sidebar.write("- Show all customers in Germany")
st.sidebar.write("- Top 5 products by total revenue")
st.sidebar.write("- Which category has the most products?")
st.sidebar.write("- List customers from London")
st.sidebar.markdown("### Northwind tables")
st.sidebar.write(", ".join(available_tables))

if user_query:
    st.session_state.messages.append({"role": "user", "content": user_query})
    st.chat_message("user").write(user_query)

    with st.chat_message("assistant"):
        streamlit_callback = StreamlitCallbackHandler(st.container())
        result = agent.invoke(
            {"input": user_query},
            config={"callbacks": [streamlit_callback]},
        )
        response = result["output"] if isinstance(result, dict) else result
        st.session_state.messages.append({"role": "assistant", "content": response})
        st.write(response)

        generated_sql = (
            extract_generated_sql(result.get("intermediate_steps"))
            if isinstance(result, dict)
            else None
        )
        if generated_sql:
            with st.expander("Generated SQL", expanded=False):
                st.code(generated_sql, language="sql")

        table_rows = (
            extract_sql_rows(result.get("intermediate_steps")) if isinstance(result, dict) else None
        )
        if not render_table(generated_sql, table_rows):
            st.caption("No tabular SQL rows were returned for this prompt.")
