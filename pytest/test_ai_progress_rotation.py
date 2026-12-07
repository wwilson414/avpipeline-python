import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
ROTATOR = ROOT / ".github" / "ai" / "scripts" / "ai-rotate-progress.sh"
TEMPLATE = (
    "# Progress Archive\n\n"
    "<!-- ARCHIVE-INSERT-POINT: newest first. -->\n\n"
    "## YYYY-MM-DD HH:MM - <title>\n\n"
    "<Progress entry summary>\n"
)
PROGRESS = (
    "# Progress\n\n"
    "## 2026-12-04 03:00 - New event\n\n- New evidence.\n\n"
    "## 2026-12-04 02:00 - Old event\n\n- Old evidence.\n"
)


class ProgressRotationTests(unittest.TestCase):
    def test_empty_template_accepts_first_archived_event_once(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            scripts = root / ".github" / "ai" / "scripts"
            archive = root / ".github" / "ai" / "archive"
            scripts.mkdir(parents=True)
            archive.mkdir()
            script = scripts / ROTATOR.name
            shutil.copyfile(ROTATOR, script)
            progress = scripts.parent / "progress.md"
            progress.write_text(PROGRESS, encoding="utf-8")
            archive_file = archive / "progress-archive.md"
            archive_file.write_text(TEMPLATE, encoding="utf-8")

            subprocess.run(["bash", str(script), "1"], check=True, capture_output=True)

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

            subprocess.run(["bash", str(script), "1"], check=True, capture_output=True)
            self.assertEqual(archive_file.read_text(encoding="utf-8"), archived)

    def test_legacy_archive_is_not_silently_modified(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            scripts = root / ".github" / "ai" / "scripts"
            archive = root / ".github" / "ai" / "archive"
            scripts.mkdir(parents=True)
            archive.mkdir()
            script = scripts / ROTATOR.name
            shutil.copyfile(ROTATOR, script)
            progress = scripts.parent / "progress.md"
            progress.write_text(PROGRESS, encoding="utf-8")
            archive_file = archive / "progress-archive.md"
            legacy = TEMPLATE + "\n- **2025-01-01 01:00**: Legacy event.\n"
            archive_file.write_text(legacy, encoding="utf-8")

            result = subprocess.run(
                ["bash", str(script), "1"], check=False, capture_output=True, text=True)

            self.assertNotEqual(result.returncode, 0)
            self.assertIn("legacy", result.stderr)
            self.assertEqual(progress.read_text(encoding="utf-8"), PROGRESS)
            self.assertEqual(archive_file.read_text(encoding="utf-8"), legacy)

    def test_rotation_preserves_progress_footer(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            scripts = root / ".github" / "ai" / "scripts"
            archive = root / ".github" / "ai" / "archive"
            scripts.mkdir(parents=True)
            archive.mkdir()
            script = scripts / ROTATOR.name
            shutil.copyfile(ROTATOR, script)
            progress = scripts.parent / "progress.md"
            footer = "<!-- End of active progress window. -->"
            progress.write_text(PROGRESS + "\n" + footer + "\n", encoding="utf-8")
            (archive / "progress-archive.md").write_text(TEMPLATE, encoding="utf-8")

            subprocess.run(["bash", str(script), "1"], check=True, capture_output=True)

            current = progress.read_text(encoding="utf-8")
            self.assertTrue(current.endswith("\n\n" + footer + "\n"))
            self.assertNotIn("02:00 - Old event", current)


if __name__ == "__main__":
    unittest.main()
