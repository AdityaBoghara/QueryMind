# QueryMind

A course-grounded SQL tutor for database students. It answers questions about the class
database (Northwind, in MySQL) and explains concepts from an open textbook, with page numbers.

It is being rebuilt from a prototype into a measured system. See the progress log below.

## Setup

You need [uv](https://docs.astral.sh/uv/), Docker and a [Groq](https://console.groq.com) API key.

```bash
uv sync
cp .env.example .env    # then set GROQ_API_KEY and choose the two MySQL passwords
docker compose up -d --wait
uv run python scripts/setup_data.py    # downloads the data and the textbook, loads MySQL
uv run querymind-build-index           # indexes the textbook
```

## Run

```bash
uv run streamlit run ui/app.py
```

This is an internal testing screen, not for public deployment.

## Tests

```bash
uv run pytest
uv run ruff check src tests ui scripts
```

Database tests skip themselves if MySQL is not set up. No test calls Groq.

## Run in Docker

The image holds no data or secrets. With MySQL running and the setup step done
(Docker Desktop on macOS or Windows):

```bash
docker build -t querymind .
docker run -p 127.0.0.1:8501:8501 -v "$PWD/data:/app/data" --env-file .env \
  -e MYSQL_HOST=host.docker.internal -e MYSQL_ADMIN_PASSWORD= querymind
```

## How it fits together

| Path | What it does |
| --- | --- |
| `src/querymind/harness/loop.py` | `answer()`: question in, SQL result and reply out |
| `src/querymind/harness/prompts.py` | The SQL agent's prompts |
| `src/querymind/db.py` | The only path for model SQL: read-only, one `SELECT`, row cap, timeout |
| `src/querymind/textbook/rag.py` | `explain_concepts()`: answers from the textbook, with pages |
| `src/querymind/models.py` | The shared data shapes |
| `ui/app.py` | Streamlit testing screen |
| `scripts/setup_data.py` | Data download and MySQL load |

## Textbook

[Database Design, 2nd Edition](https://opentextbc.ca/dbdesign01/) by Adrienne Watt and Nelson
Eng, BCcampus, licensed [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). The setup
script downloads it from the [BC public repository](https://dc.arcabc.ca); it is not stored in
this repo.

## Progress log

- **2026-12-26, Phase 1 done:** guarded executor, contracts, MySQL setup, `answer()` wrapping
  the old agent, textbook port to an openly licensed book, testing screen. SQLite mode removed.
- **Next, Phase 2:** 50 to 70 eval questions with gold SQL, the eval runner and a baseline.
- **Open:** the free Groq tier allows 8,000 tokens a minute, only one or two database
  questions; this will slow eval runs.
