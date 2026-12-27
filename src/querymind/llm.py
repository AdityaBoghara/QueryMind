"""The one place the chat model is created."""

from langchain_groq import ChatGroq

from querymind.config import Settings


def make_llm() -> ChatGroq:
    settings = Settings()
    if not settings.groq_api_key:
        raise RuntimeError("Set GROQ_API_KEY in .env (see .env.example).")
    return ChatGroq(
        api_key=settings.groq_api_key,
        model=settings.groq_model,
        temperature=0,
        max_retries=6,  # free-tier token limits reset within a minute; the client waits and retries
    )
