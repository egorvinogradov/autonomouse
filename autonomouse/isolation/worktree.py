"""Git worktree isolation per worker.

Each worker gets its own checkout off a snapshot branch so they cannot see
or stomp on each other's edits. When the run finishes the branches are
preserved (under `autonomouse/<run-id>/<task-id>`) for human review.
"""

from __future__ import annotations

import shutil
import subprocess
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator


class GitError(RuntimeError):
    pass


def _run(cmd: list[str], cwd: Path | None = None, check: bool = True) -> subprocess.CompletedProcess:
    proc = subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
    )
    if check and proc.returncode != 0:
        raise GitError(
            f"$ {' '.join(cmd)}\n[exit {proc.returncode}]\nstdout: {proc.stdout}\nstderr: {proc.stderr}"
        )
    return proc


@dataclass
class Worktree:
    path: Path
    branch: str
    base_sha: str

    def shell(self, command: str, timeout: int = 600) -> subprocess.CompletedProcess:
        """Run a shell command inside the worktree."""
        return subprocess.run(
            command,
            cwd=str(self.path),
            shell=True,
            capture_output=True,
            text=True,
            timeout=timeout,
        )

    def diff(self) -> str:
        return _run(["git", "diff", self.base_sha, "HEAD"], cwd=self.path).stdout

    def diff_stat(self) -> str:
        return _run(
            ["git", "diff", "--stat", self.base_sha, "HEAD"], cwd=self.path
        ).stdout.strip()

    def status(self) -> str:
        return _run(["git", "status", "--porcelain"], cwd=self.path).stdout

    def commit_all(self, message: str) -> str:
        _run(["git", "add", "-A"], cwd=self.path)
        status = _run(["git", "status", "--porcelain"], cwd=self.path).stdout.strip()
        if not status:
            return ""
        _run(
            ["git", "-c", "user.email=autonomouse@local", "-c", "user.name=autonomouse",
             "commit", "-m", message],
            cwd=self.path,
        )
        return _run(["git", "rev-parse", "HEAD"], cwd=self.path).stdout.strip()


class WorktreeManager:
    """Manages a pool of worker worktrees rooted in a single repo."""

    def __init__(self, repo_root: Path, run_id: str, base_dir: Path) -> None:
        self.repo_root = repo_root.resolve()
        self.run_id = run_id
        self.base_dir = base_dir / "worktrees" / run_id
        self.base_dir.mkdir(parents=True, exist_ok=True)
        if not (self.repo_root / ".git").exists():
            raise GitError(f"{self.repo_root} is not a git repo")
        self.base_sha = _run(["git", "rev-parse", "HEAD"], cwd=self.repo_root).stdout.strip()

    def create(self, task_id: str) -> Worktree:
        branch = f"autonomouse/{self.run_id}/{task_id}"
        wt_path = self.base_dir / task_id
        if wt_path.exists():
            shutil.rmtree(wt_path)
        _run(
            ["git", "worktree", "add", "-b", branch, str(wt_path), self.base_sha],
            cwd=self.repo_root,
        )
        return Worktree(path=wt_path, branch=branch, base_sha=self.base_sha)

    def remove(self, wt: Worktree, *, keep_branch: bool = True) -> None:
        try:
            _run(["git", "worktree", "remove", "--force", str(wt.path)], cwd=self.repo_root)
        except GitError:
            shutil.rmtree(wt.path, ignore_errors=True)
        if not keep_branch:
            _run(["git", "branch", "-D", wt.branch], cwd=self.repo_root, check=False)

    @contextmanager
    def worktree_for(self, task_id: str, *, keep_branch: bool = True) -> Iterator[Worktree]:
        wt = self.create(task_id)
        try:
            yield wt
        finally:
            self.remove(wt, keep_branch=keep_branch)
