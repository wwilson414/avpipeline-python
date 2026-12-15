# Orchestrator Execution & Governance Protocol

This document defines the detailed scheduling, archiving, and worktree governance rules for the **Orchestrator** role.

## 1. Task Scheduling & Dispatching
- Before reading scheduler state or dispatching work, prepare a workflow snapshot with
  `ai-lock.py prepare` and read the staged records. Do not schedule from live records while an
  interrupted multi-file apply may be pending.
- Schedule one active task at a time.
- Dispatch **Planner** when `.github/ai/plan.md` is missing or incomplete.
- Dispatch **Decomposer** when the task breakdown in `.github/ai/tasks.md` is missing.
- Dispatch the active execution agent (**Coder**), followed by the required validation/review roles (**Tester**, **Reviewer**, **Robustness Expert**, **Security Reviewer**).
- Stop for human direction when:
  - `retry_count` reaches `max_retries` (default: 3),
  - A task is `blocked`, or
  - High-risk work (e.g., destructive changes, dependency installation, architectural conflicts) requires approval.

## 2. Worktree & Parallel Session Governance (Agents Window Mode)
- Record active branch/worktree metadata in `.github/ai/task-state.json` when running in autonomous **Agents window** mode.
- When merging a worktree branch back or resolving `.github/ai/` state conflicts, execute the **`reconcile-worktree`** skill (`.github/skills/reconcile-worktree/SKILL.md`).

## 3. Progress Log Rotation (Automated)
- `.github/ai/progress.md` maintains a strict **20-event active window** in reverse chronological order (`YYYY-MM-DD HH:MM`).
- **Do not manually count or move lines** in `progress.md`. When adding an event (or at session end),
  prepare a transaction, rotate the staged copy, and apply it. Replace `<stage-directory>` with
  the path printed by the first command:
  ```text
  python -c "import tempfile; print(tempfile.mkdtemp(prefix='ai-stage-'))"
  python .github/workflow/scripts/ai-lock.py prepare "<stage-directory>"
  ```
  Add the event to `<stage-directory>/ai/progress.md`, then run:
  ```text
  python .github/workflow/scripts/ai-rotate-progress.py "<stage-directory>"
  python .github/workflow/scripts/ai-lock.py apply "<stage-directory>"
  ```
  Stop without applying if preparation or rotation fails. If apply reports a stale snapshot,
  start again with a fresh staging directory. Remove the staging directory when finished.
  Do not rotate or edit the live records outside a transaction.

## 4. Milestone Closure Protocol
Once every task in the current milestone is `done`, execute the **`archive-milestone`** skill (`.github/skills/archive-milestone/SKILL.md`) before scheduling the next milestone.

