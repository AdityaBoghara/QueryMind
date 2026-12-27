# CLAUDE.md

QueryMind is a course-grounded text-to-SQL tutor for database students. The repo is being
rebuilt from a prototype into a measured, production-grade system. The plan is in `plan.md`
(phases and gates) and in the day-by-day and work-split PDFs in the repo root.

## Work split: the most important rule

The owner writes the **core**. Claude builds **boilerplate only**. This starts from the phase 2.

- **Core (do not write; only explain concepts or review code the owner wrote):**
  prompts (`harness/prompts.py`), the harness loop (`harness/loop.py` → `answer()`),
  validators (`harness/validators.py`), tutoring policy, schema/example retrieval
  (`retrieval/`), textbook RAG (`textbook/rag.py` → `explain_concepts()`), the agent
  (`agent/`), and all eval sets, metrics and runners (`evals/*.jsonl`, `run_eval.py`).
  Test: "Would an interviewer ask why it was built this way?" If yes, it's core.
- **Boilerplate (Claude builds, one piece per request):** scaffold, `config.py`
  (pydantic-settings), `scripts/setup_data.py`, `models.py`, `db.py`, test fixtures,
  Streamlit testing UI, eval plumbing (result storage, report generator, run comparison),
  FastAPI, Langfuse wiring, Docker/compose, CI, deployment, README shell, Next.js `web/`.
- **Owner stays closely involved:** `db.py` is a security boundary, so keep it small and
  explainable line by line. For the CI eval gate, the owner picks the threshold and the
  question subset. For the frontend, the owner makes the product decisions (what cards,
  badges and citations show).
- If a request would cross into core, stop and say so. Don't fill core logic with placeholder
  code beyond a stub signature.

## Contracts (follow exactly; change only when the owner says so)

```python
# models.py: QueryResult(sql, columns, rows, row_count, truncated)
#            ValidationReport(passed, checks: dict[str, bool], error)
#            Answer(text, kind: "answer"|"clarify"|"refuse", result, validation,
#                   explanation, citations: list[Citation], retries, trace_id)
def execute(sql: str, *, max_rows: int, timeout_s: float) -> QueryResult: ...       # db.py
def answer(question: str, history: list[Message]) -> Answer: ...                    # harness/loop.py
def explain_concepts(sql: str, question: str) -> tuple[str, list[Citation]]: ...    # textbook/rag.py
```

API, Streamlit and the eval runner all call the same `answer()`. The policy layer runs
after it, so evals always score the internal validated SQL. Endpoints: `POST /ask`,
`POST /explain`, `POST /feedback`, `GET /health`.

## Non-negotiables

- Model SQL runs only through `db.execute()`: read-only, a single `SELECT`, a row cap and a
  timeout. The database is MySQL (the course uses it): connect as a `SELECT`-only user, use a
  read-only transaction and `max_execution_time`. There is never a second, unguarded path.
- Never commit the textbook PDF, databases, the vector store, `.env` or anything generated.
  Data comes from `scripts/setup_data.py`.
- Never copy eval questions into prompts or the example library.
- Privacy: no student accounts. Logs keep anonymous operational metadata only, never question
  text, SQL or answers. Langfuse is for dev/eval runs only.

## Commands

- Install: `uv sync` (the lockfile is `uv.lock`)
- Data: `docker compose up -d --wait`, then `uv run python scripts/setup_data.py`
- Run the testing UI: `uv run streamlit run ui/app.py`
- Build the textbook index: `uv run querymind-build-index`
- Tests: `uv run pytest` · Lint: `uv run ruff check src tests ui scripts`

## Current state (Phase 1 done, 2026-12-26)

- `db.py`, `models.py`, `config.py` and MySQL setup are in place. SQLite mode is gone; the
  SQLite file is only the source `scripts/setup_data.py` loads MySQL from.
- `harness/loop.py`: `answer()` is a stub that wraps the LangChain `create_sql_agent`.
  `GuardedDatabase` sends the agent's SQL through `db.execute()`. `kind` is guessed from the
  reply until Phase 3.
- `harness/prompts.py`: the prototype's prompts, changed only for MySQL.
- `textbook/rag.py`: `explain_concepts()` over Watt and Eng, "Database Design, 2nd Edition"
  (CC BY 4.0). Bump `INDEX_VERSION` when chunking or embedding changes.
- The model is `openai/gpt-oss-120b` (Groq retired Llama 3.3 70B on 2026-08-16).
