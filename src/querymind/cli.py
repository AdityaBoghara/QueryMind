"""Command-line entry points."""

from .rag.service import build_or_load_store, find_pdfs, make_embeddings


def build_index() -> None:
    pdfs = find_pdfs()
    if not pdfs:
        raise SystemExit("No PDF found in data/books.")

    print("Loading embedding model...")
    embeddings = make_embeddings()
    for pdf_path in pdfs:
        print(f"Building Chroma DB for: {pdf_path.name}")
        store = build_or_load_store(str(pdf_path), pdf_path.stat().st_mtime, embeddings)
        print(f"Done — {store._collection.count()} chunks indexed.")
