"""A2A envelope + message-type catalog.

The envelope shape is intentionally close to the GEP A2A protocol so we
can later forward payloads to an external hub (e.g. opengep.com) by
swapping the transport — schema stays.
"""

from __future__ import annotations

import uuid
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from ..core.types import utcnow


class MessageType(str, Enum):
    HELLO = "hello"
    HELLO_ACK = "hello.ack"

    PLAN_REQUEST = "plan.request"
    PLAN_RESPONSE = "plan.response"

    TASK_ASSIGN = "task.assign"
    TASK_REPORT = "task.report"

    VERDICT_REQUEST = "verdict.request"
    VERDICT_RESPONSE = "verdict.response"

    REFLEXION_REQUEST = "reflexion.request"
    REFLEXION_RESPONSE = "reflexion.response"

    CURATE_REQUEST = "curate.request"
    CURATE_RESPONSE = "curate.response"

    GENE_PUBLISH = "gene.publish"
    GENE_FETCH = "gene.fetch"
    GENE_REPORT = "gene.report"

    ERROR = "error"


class Envelope(BaseModel):
    """Generic A2A envelope.

    `from_` is serialised as `from` to match the GEP wire format.
    """

    model_config = ConfigDict(populate_by_name=True)

    id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    type: str
    from_: str = Field(alias="from")
    to: str
    correlation_id: str | None = None
    run_id: str | None = None
    timestamp: str = Field(default_factory=utcnow)
    payload: dict[str, Any] = Field(default_factory=dict)


class HelloPayload(BaseModel):
    """GEP `hello` payload."""

    name: str
    version: str = "0.1.0"
    capabilities: list[str] = Field(default_factory=list)
    role: str
    inbox: str
    env: dict[str, Any] = Field(default_factory=dict)


class FetchRequest(BaseModel):
    query: str
    limit: int = 5


class FetchResponse(BaseModel):
    genes: list[dict] = Field(default_factory=list)


class PublishRequest(BaseModel):
    gene: dict
    capsule: dict


class PublishResponse(BaseModel):
    gene_id: str
    capsule_id: str
    accepted: bool = True


class ReportRequest(BaseModel):
    gene_id: str
    outcome: str
    notes: str = ""


class ReportResponse(BaseModel):
    ok: bool = True
