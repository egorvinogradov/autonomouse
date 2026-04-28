"""Pydantic models shared by every agent role.

The schemas double as the JSON-tool descriptors handed to Claude so its
responses are validated at the API boundary.
"""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


Complexity = Literal["low", "medium", "high"]
ExecutionOrder = Literal["parallel", "sequential", "mixed"]


class Task(BaseModel):
    id: str
    description: str
    scope: list[str] = Field(
        ...,
        description="Files / directories the worker may touch. Must not overlap with any other task.",
    )
    success_criteria: str
    dependencies: list[str] = Field(default_factory=list)
    estimated_complexity: Complexity = "medium"
    context: str = ""


class Plan(BaseModel):
    goal_summary: str
    tasks: list[Task]
    execution_order: ExecutionOrder = "parallel"
    notes: str = ""

    def validate_scopes(self) -> list[str]:
        """Return a list of conflict descriptions; empty list = ok."""
        seen: dict[str, str] = {}
        conflicts: list[str] = []
        for t in self.tasks:
            for path in t.scope:
                norm = path.strip().rstrip("/")
                if norm in seen and seen[norm] != t.id:
                    conflicts.append(
                        f"Scope overlap: '{norm}' claimed by both {seen[norm]} and {t.id}"
                    )
                else:
                    seen[norm] = t.id
        return conflicts


WorkerStatus = Literal["complete", "blocked", "partial", "failed"]


class WorkerReport(BaseModel):
    task_id: str
    status: WorkerStatus
    changes_made: list[str] = Field(default_factory=list)
    tests_passing: bool = False
    test_output_tail: str = ""
    blockers: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    notes: str = ""
    branch: str = ""
    diff_stats: str = ""


class JudgeDecision(str, Enum):
    DONE = "DONE"
    REPLAN = "REPLAN"
    RETRY = "RETRY"
    BLOCKED = "BLOCKED"


class JudgeVerdict(BaseModel):
    decision: JudgeDecision
    reasoning: str
    tasks_complete: list[str] = Field(default_factory=list)
    tasks_failed: list[str] = Field(default_factory=list)
    issues_found: list[str] = Field(default_factory=list)
    feedback_for_planner: str = ""
    summary_for_human: str = ""
    retry_tasks: list[str] = Field(default_factory=list)


class Gene(BaseModel):
    """Reusable strategy template (GEP)."""

    id: str
    intent: Literal["repair", "harden", "innovate", "feature", "refactor", "migrate"]
    title: str
    preconditions: list[str]
    constraints: list[str]
    validation_steps: list[str]
    portability_notes: str = ""


class Capsule(BaseModel):
    """Proven artifact bundle for a Gene (GEP)."""

    id: str
    gene_id: str
    triggers: list[str]
    confidence: float = Field(ge=0.0, le=1.0)
    blast_radius: Literal["low", "medium", "high"]
    env_fingerprint: str
    artifacts: list[dict] = Field(
        default_factory=list,
        description="e.g. [{'kind':'patch','path':'src/foo.py','sha256':'...'}]",
    )


class EvolutionEvent(BaseModel):
    """Full audit trail of one orchestrator run."""

    run_id: str
    started_at: str = Field(default_factory=utcnow)
    finished_at: str | None = None
    goal: str
    repo: str
    plans: list[Plan] = Field(default_factory=list)
    worker_reports: list[WorkerReport] = Field(default_factory=list)
    verdicts: list[JudgeVerdict] = Field(default_factory=list)
    gene_id: str | None = None
    capsule_id: str | None = None
    cycles: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    final_status: Literal["DONE", "BLOCKED", "ABORTED"] | None = None
