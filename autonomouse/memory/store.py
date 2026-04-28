"""SQLite-backed Gene/Capsule store + EvolutionEvent log.

Schema mirrors the GEP protocol shape (Gene + Capsule + EvolutionEvent +
GDI ranking signals) so it can later sync with an A2A hub like opengep.com
without restructuring data.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from dataclasses import dataclass
from pathlib import Path

from ..core.types import Capsule, EvolutionEvent, Gene


SCHEMA = """
CREATE TABLE IF NOT EXISTS genes (
    id TEXT PRIMARY KEY,
    intent TEXT NOT NULL,
    title TEXT NOT NULL,
    payload TEXT NOT NULL,
    created_at TEXT NOT NULL,
    quality REAL DEFAULT 0.0,
    usage_count INTEGER DEFAULT 0,
    social REAL DEFAULT 0.0,
    last_used_at TEXT
);

CREATE TABLE IF NOT EXISTS capsules (
    id TEXT PRIMARY KEY,
    gene_id TEXT NOT NULL REFERENCES genes(id),
    confidence REAL NOT NULL,
    blast_radius TEXT NOT NULL,
    env_fingerprint TEXT NOT NULL,
    payload TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS evolution_events (
    run_id TEXT PRIMARY KEY,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    goal TEXT NOT NULL,
    repo TEXT NOT NULL,
    final_status TEXT,
    cycles INTEGER,
    tokens_in INTEGER,
    tokens_out INTEGER,
    gene_id TEXT,
    capsule_id TEXT,
    payload TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS gene_triggers (
    gene_id TEXT NOT NULL REFERENCES genes(id),
    trigger TEXT NOT NULL,
    PRIMARY KEY (gene_id, trigger)
);

CREATE INDEX IF NOT EXISTS idx_capsules_gene ON capsules(gene_id);
CREATE INDEX IF NOT EXISTS idx_events_started ON evolution_events(started_at);
"""


@dataclass
class GDIWeights:
    quality: float = 0.35
    usage: float = 0.30
    social: float = 0.20
    recency: float = 0.15


class Store:
    """Local persistence for Genes, Capsules, EvolutionEvents."""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        # check_same_thread=False so the bus' FastAPI threadpool can share this
        # connection; access is serialized via self._lock.
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            self._conn.executescript(SCHEMA)
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def save_gene(self, gene: Gene, triggers: list[str], *, quality: float = 0.5) -> None:
        from datetime import datetime, timezone

        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO genes (id, intent, title, payload, created_at, quality) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (gene.id, gene.intent, gene.title, gene.model_dump_json(), now, quality),
            )
            self._conn.executemany(
                "INSERT OR IGNORE INTO gene_triggers (gene_id, trigger) VALUES (?, ?)",
                [(gene.id, t) for t in triggers],
            )
            self._conn.commit()

    def save_capsule(self, capsule: Capsule) -> None:
        from datetime import datetime, timezone

        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO capsules "
                "(id, gene_id, confidence, blast_radius, env_fingerprint, payload, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    capsule.id,
                    capsule.gene_id,
                    capsule.confidence,
                    capsule.blast_radius,
                    capsule.env_fingerprint,
                    capsule.model_dump_json(),
                    now,
                ),
            )
            self._conn.commit()

    def save_event(self, event: EvolutionEvent) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO evolution_events "
                "(run_id, started_at, finished_at, goal, repo, final_status, cycles, "
                " tokens_in, tokens_out, gene_id, capsule_id, payload) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    event.run_id,
                    event.started_at,
                    event.finished_at,
                    event.goal,
                    event.repo,
                    event.final_status,
                    event.cycles,
                    event.tokens_in,
                    event.tokens_out,
                    event.gene_id,
                    event.capsule_id,
                    event.model_dump_json(),
                ),
            )
            self._conn.commit()

    def search_genes(
        self, query: str, *, limit: int = 5, weights: GDIWeights | None = None
    ) -> list[dict]:
        """Return top-N matching Genes ranked by GDI score.

        Match is a simple FTS-like LIKE over title + triggers; replace with
        embeddings later if needed.
        """
        weights = weights or GDIWeights()
        like = f"%{query.lower()}%"
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT g.*,
                       (SELECT GROUP_CONCAT(trigger, '|') FROM gene_triggers t WHERE t.gene_id = g.id) AS triggers
                FROM genes g
                WHERE LOWER(g.title) LIKE ?
                   OR LOWER(g.intent) LIKE ?
                   OR EXISTS (SELECT 1 FROM gene_triggers t
                              WHERE t.gene_id = g.id AND LOWER(t.trigger) LIKE ?)
                """,
                (like, like, like),
            ).fetchall()

        results: list[tuple[float, dict]] = []
        for r in rows:
            quality = float(r["quality"] or 0.0)
            usage = min(1.0, (r["usage_count"] or 0) / 10.0)
            social = float(r["social"] or 0.0)
            recency = self._recency(r["last_used_at"] or r["created_at"])
            gdi = (
                weights.quality * quality
                + weights.usage * usage
                + weights.social * social
                + weights.recency * recency
            )
            results.append(
                (
                    gdi,
                    {
                        "id": r["id"],
                        "intent": r["intent"],
                        "title": r["title"],
                        "triggers": (r["triggers"] or "").split("|") if r["triggers"] else [],
                        "gdi": round(gdi, 4),
                        "payload": json.loads(r["payload"]),
                    },
                )
            )
        results.sort(key=lambda x: x[0], reverse=True)
        return [r for _, r in results[:limit]]

    def mark_gene_used(self, gene_id: str) -> None:
        from datetime import datetime, timezone

        with self._lock:
            self._conn.execute(
                "UPDATE genes SET usage_count = usage_count + 1, last_used_at = ? WHERE id = ?",
                (datetime.now(timezone.utc).isoformat(), gene_id),
            )
            self._conn.commit()

    @staticmethod
    def _recency(iso_ts: str | None) -> float:
        if not iso_ts:
            return 0.0
        from datetime import datetime, timezone

        try:
            ts = datetime.fromisoformat(iso_ts)
        except ValueError:
            return 0.0
        age_days = (datetime.now(timezone.utc) - ts).total_seconds() / 86400.0
        return max(0.0, 1.0 - min(1.0, age_days / 30.0))


def env_fingerprint(repo_root: Path) -> str:
    """SHA-256 fingerprint of (python version, OS, repo HEAD, lockfile if any)."""
    import platform

    parts = [
        platform.system(),
        platform.python_version(),
    ]
    head_file = repo_root / ".git" / "HEAD"
    if head_file.exists():
        parts.append(head_file.read_text(encoding="utf-8").strip())
    for lock in ("poetry.lock", "uv.lock", "package-lock.json", "pnpm-lock.yaml", "Cargo.lock"):
        p = repo_root / lock
        if p.exists():
            parts.append(f"{lock}:{p.stat().st_size}")
    digest = hashlib.sha256("\n".join(parts).encode()).hexdigest()
    return f"sha256:{digest[:32]}"
