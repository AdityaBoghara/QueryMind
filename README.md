# QueryMind

QueryMind is a Streamlit application for:

- asking natural-language questions about a SQL database
- asking grounded questions about course-book PDFs

## Setup

```bash
uv sync
source .venv/bin/activate
cp .env.example .env
```

Set `GROQ_API_KEY` in `.env` or enter it in the application sidebar.

## Run

```bash
streamlit run app.py
```

## Build the course-book index

Place PDFs in `data/books/`, then run:

```bash
querymind-build-index
```

## Tests

```bash
pytest
```
