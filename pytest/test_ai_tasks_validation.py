import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
VALIDATOR = ROOT / ".github/workflow/scripts/ai-validate-tasks.py"
HEADER = (
    "| ID | Task | Executor | Priority | Status | Depends On | Acceptance Gate |\n"
    "| --- | --- | --- | --- | --- | --- | --- |\n"
)


def task_row(task_id, status, *, priority="P1", depends="None", gate="Verify behavior"):
    return (
        f"| {task_id} | Example | coder | {priority} | {status} | "
        f"{depends} | {gate} |\n"
    )


class TaskValidationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        scripts = self.root / ".github/workflow/scripts"
        scripts.mkdir(parents=True)
        (scripts / VALIDATOR.name).write_text(
            VALIDATOR.read_text(encoding="utf-8"), encoding="utf-8")
        agents = self.root / ".github/agents"
        agents.mkdir()
        (agents / "coder.agent.md").write_text("", encoding="utf-8")
        ai = self.root / ".github/ai"
        (ai / "schema").mkdir(parents=True)
        (ai / "schema/task-state.schema.json").write_text(
            json.dumps({"$defs": {"agent": {"type": "string", "enum": ["coder"]}}}),
            encoding="utf-8")
        (ai / "archive").mkdir()
        (ai / "archive/tasks-archive.md").write_text("", encoding="utf-8")

    def validate(self, rows, current=None):
        ai = self.root / ".github/ai"
        (ai / "tasks.md").write_text(
            "# Tasks\n\n## Active Tasks\n\n" + HEADER + rows,
            encoding="utf-8")
        (ai / "task-state.json").write_text(
            json.dumps({"current_task": current}), encoding="utf-8")
        return subprocess.run(
            [sys.executable, str(self.root / ".github/workflow/scripts" / VALIDATOR.name)],
            cwd=self.root, capture_output=True, text=True, check=False)

    def test_table_tasks_are_counted_and_checked_against_state(self):
        rows = (
            task_row("TASK-CORE-001", "done")
            + task_row("TASK-CORE-002", "in-progress",
                       depends="TASK-CORE-001"))
        current = {"id": "TASK-CORE-002", "status": "in-progress",
                   "depends_on": ["TASK-CORE-001"], "agent": "coder"}
        result = self.validate(rows, current)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("2 active, 0 inactive tasks", result.stdout)

        current["depends_on"] = []
        result = self.validate(rows, current)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("depends_on differs", result.stdout)

    def test_required_gate_and_valid_status_are_enforced(self):
        result = self.validate(task_row("TASK-CORE-001", "pending", gate=""))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Acceptance Gate must not be empty", result.stdout)

        result = self.validate(task_row("TASK-CORE-001", "unknown"))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("invalid status 'unknown'", result.stdout)

    def test_started_task_cannot_depend_on_pending_task(self):
        rows = (
            task_row("TASK-CORE-001", "pending")
            + task_row("TASK-CORE-002", "in-progress",
                       depends="TASK-CORE-001")
        )
        current = {"id": "TASK-CORE-002", "status": "in-progress",
                   "depends_on": ["TASK-CORE-001"], "agent": "coder"}
        result = self.validate(rows, current)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("dependency TASK-CORE-001 is 'pending'", result.stdout)

    def test_duplicate_and_multiple_active_rows_are_rejected(self):
        active = task_row("TASK-CORE-001", "in-progress")
        result = self.validate(
            active + active,
            {"id": "TASK-CORE-001", "status": "in-progress",
             "depends_on": [], "agent": "coder"})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("duplicate task ID TASK-CORE-001", result.stdout)

        result = self.validate(
            active + task_row("TASK-CORE-002", "review"),
            {"id": "TASK-CORE-001", "status": "in-progress",
             "depends_on": [], "agent": "coder"})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("more than one in-progress/review task", result.stdout)


if __name__ == "__main__":
    unittest.main()
