import os
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = PROJECT_ROOT / "data"
DATABASE_DIR = DATA_DIR / "databases"
BOOKS_DIR = DATA_DIR / "books"
VECTOR_STORE_DIR = DATA_DIR / "vector_store"


@dataclass(frozen=True)
class Settings:
    groq_api_key: str | None
    groq_model: str
    northwind_database: Path

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            groq_api_key=os.getenv("GROQ_API_KEY"),
            groq_model=os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile"),
            northwind_database=DATABASE_DIR / "northwind.db",
        )
