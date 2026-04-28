"""Runtime configuration loaded from environment / .env."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()


def _env(key: str, default: str | None = None) -> str | None:
    v = os.environ.get(key)
    return v if v not in (None, "") else default


@dataclass(frozen=True)
class Config:
    anthropic_api_key: str
    model_default: str
    model_planner: str
    model_worker: str
    model_judge: str
    model_curator: str
    max_tokens_per_run: int
    max_cycles: int
    max_parallel_workers: int
    data_dir: Path

    @classmethod
    def load(cls) -> "Config":
        api_key = _env("ANTHROPIC_API_KEY")
        if not api_key:
            raise RuntimeError("ANTHROPIC_API_KEY is not set (see .env.example)")

        default_model = _env("AUTONOMOUSE_MODEL", "claude-opus-4-7") or "claude-opus-4-7"
        return cls(
            anthropic_api_key=api_key,
            model_default=default_model,
            model_planner=_env("AUTONOMOUSE_MODEL_PLANNER", default_model) or default_model,
            model_worker=_env("AUTONOMOUSE_MODEL_WORKER", default_model) or default_model,
            model_judge=_env("AUTONOMOUSE_MODEL_JUDGE", default_model) or default_model,
            model_curator=_env("AUTONOMOUSE_MODEL_CURATOR", default_model) or default_model,
            max_tokens_per_run=int(_env("AUTONOMOUSE_MAX_TOKENS_PER_RUN", "2000000") or 2_000_000),
            max_cycles=int(_env("AUTONOMOUSE_MAX_CYCLES", "3") or 3),
            max_parallel_workers=int(_env("AUTONOMOUSE_MAX_PARALLEL_WORKERS", "4") or 4),
            data_dir=Path(_env("AUTONOMOUSE_DATA_DIR", ".autonomouse") or ".autonomouse").resolve(),
        )
