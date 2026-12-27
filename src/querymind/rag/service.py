"""Course-book Q&A (RAG) mode, backed by a persistent Chroma vector database.

The Chroma DB lives on disk in `data/vector_store/chroma/`. It is built once (the first time,
or after the PDF changes) and loaded instantly on every run after that — so the
book is never re-indexed on a normal startup.

Answers are grounded in the book only: a relevance guard refuses questions whose
best-matching passage is too weak, and the prompt forbids outside knowledge.

Embeddings run locally via sentence-transformers, so no key beyond Groq is needed.
"""

import json
import logging
import os
import re
from pathlib import Path

# Silence the "tokenizers parallelism / process forked" warning from HuggingFace.
# Must be set before the tokenizer is first used. Harmless either way.
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")

import streamlit as st
from langchain.chains.combine_documents import create_stuff_documents_chain
from langchain_chroma import Chroma
from langchain_community.document_loaders import PyPDFLoader
from langchain_core.prompts import ChatPromptTemplate
from langchain_text_splitters import RecursiveCharacterTextSplitter

from querymind.config import BOOKS_DIR as BASE_DIR
from querymind.config import VECTOR_STORE_DIR

CHROMA_DIR = VECTOR_STORE_DIR / "chroma"
COLLECTION_NAME = "course_book"
EMBED_MODEL = "sentence-transformers/all-MiniLM-L6-v2"

# Bump when embedding/index logic changes so the DB is rebuilt.
INDEX_VERSION = "v3-chroma"

# Best-matching passage must reach this relevance (0..1, cosine) for us to answer.
# On-topic course questions score well above it; off-topic ones fall below.
RELEVANCE_THRESHOLD = 0.26

# How many passages to retrieve and feed to the LLM. Higher = more context for
# richer, more detailed answers.
TOP_K = 6

REFUSAL_MESSAGE = (
    "I can only answer questions about the course material, and I couldn't find "
    "anything relevant to that in the book. Please ask something covered by the course."
)

# Chapter -> (printed_start_page, printed_end_page), taken from the book's table of
# contents. A chapter ends on the page before the next one starts.
CHAPTERS = {
    1: (1, 25),
    2: (26, 74),
    3: (75, 118),
    4: (119, 162),
    5: (163, 243),
    6: (244, 307),
    7: (308, 344),
    8: (345, 416),
    9: (417, 443),
    10: (444, 492),
    11: (493, 578),
    12: (579, 652),
}

# Physical PDF pages that come BEFORE printed page 1 (cover, title, TOC, preface).
# PyPDFLoader tags chunks with the physical 0-based page index, but CHAPTERS uses
# printed page numbers, so we shift by this offset.
#
# HOW TO SET: open the PDF, scroll to where Chapter 1's text (printed "1") begins,
# read the viewer's page counter V ("Page V of N"), and set PAGE_OFFSET = V - 1.
PAGE_OFFSET = 18


def make_embeddings():
    """Local embedding model (downloaded once, then cached on disk)."""
    from langchain_huggingface import HuggingFaceEmbeddings

    return HuggingFaceEmbeddings(
        model_name=EMBED_MODEL,
        encode_kwargs={"normalize_embeddings": True},
    )


def find_pdfs():
    return sorted(BASE_DIR.glob("*.pdf"))


def detect_chapter_summary(question):
    """Return the chapter number if the question asks to summarize a chapter, else None."""
    m = re.search(r"summar\w*\s+chapter\s+(\d+)", question, re.IGNORECASE) or re.search(
        r"chapter\s+(\d+)\s+summar", question, re.IGNORECASE
    )
    return int(m.group(1)) if m else None


@st.cache_data(show_spinner=False)
def _load_pages(pdf_path_str, pdf_mtime):
    """Whole-page text keyed by physical PDF page index (cached across reruns)."""
    docs = PyPDFLoader(pdf_path_str).load()
    return [(d.metadata.get("page"), d.page_content) for d in docs]


def _chapter_page_texts(pdf_path, chapter):
    """Text of every page in a chapter, using CHAPTERS + PAGE_OFFSET to map pages."""
    start, end = CHAPTERS[chapter]
    start_idx = start - 1 + PAGE_OFFSET
    end_idx = end - 1 + PAGE_OFFSET
    pages = _load_pages(str(pdf_path), Path(pdf_path).stat().st_mtime)
    return [text for idx, text in pages if idx is not None and start_idx <= idx <= end_idx]


def summarize_chapter(llm, chapter, page_texts):
    """Map-reduce summary: summarize page batches, then combine into one summary."""
    # Group pages into batches small enough to fit comfortably in one prompt.
    batches, current, size = [], [], 0
    for text in page_texts:
        if size + len(text) > 8000 and current:
            batches.append("\n".join(current))
            current, size = [], 0
        current.append(text)
        size += len(text)
    if current:
        batches.append("\n".join(current))

    def _content(resp):
        return resp.content if hasattr(resp, "content") else str(resp)

    # Map: summarize each batch.
    partials = [
        _content(
            llm.invoke(
                f"Summarize this excerpt from Chapter {chapter} of a database textbook. "
                f"Capture the key concepts, definitions, and examples.\n\n{batch}"
            )
        )
        for batch in batches
    ]

    if len(partials) == 1:
        return partials[0]

    # Reduce: combine the section summaries into one coherent chapter summary.
    combined = "\n\n".join(f"Section {i}:\n{p}" for i, p in enumerate(partials, 1))
    return _content(
        llm.invoke(
            f"Combine these section summaries into one coherent, well-structured summary "
            f"of Chapter {chapter}. Use short paragraphs or bullet points, and lead with "
            f"the chapter's main theme.\n\n{combined}"
        )
    )


def _open_collection(embeddings):
    return Chroma(
        collection_name=COLLECTION_NAME,
        embedding_function=embeddings,
        persist_directory=str(CHROMA_DIR),
        collection_metadata={"hnsw:space": "cosine"},
    )


def build_or_load_store(pdf_path, pdf_mtime, embeddings=None):
    """Return a persistent Chroma store for the PDF.

    Plain (non-Streamlit) so build_index.py can reuse it. Rebuilds only when the
    PDF or index version changes; otherwise opens the existing on-disk DB.
    """
    pdf_path = Path(pdf_path)
    embeddings = embeddings or make_embeddings()
    meta_file = CHROMA_DIR / "meta.json"
    fingerprint = {"mtime": pdf_mtime, "source": pdf_path.name, "version": INDEX_VERSION}

    store = _open_collection(embeddings)

    # Reuse the persisted DB if it already matches this PDF + version.
    if meta_file.exists():
        try:
            if json.loads(meta_file.read_text()) == fingerprint and store._collection.count() > 0:
                return store
        except Exception:  # any unreadable index is rebuilt
            logging.getLogger(__name__).exception("Could not check the stored index.")

    # (Re)build from scratch.
    store.delete_collection()
    store = _open_collection(embeddings)
    docs = PyPDFLoader(str(pdf_path)).load()
    splitter = RecursiveCharacterTextSplitter(chunk_size=1000, chunk_overlap=150)
    chunks = splitter.split_documents(docs)
    store.add_documents(chunks)  # Chroma persists to disk automatically.

    CHROMA_DIR.mkdir(parents=True, exist_ok=True)
    meta_file.write_text(json.dumps(fingerprint))
    return store


@st.cache_resource(show_spinner="the course-book database (first run only)…")
def _get_store(pdf_path_str, pdf_mtime):
    return build_or_load_store(pdf_path_str, pdf_mtime)


def _build_chain(llm):
    prompt = ChatPromptTemplate.from_messages(
        [
            (
                "system",
                (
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
                    "excerpts. Cite the page numbers you used, e.g. (p. 12).\n\n"
                    "Course-book excerpts:\n{context}"
                ),
            ),
            ("human", "{input}"),
        ]
    )
    return create_stuff_documents_chain(llm, prompt)


def render_book_qa(llm):
    """Streamlit UI for asking questions about the course book."""
    st.sidebar.markdown("---")
    st.sidebar.subheader("📘 Course Book Q&A")

    pdfs = find_pdfs()
    if not pdfs:
        st.info("No PDF found. Place your course-book PDF in `data/books/` and reload.")
        st.stop()

    if len(pdfs) == 1:
        pdf_path = pdfs[0]
    else:
        chosen = st.sidebar.selectbox("Choose the book", [p.name for p in pdfs])
        pdf_path = BASE_DIR / chosen

    st.sidebar.caption(f"Book: {pdf_path.name}")

    # mtime is part of the fingerprint so a replaced PDF re-indexes automatically.
    store = _get_store(str(pdf_path), pdf_path.stat().st_mtime)
    chain = _build_chain(llm)

    st.sidebar.markdown("### Example questions")
    st.sidebar.write("- Summarize chapter 1")
    st.sidebar.write("- What is third normal form?")
    st.sidebar.write("- Explain what a primary key is")
    st.sidebar.write("- What is an entity-relationship model?")

    # Separate history from the SQL chat.
    if "book_messages" not in st.session_state or st.sidebar.button("Clear book chat"):
        st.session_state["book_messages"] = [
            {"role": "assistant", "content": "Ask me anything about the course book!"}
        ]

    for msg in st.session_state.book_messages:
        st.chat_message(msg["role"]).write(msg["content"])

    question = st.chat_input(placeholder="Ask a question about the course book")
    if not question:
        return

    st.session_state.book_messages.append({"role": "user", "content": question})
    st.chat_message("user").write(question)

    # Chapter summaries can't be answered by semantic retrieval (a chapter is far
    # more than a few passages), so handle them with page-range map-reduce instead.
    chapter = detect_chapter_summary(question)
    if chapter is not None:
        with st.chat_message("assistant"):
            if chapter not in CHAPTERS:
                reply = (
                    f"This book only has Chapters 1–{max(CHAPTERS)}; there is no Chapter {chapter}."
                )
            else:
                with st.spinner(f"Summarizing Chapter {chapter}…"):
                    page_texts = _chapter_page_texts(pdf_path, chapter)
                    if not page_texts:
                        reply = (
                            f"I couldn't load any pages for Chapter {chapter}. "
                            "The PAGE_OFFSET is probably wrong — check the code comment on how to set it."
                        )
                    else:
                        reply = summarize_chapter(llm, chapter, page_texts)
            st.write(reply)
            st.session_state.book_messages.append({"role": "assistant", "content": reply})
        return

    with st.chat_message("assistant"):
        with st.spinner("Searching the book…"):
            # Relevance scores are normalized to [0, 1] by LangChain, so we don't
            # have to guess the distance metric (cosine vs L2) ourselves.
            scored = store.similarity_search_with_relevance_scores(question, k=TOP_K)
            best = max((rel for _doc, rel in scored), default=0.0)

            # Guard: if nothing in the book is relevant enough, refuse without the LLM.
            if not scored or best < RELEVANCE_THRESHOLD:
                st.write(REFUSAL_MESSAGE)
                st.session_state.book_messages.append(
                    {"role": "assistant", "content": REFUSAL_MESSAGE}
                )
                st.caption(f"(best match relevance: {best:.2f} — below {RELEVANCE_THRESHOLD})")
                return

            docs = [doc for doc, _rel in scored]
            answer = chain.invoke({"input": question, "context": docs})

        st.write(answer)
        st.session_state.book_messages.append({"role": "assistant", "content": answer})

        with st.expander("Sources from the book", expanded=False):
            for doc, rel in scored:
                page = doc.metadata.get("page")
                page_label = f"p. {page + 1}" if isinstance(page, int) else "unknown page"
                snippet = doc.page_content.strip().replace("\n", " ")
                truncated = len(snippet) > 800
                shown = snippet[:800] + ("…" if truncated else "")
                st.markdown(f"**{page_label}** *(relevance {rel:.2f})* — {shown}")
