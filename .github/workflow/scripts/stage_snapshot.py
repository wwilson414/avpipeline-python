"""Locate and verify a staged workflow snapshot before editing it."""

import json
from pathlib import Path


def staged_ai(stage):
    script_dir = Path(__file__).resolve().parent
    installed = script_dir.parent.name == "workflow" and script_dir.parent.parent.name == ".github"
    root = script_dir.parent.parent.parent if installed else script_dir.parent.parent
    live_ai = (root / ".github" / "ai" if installed else root / "ai").resolve()
    if stage.is_symlink() or not stage.is_dir():
        raise ValueError(f"invalid staging directory: {stage}")
    stage = stage.resolve()
    candidate = stage / "ai"
    manifest_path = stage / ".ai-snapshot.json"
    if (
        candidate.is_symlink() or not candidate.is_dir()
        or (candidate / "archive").is_symlink() or manifest_path.is_symlink()
    ):
        raise ValueError("staging directory must contain records and a snapshot manifest")
    candidate = candidate.resolve()
    if stage == live_ai or live_ai in stage.parents or (
        candidate == live_ai or live_ai in candidate.parents or candidate in live_ai.parents
    ):
        raise ValueError("staging directory must not contain or be inside live workflow records")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(manifest, dict) or not {
        "progress.md", "tasks.md", "task-state.json", "archive/progress-archive.md",
        "archive/tasks-archive.md",
    }.issubset(manifest):
        raise ValueError("invalid staging snapshot manifest")
    return candidate
