---
name: archive-milestone
description: "Close the current milestone - archive its tasks, rotate progress, update task-state."
user-invocable: false
---
# Milestone Archive Transaction

Run only when every task in the current milestone is `done`. Do all steps under the lock.
Both archives are **newest first**. Insert milestones at the archive marker; let
progress rotation place displaced events by timestamp.

Identify the current milestone from `task-state.json`. Accept either
`### Active M<N>: <name>` or `## Milestone M<N>: <name>` as its section heading.
Tasks may be table rows or `### [x] <task ID>: <title>` blocks. Use the same
[archive template](../../ai/archive/tasks-archive.md) for both forms.

Include any other fully completed milestone sections still in `tasks.md` in the
same transaction. Never move or edit unfinished milestones or the
`## Superseded Historical Work` and `## Deferred Future Work` sections.

1. Start the lock holder as an attached async command. Retain its shell session ID
   and abort if the lock is not acquired.

   ```bash
   .github/ai/scripts/ai-lock.sh hold orchestrator
   ```

   If a check stops before editing records, stop that exact lock-holder session.
   If a failure occurs after editing begins, keep it held while repairing and
   validating the records; report any failure that cannot be resolved.

2. Before editing, run both validators:

   ```bash
   .github/ai/scripts/ai-validate.sh && .github/ai/scripts/ai-validate-tasks.sh
   ```

   Stop without modifying records if validation fails. Verify that each selected
   source section contains tasks, that every task is `done`, and that all recorded
   acceptance criteria are checked. If the current milestone is absent from both
   `tasks.md` and the archive, or a section boundary or task is ambiguous, stop
   and tell the user.

   If `current_task` is not `null`, it must identify a `done` task in a selected
   milestone; otherwise stop. Check dependencies of every task that will remain
   in `tasks.md`, including completed tasks. If any depends on a task selected
   for archive, stop and report the dependency; do not remove or rewrite it.
   Order selected milestones so dependent milestones are archived before their
   dependencies. Stop if that ordering cannot be established.

3. **Crash check.** For each selected milestone, search
   `.github/ai/archive/tasks-archive.md` for `## Archived M<N>:`. If an entry
   already exists, compare its complete task data and evidence with the source
   section. If they match, do not insert it again; if they differ or are
   incomplete, stop and tell the user. If a prior run removed the current source
   section, continue only if its archive entry contains complete task data and
   evidence; otherwise stop.

4. Archive each selected milestone in the dependency-safe order:
   - Place each new entry **immediately below** `<!-- ARCHIVE-INSERT-POINT ... -->`,
     above the previously newest `## Archived ...` section. Leave an already
     verified entry unchanged.
   - Use `## Archived M<N>: <name>` and the template's seven-column task table.
     For heading-style tasks, map the heading to ID and Task, `Assigned Role` to
     Executor, and the corresponding fields to Priority, Status and Depends On.
     Normalize roles and priorities as in `ai-validate-tasks.sh`; join every
     acceptance criterion into Acceptance Gate. Escape literal pipes in table cells.
   - Preserve the full recorded task details, acceptance checkboxes, verification
     and milestone evidence under `### M<N> Acceptance Evidence`. Nest task
     headings under that section; do not invent or summarize away evidence.
   - Rewrite intro text that says the milestone is active, planning-only, or pending into past
     tense, or drop it. The archive must not claim a closed milestone is active.
   - Verify the archive entry before removing its source section. If `current_task`
     refers to a task in that section, set it to `null` before removing the section.
     Remove that section before proceeding to the next milestone, preserving the
     dependency-safe order. Do not rewrite the whole archive file.

5. Preserve all other sections of `.github/ai/tasks.md` and its existing end
   markers. If `## Active Tasks` exists and no active milestone remains, put
   `No active tasks.` under that heading; do not add it to a heading-style task
   file that has no such section. Update any current handoff in `tasks.md` and
   `handoff.md` to reflect the archive.

6. Insert a progress event for the milestone close (newest first), unless the
   same close was already recorded by an interrupted transaction, then rotate:

   ```bash
   .github/ai/scripts/ai-rotate-progress.sh
   ```

7. Update `task-state.json` (schema 1.1.0):
   - `current_task`: set to `null`.
   - If the next milestone is already scheduled: `current_milestone` = its ID,
     `current_milestone_status` = `pending`, `status` = `active`.
   - If none is scheduled: keep `current_milestone` as the closed ID,
     `current_milestone_status` = `done`, and `status` = `complete` only if no
     schedulable task or completed milestone awaiting archive remains.
   - Insert one `session_history` entry at the top. Keep at most 5 entries by dropping the oldest.
   - Leave the `archive.*` pointers unchanged; they are fixed by the schema.
   - Do not write the deprecated top-level `retry_count`.

8. Validate, then stop the exact lock-holder session:

   ```bash
   .github/ai/scripts/ai-validate.sh && .github/ai/scripts/ai-validate-tasks.sh
   ```

   If validation fails, fix the problem and re-run it while the same holder remains active.
   Stop that exact session after validation succeeds. Do not start a second holder to renew or
   replace it. If the holder exits or crashes, the kernel releases the lock; reacquire it and
   re-read the records before continuing.