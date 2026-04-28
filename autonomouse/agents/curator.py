"""Curator agent — extracts Gene+Capsule from a successful run (GEP)."""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import BaseModel

from ..core.llm import LLM
from ..core.types import Capsule, EvolutionEvent, Gene
from ..memory.store import env_fingerprint
from ..prompts import load


class CurationOutput(BaseModel):
    gene: Gene
    capsule: Capsule


class Curator:
    def __init__(self, llm: LLM, model: str) -> None:
        self.llm = llm
        self.model = model
        self.system = load("curator")

    def curate(self, *, event: EvolutionEvent, repo_root: Path) -> CurationOutput:
        fp = env_fingerprint(repo_root)
        user = (
            f"## Run\n- run_id: {event.run_id}\n- goal: {event.goal}\n"
            f"- cycles: {event.cycles}\n- env_fingerprint: {fp}\n\n"
            f"## Final plan\n```json\n{event.plans[-1].model_dump_json(indent=2)}\n```\n\n"
            f"## Worker reports\n```json\n"
            f"{json.dumps([r.model_dump() for r in event.worker_reports], indent=2)}\n```\n\n"
            f"## Final verdict\n```json\n{event.verdicts[-1].model_dump_json(indent=2)}\n```\n\n"
            "Distill into a portable Gene + Capsule. Use the env_fingerprint above for the Capsule. "
            "Emit via `emit_curation`."
        )
        return self.llm.structured(
            system=self.system,
            user=user,
            schema=CurationOutput,
            tool_name="emit_curation",
            tool_description="Emit Gene + Capsule.",
            model=self.model,
            max_tokens=4096,
            temperature=0.2,
        )


class Reflexion:
    """Generates a verbal critique of a failed worker attempt."""

    def __init__(self, llm: LLM, model: str) -> None:
        self.llm = llm
        self.model = model
        self.system = load("reflexion")

    def critique(
        self,
        *,
        task_dump: str,
        previous_report: str,
        diff: str,
        test_output: str,
    ) -> str:
        user = (
            f"## Task\n```json\n{task_dump}\n```\n\n"
            f"## Previous WorkerReport\n```json\n{previous_report}\n```\n\n"
            f"## Diff\n```\n{diff[:6000]}\n```\n\n"
            f"## Test output (tail)\n```\n{test_output[-3000:]}\n```\n\n"
            "Write the critique now. 5-10 bullets, no prose intro, no code."
        )
        return self.llm.chat(
            system=self.system,
            user=user,
            model=self.model,
            max_tokens=1500,
            temperature=0.3,
        )
