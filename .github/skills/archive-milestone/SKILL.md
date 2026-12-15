---
name: archive-milestone
description: "Close and archive the completed current milestone using the staged archive script."
---
# Milestone Archive Transaction

Run only when the current milestone is ready to close. The archive script verifies the active
milestone and task statuses, preserves its task table in the archive, updates workflow state,
records a progress event, and rotates progress. It never writes to the live workflow records.

1. Create an empty temporary staging directory and prepare a consistent snapshot:

   ```text
   python -c "import tempfile; print(tempfile.mkdtemp(prefix='ai-stage-'))"
   python .github/workflow/scripts/ai-lock.py prepare "<stage-directory>"
   ```

2. Run the deterministic archive script on that prepared copy:

   ```text
   python .github/workflow/scripts/ai-archive-milestone.py "<stage-directory>"
   ```

   The script refuses incomplete tasks, malformed tables, duplicate archive entries, or an
   inconsistent milestone state. If it reports that the milestone is already archived, stop
   without applying. If it fails, discard the stage and report the error; do not edit the archive
   or task state manually.

3. Review the staged task archive, task list, state, and progress changes. Preserve the snapshot
   manifest and do not alter archive/task rows by hand.

4. Apply the staged transaction:

   ```text
   python .github/workflow/scripts/ai-lock.py apply "<stage-directory>"
   ```

   Apply checks that every live workflow record still matches the snapshot, holds the lock while
   replacing files and running both validators, and rolls back on failure. If records changed,
   prepare a fresh staging directory and repeat. After an interrupted apply, the next `prepare`
   or `apply` recovers its journal before doing anything else. Tell the user if recovery fails.
   Remove the staging directory when it is no longer needed.
