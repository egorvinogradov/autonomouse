"""End-to-end A2A bus tests (no LLM calls).

Boots the FastAPI bus on localhost, registers a fake-handler for each role,
exercises the full Envelope round trip and the GEP endpoints
(`hello/publish/fetch/report`).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from autonomouse.a2a import A2AClient, A2AServer, Bus, Envelope
from autonomouse.a2a.protocol import HelloPayload, MessageType
from autonomouse.core.types import Capsule, Gene
from autonomouse.memory.store import Store


@pytest.fixture()
def bus_server(tmp_path: Path):
    store = Store(tmp_path / "store.sqlite")
    bus = Bus(store=store)
    server = A2AServer(bus, port=None, log_level="error")
    server.start()
    try:
        yield bus, server, store
    finally:
        server.stop()
        store.close()


def test_healthz_and_hello(bus_server) -> None:
    _, server, _ = bus_server
    with A2AClient(server.url) as c:
        assert c.healthz()["ok"] is True
        ack = c.hello(
            HelloPayload(
                name="orchestrator",
                role="orchestrator",
                inbox="(driver)",
                capabilities=["drive"],
            )
        )
        assert ack["type"] == MessageType.HELLO_ACK.value
        agents = c.agents()
        assert any(a["id"] == "orchestrator" for a in agents)


def test_envelope_round_trip(bus_server) -> None:
    bus, server, _ = bus_server

    def echo_handler(env: Envelope) -> Envelope:
        return Envelope(
            type="echo.response",
            from_="echo",
            to=env.from_,
            correlation_id=env.id,
            payload={"received": env.payload},
        )

    bus.register_agent("echo", echo_handler, role="test", capabilities=["echo"])

    with A2AClient(server.url) as c:
        env = Envelope(
            type="echo.request",
            from_="orchestrator",
            to="echo",
            payload={"x": 42},
        )
        resp = c.send(env)
        assert resp.type == "echo.response"
        assert resp.correlation_id == env.id
        assert resp.payload["received"] == {"x": 42}


def test_handler_error_becomes_envelope(bus_server) -> None:
    bus, server, _ = bus_server

    def bad_handler(env: Envelope) -> Envelope:
        raise RuntimeError("boom")

    bus.register_agent("bad", bad_handler, role="test", capabilities=[])

    with A2AClient(server.url) as c:
        env = Envelope(type="x", from_="orchestrator", to="bad", payload={})
        resp = c.send(env)
        assert resp.type == MessageType.ERROR.value
        assert "boom" in resp.payload["error"]


def test_gep_publish_fetch_report(bus_server) -> None:
    _, server, store = bus_server

    gene = Gene(
        id="gene_test_a2a",
        intent="repair",
        title="Add input validation to POST endpoints",
        preconditions=["endpoint accepts unvalidated body"],
        constraints=["no breaking changes"],
        validation_steps=["pytest -q"],
    )
    capsule = Capsule(
        id="cap_test_a2a",
        gene_id=gene.id,
        triggers=["missing input validation", "post endpoint"],
        confidence=0.85,
        blast_radius="low",
        env_fingerprint="sha256:abc",
    )

    with A2AClient(server.url) as c:
        pub = c.publish(gene, capsule)
        assert pub.accepted is True

        result = c.fetch("input validation", limit=5)
        ids = [g["id"] for g in result.genes]
        assert gene.id in ids

        rep = c.report(gene.id, outcome="success", notes="re-applied cleanly")
        assert rep.ok is True

    rows = store.search_genes("input validation")
    assert any(r["id"] == gene.id for r in rows)


def test_unknown_agent_404(bus_server) -> None:
    _, server, _ = bus_server
    import httpx

    with A2AClient(server.url) as c:
        env = Envelope(type="x", from_="orchestrator", to="ghost", payload={})
        with pytest.raises(httpx.HTTPStatusError) as ei:
            c.send(env)
        assert ei.value.response.status_code == 404


def test_envelope_log(bus_server) -> None:
    bus, server, _ = bus_server

    def ping(env: Envelope) -> Envelope:
        return Envelope(type="pong", from_="p", to=env.from_, correlation_id=env.id)

    bus.register_agent("p", ping, role="test", capabilities=[])

    with A2AClient(server.url) as c:
        c.send(Envelope(type="ping", from_="orchestrator", to="p", payload={}))
        log = c.envelope_log()
        types = [e["type"] for e in log]
        assert "ping" in types
        assert "pong" in types
