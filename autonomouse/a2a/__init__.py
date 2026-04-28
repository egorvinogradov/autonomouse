"""Local Agent-to-Agent (A2A) bus.

GEP-shaped endpoints (`hello / publish / fetch / report`) plus a generic
`inbox` channel for workflow messages between agents
(`plan.request`, `task.assign`, `task.report`, `verdict.emit`,
`reflexion.request`, `curate.request`).

The bus runs as a FastAPI app served by uvicorn in a daemon thread. Agents
register handlers; the orchestrator (or any other client) sends envelopes
over HTTP. Same machine today, multiple machines tomorrow — same wire
protocol.
"""

from .bus import Bus  # noqa: F401
from .client import A2AClient  # noqa: F401
from .protocol import Envelope, MessageType  # noqa: F401
from .server import A2AServer  # noqa: F401
