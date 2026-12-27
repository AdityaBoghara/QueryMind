# QueryMind

QueryMind is a Streamlit application for:

- asking natural-language questions about a SQL database
- asking grounded questions about course-book PDFs

## Setup

```bash
uv sync
source .venv/bin/activate
cp .env.example .env    # then choose the two MySQL passwords
docker compose up -d --wait
python scripts/setup_data.py
```

Set `GROQ_API_KEY` in `.env` or enter it in the application sidebar.

## Run

```bash
streamlit run app.py
```

## Run in Docker

The image holds no data, so mount `data/` when you run it. Run the setup step above
first to download the database, and enter your Groq key in the sidebar.

```bash
docker build -t querymind .
docker run -p 127.0.0.1:8501:8501 -v "$PWD/data:/app/data" querymind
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
