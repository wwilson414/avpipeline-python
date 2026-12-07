import json
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
VALIDATOR = ROOT / ".github/ai/scripts/ai-validate-tasks.sh"


def heading_task(task_id, status, *, checked=False, criterion="x", depends="NONE"):
    mark = "x" if checked else " "
    return (
        f"### [{mark}] {task_id}: Example\n\n"
        f"- **Status**: `{status}`\n"
        "- **Priority**: `high`\n"
        f"- **Depends On**: `{depends}`\n"
        "- **Assigned Role**: `Coder`\n"
        "- **Acceptance Criteria**:\n"
        f"  - [{criterion}] Verify the actual behavior.\n"
        "- **Verification**:\n"
        "  - Focused test.\n\n"
    )


class TaskValidationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        scripts = self.root / ".github/ai/scripts"
        scripts.mkdir(parents=True)
        (scripts / VALIDATOR.name).write_text(
            VALIDATOR.read_text(encoding="utf-8"), encoding="utf-8")
        agents = self.root / ".github/agents"
        agents.mkdir()
        (agents / "coder.agent.md").write_text("", encoding="utf-8")
        schema = self.root / ".github/ai/schema"
        schema.mkdir()
        (schema / "task-state.schema.json").write_text(
            json.dumps({"$defs": {"agent": {"enum": ["coder"]}}}),
            encoding="utf-8")

    def validate(self, tasks, current=None):
        ai = self.root / ".github/ai"
        (ai / "tasks.md").write_text(tasks, encoding="utf-8")
        (ai / "task-state.json").write_text(
            json.dumps({"current_task": current}), encoding="utf-8")
        return subprocess.run(
            ["bash", str(ai / "scripts" / VALIDATOR.name)],
            cwd=self.root, capture_output=True, text=True, check=False)

    def test_heading_tasks_are_counted_and_checked_against_state(self):
        tasks = (
            heading_task("TASK-CORE-001", "done", checked=True)
            + heading_task("TASK-CORE-002", "in-progress", criterion=" ",
                           depends="TASK-CORE-001"))
        current = {"id": "TASK-CORE-002", "status": "in-progress",
                   "depends_on": ["TASK-CORE-001"]}
        result = self.validate(tasks, current)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("2 active, 0 inactive tasks", result.stdout)
        current["depends_on"] = []
        result = self.validate(tasks, current)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("depends_on differs", result.stdout)

    def test_done_heading_requires_every_acceptance_criterion(self):
        tasks = heading_task("TASK-CORE-001", "done", checked=True, criterion=" ")
        result = self.validate(tasks)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("done task has unchecked acceptance criteria", result.stdout)
        result = self.validate(tasks.replace("[ ] Verify", "[?] Verify"))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("invalid acceptance criterion", result.stdout)
        result = self.validate(tasks.replace("### [x]", "### [ ]"))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("task checkbox and done status disagree", result.stdout)

    def test_started_heading_cannot_depend_on_pending_heading(self):
        tasks = (
            heading_task("TASK-CORE-001", "todo", criterion=" ")
            + heading_task("TASK-CORE-002", "in-progress", criterion=" ",
                           depends="TASK-CORE-001"))
        current = {"id": "TASK-CORE-002", "status": "in-progress",
                   "depends_on": ["TASK-CORE-001"]}
        result = self.validate(tasks, current)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("dependency TASK-CORE-001 is 'pending'", result.stdout)

    def test_duplicate_and_multiple_active_headings_are_rejected(self):
        active = heading_task("TASK-CORE-001", "in-progress", criterion=" ")
        result = self.validate(active + active, {
            "id": "TASK-CORE-001", "status": "in-progress", "depends_on": []})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("duplicate task ID TASK-CORE-001", result.stdout)
        result = self.validate(
            active + heading_task("TASK-CORE-002", "in-progress", criterion=" "),
            {"id": "TASK-CORE-001", "status": "in-progress", "depends_on": []})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("more than one in-progress/review task", result.stdout)

    def test_table_format_remains_supported(self):
        tasks = (
            "| ID | Task | Executor | Priority | Status | Depends On | Acceptance Gate |\n"
            "| --- | --- | --- | --- | --- | --- | --- |\n"
            "| TASK-CORE-001 | Example | coder | P1 | pending | None | Verify |\n")
        result = self.validate(tasks)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("1 active, 0 inactive tasks", result.stdout)


if __name__ == "__main__":
    unittest.main()
