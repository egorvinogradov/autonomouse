"""FastAPI bus that hosts A2A endpoints.

Endpoints:
- `POST /a2a/hello`          GEP handshake; agent registers (informational)
- `POST /a2a/publish`        GEP publish: store a Gene+Capsule
- `POST /a2a/fetch`          GEP fetch: search Genes
- `POST /a2a/report`         GEP report: record outcome of using a Gene
- `POST /a2a/inbox/{agent}`  generic envelope delivery to a registered agent
- `GET  /a2a/agents`         list registered agents
- `GET  /a2a/log`            in-memory envelope log (for debugging)
- `GET  /healthz`
"""

from __future__ import annotations

import logging
import threading
from collections import deque
from collections.abc import Callable
from typing import Deque

from fastapi import FastAPI, HTTPException
from rich.console import Console

from ..core.types import Capsule, Gene
from ..memory.store import Store
from .protocol import (
    Envelope,
    FetchRequest,
    FetchResponse,
    HelloPayload,
    MessageType,
    PublishRequest,
    PublishResponse,
    ReportRequest,
    ReportResponse,
)

logger = logging.getLogger(__name__)

Handler = Callable[[Envelope], Envelope]


class Bus:
    def __init__(self, store: Store, console: Console | None = None, log_size: int = 200) -> None:
        self.store = store
        self.console = console
        self._handlers: dict[str, Handler] = {}
        self._agents: dict[str, dict] = {}
        self._lock = threading.RLock()
        self._log: Deque[dict] = deque(maxlen=log_size)
        self.app = FastAPI(title="autonomouse A2A bus", version="0.1.0")
        self._wire_routes()

    # ── public API ──────────────────────────────────────────────────────────

    def register_agent(
        self,
        agent_id: str,
        handler: Handler,
        *,
        role: str,
        capabilities: list[str],
    ) -> None:
        with self._lock:
            self._handlers[agent_id] = handler
            self._agents[agent_id] = {
                "id": agent_id,
                "role": role,
                "capabilities": capabilities,
                "inbox": f"/a2a/inbox/{agent_id}",
            }
        if self.console:
            self.console.log(f"[dim]bus: registered [bold]{agent_id}[/] (role={role})[/]")

    def unregister_agent(self, agent_id: str) -> None:
        with self._lock:
            self._handlers.pop(agent_id, None)
            self._agents.pop(agent_id, None)

    def agents(self) -> list[dict]:
        with self._lock:
            return list(self._agents.values())

    def envelope_log(self) -> list[dict]:
        return list(self._log)

    # ── routes ──────────────────────────────────────────────────────────────

    def _wire_routes(self) -> None:
        app = self.app

        @app.get("/healthz")
        def healthz() -> dict:
            return {"ok": True, "agents": list(self._handlers.keys())}

        @app.get("/a2a/agents")
        def list_agents() -> list[dict]:
            return self.agents()

        @app.get("/a2a/log")
        def envelope_log() -> list[dict]:
            return self.envelope_log()

        @app.post("/a2a/hello")
        def hello(payload: HelloPayload) -> dict:
            with self._lock:
                self._agents[payload.name] = {
                    "id": payload.name,
                    "role": payload.role,
                    "capabilities": payload.capabilities,
                    "inbox": payload.inbox,
                    "version": payload.version,
                    "env": payload.env,
                }
            self._record(MessageType.HELLO, payload.name, "bus", payload.model_dump())
            return {"type": MessageType.HELLO_ACK.value, "agent": payload.name}

        @app.post("/a2a/inbox/{agent_id}")
        def inbox(agent_id: str, env: Envelope) -> Envelope:
            handler = self._handlers.get(agent_id)
            if handler is None:
                raise HTTPException(status_code=404, detail=f"no handler for '{agent_id}'")
            self._record(env.type, env.from_, env.to, env.payload)
            try:
                response = handler(env)
            except Exception as e:
                logger.exception("handler error for %s", agent_id)
                response = Envelope(
                    type=MessageType.ERROR.value,
                    from_=agent_id,
                    to=env.from_,
                    correlation_id=env.id,
                    run_id=env.run_id,
                    payload={"error": f"{type(e).__name__}: {e}"},
                )
            self._record(response.type, response.from_, response.to, response.payload)
            return response

        # ── GEP endpoints (Gene/Capsule store) ──────────────────────────────

        @app.post("/a2a/publish", response_model=PublishResponse)
        def publish(req: PublishRequest) -> PublishResponse:
            gene = Gene.model_validate(req.gene)
            capsule = Capsule.model_validate(req.capsule)
            self.store.save_gene(gene, triggers=capsule.triggers)
            self.store.save_capsule(capsule)
            self._record(MessageType.GENE_PUBLISH, "client", "bus", {"gene_id": gene.id})
            return PublishResponse(gene_id=gene.id, capsule_id=capsule.id, accepted=True)

        @app.post("/a2a/fetch", response_model=FetchResponse)
        def fetch(req: FetchRequest) -> FetchResponse:
            results = self.store.search_genes(req.query, limit=req.limit)
            self._record(
                MessageType.GENE_FETCH, "client", "bus", {"query": req.query, "n": len(results)}
            )
            return FetchResponse(genes=results)

        @app.post("/a2a/report", response_model=ReportResponse)
        def report(req: ReportRequest) -> ReportResponse:
            self.store.mark_gene_used(req.gene_id)
            self._record(MessageType.GENE_REPORT, "client", "bus", req.model_dump())
            return ReportResponse(ok=True)

    def _record(self, msg_type: str | MessageType, src: str, dst: str, payload: dict) -> None:
        from ..core.types import utcnow

        self._log.append(
            {
                "ts": utcnow(),
                "type": msg_type.value if isinstance(msg_type, MessageType) else msg_type,
                "from": src,
                "to": dst,
                "payload_keys": sorted(payload.keys()) if isinstance(payload, dict) else [],
            }
        )
