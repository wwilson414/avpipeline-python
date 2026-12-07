# Current Handoff

## Goal

Preserve the synthetic acceptance evidence for the confirmed media-component fixes and optimization work in [the task archive](archive/tasks-archive.md). Exclude Opus and deployed-service operations.

## Execution State

- Branch: `optimize-media-components`; preserve existing uncommitted changes. M1, M2, and M3 and TASK-CORE-001 through TASK-CORE-012 are archived. No task or next milestone is scheduled.
- The scope rule in [tasks.md](tasks.md) and milestone labels in [plan.md](plan.md) predate the completed reviews. The task archive and scheduler state record the current status.
- The Orchestrator is the sole writer of task records, handoffs, progress and task/progress archives. `.github/ai/scripts/ai-lock.sh hold orchestrator` holds a kernel-managed per-worktree `flock`; retain its attached session during edits and stop that exact session afterward. Lifecycle checks passed for contention, SIGKILL, 13 immediate TERM attempts, wait acquisition/timeout and stable inode; `pytest/test_ai_lock.py` passed all five tests. The lock only serializes Orchestrator writers.
- All performance candidates were rejected or left unchanged because of unsafe behavior, insufficient gains, or unapproved quality/resource/latency budgets. Production tuning defaults remain unchanged.
- All six TASK-CORE-012 acceptance criteria have synthetic evidence: two modes and two identical-settings cohorts used one hashed fixture, one warm-up and three trials each. No optimization A/B or production improvement is claimed.
- All 24 warm-up, trial, restart and loss outputs had 150 HLS and 150 DASH nonempty init/media references; healthy and recovery drops/continuity were zero. Controlled 15-packet video omission was detected in both modes.
- Separate cases cover topology changes and transient XML errors, 7/16-packet bursts, relay/buffer interactions, cadence/keyframe combinations, simulated retention, and actual manager recovery from Shaka/FFmpeg/relay crashes and source silence. The manager scenarios checked decoded dual-track recovery, 12-second test retention, stable paths and process reaping.
- A crashed unicast worker exposed a stop-event deadlock; a one-way pipe fixes its cleanup. An invalid-PMT regression exposed repeated parsing and alternating stale errors; the monitor now reparses unchanged tables only after stale PSI resumes. Both have focused regressions.
- The integrated harness now checks all local HLS and finite DASH timeline references and rejects early consumer exits. Its post-capture validation changes passed live two-mode smokes, injected-exit checks and focused tests.
- Full isolated regression passed 205 tests; changed Python modules compiled, changed shell scripts passed `bash -n`, and `git diff --check` passed. ShellCheck is unavailable. Raw evidence, measurements and limitations are in `docs/media-performance.md`.

## Blockers

- Representative production traffic, accepted CPU/latency/quality/burst budgets and a controlled player are unavailable. Synthetic performance does not certify production, network recovery, or player delay.
- Manager recovery trials are single observations on one local unicast channel; they do not prove deployed service-manager restart, multicast, multi-channel capacity, or client continuity.
- `ip: socket not open` remains a visible TSDuck abort diagnostic; affected workers exit and are reaped.

## Next Step

Reconcile the plan's milestone labels. Obtain authorized production traffic and a controlled player, and agree tradeoff budgets before making production performance or playback claims.
