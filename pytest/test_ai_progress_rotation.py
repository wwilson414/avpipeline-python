import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
ROTATOR = ROOT / ".github" / "workflow" / "scripts" / "ai-rotate-progress.py"
SNAPSHOT = {
    "progress.md": None,
    "tasks.md": None,
    "task-state.json": None,
    "archive/progress-archive.md": None,
    "archive/tasks-archive.md": None,
}
TEMPLATE = (
    "# Progress Archive\n\n"
    "<!-- ARCHIVE-INSERT-POINT: newest first. -->\n\n"
)
PROGRESS = (
    "# Progress\n\n"
    "## 2026-12-04 03:00 - New event\n\n- New evidence.\n\n"
    "## 2026-12-04 02:00 - Old event\n\n- Old evidence.\n"
)


def write_stage(stage, archive_text=TEMPLATE, progress_text=PROGRESS):
    ai = stage / "ai"
    archive = ai / "archive"
    archive.mkdir(parents=True)
    (ai / "progress.md").write_text(progress_text, encoding="utf-8")
    (archive / "progress-archive.md").write_text(archive_text, encoding="utf-8")
    (stage / ".ai-snapshot.json").write_text(
        json.dumps(SNAPSHOT), encoding="utf-8")


class ProgressRotationTests(unittest.TestCase):
    def test_empty_template_accepts_first_archived_event_once(self):
        with tempfile.TemporaryDirectory() as temporary:
            stage = Path(temporary)
            write_stage(stage)
            progress = stage / "ai" / "progress.md"
            archive_file = stage / "ai" / "archive" / "progress-archive.md"

            subprocess.run(
                [sys.executable, str(ROTATOR), str(stage), "1"],
                check=True, capture_output=True)

            current = progress.read_text(encoding="utf-8")
            archived = archive_file.read_text(encoding="utf-8")
            self.assertIn("03:00 - New event", current)
            self.assertNotIn("02:00 - Old event", current)
            self.assertTrue(archived.startswith(TEMPLATE))
            self.assertEqual(archived.count("02:00 - Old event"), 1)
            self.assertTrue(current.endswith("\n"))
            self.assertFalse(current.endswith("\n\n"))
            self.assertTrue(archived.endswith("\n"))
            self.assertFalse(archived.endswith("\n\n"))

            subprocess.run(
                [sys.executable, str(ROTATOR), str(stage), "1"],
                check=True, capture_output=True)
            self.assertEqual(archive_file.read_text(encoding="utf-8"), archived)

    def test_legacy_archive_is_not_silently_modified(self):
        with tempfile.TemporaryDirectory() as temporary:
            stage = Path(temporary)
            legacy = TEMPLATE + "\n- **2025-01-01 01:00**: Legacy event.\n"
            write_stage(stage, archive_text=legacy)
            progress = stage / "ai" / "progress.md"
            archive_file = stage / "ai" / "archive" / "progress-archive.md"

            result = subprocess.run(
                [sys.executable, str(ROTATOR), str(stage), "1"],
                check=False, capture_output=True, text=True)

            self.assertNotEqual(result.returncode, 0)
            self.assertIn("legacy", result.stderr)
            self.assertEqual(progress.read_text(encoding="utf-8"), PROGRESS)
            self.assertEqual(archive_file.read_text(encoding="utf-8"), legacy)

    def test_rotation_preserves_progress_footer(self):
        with tempfile.TemporaryDirectory() as temporary:
            stage = Path(temporary)
            progress = stage / "ai" / "progress.md"
            footer = "<!-- End of active progress window. -->"
            write_stage(stage, progress_text=PROGRESS + "\n" + footer + "\n")

            subprocess.run(
                [sys.executable, str(ROTATOR), str(stage), "1"],
                check=True, capture_output=True)

            current = progress.read_text(encoding="utf-8")
            self.assertTrue(current.endswith("\n\n" + footer + "\n"))
            self.assertNotIn("02:00 - Old event", current)


if __name__ == "__main__":
    unittest.main()
