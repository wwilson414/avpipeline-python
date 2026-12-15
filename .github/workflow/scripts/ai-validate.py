#!/usr/bin/env python3
import json, os, re, sys, glob
import subprocess
from pathlib import Path

script_dir = Path(__file__).resolve().parent
installed = script_dir.parent.name == "workflow" and script_dir.parent.parent.name == ".github"
root = script_dir.parent.parent.parent if installed else script_dir.parent.parent
ai_dir = root / ".github" / "ai" if installed else root / "ai"
AI = ai_dir.relative_to(root).as_posix()
os.chdir(root)
MAX_PROGRESS_EVENTS = 20   # keep in sync with ai-rotate-progress.py default
MAX_SESSION_HISTORY = 5    # keep in sync with task-state.schema.json
SCHEMA_VERSION = "1.1.0"

errors, warns = [], []
err = errors.append

def read(p):
    with open(p, encoding="utf-8") as f:
        return f.read()

def fences_balanced(text):
    open_f = None  # (char, length)
    for line in text.splitlines():
        m = re.match(r"^\s{0,3}(`{3,}|~{3,})(.*)$", line)
        if not m:
            continue
        run, rest = m.group(1), m.group(2)
        ch, n = run[0], len(run)
        if open_f is None:
            if ch == "`" and "`" in rest:
                continue  # inline code, not a fence
            open_f = (ch, n)
        elif ch == open_f[0] and n >= open_f[1] and rest.strip() == "":
            open_f = None
    return open_f is None

def schema_errors(value, rule, schema, location="$"):
    errors = []
    reference = rule.get("$ref")
    if reference:
        prefix = "#/$defs/"
        if not reference.startswith(prefix) or reference[len(prefix):] not in schema.get("$defs", {}):
            return [f"{location}: unsupported schema reference {reference!r}"]
        errors.extend(schema_errors(
            value, schema["$defs"][reference[len(prefix):]], schema, location
        ))

    expected = rule.get("type")
    if expected is not None:
        allowed = expected if isinstance(expected, list) else [expected]
        matches = {
            "object": lambda item: isinstance(item, dict),
            "array": lambda item: isinstance(item, list),
            "string": lambda item: isinstance(item, str),
            "integer": lambda item: isinstance(item, int) and not isinstance(item, bool),
            "number": lambda item: isinstance(item, (int, float)) and not isinstance(item, bool),
            "boolean": lambda item: isinstance(item, bool),
            "null": lambda item: item is None,
        }
        if not any(kind in matches and matches[kind](value) for kind in allowed):
            errors.append(f"{location}: expected {expected}, got {type(value).__name__}")
            return errors

    if "const" in rule and value != rule["const"]:
        errors.append(f"{location}: expected {rule['const']!r}, got {value!r}")
    if "enum" in rule and value not in rule["enum"]:
        errors.append(f"{location}: value {value!r} is not in the allowed set")

    if isinstance(value, str):
        if len(value) < rule.get("minLength", 0):
            errors.append(f"{location}: string is shorter than {rule['minLength']}")
        if "maxLength" in rule and len(value) > rule["maxLength"]:
            errors.append(f"{location}: string is longer than {rule['maxLength']}")
        if "pattern" in rule and re.search(rule["pattern"], value) is None:
            errors.append(f"{location}: value {value!r} does not match {rule['pattern']!r}")

    if isinstance(value, dict):
        for key in rule.get("required", []):
            if key not in value:
                errors.append(f"{location}: missing required property {key!r}")
        properties = rule.get("properties", {})
        if rule.get("additionalProperties") is False:
            for key in value.keys() - properties.keys():
                errors.append(f"{location}: unexpected property {key!r}")
        for key, child in properties.items():
            if key in value:
                errors.extend(schema_errors(value[key], child, schema, f"{location}.{key}"))

    if isinstance(value, list):
        if "minItems" in rule and len(value) < rule["minItems"]:
            errors.append(f"{location}: fewer than {rule['minItems']} items")
        if "maxItems" in rule and len(value) > rule["maxItems"]:
            errors.append(f"{location}: more than {rule['maxItems']} items")
        if rule.get("uniqueItems") and len({json.dumps(item, sort_keys=True) for item in value}) != len(value):
            errors.append(f"{location}: items must be unique")
        if "items" in rule:
            for index, item in enumerate(value):
                errors.extend(schema_errors(item, rule["items"], schema, f"{location}[{index}]"))

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in rule and value < rule["minimum"]:
            errors.append(f"{location}: value is below {rule['minimum']}")
        if "maximum" in rule and value > rule["maximum"]:
            errors.append(f"{location}: value is above {rule['maximum']}")

    for child in rule.get("allOf", []):
        errors.extend(schema_errors(value, child, schema, location))
    condition = rule.get("if")
    if condition is not None and not schema_errors(value, condition, schema, location):
        errors.extend(schema_errors(value, rule.get("then", {}), schema, location))
    return errors

# ---- task-state.json
ts_path = f"{AI}/task-state.json"
state = None
state_loaded = False
try:
    state = json.loads(read(ts_path))
    state_loaded = True
except FileNotFoundError:
    err(f"{ts_path}: file not found")
except (OSError, UnicodeError, ValueError) as e:
    err(f"{ts_path}: invalid JSON: {e}")

if state_loaded and not isinstance(state, dict):
    err(f"{ts_path}: top-level value must be an object")

if isinstance(state, dict):
    # Validate the complete state schema without requiring third-party packages.
    schema_path = f"{AI}/schema/task-state.schema.json"
    if os.path.exists(schema_path):
        try:
            schema = json.loads(read(schema_path))
            for violation in schema_errors(state, schema, schema):
                err(f"{ts_path}: schema violation: {violation}")
        except (OSError, UnicodeError, ValueError, TypeError) as e:
            err(f"{schema_path}: cannot read schema: {e}")
    else:
        err(f"{schema_path} not found; cannot validate state")

    # 2) Checks that work even without jsonschema
    if state.get("schema_version") != SCHEMA_VERSION:
        err(f"{ts_path}: schema_version must be {SCHEMA_VERSION}, got {state.get('schema_version')!r} (migrate state file)")

    cur = state.get("current_task")
    gstatus = state.get("status")

    if cur is not None and not isinstance(cur, dict):
        err(f"{ts_path}: current_task must be an object or null")
    elif isinstance(cur, dict):
        rc, mr = cur.get("retry_count", 0), cur.get("max_retries", 3)
        if isinstance(rc, int) and not isinstance(rc, bool) and isinstance(mr, int) and not isinstance(mr, bool):
            if rc > mr:
                err(f"{ts_path}: current_task {cur.get('id')} retry_count {rc} > max_retries {mr}")
            if rc >= mr and (cur.get("status") != "blocked" or gstatus != "blocked"):
                err(f"{ts_path}: current_task {cur.get('id')} reached max_retries and must be blocked")
        if cur.get("id") in (cur.get("depends_on") or []):
            err(f"{ts_path}: current_task {cur.get('id')} depends on itself")
        if cur.get("status") == "blocked" and gstatus != "blocked":
            err(f"{ts_path}: blocked current_task requires global status 'blocked'")

    if gstatus == "complete" and cur is not None:
        err(f"{ts_path}: status is 'complete' but current_task is not null")

    # 3) session_history: newest first, bounded
    hist = state.get("session_history") or []
    if isinstance(hist, list):
        if len(hist) > MAX_SESSION_HISTORY:
            err(f"{ts_path}: session_history has {len(hist)} entries (> {MAX_SESSION_HISTORY}); drop the oldest")
        stamps = [h.get("timestamp", "") for h in hist if isinstance(h, dict)]
        if any(a < b for a, b in zip(stamps, stamps[1:])):
            err(f"{ts_path}: session_history is not newest-first")

    # 4) session metadata
    sess = state.get("session") or {}
    if not (isinstance(sess, dict) and sess.get("task_id_prefix")):
        warns.append("session.task_id_prefix is not set; Decomposer cannot create task IDs")

    # 5) archive pointers must exist and use the canonical paths
    arch = state.get("archive") or {}
    if isinstance(arch, dict):
        expected_archives = {
            "progress_archive": f"{AI}/archive/progress-archive.md",
            "tasks_archive": f"{AI}/archive/tasks-archive.md",
        }
        for k, expected in expected_archives.items():
            v = arch.get(k)
            if isinstance(v, str) and v and not os.path.exists(v):
                err(f"archive pointer '{k}' -> {v} does not exist")
            if v != expected:
                err(f"archive.{k} must be {expected}, got {v!r}")

# ---- progress.md: bounded, newest first
event_re = re.compile(r"^## \d{4}-\d{2}-\d{2} \d{2}:\d{2} - \S.*$")
stamp_re = re.compile(r"(?m)^## (\d{4}-\d{2}-\d{2} \d{2}:\d{2}) - ")
legacy_event_re = re.compile(r"^[-*] \*\*\d{4}-\d{2}-\d{2} \d{2}:\d{2}\*\*:")
prog = f"{AI}/progress.md"
if os.path.exists(prog):
    progress_text = read(prog)
    progress_lines = progress_text.splitlines()
    invalid_headings = [
        line for line in progress_lines
        if line.startswith("## ") and not event_re.match(line)
    ]
    if invalid_headings:
        err(f"{prog}: non-event level-2 heading '{invalid_headings[0]}'")
    if any(legacy_event_re.match(line) for line in progress_lines):
        err(f"{prog}: legacy dated bullet events found; use '## YYYY-MM-DD HH:MM - title'")
    stamps = [
        match.group(1)
        for line in progress_lines
        if (match := stamp_re.match(line))
    ]
    if len(stamps) > MAX_PROGRESS_EVENTS:
        err(f"{prog}: {len(stamps)} events (> {MAX_PROGRESS_EVENTS}); run {script_dir / 'ai-rotate-progress.py'} on a prepared stage")
    if any(a < b for a, b in zip(stamps, stamps[1:])):
        err(f"{prog}: events are not in reverse chronological order")

# ---- progress archive: canonical event format and newest first
progress_archive = f"{AI}/archive/progress-archive.md"
if os.path.exists(progress_archive):
    archive_text = read(progress_archive)
    if legacy_event_re.search(archive_text):
        err(f"{progress_archive}: legacy dated bullet events found")
    invalid_archive_headings = [
        line for line in archive_text.splitlines()
        if line.startswith("## ") and not event_re.match(line)
    ]
    if invalid_archive_headings:
        err(f"{progress_archive}: non-event level-2 heading '{invalid_archive_headings[0]}'")
    archive_stamps = [
        match.group(1)
        for match in stamp_re.finditer(archive_text)
    ]
    if any(a < b for a, b in zip(archive_stamps, archive_stamps[1:])):
        err(f"{progress_archive}: events are not in reverse chronological order")

# ---- handoff.md: one canonical current handoff
ho = f"{AI}/handoff.md"
if os.path.exists(ho):
    handoff_text = read(ho)
    handoff_lines = handoff_text.splitlines()
    if not handoff_lines or handoff_lines[0].strip() != "# Current Handoff":
        err(f"{ho}: first line must be '# Current Handoff' (no front matter or preamble)")
    n = len(re.findall(r"(?m)^# Current Handoff\s*$", handoff_text))
    if n != 1:
        err(f"{ho}: expected exactly one '# Current Handoff' heading, found {n}")
    sections = re.findall(r"(?m)^## (.+?)\s*$", handoff_text)
    required_sections = ["Goal", "Execution State", "Blockers", "Next Step"]
    for section in required_sections:
        if sections.count(section) != 1:
            err(f"{ho}: expected exactly one '## {section}' section")
    unexpected_sections = [
        section for section in sections if section not in required_sections
    ]
    if unexpected_sections:
        err(f"{ho}: unexpected section(s): {', '.join(unexpected_sections)}")

# ---- plan.md / tasks.md: no history or session logs
for name in ("plan.md", "tasks.md"):
    p = f"{AI}/{name}"
    if os.path.exists(p) and re.search(
            r"(?im)^#{1,6}\s*(change history|session log|changelog)\b", read(p)):
        err(f"{p}: contains change-history/session-log section")

# ---- workflow md (archive excluded): balanced fences, no conflict markers
for p in glob.glob(f"{AI}/**/*.md", recursive=True):
    if p.replace("\\", "/").startswith(f"{AI}/archive/"):
        continue
    text = read(p)
    if not fences_balanced(text):
        err(f"{p}: unbalanced code fences")
    if re.search(r"(?m)^(<{7}|>{7}) ", text):
        err(f"{p}: merge conflict markers present")

for w in warns:
    print(f"WARN: {w}")
if errors:
    for e in errors:
        print(f"ERROR: {e}")
else:
    print("ai records OK")

# Whitespace check limited to workflow records, not business code.
try:
    result = subprocess.run(["git", "diff", "--check", "--", AI], capture_output=True, text=True)
except OSError as error:
    print(f"ERROR: cannot run git diff --check: {error}", file=sys.stderr)
    sys.exit(1)
if result.returncode:
    print(f"ERROR: git diff --check reports whitespace problems in {AI}", file=sys.stderr)
    sys.stderr.write(result.stdout + result.stderr)
    sys.exit(1)
try:
    unmerged = subprocess.run(
        ["git", "ls-files", "--unmerged", "--", AI],
        capture_output=True,
        text=True,
        check=True,
    )
except (OSError, subprocess.CalledProcessError) as error:
    print(f"ERROR: cannot inspect unmerged workflow files: {error}", file=sys.stderr)
    sys.exit(1)
if unmerged.stdout.strip():
    print("ERROR: unresolved Git index entries remain in workflow records:", file=sys.stderr)
    sys.stderr.write(unmerged.stdout)
    sys.exit(1)
sys.exit(1 if errors else 0)
