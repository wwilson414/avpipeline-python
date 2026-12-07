import os
from pathlib import Path
import selectors
import shutil
import signal
import subprocess
import tempfile
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]
LOCK_SCRIPT = ROOT / '.github' / 'ai' / 'scripts' / 'ai-lock.sh'


class AiLockTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        scripts = self.root / '.github' / 'ai' / 'scripts'
        scripts.mkdir(parents=True)
        self.script = scripts / LOCK_SCRIPT.name
        shutil.copy2(LOCK_SCRIPT, self.script)
        self.script.chmod(0o755)
        subprocess.run(['git', 'init', '-q', str(self.root)], check=True,
                       capture_output=True, text=True)
        self.lock_file = self.root / '.git' / 'avpipeline-workflow.lock'
        self.info_file = Path(str(self.lock_file) + '.info')
        self.processes = []
        self.addCleanup(self.cleanup_processes)

    def start_holder(self, owner, *options):
        process = subprocess.Popen(
            [str(self.script), 'hold', owner, *options],
            cwd=self.root, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, bufsize=1, start_new_session=True)
        self.processes.append(process)
        return process

    def acquisition_line(self, process, timeout=5):
        selector = selectors.DefaultSelector()
        try:
            selector.register(process.stdout, selectors.EVENT_READ)
            self.assertTrue(selector.select(timeout),
                            f'holder did not announce acquisition: {process.args}')
            return process.stdout.readline().strip()
        finally:
            selector.close()

    def run_lock(self, *args, timeout=5):
        return subprocess.run(
            [str(self.script), *args], cwd=self.root,
            capture_output=True, text=True, timeout=timeout)

    def terminate(self, process):
        os.kill(process.pid, signal.SIGTERM)
        return process.wait(timeout=3)

    def cleanup_processes(self):
        for process in self.processes:
            if process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait(timeout=3)
            for stream in (process.stdout, process.stderr):
                if stream is not None:
                    stream.close()

    def test_contention_reports_owner_and_preserves_metadata(self):
        holder = self.start_holder('owner-A')
        line = self.acquisition_line(holder)
        self.assertIn('workflow lock held: owner=owner-A ', line)

        status = self.run_lock('status')
        self.assertEqual(status.returncode, 1, status.stdout + status.stderr)
        self.assertIn('locked: owner=owner-A ', status.stdout)
        original_metadata = self.info_file.read_bytes()

        contender = self.run_lock('hold', 'owner-B')
        self.assertEqual(contender.returncode, 1)
        self.assertIn('owner=owner-A ', contender.stderr)
        self.assertEqual(self.info_file.read_bytes(), original_metadata)

        self.assertEqual(self.terminate(holder), 0)
        self.assertFalse(self.info_file.exists())

    def test_sigkill_releases_lock_and_status_ignores_stale_metadata(self):
        holder = self.start_holder('crash-owner')
        self.acquisition_line(holder)
        metadata = self.info_file.read_bytes()

        os.kill(holder.pid, signal.SIGKILL)
        self.assertEqual(holder.wait(timeout=3), -signal.SIGKILL)
        self.assertEqual(self.info_file.read_bytes(), metadata)

        status = self.run_lock('status')
        self.assertEqual(status.returncode, 0, status.stdout + status.stderr)
        self.assertEqual(status.stdout.strip(), 'free')
        self.assertFalse(self.info_file.exists())

    def test_term_release_including_repeated_immediate_signals(self):
        inode = None
        for index in range(8):
            owner = f'immediate-{index}'
            holder = self.start_holder(owner)
            line = self.acquisition_line(holder)
            self.assertIn(f'workflow lock held: owner={owner} ', line)
            current_inode = self.lock_file.stat().st_ino
            if inode is None:
                inode = current_inode
            self.assertEqual(current_inode, inode)

            # Signal immediately after the acquisition line; do not allow a settling delay.
            self.assertEqual(self.terminate(holder), 0)
            self.assertFalse(self.info_file.exists())
            status = self.run_lock('status')
            self.assertEqual(status.returncode, 0, status.stdout + status.stderr)
            self.assertEqual(status.stdout.strip(), 'free')

    def test_wait_acquires_after_release_and_times_out_while_held(self):
        current = self.start_holder('current')
        self.acquisition_line(current)
        waiter = self.start_holder('waiter', '--wait', '4')
        time.sleep(0.15)
        self.assertIsNone(waiter.poll(), 'waiter exited before the lock was released')

        self.assertEqual(self.terminate(current), 0)
        line = self.acquisition_line(waiter, timeout=5)
        self.assertIn('workflow lock held: owner=waiter ', line)
        self.assertEqual(self.terminate(waiter), 0)

        held = self.start_holder('timeout-holder')
        self.acquisition_line(held)
        metadata = self.info_file.read_bytes()
        started = time.monotonic()
        result = self.run_lock('hold', 'timeout-contender', '--wait', '1', timeout=4)
        elapsed = time.monotonic() - started
        self.assertEqual(result.returncode, 1)
        self.assertIn('LOCKED after 1s:', result.stderr)
        self.assertIn('owner=timeout-holder ', result.stderr)
        self.assertEqual(self.info_file.read_bytes(), metadata)
        self.assertGreaterEqual(elapsed, 0.8)
        self.assertLess(elapsed, 3.0)
        self.assertEqual(self.terminate(held), 0)

    def test_lock_path_and_inode_remain_stable(self):
        first = self.start_holder('first')
        self.acquisition_line(first)
        self.assertTrue(self.lock_file.is_file())
        inode = self.lock_file.stat().st_ino
        self.assertEqual(self.terminate(first), 0)

        status = self.run_lock('status')
        self.assertEqual(status.returncode, 0, status.stdout + status.stderr)
        self.assertTrue(self.lock_file.is_file())
        self.assertEqual(self.lock_file.stat().st_ino, inode)

        second = self.start_holder('second')
        self.acquisition_line(second)
        self.assertTrue(self.lock_file.is_file())
        self.assertEqual(self.lock_file.stat().st_ino, inode)
        self.assertEqual(self.terminate(second), 0)
        self.assertEqual(self.lock_file.stat().st_ino, inode)


if __name__ == '__main__':
    unittest.main()
