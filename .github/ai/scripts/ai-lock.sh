#!/usr/bin/env bash
# Per-worktree advisory lock for .github/ai workflow records.
#
# Usage:
#   ai-lock.sh hold <owner> [--wait <seconds>]
#   ai-lock.sh status
#
# Start `hold` as an attached async command and retain its shell session ID.
# Stop that exact session after editing and validating the workflow records.
# The kernel releases the lock when the holder exits, including on a crash.
# The stable lock file lives under this worktree's Git directory and is never
# removed, so concurrent holders always contend on the same inode.
#
# The owner label is diagnostic only; ownership is the open flock held by the
# specific `hold` process. The lock does not authorize roles or span worktrees.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$SCRIPT_DIR/../../.." && pwd)"
cd "$ROOT"

usage() {
  echo "usage: $0 hold <owner> [--wait <seconds>] | status" >&2
  exit 2
}

cmd="${1:-status}"
owner="${2:-}"
wait_seconds=0

case "$cmd" in
  hold)
    [ -n "$owner" ] || usage
    case "$owner" in
      *[!A-Za-z0-9_.-]*)
        echo "owner must match [A-Za-z0-9_.-]+" >&2
        exit 2
        ;;
    esac
    shift 2
    if [ "$#" -gt 0 ]; then
      [ "$#" -eq 2 ] && [ "$1" = "--wait" ] || usage
      wait_seconds="$2"
      case "$wait_seconds" in
        ''|*[!0-9]*)
          echo "--wait must be a non-negative integer" >&2
          exit 2
          ;;
      esac
    fi
    ;;
  status)
    [ "$#" -le 1 ] || usage
    ;;
  *)
    usage
    ;;
esac

command -v flock >/dev/null 2>&1 || {
  echo "flock is required to coordinate workflow record writes" >&2
  exit 2
}

LOCK_FILE="$(git rev-parse --git-path avpipeline-workflow.lock)"
INFO_FILE="${LOCK_FILE}.info"
mkdir -p "$(dirname "$LOCK_FILE")"
umask 077

show_holder() {
  if [ -f "$INFO_FILE" ]; then
    cat "$INFO_FILE" 8>&- 9>&-
  else
    echo "holder metadata unavailable"
  fi
}

cleanup_stale_artifacts() {
  local path
  local -a stale_paths=()
  shopt -s nullglob
  stale_paths=("${INFO_FILE}.tmp."* "${LOCK_FILE}.wait."*)
  shopt -u nullglob
  for path in "${stale_paths[@]}"; do
    if [ -d "$path" ]; then
      rm -f "$path/wake" 8>&- 9>&-
      rmdir "$path" 8>&- 9>&- 2>/dev/null || true
    else
      rm -f "$path" 8>&- 9>&-
    fi
  done
}

case "$cmd" in
  status)
    exec 8>"$LOCK_FILE"
    if flock -n 8; then
      cleanup_stale_artifacts
      rm -f "$INFO_FILE" 8>&-
      echo "free"
      exit 0
    fi
    printf 'locked: '
    show_holder
    exit 1
    ;;

  hold)
    exec 9>"$LOCK_FILE"
    if [ "$wait_seconds" -eq 0 ]; then
      if ! flock -n 9; then
        printf 'LOCKED: '
        show_holder >&2
        exit 1
      fi
    elif ! flock -x -w "$wait_seconds" 9; then
      printf 'LOCKED after %ss: ' "$wait_seconds" >&2
      show_holder >&2
      exit 1
    fi

    cleanup_stale_artifacts
    token="$$-${RANDOM}-${RANDOM}-$(date +%s 9>&-)"
    info_tmp="$(mktemp "${INFO_FILE}.tmp.XXXXXX" 9>&-)"
    printf 'owner=%s pid=%s token=%s acquired=%s\n' \
      "$owner" "$$" "$token" "$(date '+%Y-%m-%d %H:%M:%S %z' 9>&-)" \
      > "$info_tmp"
    mv -f "$info_tmp" "$INFO_FILE" 9>&-

    stopping=0
    wait_dir=""
    cleanup() {
      local current
      current="$(cat "$INFO_FILE" 7>&- 9>&- 2>/dev/null || true)"
      if [[ "$current" == *"token=$token "* ]]; then
        rm -f "$INFO_FILE" 7>&- 9>&-
      fi
      if [ -n "$wait_dir" ]; then
        rm -f "$wait_dir/wake" 7>&- 9>&-
        rmdir "$wait_dir" 7>&- 9>&- 2>/dev/null || true
      fi
    }

    stop_holder() {
      stopping=1
      printf '\n' >&7
    }

    trap cleanup EXIT
    trap stop_holder HUP INT TERM
    wait_dir="$(mktemp -d "${LOCK_FILE}.wait.XXXXXX" 9>&-)"
    mkfifo "$wait_dir/wake" 9>&-
    exec 7<>"$wait_dir/wake"
    rm -f "$wait_dir/wake" 7>&- 9>&-
    rmdir "$wait_dir" 7>&- 9>&-
    wait_dir=""
    printf 'workflow lock held: owner=%s pid=%s token=%s\n' \
      "$owner" "$$" "$token"
    while [ "$stopping" -eq 0 ]; do
      IFS= read -r -t 3600 -u 7 _ || true
    done
    ;;
esac
