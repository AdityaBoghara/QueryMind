"""Textbook Q&A: find passages in the course book and answer only from them.

The book is "Database Design, 2nd Edition" by Adrienne Watt and Nelson Eng (CC BY 4.0),
downloaded by scripts/setup_data.py. Every passage carries its printed page number, which the
model sees and cites.
"""

import json
import logging
import os
import re
from functools import lru_cache

# Must be set before the tokenizer is first used; silences a fork warning.
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")

from langchain_chroma import Chroma
from langchain_core.documents import Document
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_text_splitters import RecursiveCharacterTextSplitter
from pypdf import PdfReader

from querymind.config import BOOK_PATH, VECTOR_STORE_DIR
from querymind.llm import make_llm
from querymind.models import Citation

# Printed page = PDF page index - 8. tests/test_rag.py checks this against every page footer.
# The PDF's own "page labels" count from the cover, so they are not the printed numbers.
PAGE_OFFSET = 8
FIRST_INDEX = 9  # Chapter 1; earlier pages are cover and contents
END_INDEX = 150  # "About the Authors" onwards is not course material

CHROMA_DIR = VECTOR_STORE_DIR / "chroma"
COLLECTION_NAME = "course_book"
EMBED_MODEL = "sentence-transformers/all-MiniLM-L6-v2"
INDEX_VERSION = "v4-open-book"  # bump when chunking or embedding changes, to rebuild

RELEVANCE_THRESHOLD = 0.26  # best passage must reach this (0..1, cosine) for us to answer
TOP_K = 6
SNIPPET_LENGTH = 800

REFUSAL_MESSAGE = (
    "I can only answer questions about the course material, and I couldn't find "
    "anything relevant to that in the book. Please ask something covered by the course."
)

_FOOTER = re.compile(r"\n(?:CHAPTER \d+ .*• \d+|\d+ • DATABASE DESIGN|\d+)\s*$")
_SUMMARY = re.compile(r"summar\w*\s+chapter\s+(\d+)|chapter\s+(\d+)\s+summar", re.IGNORECASE)


@lru_cache(maxsize=1)
def load_pages() -> tuple[Document, ...]:
    """One document per book page, with its printed page number and chapter title."""
    if not BOOK_PATH.exists():
        raise FileNotFoundError(f"{BOOK_PATH} is missing. Run: python scripts/setup_data.py")
    reader = PdfReader(BOOK_PATH)

    starts = {}  # PDF page index -> chapter or appendix title, from the PDF's bookmarks

    def walk(outline):
        for item in outline:
            if isinstance(item, list):
                walk(item)
            elif item.title.startswith(("Chapter ", "Appendix ")):
                starts[reader.get_destination_page_number(item)] = item.title

    walk(reader.outline)

    pages, section = [], None
    for index in range(FIRST_INDEX, END_INDEX):
        section = starts.get(index, section)
        text = _FOOTER.sub("", reader.pages[index].extract_text() or "").strip()
        metadata = {"page": str(index - PAGE_OFFSET), "section": section}
        pages.append(Document(page_content=text, metadata=metadata))
    return tuple(pages)


@lru_cache(maxsize=1)
def get_store() -> Chroma:
    """The vector index on disk. Rebuilt only when the book or INDEX_VERSION changes."""
    from langchain_huggingface import HuggingFaceEmbeddings

    pages = load_pages()
    embeddings = HuggingFaceEmbeddings(
        model_name=EMBED_MODEL, encode_kwargs={"normalize_embeddings": True}
    )
    meta_file = CHROMA_DIR / "meta.json"
    fingerprint = {
        "source": BOOK_PATH.name,
        "mtime": BOOK_PATH.stat().st_mtime,
        "version": INDEX_VERSION,
    }

    def open_collection():
        return Chroma(
            collection_name=COLLECTION_NAME,
            embedding_function=embeddings,
            persist_directory=str(CHROMA_DIR),
            collection_metadata={"hnsw:space": "cosine"},
        )

    store = open_collection()
    if meta_file.exists():
        try:
            if json.loads(meta_file.read_text()) == fingerprint and store._collection.count() > 0:
                return store
        except Exception:  # any unreadable index is rebuilt
            logging.getLogger(__name__).exception("Could not check the stored index.")

    store.delete_collection()
    store = open_collection()
    splitter = RecursiveCharacterTextSplitter(chunk_size=1000, chunk_overlap=150)
    store.add_documents(splitter.split_documents(pages))  # split per page, so pages stay exact
    meta_file.write_text(json.dumps(fingerprint))
    return store


def explain_concepts(sql: str, question: str) -> tuple[str, list[Citation]]:
    """Explain the concepts behind a question (and its SQL, if any) from the textbook.

    Pass sql="" for a plain concept question. "Summarize chapter N" summarizes that chapter.
    """
    if match := _SUMMARY.search(question):
        return _summarize_chapter(int(match.group(1) or match.group(2)))

    query = f"{question}\n{sql}".strip()
    scored = get_store().similarity_search_with_relevance_scores(query, k=TOP_K)
    if not scored or max(score for _, score in scored) < RELEVANCE_THRESHOLD:
        return REFUSAL_MESSAGE, []  # no model call for off-topic questions

    context = "\n\n".join(f"[p. {doc.metadata['page']}]\n{doc.page_content}" for doc, _ in scored)
    system = (
        "You are a helpful teaching assistant for a course. "
        "Answer the student's question using ONLY the course-book excerpts below. "
        "You must not use any outside knowledge. If the excerpts do not contain "
        "the answer, reply exactly: "
        f'"{REFUSAL_MESSAGE}" '
        "Otherwise give a thorough, detailed explanation grounded in the excerpts: "
        "explain the key idea in your own words, define any important terms, walk "
        "through relevant steps or examples the book gives, and organize longer "
        "answers with short paragraphs or bullet points so they are easy to follow. "
        "Do not pad the answer with information that is not supported by the "
        "excerpts. Each excerpt starts with its printed page number in brackets. Cite the "
        "pages you used, e.g. (p. 12), and never cite a page that is not shown.\n\n"
        f"Course-book excerpts:\n{context}"
    )
    request = f"{question}\n\nSQL query:\n{sql}" if sql else question
    text = make_llm().invoke([SystemMessage(content=system), HumanMessage(content=request)]).content
    if REFUSAL_MESSAGE in text:
        return text, []

    citations = {}  # one per page, keeping the most relevant passage
    for doc, _ in scored:
        page = doc.metadata["page"]
        citations.setdefault(
            page,
            Citation(
                page=page,
                section=doc.metadata["section"],
                snippet=" ".join(doc.page_content.split())[:SNIPPET_LENGTH],
            ),
        )
    return text, list(citations.values())


def _summarize_chapter(chapter: int) -> tuple[str, list[Citation]]:
    """Map-reduce: summarize page batches, then combine them."""
    pages = [
        page
        for page in load_pages()
        if (page.metadata["section"] or "").startswith(f"Chapter {chapter} ")
    ]
    if not pages:
        return f"This book has no Chapter {chapter}.", []

    batches = [""]
    for page in pages:
        if batches[-1] and len(batches[-1]) + len(page.page_content) > 8000:
            batches.append("")
        batches[-1] += page.page_content + "\n"

    llm = make_llm()
    parts = [
        llm.invoke(
            f"Summarize this excerpt from Chapter {chapter} of a database textbook. "
            f"Capture the key concepts, definitions, and examples.\n\n{batch}"
        ).content
        for batch in batches
    ]
    if len(parts) == 1:
        summary = parts[0]
    else:
        combined = "\n\n".join(f"Section {i}:\n{part}" for i, part in enumerate(parts, 1))
        summary = llm.invoke(
            f"Combine these section summaries into one coherent, well-structured summary "
            f"of Chapter {chapter}. Use short paragraphs or bullet points, and lead with "
            f"the chapter's main theme.\n\n{combined}"
        ).content

    first, last = pages[0].metadata["page"], pages[-1].metadata["page"]
    citation = Citation(
        page=f"{first}-{last}",
        section=pages[0].metadata["section"],
        snippet=" ".join(pages[0].page_content.split())[:SNIPPET_LENGTH],
    )
    return f"{summary}\n\n(pp. {first}-{last})", [citation]
