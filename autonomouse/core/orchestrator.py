"""Orchestrator that drives every agent over the local A2A bus.

Wire diagram per cycle:

  orchestrator ──plan.request──▶  planner          (HTTP)
  orchestrator ──task.assign───▶  worker-<task-id> (HTTP, parallel)
  orchestrator ──verdict.request▶ judge            (HTTP)
  orchestrator ──reflexion.request▶ reflexion       (HTTP, on RETRY)
  orchestrator ──curate.request──▶ curator         (HTTP, on DONE)
  orchestrator ──fetch / publish / report ─▶ bus    (GEP endpoints)
"""

from __future__ import annotations

import json
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from rich.console import Console

from ..a2a import A2AClient, A2AServer, Bus, Envelope
from ..a2a.handlers import (
    curator_handler,
    judge_handler,
    planner_handler,
    reflexion_handler,
    worker_handler,
)
from ..a2a.protocol import HelloPayload, MessageType
from ..agents.curator import Curator, Reflexion
from ..agents.judge import Judge
from ..agents.planner import Planner
from ..agents.worker import Worker, WorkerConfig
from ..core.config import Config
from ..core.llm import LLM
from ..core.types import (
    Capsule,
    EvolutionEvent,
    Gene,
    JudgeDecision,
    JudgeVerdict,
    Plan,
    Task,
    WorkerReport,
)
from ..isolation.worktree import WorktreeManager, _run as git_run
from ..memory.store import Store


@dataclass
class RunOptions:
    repo: Path
    goal: str
    test_cmd: str
    run_id: str = ""
    auto_curate: bool = True


class Orchestrator:
    def __init__(self, cfg: Config, console: Console | None = None) -> None:
        self.cfg = cfg
        self.console = console or Console()

    def run(self, opts: RunOptions) -> EvolutionEvent:
        run_id = opts.run_id or self._mint_run_id()
        run_dir = self.cfg.data_dir / "runs" / run_id
        run_dir.mkdir(parents=True, exist_ok=True)

        store = Store(self.cfg.data_dir / "store.sqlite")
        bus = Bus(store=store, console=self.console)
        server = A2AServer(bus)
        server.start()

        llm = LLM(api_key=self.cfg.anthropic_api_key, default_model=self.cfg.model_default)
        wm = WorktreeManager(opts.repo, run_id, self.cfg.data_dir)
        worker_cfg = WorkerConfig(test_cmd=opts.test_cmd)

        bus.register_agent(
            "planner",
            planner_handler(Planner(llm, self.cfg.model_planner), opts.repo),
            role="planner",
            capabilities=["plan", "replan"],
        )
        bus.register_agent(
            "judge",
            judge_handler(Judge(llm, self.cfg.model_judge)),
            role="judge",
            capabilities=["evaluate"],
        )
        bus.register_agent(
            "reflexion",
            reflexion_handler(Reflexion(llm, self.cfg.model_worker)),
            role="reflexion",
            capabilities=["critique"],
        )
        bus.register_agent(
            "curator",
            curator_handler(Curator(llm, self.cfg.model_curator), opts.repo),
            role="curator",
            capabilities=["curate"],
        )

        client = A2AClient(server.url)
        client.hello(
            HelloPayload(
                name="orchestrator",
                role="orchestrator",
                inbox="(driver)",
                capabilities=["drive"],
                env={"repo": str(opts.repo), "run_id": run_id},
            )
        )

        event = EvolutionEvent(
            run_id=run_id,
            goal=opts.goal,
            repo=str(opts.repo.resolve()),
        )
        try:
            self._log(f"[bold cyan]autonomouse[/] run [bold]{run_id}[/] on [bold]{opts.repo}[/]")
            self._log(f"bus: [dim]{server.url}[/]")
            self._log(f"goal: {opts.goal}")

            precedents = client.fetch(opts.goal, limit=3).genes
            if precedents:
                self._log(f"Fetched {len(precedents)} precedent gene(s):")
                for p in precedents:
                    self._log(f"  - {p['id']} (gdi={p['gdi']}): {p['title']}")

            plan = self._req_plan(client, run_id, opts.goal, precedents=precedents)
            event.plans.append(plan)
            self._dump(run_dir / "plan_1.json", plan.model_dump())
            self._log_plan(plan)

            previous_attempts: dict[str, tuple[WorkerReport, str, str]] = {}
            verdict: JudgeVerdict | None = None

            for cycle in range(1, self.cfg.max_cycles + 1):
                event.cycles = cycle
                self._log(f"\n[bold]── Cycle {cycle}/{self.cfg.max_cycles} ──[/]")

                if cycle == 1:
                    tasks_to_run = plan.tasks
                else:
                    assert verdict is not None
                    if verdict.decision == JudgeDecision.RETRY:
                        retry_set = set(verdict.retry_tasks)
                        tasks_to_run = [t for t in plan.tasks if t.id in retry_set]
                    elif verdict.decision == JudgeDecision.REPLAN:
                        plan = self._req_plan(
                            client,
                            run_id,
                            opts.goal,
                            precedents=precedents,
                            replan_feedback=verdict.feedback_for_planner,
                        )
                        event.plans.append(plan)
                        self._dump(run_dir / f"plan_{cycle}.json", plan.model_dump())
                        self._log_plan(plan)
                        previous_attempts.clear()
                        tasks_to_run = plan.tasks
                    else:
                        break

                self._register_workers(bus, tasks_to_run, llm, wm, worker_cfg)

                reflexions = self._gather_reflexions(
                    client, run_id, tasks_to_run, previous_attempts
                )

                reports = self._dispatch_workers(
                    client, run_id, tasks_to_run, reflexions, run_dir, cycle
                )
                event.worker_reports = self._merge_reports(event.worker_reports, reports)
                self._dump(
                    run_dir / f"reports_{cycle}.json",
                    [r.model_dump() for r in reports],
                )

                verdict = self._req_verdict(
                    client, run_id, opts.goal, plan, event.worker_reports, cycle
                )
                event.verdicts.append(verdict)
                self._dump(run_dir / f"verdict_{cycle}.json", verdict.model_dump())
                self._log(
                    f"[bold]Judge:[/] [yellow]{verdict.decision.value}[/] — {verdict.reasoning[:200]}"
                )

                if verdict.decision == JudgeDecision.DONE:
                    event.final_status = "DONE"
                    break
                if verdict.decision == JudgeDecision.BLOCKED:
                    event.final_status = "BLOCKED"
                    break

                for r in reports:
                    diff = self._read_diff(wm, r) or ""
                    previous_attempts[r.task_id] = (r, diff, r.test_output_tail)
            else:
                event.final_status = "BLOCKED"

            event.tokens_in = llm.usage.input_tokens
            event.tokens_out = llm.usage.output_tokens
            event.finished_at = datetime.now(timezone.utc).isoformat()

            if event.final_status == "DONE" and opts.auto_curate:
                try:
                    gene, capsule = self._req_curate(client, run_id, event)
                    client.publish(gene, capsule)
                    event.gene_id = gene.id
                    event.capsule_id = capsule.id
                    self._log(
                        f"[green]Published gene[/] {gene.id} + capsule {capsule.id} "
                        f"(conf={capsule.confidence})"
                    )
                except Exception as e:
                    self._log(f"[red]Curation failed:[/] {e}")

            store.save_event(event)
            self._dump(run_dir / "event.json", event.model_dump())
            self._dump(run_dir / "envelope_log.json", client.envelope_log())
            self._summary(event)
            return event
        finally:
            try:
                client.close()
            finally:
                server.stop()
                store.close()

    # ── A2A request helpers ─────────────────────────────────────────────────

    def _req_plan(
        self,
        client: A2AClient,
        run_id: str,
        goal: str,
        *,
        precedents: list[dict] | None = None,
        replan_feedback: str | None = None,
    ) -> Plan:
        env = Envelope(
            type=MessageType.PLAN_REQUEST.value,
            from_="orchestrator",
            to="planner",
            run_id=run_id,
            payload={
                "goal": goal,
                "precedents": precedents or [],
                "replan_feedback": replan_feedback,
            },
        )
        resp = client.send(env)
        if resp.type == MessageType.ERROR.value:
            raise RuntimeError(f"planner error: {resp.payload}")
        return Plan.model_validate(resp.payload["plan"])

    def _req_verdict(
        self,
        client: A2AClient,
        run_id: str,
        goal: str,
        plan: Plan,
        reports: list[WorkerReport],
        cycle: int,
    ) -> JudgeVerdict:
        env = Envelope(
            type=MessageType.VERDICT_REQUEST.value,
            from_="orchestrator",
            to="judge",
            run_id=run_id,
            payload={
                "goal": goal,
                "plan": plan.model_dump(),
                "reports": [r.model_dump() for r in reports],
                "cycle": cycle,
                "max_cycles": self.cfg.max_cycles,
            },
        )
        resp = client.send(env)
        if resp.type == MessageType.ERROR.value:
            raise RuntimeError(f"judge error: {resp.payload}")
        return JudgeVerdict.model_validate(resp.payload["verdict"])

    def _req_curate(
        self, client: A2AClient, run_id: str, event: EvolutionEvent
    ) -> tuple[Gene, Capsule]:
        env = Envelope(
            type=MessageType.CURATE_REQUEST.value,
            from_="orchestrator",
            to="curator",
            run_id=run_id,
            payload={"event": event.model_dump()},
        )
        resp = client.send(env)
        if resp.type == MessageType.ERROR.value:
            raise RuntimeError(f"curator error: {resp.payload}")
        return (
            Gene.model_validate(resp.payload["gene"]),
            Capsule.model_validate(resp.payload["capsule"]),
        )

    def _req_reflexion(
        self,
        client: A2AClient,
        run_id: str,
        task: Task,
        prev: tuple[WorkerReport, str, str],
    ) -> str:
        prev_report, diff, test_tail = prev
        env = Envelope(
            type=MessageType.REFLEXION_REQUEST.value,
            from_="orchestrator",
            to="reflexion",
            run_id=run_id,
            payload={
                "task_dump": task.model_dump_json(),
                "previous_report": prev_report.model_dump_json(),
                "diff": diff,
                "test_output": test_tail,
            },
        )
        resp = client.send(env)
        if resp.type == MessageType.ERROR.value:
            raise RuntimeError(f"reflexion error: {resp.payload}")
        return resp.payload["critique"]

    def _gather_reflexions(
        self,
        client: A2AClient,
        run_id: str,
        tasks: list[Task],
        previous: dict[str, tuple[WorkerReport, str, str]],
    ) -> dict[str, str]:
        out: dict[str, str] = {}
        for t in tasks:
            if t.id in previous:
                out[t.id] = self._req_reflexion(client, run_id, t, previous[t.id])
        return out

    # ── workers ─────────────────────────────────────────────────────────────

    def _register_workers(
        self,
        bus: Bus,
        tasks: list[Task],
        llm: LLM,
        wm: WorktreeManager,
        cfg: WorkerConfig,
    ) -> None:
        for t in tasks:
            agent_id = f"worker-{t.id}"
            if agent_id in {a["id"] for a in bus.agents()}:
                continue
            worker = Worker(llm, self.cfg.model_worker, cfg)
            bus.register_agent(
                agent_id,
                worker_handler(worker, wm, cfg),
                role="worker",
                capabilities=["execute"],
            )

    def _dispatch_workers(
        self,
        client: A2AClient,
        run_id: str,
        tasks: list[Task],
        reflexions: dict[str, str],
        run_dir: Path,
        cycle: int,
    ) -> list[WorkerReport]:
        if len(tasks) > self.cfg.max_parallel_workers:
            self._log(
                f"[yellow]{len(tasks)} tasks > max_parallel_workers="
                f"{self.cfg.max_parallel_workers}; batching.[/]"
            )

        reports: list[WorkerReport] = []
        for i in range(0, len(tasks), self.cfg.max_parallel_workers):
            batch = tasks[i : i + self.cfg.max_parallel_workers]
            with ThreadPoolExecutor(max_workers=len(batch)) as pool:
                futures = {
                    pool.submit(
                        self._dispatch_one_worker,
                        client,
                        run_id,
                        task,
                        reflexions.get(task.id),
                        run_dir,
                        cycle,
                    ): task
                    for task in batch
                }
                for fut in as_completed(futures):
                    task = futures[fut]
                    try:
                        reports.append(fut.result())
                    except Exception as e:
                        reports.append(
                            WorkerReport(
                                task_id=task.id,
                                status="failed",
                                blockers=[f"Worker raised {type(e).__name__}: {e}"],
                            )
                        )
        return reports

    def _dispatch_one_worker(
        self,
        client: A2AClient,
        run_id: str,
        task: Task,
        reflexion: str | None,
        run_dir: Path,
        cycle: int,
    ) -> WorkerReport:
        worker_dir = run_dir / "workers" / task.id
        worker_dir.mkdir(parents=True, exist_ok=True)
        if reflexion:
            (worker_dir / f"reflexion_cycle{cycle}.md").write_text(
                reflexion, encoding="utf-8"
            )

        env = Envelope(
            type=MessageType.TASK_ASSIGN.value,
            from_="orchestrator",
            to=f"worker-{task.id}",
            run_id=run_id,
            payload={"task": task.model_dump(), "reflexion": reflexion},
        )
        resp = client.send(env)
        if resp.type == MessageType.ERROR.value:
            raise RuntimeError(f"worker error: {resp.payload}")
        report = WorkerReport.model_validate(resp.payload["report"])
        diff = resp.payload.get("diff", "")
        sha = resp.payload.get("commit_sha", "")
        (worker_dir / f"diff_cycle{cycle}.patch").write_text(diff, encoding="utf-8")
        (worker_dir / f"report_cycle{cycle}.json").write_text(
            report.model_dump_json(indent=2), encoding="utf-8"
        )
        self._log(
            f"  [bold]{task.id}[/] → [green]{report.status}[/] "
            f"tests={'pass' if report.tests_passing else 'FAIL'} "
            f"branch={report.branch} {('sha=' + sha[:7]) if sha else '(no changes)'}"
        )
        return report

    # ── helpers ─────────────────────────────────────────────────────────────

    @staticmethod
    def _mint_run_id() -> str:
        return (
            datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
            + "-"
            + uuid.uuid4().hex[:6]
        )

    @staticmethod
    def _merge_reports(
        existing: list[WorkerReport], new: list[WorkerReport]
    ) -> list[WorkerReport]:
        by_id = {r.task_id: r for r in existing}
        for r in new:
            by_id[r.task_id] = r
        return list(by_id.values())

    @staticmethod
    def _read_diff(wm: WorktreeManager, r: WorkerReport) -> str:
        try:
            return git_run(["git", "diff", wm.base_sha, r.branch], cwd=wm.repo_root).stdout
        except Exception:
            return ""

    def _log(self, msg: str) -> None:
        self.console.log(msg)

    def _log_plan(self, plan: Plan) -> None:
        self._log(f"[bold]Plan:[/] {plan.goal_summary} ({plan.execution_order})")
        for t in plan.tasks:
            self._log(f"  - {t.id} [{t.estimated_complexity}] {t.description}")
            self._log(f"    scope: {t.scope}")

    def _dump(self, path: Path, payload: object) -> None:
        path.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")

    def _summary(self, event: EvolutionEvent) -> None:
        self._log("\n[bold]── Summary ──[/]")
        self._log(f"status: [bold]{event.final_status}[/]  cycles: {event.cycles}")
        self._log(
            f"tokens: in={event.tokens_in:,} out={event.tokens_out:,}  "
            f"reports: {len(event.worker_reports)}"
        )
        for r in event.worker_reports:
            self._log(
                f"  - {r.task_id}: {r.status} "
                f"(tests={'pass' if r.tests_passing else 'fail'}) branch={r.branch}"
            )
        self._log(
            "\n[bold yellow]Human review required[/]: inspect the per-task branches "
            "(prefix `autonomouse/<run-id>/`) before merging."
        )
