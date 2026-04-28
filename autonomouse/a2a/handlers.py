"""Adapt each agent role into a Bus handler.

Every handler receives an Envelope and returns an Envelope. The orchestrator
sends typed messages; the handler decodes the payload, calls the underlying
agent, and packs the result back as an envelope.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from ..agents.curator import Curator, Reflexion
from ..agents.judge import Judge
from ..agents.planner import Planner
from ..agents.worker import Worker, WorkerConfig
from ..core.types import EvolutionEvent, Plan, Task, WorkerReport
from ..isolation.worktree import WorktreeManager
from .protocol import Envelope, MessageType


def _err(env: Envelope, who: str, msg: str) -> Envelope:
    return Envelope(
        type=MessageType.ERROR.value,
        from_=who,
        to=env.from_,
        correlation_id=env.id,
        run_id=env.run_id,
        payload={"error": msg, "rejected_type": env.type},
    )


def planner_handler(planner: Planner, repo: Path) -> Callable[[Envelope], Envelope]:
    def handle(env: Envelope) -> Envelope:
        if env.type != MessageType.PLAN_REQUEST.value:
            return _err(env, "planner", f"unexpected type {env.type}")
        plan = planner.plan(
            goal=env.payload["goal"],
            repo=repo,
            precedents=env.payload.get("precedents"),
            replan_feedback=env.payload.get("replan_feedback"),
        )
        return Envelope(
            type=MessageType.PLAN_RESPONSE.value,
            from_="planner",
            to=env.from_,
            correlation_id=env.id,
            run_id=env.run_id,
            payload={"plan": plan.model_dump()},
        )

    return handle


def judge_handler(judge: Judge) -> Callable[[Envelope], Envelope]:
    def handle(env: Envelope) -> Envelope:
        if env.type != MessageType.VERDICT_REQUEST.value:
            return _err(env, "judge", f"unexpected type {env.type}")
        plan = Plan.model_validate(env.payload["plan"])
        reports = [WorkerReport.model_validate(r) for r in env.payload["reports"]]
        verdict = judge.evaluate(
            goal=env.payload["goal"],
            plan=plan,
            reports=reports,
            cycle=env.payload["cycle"],
            max_cycles=env.payload["max_cycles"],
        )
        return Envelope(
            type=MessageType.VERDICT_RESPONSE.value,
            from_="judge",
            to=env.from_,
            correlation_id=env.id,
            run_id=env.run_id,
            payload={"verdict": verdict.model_dump()},
        )

    return handle


def reflexion_handler(reflexion: Reflexion) -> Callable[[Envelope], Envelope]:
    def handle(env: Envelope) -> Envelope:
        if env.type != MessageType.REFLEXION_REQUEST.value:
            return _err(env, "reflexion", f"unexpected type {env.type}")
        critique = reflexion.critique(
            task_dump=env.payload["task_dump"],
            previous_report=env.payload["previous_report"],
            diff=env.payload.get("diff", ""),
            test_output=env.payload.get("test_output", ""),
        )
        return Envelope(
            type=MessageType.REFLEXION_RESPONSE.value,
            from_="reflexion",
            to=env.from_,
            correlation_id=env.id,
            run_id=env.run_id,
            payload={"critique": critique},
        )

    return handle


def curator_handler(curator: Curator, repo: Path) -> Callable[[Envelope], Envelope]:
    def handle(env: Envelope) -> Envelope:
        if env.type != MessageType.CURATE_REQUEST.value:
            return _err(env, "curator", f"unexpected type {env.type}")
        event = EvolutionEvent.model_validate(env.payload["event"])
        out = curator.curate(event=event, repo_root=repo)
        return Envelope(
            type=MessageType.CURATE_RESPONSE.value,
            from_="curator",
            to=env.from_,
            correlation_id=env.id,
            run_id=env.run_id,
            payload={"gene": out.gene.model_dump(), "capsule": out.capsule.model_dump()},
        )

    return handle


def worker_handler(
    worker: Worker, wm: WorktreeManager, cfg: WorkerConfig
) -> Callable[[Envelope], Envelope]:
    """Stateful worker handler: creates a worktree, runs the tool-use loop,
    commits, and returns the report. The worker keeps no state between
    envelopes — each TASK_ASSIGN spawns a fresh worktree."""

    def handle(env: Envelope) -> Envelope:
        if env.type != MessageType.TASK_ASSIGN.value:
            return _err(env, env.to, f"unexpected type {env.type}")
        task = Task.model_validate(env.payload["task"])
        reflexion = env.payload.get("reflexion")
        wt = wm.create(task.id)
        try:
            report = worker.run(task=task, worktree=wt, reflexion=reflexion)
            from ..agents.worker import verify

            passed, tail = verify(cfg.test_cmd, wt)
            report.tests_passing = passed
            report.test_output_tail = tail
            if not passed and report.status == "complete":
                report.status = "failed"
                report.blockers.append(
                    "Worker self-reported complete but final test verification failed."
                )
            sha = wt.commit_all(f"autonomouse: {task.id}")
            return Envelope(
                type=MessageType.TASK_REPORT.value,
                from_=env.to,
                to=env.from_,
                correlation_id=env.id,
                run_id=env.run_id,
                payload={
                    "report": report.model_dump(),
                    "diff": wt.diff(),
                    "commit_sha": sha,
                },
            )
        finally:
            wm.remove(wt, keep_branch=True)

    return handle
