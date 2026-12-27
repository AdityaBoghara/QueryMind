"""Textbook tests. They need the book from scripts/setup_data.py; the model is scripted."""

import re

import pytest
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage
from pypdf import PdfReader

from querymind.config import BOOK_PATH
from querymind.textbook import rag

pytestmark = pytest.mark.skipif(not BOOK_PATH.exists(), reason="run scripts/setup_data.py")


def test_page_numbers_match_the_printed_footers():
    reader = PdfReader(BOOK_PATH)
    checked = 0
    for page in rag.load_pages():
        number = int(page.metadata["page"])
        text = reader.pages[number + rag.PAGE_OFFSET].extract_text().rstrip()
        footer = re.search(r"(?:\n(\d+) • DATABASE DESIGN|• (\d+)|\n(\d+))$", text)
        if footer:
            assert int(next(filter(None, footer.groups()))) == number
            checked += 1
    assert checked > 120  # nearly every page has a footer


def test_sections_follow_the_chapters():
    pages = {page.metadata["page"]: page.metadata["section"] for page in rag.load_pages()}
    assert pages["1"].startswith("Chapter 1 ")
    assert pages["76"].startswith("Chapter 12 Normalization")


def use_model(monkeypatch, *texts):
    model = FakeMessagesListChatModel(responses=[AIMessage(content=text) for text in texts])
    monkeypatch.setattr(rag, "make_llm", lambda: model)


def test_concept_question_cites_the_pages_it_was_given(monkeypatch):
    use_model(monkeypatch, "3NF removes transitive dependencies (p. 76).")
    text, citations = rag.explain_concepts("", "What is third normal form?")
    assert "3NF" in text
    pages = [citation.page for citation in citations]
    assert pages and len(pages) == len(set(pages))
    assert any(citation.section.startswith("Chapter 12") for citation in citations)


def test_off_topic_is_refused_without_calling_the_model(monkeypatch):
    def no_model():
        raise AssertionError("the model must not be called")

    monkeypatch.setattr(rag, "make_llm", no_model)
    reply = rag.explain_concepts("", "What is a good recipe for lasagna?")
    assert reply == (rag.REFUSAL_MESSAGE, [])


def test_chapter_summary_cites_the_chapter_pages(monkeypatch):
    use_model(monkeypatch, "Summary.")
    text, citations = rag.explain_concepts("", "Summarize chapter 3")
    assert text.startswith("Summary.")
    assert [citation.page for citation in citations] == ["10-14"]
    assert rag.explain_concepts("", "Summarize chapter 99") == ("This book has no Chapter 99.", [])
