"""Smoke tests that exercise everything except the network-bound LLM calls."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from autonomouse.core.types import (
    Capsule,
    EvolutionEvent,
    Gene,
    JudgeDecision,
    JudgeVerdict,
    Plan,
    Task,
    WorkerReport,
)
from autonomouse.isolation.worktree import WorktreeManager
from autonomouse.memory.store import Store, env_fingerprint
from autonomouse.prompts import load


def test_prompts_loadable() -> None:
    for name in ("planner", "worker", "judge", "curator", "reflexion"):
        text = load(name)
        assert len(text) > 100, f"{name} prompt looks empty"


def test_plan_scope_conflict_detection() -> None:
    plan = Plan(
        goal_summary="x",
        tasks=[
            Task(id="t1", description="a", scope=["src/a.py"], success_criteria="y"),
            Task(id="t2", description="b", scope=["src/a.py"], success_criteria="y"),
        ],
    )
    conflicts = plan.validate_scopes()
    assert len(conflicts) == 1 and "src/a.py" in conflicts[0]


def test_plan_no_conflict() -> None:
    plan = Plan(
        goal_summary="x",
        tasks=[
            Task(id="t1", description="a", scope=["src/a.py"], success_criteria="y"),
            Task(id="t2", description="b", scope=["src/b.py"], success_criteria="y"),
        ],
    )
    assert plan.validate_scopes() == []


def test_store_roundtrip(tmp_path: Path) -> None:
    store = Store(tmp_path / "store.sqlite")
    try:
        gene = Gene(
            id="gene_test_1",
            intent="repair",
            title="Add input validation to POST endpoints",
            preconditions=["endpoint accepts unvalidated body"],
            constraints=["no breaking changes"],
            validation_steps=["pytest -q"],
        )
        capsule = Capsule(
            id="cap_test_1",
            gene_id=gene.id,
            triggers=["missing input validation"],
            confidence=0.8,
            blast_radius="low",
            env_fingerprint="sha256:abc",
        )
        store.save_gene(gene, triggers=capsule.triggers, quality=0.7)
        store.save_capsule(capsule)
        results = store.search_genes("input validation")
        assert any(r["id"] == gene.id for r in results)
        assert results[0]["gdi"] > 0

        event = EvolutionEvent(run_id="r1", goal="g", repo="/tmp/r")
        event.final_status = "DONE"
        store.save_event(event)
    finally:
        store.close()


def test_judge_verdict_serialises() -> None:
    v = JudgeVerdict(decision=JudgeDecision.RETRY, reasoning="x", retry_tasks=["t1"])
    dumped = v.model_dump_json()
    assert "RETRY" in dumped


@pytest.fixture()
def tiny_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "demo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "t@t"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=repo, check=True)
    (repo / "hello.txt").write_text("hi", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)
    return repo


def test_worktree_manager(tiny_repo: Path, tmp_path: Path) -> None:
    wm = WorktreeManager(tiny_repo, run_id="r1", base_dir=tmp_path / "data")
    wt = wm.create("t1")
    try:
        assert wt.path.exists()
        assert (wt.path / "hello.txt").read_text() == "hi"
        (wt.path / "hello.txt").write_text("howdy", encoding="utf-8")
        sha = wt.commit_all("test change")
        assert sha
        assert "hello.txt" in wt.diff_stat()
    finally:
        wm.remove(wt, keep_branch=True)


def test_worker_report_roundtrip() -> None:
    r = WorkerReport(task_id="t1", status="complete", tests_passing=True)
    parsed = WorkerReport.model_validate_json(r.model_dump_json())
    assert parsed.task_id == "t1"


def test_env_fingerprint(tiny_repo: Path) -> None:
    fp = env_fingerprint(tiny_repo)
    assert fp.startswith("sha256:")
    assert len(fp) > 20
