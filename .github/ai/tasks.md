# Project Tasks

> **Rules**:
> - **Task IDs**: Use the current session prefix: `TASK-CORE-001`, `TASK-CORE-002`, etc.
> - **Status Sync**: This list uses `todo` | `in-progress` | `in-review` | `blocked` | `done`. `task-state.json` holds only the single active task, not this backlog; its lifecycle maps `pending` to `todo` and `review` to `in-review`. Only the Orchestrator writes this list and execution state.
> - **Decomposition**: `Decomposer` / `Planner` propose tasks and acceptance criteria; only `Orchestrator` records them, dispatches and updates execution status.
> - **Write Lock**: The per-worktree lock serializes concurrent Orchestrator writers; it does not grant other roles write access.
> - **Scope**: Follow [plan.md](plan.md). Preserve uncommitted production edits on `optimize-media-components`. Existing implementation is not completed review. No Opus, new input-mode feature development, architecture rewrite, or deployed-service operations.
> - **Sizing**: Each implementation task targets at most five files and roughly 200–300 core logic lines; tests/documentation accompany the same responsibility. Listed existing files are focused edit candidates, not mandates to modify all of them.
> - **Optimization gate**: TASK-CORE-006 through TASK-CORE-011 must implement justified improvements, including focused tests and operator documentation, or record measured rejection of candidates with a documented no-change decision. Merely proposing flags or running validation does not satisfy them. Preserve compatible defaults; expose accepted quality/CPU/latency/resilience tradeoffs through explicit validated options. Unapproved configuration surfaces or default changes require a decision first.
> - **Verification safety**: Unit tests use mocks. Media experiments use unique temporary output paths and reserved local ports, with cleanup limited to their own children/files. The separate manager recovery harness runs the internal manager loop only in an isolated loopback network namespace with private configuration and runtime paths. Never invoke manager start/stop/restart or touch deployed services.

---

## Assumptions and Unresolved Decisions

- Synthetic tools and safe local resources can be provisioned; external dependencies are not added as Python package requirements. Missing prerequisites are reported, not bypassed by using deployed services.
- Benchmark cases and evidence are recorded in `docs/media-performance.md`; trial durations, warm-up and timestamp methods are held constant within each comparison.
- Confirm the primary optimization metric and acceptable CPU, memory, visual-quality, bitrate, burst-loss and startup/recovery budgets before selecting tradeoff-changing defaults.
- Confirm whether segment/update defaults may change and which source GOP/client constraints apply; otherwise lower-latency tradeoffs remain explicit opt-in.
- Approve any new total-source-bitrate/burst configuration surface before implementation; preserve existing URL override behavior and document fallback if automatic observation is insufficient.
- TASK-CORE-001 through TASK-CORE-012 have recorded synthetic evidence; production validation remains external.

## Orchestrator Handoff

- **Active task**: None; M1, M2, and M3 and TASK-CORE-001 through TASK-CORE-012 are archived.
- **Next**: reconcile the plan's stale milestone labels; obtain authorized production traffic and a controlled player for external validation.
- **Dependency graph**: Preserved with the completed tasks in [the archive](archive/tasks-archive.md); no schedulable tasks remain.
- **Records**: The scope rule above and milestone labels in [plan.md](plan.md) predate the completed reviews. The archive and task state record the current status.
- **State ownership**: Do not mirror this backlog into `task-state.json`; the Orchestrator selects one active task using schema lifecycle vocabulary.
