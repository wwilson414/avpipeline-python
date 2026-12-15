#!/usr/bin/env python3
"""Archive the completed current milestone in a prepared workflow snapshot."""

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

from stage_snapshot import staged_ai


class ArchiveError(Exception):
    pass


def atomic_write(path, text):
    mode = path.stat().st_mode & 0o777
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".ai-archive-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def split_task_tables(section):
    lines = section.splitlines()
    tables = []
    expected_header = (
        "ID", "Task", "Executor", "Priority", "Status", "Depends On", "Acceptance Gate"
    )
    index = 0
    while index + 1 < len(lines):
        if not lines[index].lstrip().startswith("|") or not re.match(
            r"^\s*\|[\s:\-|]+\|\s*$", lines[index + 1]
        ):
            index += 1
            continue
        header = [cell.strip() for cell in lines[index].strip().strip("|").split("|")]
        if tuple(header) != expected_header:
            raise ArchiveError(
                f"active milestone task table must use columns {list(expected_header)}"
            )
        index += 2
        rows = []
        while index < len(lines) and lines[index].lstrip().startswith("|"):
            cells = [cell.strip() for cell in lines[index].strip().strip("|").split("|")]
            if len(cells) != len(header):
                raise ArchiveError("active milestone task table contains a malformed row")
            rows.append(dict(zip(header, cells)))
            index += 1
        tables.append(rows)
    if not tables or not any(tables):
        raise ArchiveError("active milestone has no task rows to archive")
    return [row for table in tables for row in table]


def active_milestones(text):
    return list(re.finditer(r"(?m)^(#{2,3}) Active (M[0-9]+):\s*(.*?)\s*$", text))


def active_task_count(text):
    heading, lines, count, index = "", text.splitlines(), 0, 0
    while index + 1 < len(lines):
        line = lines[index]
        if line.startswith("#"):
            heading = line.lstrip("# ").strip().lower()
        if lines[index].lstrip().startswith("|") and re.match(
            r"^\s*\|[\s:\-|]+\|\s*$", lines[index + 1]
        ):
            header = [cell.strip() for cell in lines[index].strip().strip("|").split("|")]
            is_inactive = heading.startswith(("deferred", "superseded"))
            index += 2
            while index < len(lines) and lines[index].lstrip().startswith("|"):
                cells = [cell.strip() for cell in lines[index].strip().strip("|").split("|")]
                if not is_inactive and "ID" in header and len(cells) == len(header):
                    count += 1
                index += 1
            continue
        index += 1
    return count


def add_empty_active_section(text):
    if re.search(r"(?m)^## Active Tasks\s*$", text):
        heading = re.search(r"(?m)^## Active Tasks\s*$", text)
        assert heading is not None
        end = re.search(r"(?m)^## ", text[heading.end():])
        body_end = heading.end() + end.start() if end else len(text)
        body = text[heading.end():body_end]
        if body.strip() and body.strip() != "No active tasks.":
            raise ArchiveError("cannot replace unrecognized content under 'Active Tasks'")
        return (
            text[:heading.end()]
            + "\n\nNo active tasks.\n\n"
            + text[body_end:].lstrip("\n")
        )
    match = re.search(r"(?m)^## (?:Superseded|Deferred)\b", text)
    insertion = match.start() if match else len(text)
    section = "## Active Tasks\n\nNo active tasks.\n\n"
    return text[:insertion].rstrip("\n") + "\n\n" + section + text[insertion:].lstrip("\n")


def archive_milestone(ai_dir, timestamp, session):
    tasks_path = ai_dir / "tasks.md"
    state_path = ai_dir / "task-state.json"
    archive_path = ai_dir / "archive" / "tasks-archive.md"
    progress_path = ai_dir / "progress.md"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    if not isinstance(state, dict):
        raise ArchiveError("task-state.json must contain an object")
    milestone = state.get("current_milestone")
    if not isinstance(milestone, str) or re.fullmatch(r"M[0-9]+", milestone) is None:
        raise ArchiveError("task-state.json has an invalid current_milestone")

    tasks_text = tasks_path.read_text(encoding="utf-8")
    archive_text = archive_path.read_text(encoding="utf-8")
    matches = [match for match in active_milestones(tasks_text) if match.group(2) == milestone]
    archived_heading = re.search(
        rf"(?m)^## Archived {re.escape(milestone)}(?::|\s*$)", archive_text
    )
    if not matches:
        if archived_heading and state.get("current_milestone_status") == "done":
            print(f"{milestone} is already archived.")
            return
        raise ArchiveError(f"active section for {milestone} was not found")
    if len(matches) != 1:
        raise ArchiveError(f"expected exactly one active section for {milestone}")
    if archived_heading:
        raise ArchiveError(f"{milestone} is already present in the task archive")
    if state.get("current_milestone_status") == "done":
        raise ArchiveError(f"{milestone} is marked done but is still active in tasks.md")

    current = matches[0]
    level = len(current.group(1))
    next_heading = re.search(
        rf"(?m)^(?:#{{1,{level}}}\s|#{{2,3}} Active M[0-9]+:)",
        tasks_text[current.end():],
    )
    section_end = current.end() + next_heading.start() if next_heading else len(tasks_text)
    section = tasks_text[current.start():section_end]
    rows = split_task_tables(section)
    unfinished = [
        row.get("ID", "<unknown>")
        for row in rows
        if row.get("Status", "").strip("`") != "done"
    ]
    if unfinished:
        raise ArchiveError("milestone has unfinished tasks: " + ", ".join(unfinished))
    current_task = state.get("current_task")
    if current_task is not None:
        if not isinstance(current_task, dict):
            raise ArchiveError("task-state.json current_task must be an object or null")
        current_row = next(
            (row for row in rows if row.get("ID") == current_task.get("id")),
            None,
        )
        if (
            current_row is None
            or current_row.get("Status") != "done"
            or current_task.get("status") != "done"
        ):
            raise ArchiveError("current_task must match a completed task in the active milestone")

    marker = re.search(r"(?m)^.*ARCHIVE-INSERT-POINT.*(?:\n|$)", archive_text)
    if marker is None or len(re.findall(r"(?m)^.*ARCHIVE-INSERT-POINT.*$", archive_text)) != 1:
        raise ArchiveError("task archive must contain exactly one ARCHIVE-INSERT-POINT marker")

    archived_section = re.sub(
        rf"^#{{{level}}} Active {re.escape(milestone)}:",
        f"## Archived {milestone}:",
        section,
        count=1,
    ).strip("\n")
    archive_prefix = archive_text[:marker.end()].rstrip("\n")
    archive_suffix = archive_text[marker.end():].lstrip("\n")
    updated_archive = (
        archive_prefix + "\n\n" + archived_section + "\n\n" + archive_suffix
    ).rstrip("\n") + "\n"
    updated_tasks = tasks_text[:current.start()] + tasks_text[section_end:]
    remaining = active_milestones(updated_tasks)
    if not remaining:
        if active_task_count(updated_tasks):
            raise ArchiveError("active task rows remain outside an active milestone section")
        updated_tasks = add_empty_active_section(updated_tasks)

    next_milestone = remaining[0].group(2) if remaining else None
    state["current_task"] = None
    if next_milestone:
        state["current_milestone"] = next_milestone
        state["current_milestone_status"] = "pending"
        state["status"] = "active"
        next_step = f"Continue with {next_milestone}"
    else:
        state["current_milestone_status"] = "done"
        state["status"] = "complete"
        next_step = "Await next milestone"
    history = state.get("session_history")
    if not isinstance(history, list) or any(not isinstance(entry, dict) for entry in history):
        raise ArchiveError("task-state.json session_history must be an array")
    action = f"Archived {milestone} ({len(rows)} tasks)"
    history.append({
        "timestamp": timestamp,
        "session": session,
        "action": action,
        "next": next_step,
    })
    history.sort(key=lambda entry: entry.get("timestamp", ""), reverse=True)
    state["session_history"] = history[:5]
    progress_text = progress_path.read_text(encoding="utf-8")
    title = current.group(3).strip() or milestone
    progress_event = (
        f"## {timestamp} - Closed {milestone}: {title}\n\n"
        f"Archived {len(rows)} completed tasks from {milestone}.\n\n"
    )
    first_event = re.search(r"(?m)^## \d{4}-\d{2}-\d{2} \d{2}:\d{2} - ", progress_text)
    if first_event:
        updated_progress = (
            progress_text[:first_event.start()]
            + progress_event
            + progress_text[first_event.start():]
        )
    else:
        footer = re.search(r"(?m)^<!-- End of active progress window\. -->", progress_text)
        if footer:
            updated_progress = (
                progress_text[:footer.start()].rstrip("\n")
                + "\n\n" + progress_event
                + progress_text[footer.start():]
            )
        else:
            updated_progress = progress_text.rstrip("\n") + "\n\n" + progress_event

    atomic_write(archive_path, updated_archive)
    atomic_write(tasks_path, updated_tasks)
    atomic_write(state_path, json.dumps(state, indent=2, ensure_ascii=False) + "\n")
    atomic_write(progress_path, updated_progress)
    rotate = subprocess.run(
        [sys.executable, str(Path(__file__).resolve().parent / "ai-rotate-progress.py"),
         str(ai_dir.parent)],
        capture_output=True,
        text=True,
    )
    if rotate.returncode:
        if rotate.stdout:
            sys.stdout.write(rotate.stdout)
        if rotate.stderr:
            sys.stderr.write(rotate.stderr)
        raise ArchiveError(f"progress rotation failed with exit code {rotate.returncode}")
    if rotate.stdout:
        sys.stdout.write(rotate.stdout)
    print(f"Archived {milestone}: {len(rows)} completed task(s).")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", type=Path, help="Directory prepared by ai-lock.py")
    parser.add_argument("--timestamp", default=datetime.now().strftime("%Y-%m-%d %H:%M"))
    parser.add_argument("--session", default="archive-milestone")
    args = parser.parse_args()
    try:
        ai_dir = staged_ai(args.stage)
        datetime.strptime(args.timestamp, "%Y-%m-%d %H:%M")
        if not args.session.strip():
            raise ArchiveError("session must not be empty")
        archive_milestone(ai_dir, args.timestamp, args.session.strip())
    except (OSError, UnicodeError, ValueError, ArchiveError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
