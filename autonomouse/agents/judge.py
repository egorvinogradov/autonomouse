"""Judge agent."""

from __future__ import annotations

import json

from ..core.llm import LLM
from ..core.types import JudgeDecision, JudgeVerdict, Plan, WorkerReport
from ..prompts import load


class Judge:
    def __init__(self, llm: LLM, model: str) -> None:
        self.llm = llm
        self.model = model
        self.system = load("judge")

    def evaluate(
        self,
        *,
        goal: str,
        plan: Plan,
        reports: list[WorkerReport],
        cycle: int,
        max_cycles: int,
    ) -> JudgeVerdict:
        if cycle >= max_cycles and not all(r.status == "complete" for r in reports):
            return JudgeVerdict(
                decision=JudgeDecision.BLOCKED,
                reasoning=f"Reached max_cycles={max_cycles} without all tasks complete.",
                tasks_failed=[r.task_id for r in reports if r.status != "complete"],
                summary_for_human=(
                    f"Cycle cap of {max_cycles} hit. "
                    f"{sum(1 for r in reports if r.status == 'complete')}/{len(reports)} tasks complete."
                ),
            )

        user = (
            f"## Original goal\n{goal}\n\n"
            f"## Cycle: {cycle} / {max_cycles}\n\n"
            f"## Plan\n```json\n{plan.model_dump_json(indent=2)}\n```\n\n"
            f"## Worker reports\n```json\n{json.dumps([r.model_dump() for r in reports], indent=2)}\n```\n\n"
            "Decide DONE / REPLAN / RETRY / BLOCKED via `emit_verdict`. Be strict."
        )
        return self.llm.structured(
            system=self.system,
            user=user,
            schema=JudgeVerdict,
            tool_name="emit_verdict",
            tool_description="Emit the structured judge verdict.",
            model=self.model,
            max_tokens=4096,
            temperature=0.1,
        )
