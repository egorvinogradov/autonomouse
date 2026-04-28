# autonomouse

A planner–worker–judge–curator multi-agent system for autonomous coding tasks, with a built-in self-improvement loop (Gene/Capsule store, GEP-style).

Inspired by Cursor's FastRender experiment, Composio Agent Orchestrator, GEPA, Reflexion, and the GEP protocol from [opengep.com](https://opengep.com).

## Architecture

```
HUMAN
  │  goal
  ▼
PLANNER ──▶ tasks (non-overlapping file scopes)
  │
  ├─▶ WORKER 1 (git worktree, own branch)
  ├─▶ WORKER 2 (git worktree, own branch)
  └─▶ WORKER N (git worktree, own branch)
        │   compile/test at every step
        ▼
       JUDGE
        │
        ├─ DONE      ──▶ CURATOR ──▶ Gene/Capsule store ──▶ HUMAN review
        ├─ REPLAN    ──▶ Planner (with feedback)
        ├─ RETRY     ──▶ Worker (with Reflexion critique)
        └─ BLOCKED   ──▶ HUMAN
```

### Roles

- **Planner** — decomposes a goal into atomic, parallelizable tasks with non-overlapping file scopes.
- **Worker** — executes one task in an isolated git worktree, testing at every step.
- **Judge** — evaluates the cycle and decides DONE / REPLAN / RETRY / BLOCKED.
- **Curator** — on DONE, packages what worked into a `Gene` (reusable strategy) + `Capsule` (proven artifact) and stores it for future runs.
- **Reflexion** — on RETRY, the worker first writes a verbal critique of its previous attempt.

## Guardrails (hardcoded)

- **≤ 4 parallel workers** per cycle (degradation past 4 per Google DeepMind).
- **Non-overlapping file scopes** validated before workers spawn.
- **Test-at-every-step** required by the worker prompt.
- **Hard token budget** per run (env: `AUTONOMOUSE_MAX_TOKENS_PER_RUN`).
- **Hard cycle cap** (default 3) — Judge escalates to BLOCKED past that.
- **Mandatory human review** before any merge of the worker branches.
- **Inherited Genes are dry-run by default** — never trusted without local re-validation.

## Install

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env  # add your ANTHROPIC_API_KEY
```

## Use

```bash
autonomouse run \
  --repo /path/to/target/repo \
  --test-cmd "pytest -q" \
  --goal "Add input validation to the 3 POST endpoints in api/users.py"
```

Outputs land in `.autonomouse/runs/<run-id>/`:
- `plan.json` — the Planner's task breakdown
- `workers/<task-id>/` — per-worker logs, diffs, reports
- `judge.json` — Judge verdicts per cycle
- `event.json` — the EvolutionEvent (full audit trail)
- branches `autonomouse/<run-id>/<task-id>` in your repo for human review

## Self-improvement (Gene/Capsule store)

Every successful run produces:

- A **Gene** — abstract strategy (intent, preconditions, validation steps).
- A **Capsule** — proven artifact bundle (diff, tests, env fingerprint, confidence).
- An **EvolutionEvent** — full audit trail.

Stored in `.autonomouse/store.sqlite`. The Planner queries this store before decomposing a new goal and may seed tasks with relevant precedents.

The store is A2A-compatible (`hello / publish / fetch / report`) so it can later sync with an external GEP hub.

## Status

Phase 1 (this commit): Planner + parallel Workers + Judge + Curator + Reflexion + git worktree isolation + SQLite Gene/Capsule store + CLI.

Phase 2: A2A hub sync, GEPA prompt optimization over logged events, Telegram notifications.
