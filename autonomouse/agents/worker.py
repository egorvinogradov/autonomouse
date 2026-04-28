"""Worker agent — executes one task inside a git worktree using a tool-use loop."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from anthropic import Anthropic

from ..core.llm import LLM, TokenUsage
from ..core.types import Task, WorkerReport
from ..isolation.worktree import Worktree
from ..prompts import load
from ..verification.runner import run_tests


WORKER_TOOLS: list[dict] = [
    {
        "name": "shell",
        "description": (
            "Run a shell command inside the worker's git worktree. "
            "Use it to read files, run tests/builds, run git diff. "
            "Output is truncated to ~4000 chars."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "command": {"type": "string"},
                "timeout_s": {"type": "integer", "default": 600},
            },
            "required": ["command"],
        },
    },
    {
        "name": "edit_file",
        "description": (
            "Write the full contents of a file inside the worktree. "
            "Use this to create or completely overwrite a file. "
            "The path MUST be inside the assigned scope."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "contents": {"type": "string"},
            },
            "required": ["path", "contents"],
        },
    },
    {
        "name": "patch_file",
        "description": (
            "Apply a string replacement to an existing file. "
            "old_string must occur exactly once and must be unique."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "old_string": {"type": "string"},
                "new_string": {"type": "string"},
            },
            "required": ["path", "old_string", "new_string"],
        },
    },
    {
        "name": "emit_report",
        "description": "Emit the final completion report. Call this exactly once when finished or blocked.",
        "input_schema": WorkerReport.model_json_schema(),
    },
]


@dataclass
class WorkerConfig:
    test_cmd: str
    max_tool_iterations: int = 30
    max_tokens_per_call: int = 8192


class ScopeViolation(Exception):
    pass


def _in_scope(rel_path: str, scope: list[str]) -> bool:
    p = rel_path.lstrip("./").rstrip("/")
    for s in scope:
        s_norm = s.lstrip("./").rstrip("/")
        if p == s_norm or p.startswith(s_norm + "/"):
            return True
    return False


def _truncate(s: str, n: int = 4000) -> str:
    if len(s) <= n:
        return s
    half = n // 2
    return s[:half] + f"\n... [truncated {len(s) - n} chars] ...\n" + s[-half:]


class Worker:
    """Runs a tool-use loop until Claude calls `emit_report`."""

    def __init__(self, llm: LLM, model: str, cfg: WorkerConfig) -> None:
        self.llm = llm
        self.model = model
        self.cfg = cfg
        self.system = load("worker")
        self._client: Anthropic = llm._client  # reuse the underlying SDK

    def run(
        self,
        *,
        task: Task,
        worktree: Worktree,
        reflexion: str | None = None,
    ) -> WorkerReport:
        user_prompt = self._render_user_prompt(task, worktree, reflexion)
        messages: list[dict] = [{"role": "user", "content": user_prompt}]
        report: WorkerReport | None = None

        for _ in range(self.cfg.max_tool_iterations):
            create_kwargs: dict = {
                "model": self.model,
                "max_tokens": self.cfg.max_tokens_per_call,
                "temperature": 0.2,
                "system": self.system,
                "tools": WORKER_TOOLS,
                "messages": messages,
            }
            try:
                resp = self._client.messages.create(**create_kwargs)
            except Exception as e:  # noqa: BLE001
                msg = str(e).lower()
                if "temperature" in msg and "deprecated" in msg:
                    create_kwargs.pop("temperature", None)
                    resp = self._client.messages.create(**create_kwargs)
                else:
                    raise
            self.llm.usage.add(TokenUsage(resp.usage.input_tokens, resp.usage.output_tokens))

            messages.append({"role": "assistant", "content": resp.content})

            tool_uses = [b for b in resp.content if getattr(b, "type", None) == "tool_use"]
            if not tool_uses:
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "You produced no tool call. You MUST either continue with shell/edit "
                            "tools or emit your final completion via `emit_report`."
                        ),
                    }
                )
                continue

            tool_results: list[dict] = []
            for tu in tool_uses:
                if tu.name == "emit_report":
                    try:
                        report = WorkerReport.model_validate(tu.input)
                        report.task_id = task.id
                        report.branch = worktree.branch
                        report.diff_stats = worktree.diff_stat()
                        return report
                    except Exception as e:
                        tool_results.append(
                            {
                                "type": "tool_result",
                                "tool_use_id": tu.id,
                                "content": f"Report failed validation: {e}. Re-emit.",
                                "is_error": True,
                            }
                        )
                        continue

                content, is_error = self._dispatch(tu.name, tu.input, task, worktree)
                tool_results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": tu.id,
                        "content": content,
                        "is_error": is_error,
                    }
                )

            messages.append({"role": "user", "content": tool_results})

        return WorkerReport(
            task_id=task.id,
            status="failed",
            blockers=[
                f"Worker exhausted {self.cfg.max_tool_iterations} tool iterations without completion."
            ],
            branch=worktree.branch,
            diff_stats=worktree.diff_stat(),
        )

    def _render_user_prompt(
        self, task: Task, worktree: Worktree, reflexion: str | None
    ) -> str:
        parts = [
            "## Your task",
            f"**id**: {task.id}",
            f"**description**: {task.description}",
            f"**scope** (you may ONLY edit these): {json.dumps(task.scope)}",
            f"**success_criteria**: {task.success_criteria}",
            f"**context**: {task.context or '(none)'}",
            "",
            "## Environment",
            f"- worktree root: `{worktree.path}` (your shell cwd)",
            f"- branch: `{worktree.branch}`",
            f"- test command: `{self.cfg.test_cmd}`",
            "",
            "Run the test command after every change. When success criteria are met, "
            "call `emit_report` with `status='complete'` and `tests_passing=True`.",
        ]
        if reflexion:
            parts.extend(["", "## Reflexion (your previous attempt failed — read this first)", reflexion])
        return "\n".join(parts)

    def _dispatch(
        self, name: str, args: dict[str, Any], task: Task, wt: Worktree
    ) -> tuple[str, bool]:
        try:
            if name == "shell":
                return self._tool_shell(args, wt)
            if name == "edit_file":
                return self._tool_edit_file(args, task, wt)
            if name == "patch_file":
                return self._tool_patch_file(args, task, wt)
            return (f"Unknown tool: {name}", True)
        except ScopeViolation as e:
            return (f"SCOPE VIOLATION: {e}. Stay within {task.scope}.", True)
        except Exception as e:
            return (f"Tool error: {type(e).__name__}: {e}", True)

    def _tool_shell(self, args: dict[str, Any], wt: Worktree) -> tuple[str, bool]:
        cmd = args["command"]
        timeout = int(args.get("timeout_s", 600))
        proc = wt.shell(cmd, timeout=timeout)
        body = (
            f"$ {cmd}\n[exit {proc.returncode}]\n"
            f"--- stdout ---\n{_truncate(proc.stdout or '')}\n"
            f"--- stderr ---\n{_truncate(proc.stderr or '')}"
        )
        return (body, proc.returncode != 0)

    def _tool_edit_file(
        self, args: dict[str, Any], task: Task, wt: Worktree
    ) -> tuple[str, bool]:
        path = args["path"]
        if not _in_scope(path, task.scope):
            raise ScopeViolation(f"Path '{path}' is outside scope")
        target = (wt.path / path).resolve()
        if os.path.commonpath([str(target), str(wt.path.resolve())]) != str(wt.path.resolve()):
            raise ScopeViolation(f"Path '{path}' escapes worktree")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(args["contents"], encoding="utf-8")
        return (f"Wrote {len(args['contents'])} chars to {path}", False)

    def _tool_patch_file(
        self, args: dict[str, Any], task: Task, wt: Worktree
    ) -> tuple[str, bool]:
        path = args["path"]
        if not _in_scope(path, task.scope):
            raise ScopeViolation(f"Path '{path}' is outside scope")
        target = (wt.path / path).resolve()
        if not target.exists():
            return (f"File does not exist: {path}", True)
        if os.path.commonpath([str(target), str(wt.path.resolve())]) != str(wt.path.resolve()):
            raise ScopeViolation(f"Path '{path}' escapes worktree")
        original = target.read_text(encoding="utf-8")
        old, new = args["old_string"], args["new_string"]
        count = original.count(old)
        if count == 0:
            return (f"old_string not found in {path}", True)
        if count > 1:
            return (
                f"old_string occurs {count} times in {path}; make it unique by adding context.",
                True,
            )
        target.write_text(original.replace(old, new, 1), encoding="utf-8")
        return (f"Patched {path}", False)


def verify(cmd: str, wt: Worktree) -> tuple[bool, str]:
    """Convenience: run the test command in the worker's worktree."""
    res = run_tests(cmd, wt.path)
    return res.passed, res.output_tail
