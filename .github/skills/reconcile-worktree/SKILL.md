---
name: reconcile-worktree
description: Reconcile ai state after a worktree branch is merged back.
---
# Worktree Merge Reconciliation

Before preparing a transaction, check whether any workflow files are unmerged:

```text
git ls-files --unmerged -- .github/ai
```

If conflicts remain, re-derive the authoritative values from both branches, resolve each
conflicted workflow file in the working tree, and stage only those resolved paths with `git add
-- <path>`. Verify the command above returns no entries. This Git conflict-resolution step is
required before staging the reconciliation transaction; all subsequent workflow edits remain
isolated in the prepared copy.

Prepare an empty temporary staging directory, replacing `<stage-directory>` with the printed path:

```text
python -c "import tempfile; print(tempfile.mkdtemp(prefix='ai-stage-'))"
python .github/workflow/scripts/ai-lock.py prepare "<stage-directory>"
```

Stop if preparation fails. Perform steps 1–5 on `<stage-directory>/ai/`, not on live records.
Preserve the snapshot manifest. For git history, use the actual project and branches.

1. If `task-state.json` contains conflict markers (`<<<<<<<`), do not resolve blindly. Re-derive the authoritative state from the git history of both branches (`git log`, `git show <branch>:.github/ai/task-state.json`).
2. Compare the single `current_task` object from both branches. Never silently drop a task
   or choose between conflicting active-task records.
3. Append both branches' completed task entries to `.github/ai/archive/tasks-archive.md`, ordered by timestamp, not by branch.
4. If the same `task_id` has different `retry_count` values, do not pick one. List the mismatches in `handoff.md` Blockers and ask the human.
5. Merge `progress.md` events from both branches newest-first, then run
   `python .github/workflow/scripts/ai-rotate-progress.py "<stage-directory>"`.
6. Run `python .github/workflow/scripts/ai-lock.py apply "<stage-directory>"`. It checks for concurrent changes, applies
   and validates under a process-held lock, and rolls back on failure. If the snapshot is stale,
   prepare a new staging directory and repeat reconciliation. After an interrupted apply,
   the next prepare or apply recovers its journal. Tell the user if recovery fails.
7. Verify `git ls-files --unmerged -- .github/ai` still returns no entries before considering
   reconciliation complete. Do not stage unrelated project changes.
