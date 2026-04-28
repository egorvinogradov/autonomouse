"""HTTP client for the A2A bus."""

from __future__ import annotations

from typing import Any

import httpx

from ..core.types import Capsule, Gene
from .protocol import (
    Envelope,
    FetchRequest,
    FetchResponse,
    HelloPayload,
    PublishRequest,
    PublishResponse,
    ReportRequest,
    ReportResponse,
)


class A2AClient:
    """Send envelopes + GEP requests to a Bus URL."""

    def __init__(self, base_url: str, *, timeout_s: float = 1800.0) -> None:
        self.base_url = base_url.rstrip("/")
        self._client = httpx.Client(timeout=httpx.Timeout(timeout_s))

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "A2AClient":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ── envelope channel ────────────────────────────────────────────────────

    def send(self, env: Envelope) -> Envelope:
        url = f"{self.base_url}/a2a/inbox/{env.to}"
        resp = self._client.post(url, json=env.model_dump(by_alias=True))
        resp.raise_for_status()
        return Envelope.model_validate(resp.json())

    def hello(self, payload: HelloPayload) -> dict:
        resp = self._client.post(f"{self.base_url}/a2a/hello", json=payload.model_dump())
        resp.raise_for_status()
        return resp.json()

    # ── GEP channel ─────────────────────────────────────────────────────────

    def publish(self, gene: Gene, capsule: Capsule) -> PublishResponse:
        req = PublishRequest(gene=gene.model_dump(), capsule=capsule.model_dump())
        resp = self._client.post(f"{self.base_url}/a2a/publish", json=req.model_dump())
        resp.raise_for_status()
        return PublishResponse.model_validate(resp.json())

    def fetch(self, query: str, *, limit: int = 5) -> FetchResponse:
        req = FetchRequest(query=query, limit=limit)
        resp = self._client.post(f"{self.base_url}/a2a/fetch", json=req.model_dump())
        resp.raise_for_status()
        return FetchResponse.model_validate(resp.json())

    def report(self, gene_id: str, outcome: str, notes: str = "") -> ReportResponse:
        req = ReportRequest(gene_id=gene_id, outcome=outcome, notes=notes)
        resp = self._client.post(f"{self.base_url}/a2a/report", json=req.model_dump())
        resp.raise_for_status()
        return ReportResponse.model_validate(resp.json())

    # ── misc ────────────────────────────────────────────────────────────────

    def agents(self) -> list[dict[str, Any]]:
        resp = self._client.get(f"{self.base_url}/a2a/agents")
        resp.raise_for_status()
        return resp.json()

    def envelope_log(self) -> list[dict[str, Any]]:
        resp = self._client.get(f"{self.base_url}/a2a/log")
        resp.raise_for_status()
        return resp.json()

    def healthz(self) -> dict[str, Any]:
        resp = self._client.get(f"{self.base_url}/healthz")
        resp.raise_for_status()
        return resp.json()
