"""Runtime configuration from environment variables. No secrets live in code.

DERA_LLM_PROVIDER  demo (default, deterministic, no key) | anthropic
DERA_LLM_MODEL     model id for the anthropic provider (default claude-opus-5-5)
DERA_LLM_EFFORT    low | medium | high (default medium)
DERA_DB            SQLite path (default var/dera.db)
DERA_DATA_DIR      folder holding scenarios/ and eval/ (default ./data)
The Anthropic SDK reads credentials itself (ANTHROPIC_API_KEY or an `ant auth login` profile).
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Settings:
    llm_provider: str
    llm_model: str
    llm_effort: str
    db_path: Path
    data_dir: Path


def load_settings() -> Settings:
    return Settings(
        llm_provider=os.environ.get("DERA_LLM_PROVIDER", "demo").lower(),
        llm_model=os.environ.get("DERA_LLM_MODEL", "claude-opus-5-5"),
        llm_effort=os.environ.get("DERA_LLM_EFFORT", "medium"),
        db_path=Path(os.environ.get("DERA_DB", PROJECT_ROOT / "var" / "dera.db")),
        data_dir=Path(os.environ.get("DERA_DATA_DIR", PROJECT_ROOT / "data")),
    )
