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

## A2A bus (local)

All inter-agent communication goes over a **local A2A bus** — a FastAPI app served by uvicorn in a daemon thread on localhost. Agents are addressable HTTP services; today they share one process, tomorrow you can run them on separate machines without changing the wire protocol.

### Endpoints

- `POST /a2a/hello`  — GEP handshake, agent registration
- `POST /a2a/publish` — GEP: store a `Gene` + `Capsule`
- `POST /a2a/fetch`   — GEP: search Genes (returns top-N ranked by GDI)
- `POST /a2a/report`  — GEP: record outcome of using a Gene
- `POST /a2a/inbox/{agent_id}` — generic Envelope delivery
- `GET  /a2a/agents`  — list registered agents
- `GET  /a2a/log`     — in-memory envelope log
- `GET  /healthz`

### Envelope shape (GEP-compatible)

```json
{
  "id": "uuid",
  "type": "task.assign | plan.request | verdict.request | gene.publish | ...",
  "from": "orchestrator",
  "to": "worker-task-001",
  "correlation_id": "uuid",
  "run_id": "20260427T1845-abc123",
  "timestamp": "2026-04-27T18:45:01Z",
  "payload": {}
}
```

### Wire diagram per cycle

```
orchestrator ──plan.request────────▶  planner          (HTTP)
orchestrator ──task.assign─────────▶  worker-<task-id> (HTTP, parallel ≤4)
orchestrator ──verdict.request─────▶  judge            (HTTP)
orchestrator ──reflexion.request──▶   reflexion        (HTTP, on RETRY)
orchestrator ──curate.request─────▶   curator          (HTTP, on DONE)
orchestrator ──fetch / publish / report─▶ bus          (GEP endpoints)
```

The full envelope log of a run is dumped to `runs/<run-id>/envelope_log.json` for debugging and for later GEPA-style prompt optimisation.

## Status

Phase 1 (this commit): Planner + parallel Workers + Judge + Curator + Reflexion + git worktree isolation + SQLite Gene/Capsule store + CLI + **local A2A bus** with GEP-shaped endpoints.

Phase 2: external A2A hub sync (e.g. opengep.com), GEPA prompt optimisation over the envelope log, Telegram notifications.