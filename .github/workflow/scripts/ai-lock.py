#!/usr/bin/env python3
"""Stage and commit workflow records with a process-held per-worktree lock."""

import argparse
import errno
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

if os.name == "nt":
    import msvcrt
else:
    import fcntl


SCRIPT_DIR = Path(__file__).resolve().parent
INSTALLED = SCRIPT_DIR.parent.name == "workflow" and SCRIPT_DIR.parent.parent.name == ".github"
ROOT = SCRIPT_DIR.parent.parent.parent if INSTALLED else SCRIPT_DIR.parent.parent
AI_DIR = ROOT / ".github" / "ai" if INSTALLED else ROOT / "ai"
LOCK = AI_DIR / ".lock"
JOURNAL = AI_DIR / ".lock-journal"
PREPARING = AI_DIR / ".lock-prepare"
COMMITTED = AI_DIR / ".lock-committed"
RECORDS = (
    "decisions.md",
    "handoff.md",
    "plan.md",
    "progress.md",
    "tasks.md",
    "task-state.json",
    "archive/progress-archive.md",
    "archive/tasks-archive.md",
)


class TransactionError(Exception):
    pass


def fsync_dir(path):
    if os.name == "nt":
        # Python cannot fsync directory handles on Windows.
        return
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_write(path, data, mode):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".ai-tmp-")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            if os.name == "nt":
                os.chmod(temporary, mode)
            else:
                os.fchmod(stream.fileno(), mode)
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        fsync_dir(path.parent)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def read_record(path):
    if path.is_symlink():
        raise TransactionError(f"refusing symlink record: {path}")
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise TransactionError(f"record is not a regular file: {path}")
    return path.read_bytes(), stat.S_IMODE(info.st_mode)


def describe(record):
    if record is None:
        return None
    data, mode = record
    return {"sha256": hashlib.sha256(data).hexdigest(), "mode": mode}


def read_records(directory):
    return {name: read_record(directory / name) for name in RECORDS}


def write_record(path, record):
    if record is None:
        if path.is_symlink() or path.exists():
            if path.is_symlink() or not path.is_file():
                raise TransactionError(f"refusing to remove non-file record: {path}")
            path.unlink()
            fsync_dir(path.parent)
    else:
        atomic_write(path, *record)


def remove_directory(path):
    if path.is_symlink() or (path.exists() and not path.is_dir()):
        raise TransactionError(f"invalid transaction directory: {path}")
    if path.exists():
        shutil.rmtree(path)
        fsync_dir(path.parent)


def recover():
    if COMMITTED.exists():
        print("Cleaning up a committed transaction journal.", file=sys.stderr)
    remove_directory(COMMITTED)
    if JOURNAL.is_symlink() or (JOURNAL.exists() and not JOURNAL.is_dir()):
        raise TransactionError(f"invalid transaction journal: {JOURNAL}")
    if JOURNAL.exists():
        print("Recovering an interrupted workflow transaction.", file=sys.stderr)
        manifest = json.loads((JOURNAL / "manifest.json").read_text(encoding="utf-8"))
        if not isinstance(manifest, dict) or set(manifest) != set(RECORDS):
            raise TransactionError("invalid transaction journal manifest")
        for name in RECORDS:
            current = describe(read_record(AI_DIR / name))
            if current not in (manifest[name]["before"], manifest[name]["after"]):
                raise TransactionError(
                    f"record changed after interruption: {name}; recovery journal retained"
                )
        for name in RECORDS:
            metadata = manifest[name]["before"]
            if metadata is None:
                record = None
            else:
                data = (JOURNAL / "records" / name).read_bytes()
                record = data, metadata["mode"]
                if describe(record) != metadata:
                    raise TransactionError(f"corrupt transaction backup: {name}")
            write_record(AI_DIR / name, record)
        os.rename(JOURNAL, COMMITTED)
        fsync_dir(AI_DIR)
        remove_directory(COMMITTED)
    remove_directory(PREPARING)


def create_journal(records, staged):
    PREPARING.mkdir()
    backup_dir = PREPARING / "records"
    backup_dir.mkdir()
    fsync_dir(PREPARING)
    backup_parents = {
        backup_dir / Path(name).parent
        for name in records
    }
    for directory in sorted(backup_parents, key=lambda path: len(path.parts)):
        if not directory.exists():
            directory.mkdir()
            fsync_dir(directory.parent)
    for name, record in records.items():
        if record is not None:
            atomic_write(backup_dir / name, record[0], 0o600)
    manifest = {
        name: {"before": describe(records[name]), "after": describe(staged[name])}
        for name in RECORDS
    }
    atomic_write(PREPARING / "manifest.json", json.dumps(manifest).encode(), 0o600)
    fsync_dir(PREPARING)
    os.rename(PREPARING, JOURNAL)
    fsync_dir(AI_DIR)


def prepare(stage):
    if stage.is_symlink() or not stage.is_dir() or any(stage.iterdir()):
        raise TransactionError(f"staging directory must exist and be empty: {stage}")
    stage = stage.resolve()
    if stage == AI_DIR or AI_DIR in stage.parents:
        raise TransactionError("staging directory must be outside the live workflow directory")
    records = read_records(AI_DIR)
    staged_ai = stage / "ai"
    for name, record in records.items():
        if record is not None:
            atomic_write(staged_ai / name, *record)
    manifest = {name: describe(record) for name, record in records.items()}
    atomic_write(stage / ".ai-snapshot.json", json.dumps(manifest).encode(), 0o600)
    print(f"Prepared workflow records in {staged_ai}")


def apply(stage):
    if stage.is_symlink() or not stage.is_dir():
        raise TransactionError(f"invalid staging directory: {stage}")
    stage = stage.resolve()
    if stage == AI_DIR or AI_DIR in stage.parents:
        raise TransactionError("staging directory must be outside the live workflow directory")
    manifest = json.loads((stage / ".ai-snapshot.json").read_text(encoding="utf-8"))
    if not isinstance(manifest, dict) or set(manifest) != set(RECORDS):
        raise TransactionError("invalid staging snapshot manifest")
    original = read_records(AI_DIR)
    changed = [name for name in RECORDS if describe(original[name]) != manifest[name]]
    if changed:
        raise TransactionError("workflow records changed since preparation: " + ", ".join(changed))
    staged = read_records(stage / "ai")
    missing = [name for name in RECORDS if original[name] is not None and staged[name] is None]
    if missing:
        raise TransactionError("staged records are missing: " + ", ".join(missing))
    create_journal(original, staged)
    try:
        for name in RECORDS:
            if original[name] != staged[name]:
                write_record(AI_DIR / name, staged[name])
        validation_env = os.environ.copy()
        validation_env.pop("AI_TASKS_BEFORE", None)
        task_backup = JOURNAL / "records" / "tasks.md"
        if task_backup.is_file():
            validation_env["AI_TASKS_BEFORE"] = str(task_backup)
        for script in ("ai-validate.py", "ai-validate-tasks.py"):
            result = subprocess.run(
                [sys.executable, str(SCRIPT_DIR / script)],
                cwd=ROOT,
                env=validation_env,
            )
            if result.returncode:
                raise TransactionError(f"{script} failed with exit code {result.returncode}")
        os.rename(JOURNAL, COMMITTED)
    except (OSError, TransactionError) as error:
        try:
            recover()
        except (OSError, ValueError, KeyError, TypeError, TransactionError) as recovery_error:
            raise TransactionError(
                f"{error}; rollback failed: {recovery_error}; recovery journal retained"
            ) from recovery_error
        raise
    try:
        fsync_dir(AI_DIR)
        remove_directory(COMMITTED)
    except (OSError, TransactionError) as error:
        raise TransactionError(f"transaction committed, but journal cleanup failed: {error}")
    print("Workflow transaction committed.")


def acquire_lock(stream):
    try:
        if os.name == "nt":
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as error:
        if error.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
            raise TransactionError("workflow records are locked by another process") from error
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for command in ("prepare", "apply"):
        sub.add_parser(command).add_argument("stage", type=Path)
    sub.add_parser("status")
    args = parser.parse_args()
    try:
        if LOCK.is_symlink() or (LOCK.exists() and not LOCK.is_file()):
            raise TransactionError(
                f"legacy or invalid lock at {LOCK}; stop all writers and resolve it before upgrading"
            )
        with LOCK.open("a+b") as lock:
            acquire_lock(lock)
            if args.command == "status":
                print("free" + (" (recovery pending)" if JOURNAL.exists() else ""))
            else:
                recover()
                if args.command == "prepare":
                    prepare(args.stage)
                else:
                    apply(args.stage)
    except (OSError, ValueError, KeyError, TypeError, TransactionError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
