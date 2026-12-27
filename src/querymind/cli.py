"""Command-line entry points."""

from querymind.textbook.rag import get_store


def build_index() -> None:
    print("Indexing the textbook (slow the first time)...")
    print(f"Done: {get_store()._collection.count()} chunks indexed.")
