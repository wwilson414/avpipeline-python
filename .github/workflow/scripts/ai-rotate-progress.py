#!/usr/bin/env python3
import argparse
import os, re, sys, tempfile
from pathlib import Path

from stage_snapshot import staged_ai

parser = argparse.ArgumentParser(description="Rotate staged progress events into the archive.")
parser.add_argument("stage", type=Path, help="Directory prepared by ai-lock.py")
parser.add_argument("keep", nargs="?", type=int, default=20)
args = parser.parse_args()
try:
    ai_dir = staged_ai(args.stage)
except (OSError, UnicodeError, ValueError) as error:
    sys.exit(f"ERROR: invalid staging snapshot: {error}")
keep = args.keep
if keep < 1:
    parser.error("keep must be >= 1")
progress = str(ai_dir / "progress.md")
archive = str(ai_dir / "archive" / "progress-archive.md")
if not os.path.isfile(progress):
    sys.exit(f"progress.md not found: {progress}")
if not os.path.isfile(archive):
    sys.exit(f"progress archive not found: {archive}")

def read(p):
    with open(p, encoding="utf-8") as f:
        return f.read()

def atomic_write(path, content):
    mode = os.stat(path).st_mode & 0o777 if os.path.exists(path) else 0o644
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)

# An event starts with: ## YYYY-MM-DD HH:MM - title
pat = re.compile(r"(?m)^## (?=\d{4}-\d{2}-\d{2} \d{2}:\d{2} - \S)")
legacy_pat = re.compile(r"(?m)^[-*] \*\*\d{4}-\d{2}-\d{2} \d{2}:\d{2}\*\*:")
stamp_pat = re.compile(r"^## (\d{4}-\d{2}-\d{2} \d{2}:\d{2}) - ")

def event_timestamp(event):
    match = stamp_pat.match(event)
    if match is None:
        raise SystemExit("progress event has no canonical timestamp")
    return match.group(1)

def split_events(text):
    """Return (head, [event_text, ...], footer); each event ends with a blank line."""
    starts = [m.start() for m in pat.finditer(text)]
    if not starts:
        return text, [], ""
    first = starts[0]
    footer_at = text.find("\n<!-- End of active progress window. -->", first)
    end = footer_at if footer_at >= 0 else len(text)
    starts = [m.start() for m in pat.finditer(text[:end])]
    bounds = starts + [end]
    evs = [text[a:b].strip("\n") + "\n\n" for a, b in zip(bounds, bounds[1:])]
    footer = text[footer_at:].lstrip("\n") if footer_at >= 0 else ""
    return text[:first], evs, footer

text = read(progress)
if legacy_pat.search(text):
    raise SystemExit(
        "progress.md contains legacy dated bullet events; "
        "migrate them to '## YYYY-MM-DD HH:MM - title' first"
    )
invalid = [
    line for line in text.splitlines()
    if line.startswith("## ")
    and not pat.match(line)
]
if invalid:
    raise SystemExit(f"progress.md contains non-event level-2 heading: {invalid[0]}")

head, events, footer = split_events(text)
ordered_events = sorted(
    events,
    key=event_timestamp,
    reverse=True,
)

if len(events) <= keep:
    if events != ordered_events:
        atomic_write(progress, head + "".join(ordered_events).rstrip("\n") + "\n\n" + footer)
    print(f"progress.md has {len(events)} events (<= {keep}); nothing to rotate")
    sys.exit(0)

kept, displaced = ordered_events[:keep], ordered_events[keep:]

# 1) archive first. Dedupe by full event text so that two different events
#    in the same minute are never confused with each other.
arch_text = read(archive)
arch_head, arch_events, _ = split_events(arch_text)
if legacy_pat.search(arch_text):
    raise SystemExit(
        "progress-archive.md contains legacy dated bullet events; migrate the archive first"
    )
invalid_archive_headings = [
    line for line in arch_text.splitlines()
    if line.startswith("## ") and not pat.match(line)
]
if invalid_archive_headings:
    raise SystemExit(
        "progress-archive.md contains a non-event level-2 heading; migrate the archive first"
    )
seen = {e.strip() for e in arch_events}
new = [e for e in displaced if e.strip() not in seen]
merged = sorted(
    new + arch_events,
    key=event_timestamp,
    reverse=True,
)
if new or merged != arch_events:
    if arch_head and not arch_head.endswith("\n\n"):
        arch_head = arch_head.rstrip("\n") + "\n\n"
    atomic_write(archive, (arch_head + "".join(merged)).rstrip("\n") + "\n")

# 2) atomically rewrite progress.md (only after the archive is safely written)
current = head + "".join(kept).rstrip("\n")
if footer:
    current += "\n\n" + footer.strip("\n")
atomic_write(progress, current.rstrip("\n") + "\n")

print(f"rotated: kept {len(kept)}, archived {len(new)} "
      f"(skipped {len(displaced) - len(new)} duplicates) -> {archive}")
