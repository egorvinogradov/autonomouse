"""Test/build verification runner."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path


@dataclass
class TestResult:
    passed: bool
    exit_code: int
    output_tail: str
    duration_s: float


def run_tests(cmd: str, cwd: Path, *, timeout: int = 1800, tail_lines: int = 200) -> TestResult:
    if not cmd.strip():
        return TestResult(passed=True, exit_code=0, output_tail="(no test command)", duration_s=0.0)

    import time

    t0 = time.time()
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(cwd),
            shell=True,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as e:
        return TestResult(
            passed=False,
            exit_code=-1,
            output_tail=f"(test command timed out after {timeout}s)\n{(e.stdout or '')[-2000:]}",
            duration_s=time.time() - t0,
        )

    out = (proc.stdout or "") + (proc.stderr or "")
    lines = out.splitlines()
    tail = "\n".join(lines[-tail_lines:])
    return TestResult(
        passed=proc.returncode == 0,
        exit_code=proc.returncode,
        output_tail=tail,
        duration_s=time.time() - t0,
    )
