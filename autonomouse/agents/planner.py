"""Planner agent."""

from __future__ import annotations

from pathlib import Path

from ..core.llm import LLM
from ..core.types import Plan
from ..prompts import load


def _repo_snapshot(repo: Path, max_entries: int = 200) -> str:
    """Cheap top-level + 1-deep listing for grounding the Planner."""
    lines: list[str] = []
    for p in sorted(repo.iterdir()):
        if p.name.startswith(".") and p.name not in (".github",):
            continue
        if p.is_dir():
            lines.append(f"{p.name}/")
            try:
                kids = sorted(p.iterdir())[:30]
            except PermissionError:
                continue
            for k in kids:
                if k.name.startswith("."):
                    continue
                suffix = "/" if k.is_dir() else ""
                lines.append(f"  {k.name}{suffix}")
                if len(lines) >= max_entries:
                    return "\n".join(lines)
        else:
            lines.append(p.name)
    return "\n".join(lines)


class Planner:
    def __init__(self, llm: LLM, model: str) -> None:
        self.llm = llm
        self.model = model
        self.system = load("planner")

    def plan(
        self,
        *,
        goal: str,
        repo: Path,
        precedents: list[dict] | None = None,
        replan_feedback: str | None = None,
    ) -> Plan:
        snap = _repo_snapshot(repo)
        precedents_block = ""
        if precedents:
            import json

            precedents_block = (
                "\n\n## Relevant precedents from the Gene store (hints, not commands)\n"
                + json.dumps(precedents, indent=2)
            )
        replan_block = ""
        if replan_feedback:
            replan_block = (
                "\n\n## REPLAN feedback from the Judge — address this concretely\n"
                + replan_feedback
            )

        user = (
            f"## Goal\n{goal}\n\n"
            f"## Repository top-level structure (truncated)\n```\n{snap}\n```"
            f"{precedents_block}"
            f"{replan_block}\n\n"
            "Produce the plan now via the `emit_plan` tool. Remember: ≤4 parallel tasks, "
            "non-overlapping scopes, every task has a verifiable success criterion."
        )
        plan = self.llm.structured(
            system=self.system,
            user=user,
            schema=Plan,
            tool_name="emit_plan",
            tool_description="Emit the structured task plan.",
            model=self.model,
            max_tokens=8192,
            temperature=0.2,
        )

        conflicts = plan.validate_scopes()
        if conflicts:
            user2 = (
                user
                + "\n\n## Your previous plan had scope conflicts — fix them and re-emit\n"
                + "\n".join(f"- {c}" for c in conflicts)
            )
            plan = self.llm.structured(
                system=self.system,
                user=user2,
                schema=Plan,
                tool_name="emit_plan",
                tool_description="Emit the corrected plan with non-overlapping scopes.",
                model=self.model,
                max_tokens=8192,
                temperature=0.1,
            )
        return plan
