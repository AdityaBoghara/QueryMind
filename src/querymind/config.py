from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = PROJECT_ROOT / "data"
BOOK_PATH = DATA_DIR / "books" / "database-design-2e-watt-eng.pdf"


class Settings(BaseSettings):
    """Read from environment variables, then `.env`. Field names are the variable names."""

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env", extra="ignore", frozen=True, hide_input_in_errors=True
    )

    groq_api_key: str | None = None
    groq_model: str = "openai/gpt-oss-120b"

    # SQLite source file that setup_data.py loads MySQL from.
    northwind_database: Path = DATA_DIR / "databases" / "northwind.db"

    mysql_host: str = "127.0.0.1"
    mysql_port: int = 3306
    mysql_database: str = "northwind"
    # The SELECT-only account db.execute() connects as.
    mysql_user: str = "querymind_reader"
    mysql_password: str = ""
    # Used only by scripts/setup_data.py.
    mysql_admin_user: str = "root"
    mysql_admin_password: str = ""

    # Limits that callers pass to db.execute().
    max_rows: int = Field(200, ge=1)
    query_timeout_s: float = Field(5.0, gt=0)
