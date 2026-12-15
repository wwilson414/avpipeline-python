import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
LOCK_SCRIPT = ROOT / '.github' / 'workflow' / 'scripts' / 'ai-lock.py'


class AiLockTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        scripts = self.root / '.github' / 'workflow' / 'scripts'
        scripts.mkdir(parents=True)
        (self.root / '.github' / 'ai').mkdir()
        self.script = scripts / LOCK_SCRIPT.name
        shutil.copy2(LOCK_SCRIPT, self.script)
        self.lock_file = self.root / '.github' / 'ai' / '.lock'
        self.processes = []
        self.addCleanup(self.cleanup_processes)

    def start_holder(self):
        process = subprocess.Popen(
            [sys.executable, '-c',
             'import fcntl, sys, time; '
             'lock = open(sys.argv[1], "a+b"); '
             'fcntl.flock(lock, fcntl.LOCK_EX); '
             'print("locked", flush=True); time.sleep(30)',
             str(self.lock_file)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, bufsize=1, start_new_session=True)
        self.processes.append(process)
        self.assertEqual(process.stdout.readline().strip(), 'locked')
        return process

    def run_lock(self, *args):
        return subprocess.run(
            [sys.executable, str(self.script), *args], cwd=self.root,
            capture_output=True, text=True, timeout=5)

    def terminate(self, process):
        process.terminate()
        return process.wait(timeout=3)

    def cleanup_processes(self):
        for process in self.processes:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=3)
            for stream in (process.stdout, process.stderr):
                if stream is not None:
                    stream.close()

    def test_status_reports_free_and_busy_lock(self):
        status = self.run_lock('status')
        self.assertEqual(status.returncode, 0, status.stdout + status.stderr)
        self.assertTrue(self.lock_file.is_file())
        self.assertEqual(status.stdout.strip(), 'free')
        inode = self.lock_file.stat().st_ino

        holder = self.start_holder()
        status = self.run_lock('status')
        self.assertEqual(status.returncode, 1)
        self.assertIn('workflow records are locked', status.stderr)
        self.terminate(holder)

        status = self.run_lock('status')
        self.assertEqual(status.returncode, 0, status.stdout + status.stderr)
        self.assertEqual(status.stdout.strip(), 'free')
        self.assertEqual(self.lock_file.stat().st_ino, inode)

    def test_prepare_copies_records_into_staging_directory(self):
        ai = self.root / '.github' / 'ai'
        (ai / 'progress.md').write_text('# Progress\n', encoding='utf-8')
        stage = self.root / 'stage'
        stage.mkdir()

        result = self.run_lock('prepare', str(stage))

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(
            (stage / 'ai' / 'progress.md').read_text(encoding='utf-8'),
            '# Progress\n')
        self.assertTrue((stage / '.ai-snapshot.json').is_file())


if __name__ == '__main__':
    unittest.main()
