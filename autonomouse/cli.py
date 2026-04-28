"""CLI entry point: `autonomouse run --repo PATH --goal "..."`."""

from __future__ import annotations

from pathlib import Path

import typer
from rich.console import Console

from .core.config import Config
from .core.orchestrator import Orchestrator, RunOptions

app = typer.Typer(
    add_completion=False,
    help="Planner-Worker-Judge-Curator multi-agent system with self-improvement.",
)
console = Console()


@app.command()
def run(
    repo: Path = typer.Option(..., "--repo", "-r", help="Path to the target git repository."),
    goal: str = typer.Option(..., "--goal", "-g", help="High-level goal for the run."),
    test_cmd: str = typer.Option(
        "", "--test-cmd", "-t", help="Test/build command run in each worker's worktree."
    ),
    max_cycles: int = typer.Option(0, "--max-cycles", help="Override AUTONOMOUSE_MAX_CYCLES."),
    max_workers: int = typer.Option(
        0, "--max-workers", help="Override AUTONOMOUSE_MAX_PARALLEL_WORKERS."
    ),
    no_curate: bool = typer.Option(False, "--no-curate", help="Skip the Curator on DONE."),
) -> None:
    """Run a planner-worker-judge cycle on REPO toward GOAL."""
    cfg = Config.load()
    if max_cycles:
        cfg = _replace(cfg, max_cycles=max_cycles)
    if max_workers:
        cfg = _replace(cfg, max_parallel_workers=max_workers)

    orch = Orchestrator(cfg, console=console)
    event = orch.run(
        RunOptions(
            repo=repo.resolve(),
            goal=goal,
            test_cmd=test_cmd,
            auto_curate=not no_curate,
        )
    )
    if event.final_status != "DONE":
        raise typer.Exit(code=1 if event.final_status == "BLOCKED" else 2)


@app.command()
def genes(
    query: str = typer.Argument("", help="Search string. Empty = list latest."),
    limit: int = typer.Option(10, "--limit", "-n"),
) -> None:
    """List genes in the local store, ranked by GDI."""
    from .memory.store import Store

    cfg = Config.load()
    store = Store(cfg.data_dir / "store.sqlite")
    try:
        results = store.search_genes(query or " ", limit=limit)
        if not results:
            console.print("[yellow](no genes yet — run something successfully first)[/]")
            return
        for r in results:
            console.print(
                f"[bold]{r['id']}[/]  gdi={r['gdi']}  intent={r['intent']}\n"
                f"  {r['title']}\n  triggers: {r['triggers']}\n"
            )
    finally:
        store.close()


def _replace(cfg: Config, **kwargs: object) -> Config:
    from dataclasses import replace

    return replace(cfg, **kwargs)


if __name__ == "__main__":
    app()
