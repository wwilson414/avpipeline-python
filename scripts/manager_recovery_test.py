#!/usr/bin/env python3
"""Exercise the actual channel manager with isolated synthetic UDP input."""

import argparse
import hashlib
import json
import logging
import multiprocessing
import os
from pathlib import Path
import re
import select
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from unittest.mock import patch

from media_benchmark import (
    BenchmarkError, run_capture, safe_run_directory, source_command,
    tool_versions, udp_drop_counters, write_json,
)


CHANNEL = "synthetic"
SEGMENT_SECONDS = 4
LIVE_WINDOW = 1
PRESERVED_SEGMENTS = 1
RETENTION_SECONDS = SEGMENT_SECONDS * (LIVE_WINDOW + PRESERVED_SEGMENTS + 1)
TIMEOUT_SECONDS = 45
FIXTURE_SECONDS = 65


def _isolated_manager(directory, mode, input_port, packager_port):
    directory = Path(directory)
    logs = directory / "logs"
    workers = directory / "workers"
    probe_dir = directory / "probe"
    for path in (logs, workers, probe_dir):
        path.mkdir()
    os.environ["TMPDIR"] = str(probe_dir)
    tempfile.tempdir = str(probe_dir)

    process_log = open(logs / "manager-process.log", "a", encoding="utf-8")
    os.dup2(process_log.fileno(), 1)
    os.dup2(process_log.fileno(), 2)

    config = {
        "baseDir": str(directory / "output"),
        "multiviewChannels": [{
            "id": CHANNEL,
            "enabled": True,
            "transcode_mode": mode,
            "input": {"mode": "unicast", "udp_port": input_port},
            "video": {
                "encoder": "avc",
                "average_bitrate": 8_500_000,
                "gop_size": 60,
                "keyint_min": 60,
            },
            "audio": {"encoder": "aac"},
            "packager": {
                "udp_port": packager_port,
                "segment_duration": SEGMENT_SECONDS,
                "live_window_size": LIVE_WINDOW,
                "preserved_segments_outside_live_window": PRESERVED_SEGMENTS,
            },
        }],
    }
    config_path = directory / "mvc.json"
    write_json(config_path, config)

    real_makedirs = os.makedirs
    real_file_handler = logging.FileHandler
    redirected_directories = {
        "/run/avpipeline": directory / "pid",
        "/run/avpipeline/workers": workers,
        "/var/log/avpipeline": logs,
    }

    def isolated_makedirs(path, *args, **kwargs):
        if os.fspath(path) not in redirected_directories:
            raise RuntimeError(f"unexpected manager import directory: {path}")
        return real_makedirs(redirected_directories[os.fspath(path)], *args, **kwargs)

    def isolated_file_handler(path, *args, **kwargs):
        if os.fspath(path) != "/var/log/avpipeline/avpipeline.log":
            raise RuntimeError(f"unexpected manager import log: {path}")
        return real_file_handler(logs / "avpipeline.log", *args, **kwargs)

    with patch("os.makedirs", side_effect=isolated_makedirs), \
            patch("logging.FileHandler", side_effect=isolated_file_handler):
        import avpipeline

    avpipeline.PID_DIR = str(directory / "pid")
    avpipeline.WORKER_PID_DIR = str(workers)
    avpipeline.LOG_DIR = str(logs)
    avpipeline.JSON_FILE = str(config_path)
    avpipeline.run_manager_loop(CHANNEL)


def _ports():
    sockets = []
    try:
        for _ in range(2):
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.bind(("127.0.0.1", 0))
            sockets.append(sock)
        return tuple(sock.getsockname()[1] for sock in sockets)
    finally:
        for sock in sockets:
            sock.close()


def _pid_is_running(pidfd):
    return not select.select([pidfd], [], [], 0)[0]


def _worker_reaped(pid, pidfd):
    return not _pid_is_running(pidfd) and not Path(f"/proc/{pid}").exists()


def _worker(directory, role, manager_pid, handles):
    path = directory / "workers" / f"{CHANNEL}_{role}.pid"
    try:
        pid = int(path.read_text(encoding="ascii").strip())
        if pid in handles:
            return pid if _pid_is_running(handles[pid]) else None
        pidfd = os.pidfd_open(pid)
    except (FileNotFoundError, ProcessLookupError, ValueError):
        return None

    try:
        status = Path(f"/proc/{pid}/status").read_text(encoding="ascii")
        parent_match = re.search(r"^PPid:\s+(\d+)$", status, re.M)
        executable = os.path.realpath(f"/proc/{pid}/exe")
        expected = shutil.which("packager" if role == "shaka" else "ffmpeg")
        if (parent_match is None or int(parent_match.group(1)) != manager_pid
                or expected is None or executable != os.path.realpath(expected)
                or not _pid_is_running(pidfd)):
            os.close(pidfd)
            return None
    except (FileNotFoundError, ProcessLookupError):
        os.close(pidfd)
        return None
    handles[pid] = pidfd
    return pid


def _observe_monitors(manager_pid, handles):
    children_path = Path(f"/proc/{manager_pid}/task/{manager_pid}/children")
    try:
        children = [int(value) for value in
                    children_path.read_text(encoding="ascii").split()]
    except FileNotFoundError:
        return
    for pid in children:
        if pid in handles:
            continue
        try:
            command = Path(f"/proc/{pid}/cmdline").read_bytes()
            if b"multiprocessing.spawn" not in command or b"spawn_main" not in command:
                continue
            pidfd = os.pidfd_open(pid)
            try:
                status = Path(f"/proc/{pid}/status").read_text(encoding="ascii")
                parent = re.search(r"^PPid:\s+(\d+)$", status, re.M)
                if parent and int(parent.group(1)) == manager_pid and _pid_is_running(pidfd):
                    handles[pid] = pidfd
                    pidfd = None
            finally:
                if pidfd is not None:
                    os.close(pidfd)
        except (FileNotFoundError, ProcessLookupError):
            continue


def _snapshot(output_dir):
    snapshots = {}
    try:
        master = (output_dir / f"{CHANNEL}.m3u8").read_text(encoding="utf-8")
        dash = (output_dir / f"{CHANNEL}.mpd").read_text(encoding="utf-8")
        ET.fromstring(dash)
        for track in ("video", "audio-1"):
            playlist = output_dir / f"{CHANNEL}_{track}.m3u8"
            text = playlist.read_text(encoding="utf-8")
            init = re.search(r'^#EXT-X-MAP:URI="([^"]+)"$', text, re.M)
            segments = [
                line.strip() for line in text.splitlines()
                if line.strip() and not line.startswith("#")]
            if not init or not segments:
                return None
            names = [init.group(1), *segments]
            if any(Path(name).name != name or not (output_dir / name).is_file()
                   for name in names):
                return None
            if playlist.name not in master or init.group(1) not in dash:
                return None
            snapshots[track] = {"init": init.group(1), "segments": segments,
                                "playlist": text}
    except (OSError, ET.ParseError):
        return None
    return {"tracks": snapshots, "master": master, "dash": dash}


def _wait_for(predicate, manager, source, timeout, description, monitor=None):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not manager.is_alive():
            raise BenchmarkError(
                f"manager exited {manager.exitcode} while waiting for {description}")
        if source is not None and source.poll() is not None:
            raise BenchmarkError(
                f"synthetic source exited {source.returncode} while waiting for {description}")
        if monitor is not None:
            monitor()
        result = predicate()
        if result:
            return result
        time.sleep(0.1)
    raise BenchmarkError(f"timed out waiting for {description}")


def _retained_files(output_dir, snapshot):
    retained = {}
    for track in snapshot["tracks"].values():
        segments = []
        for name in track["segments"]:
            path = output_dir / name
            stat = path.stat()
            expires = stat.st_mtime + RETENTION_SECONDS
            segments.append(expires)
            retained[name] = {
                "expires": expires,
                "size": stat.st_size,
                "mtime_ns": stat.st_mtime_ns,
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            }
        init_path = output_dir / track["init"]
        init_stat = init_path.stat()
        retained[track["init"]] = {
            "expires": max(segments),
            "size": init_stat.st_size,
            "mtime_ns": init_stat.st_mtime_ns,
            "sha256": hashlib.sha256(init_path.read_bytes()).hexdigest(),
        }
    return retained


def _check_retained(output_dir, retained, verify_hash=False):
    now = time.time()
    for name, metadata in retained.items():
        if now < metadata["expires"]:
            path = output_dir / name
            try:
                stat = path.stat()
            except FileNotFoundError as exc:
                raise BenchmarkError(
                    f"retired generation file removed before retention expired: {path}") from exc
            if (stat.st_size != metadata["size"]
                    or stat.st_mtime_ns != metadata["mtime_ns"]):
                raise BenchmarkError(f"retired generation file changed: {path}")
            if (verify_hash
                    and hashlib.sha256(path.read_bytes()).hexdigest() != metadata["sha256"]):
                raise BenchmarkError(f"retired generation file changed: {path}")


def _new_published_segments(output_dir, previous, current, published_after,
                            require_discontinuity):
    eligible = set(current["segments"])
    if require_discontinuity:
        marker = "#EXT-X-DISCONTINUITY\n"
        if current["playlist"].count(marker) <= previous["playlist"].count(marker):
            return []
        following_marker = current["playlist"].rsplit(marker, 1)[1]
        eligible.intersection_update(following_marker.splitlines())
    return [
        name for name in current["segments"]
        if name in eligible and name not in previous["segments"]
        and (output_dir / name).stat().st_mtime >= published_after
    ]


def _post_fault_snapshot(output_dir, before, rotate, published_after,
                         require_discontinuity=False):
    after = _snapshot(output_dir)
    if after is None:
        return None
    for track in ("video", "audio-1"):
        previous = before["tracks"][track]
        current = after["tracks"][track]
        if (current["init"] != previous["init"]) != rotate:
            return None
        try:
            published = _new_published_segments(
                output_dir, previous, current, published_after, require_discontinuity)
        except FileNotFoundError:
            return None
        if not published:
            return None
    return after


def _probe_output(output_dir, snapshot, before, published_after, require_discontinuity,
                  directory, commands):
    results = {}
    for track, codec in (("video", "h264"), ("audio-1", "aac")):
        info = snapshot["tracks"][track]
        segments = _new_published_segments(
            output_dir, before["tracks"][track], info, published_after,
            require_discontinuity)
        if not segments:
            raise BenchmarkError(f"{directory.name}: no new {track} segment to probe")
        media = directory / f"{track}-probe.mp4"
        media.write_bytes((output_dir / info["init"]).read_bytes()
                          + (output_dir / segments[-1]).read_bytes())
        stdout, _ = run_capture(
            f"{directory.name} {track} probe",
            ["ffprobe", "-v", "error", "-show_entries",
             "stream=codec_name", "-of", "json", str(media)],
            commands, timeout=20)
        streams = json.loads(stdout).get("streams", [])
        if not any(stream.get("codec_name") == codec for stream in streams):
            raise BenchmarkError(f"{directory.name}: {track} is not probeable as {codec}")
        run_capture(
            f"{directory.name} {track} decode",
            ["ffmpeg", "-hide_banner", "-nostdin", "-v", "error", "-xerror",
             "-i", str(media), "-f", "null", "-"],
            commands, timeout=20)
        results[track] = {
            "segment": segments[-1],
            "streams": streams,
            "decoded_without_errors": True,
        }
    return results


def _stop_source(source):
    if source is None or source.poll() is not None:
        return
    source.terminate()
    try:
        source.wait(timeout=5)
    except subprocess.TimeoutExpired:
        source.kill()
        source.wait(timeout=5)


def _stop_manager(manager, handles):
    if manager.is_alive():
        manager.terminate()
        manager.join(15)
    if manager.is_alive():
        children_path = Path(f"/proc/{manager.pid}/task/{manager.pid}/children")
        try:
            children = [int(value) for value in
                        children_path.read_text(encoding="ascii").split()]
        except FileNotFoundError:
            children = []
        for pid in children:
            try:
                pidfd = os.pidfd_open(pid)
                try:
                    status = Path(f"/proc/{pid}/status").read_text(encoding="ascii")
                    parent = re.search(r"^PPid:\s+(\d+)$", status, re.M)
                    if parent and int(parent.group(1)) == manager.pid:
                        signal.pidfd_send_signal(pidfd, signal.SIGKILL)
                finally:
                    os.close(pidfd)
            except (FileNotFoundError, ProcessLookupError):
                continue
        manager.join(5)
    if manager.is_alive():
        manager.kill()
        manager.join(5)
        raise BenchmarkError("manager did not shut down after SIGTERM")
    if manager.exitcode != 0:
        raise BenchmarkError(f"manager exited with status {manager.exitcode}")
    leaked = [pid for pid, pidfd in handles.items() if not _worker_reaped(pid, pidfd)]
    if leaked:
        raise BenchmarkError(f"manager left worker processes unreaped: {leaked}")


def _run_scenario(run_dir, fixture, mode, fault, commands):
    name = f"{mode}-{fault}"
    directory = run_dir / name
    directory.mkdir(mode=0o700)
    input_port, packager_port = _ports()
    manager = multiprocessing.get_context("spawn").Process(
        target=_isolated_manager,
        args=(str(directory), mode, input_port, packager_port),
        name=f"manager-recovery-{name}")
    source = None
    source_log = None
    handles = {}
    monitor_handles = {}
    result = None
    try:
        manager.start()

        def observe_monitors():
            _observe_monitors(manager.pid, monitor_handles)

        _wait_for(
            lambda: str(input_port) in (udp_drop_counters((input_port,)) or {}),
            manager, None, TIMEOUT_SECONDS, f"{name} unicast receiver", observe_monitors)
        _wait_for(
            lambda: next((pid for pid, pidfd in monitor_handles.items()
                          if _pid_is_running(pidfd)), None),
            manager, None, TIMEOUT_SECONDS, f"{name} monitor process", observe_monitors)
        initial_monitor = next(
            pid for pid, pidfd in monitor_handles.items() if _pid_is_running(pidfd))
        source_command_line = [
            "tsp", "-I", "file", str(fixture), "-P", "regulate",
            "--bitrate", "10000000", "-O", "ip", f"127.0.0.1:{input_port}",
        ]
        commands.append({"scenario": name, "argv": source_command_line})
        source_log = open(directory / "source.log", "w", encoding="utf-8")
        source = subprocess.Popen(
            source_command_line, stdin=subprocess.DEVNULL,
            stdout=source_log, stderr=source_log)
        output_dir = directory / "output" / CHANNEL
        before = _wait_for(
            lambda: _snapshot(output_dir), manager, source,
            TIMEOUT_SECONDS, f"{name} initial manifests and media", observe_monitors)
        roles = ("shaka", "ffmpeg") if mode == "transcode" else ("shaka",)

        def active_workers():
            workers = {role: _worker(directory, role, manager.pid, handles)
                       for role in roles}
            return workers if all(workers.values()) else None

        initial = _wait_for(
            active_workers, manager, source, TIMEOUT_SECONDS, f"{name} workers",
            observe_monitors)
        retained = _retained_files(output_dir, before)
        fault_time = time.monotonic()
        if fault == "silence":
            log_path = directory / "logs" / "avpipeline.log"
            log_offset = log_path.stat().st_size
            source.send_signal(signal.SIGSTOP)

            def stale_logged():
                with log_path.open(encoding="utf-8") as log:
                    log.seek(log_offset)
                    return "TSDuck monitor unavailable" in log.read()

            try:
                _wait_for(
                    stale_logged,
                    manager, source, TIMEOUT_SECONDS, f"{name} stale detection",
                    observe_monitors)
                stale_seconds = time.monotonic() - fault_time
            finally:
                if source.poll() is None:
                    source.send_signal(signal.SIGCONT)
            resume_time = time.monotonic()
        elif fault == "relay":
            signal.pidfd_send_signal(monitor_handles[initial_monitor], signal.SIGKILL)
            stale_seconds = None
            resume_time = None
        else:
            signal.pidfd_send_signal(handles[initial[fault]], signal.SIGKILL)
            stale_seconds = None
            resume_time = None

        def replacement_workers():
            current = active_workers()
            if current is None:
                return None
            if fault == "shaka" and any(
                    current[role] == initial[role] for role in roles):
                return None
            if fault == "ffmpeg" and current["ffmpeg"] == initial["ffmpeg"]:
                return None
            return current

        def monitor_retention():
            observe_monitors()
            if not _pid_is_running(handles[initial["shaka"]]):
                _check_retained(output_dir, retained)

        replacement_monitor = None
        monitor_recovery_seconds = None
        if fault == "relay":
            replacement_monitor = _wait_for(
                lambda: next((pid for pid, pidfd in monitor_handles.items()
                              if pid != initial_monitor and _pid_is_running(pidfd)), None),
                manager, source, TIMEOUT_SECONDS, f"{name} monitor reattachment",
                monitor_retention)
            _wait_for(
                lambda: _worker_reaped(initial_monitor, monitor_handles[initial_monitor]),
                manager, source, 5, f"{name} old monitor reaping", monitor_retention)
            monitor_recovery_seconds = time.monotonic() - fault_time

        current = _wait_for(
            replacement_workers, manager, source, TIMEOUT_SECONDS,
            f"{name} initial worker recovery", monitor_retention)
        workers_seconds = time.monotonic() - fault_time
        observed = {"workers": None, "published_after": None, "transitions": []}

        def recovered_output():
            candidate = replacement_workers()
            if candidate is None:
                return None
            if candidate != observed["workers"]:
                observed["workers"] = candidate
                observed["published_after"] = time.time() + (
                    SEGMENT_SECONDS if fault != "shaka" else 0)
                observed["transitions"].append({
                    "seconds_since_fault": time.monotonic() - fault_time,
                    "workers": candidate,
                })
            rotate = candidate["shaka"] != initial["shaka"]
            snapshot = _post_fault_snapshot(
                output_dir, before, rotate, observed["published_after"],
                require_discontinuity=fault == "silence" and not rotate)
            if snapshot is not None and active_workers() == candidate:
                return candidate, snapshot
            return None

        current, after = _wait_for(
            recovered_output,
            manager, source, TIMEOUT_SECONDS,
            f"{name} new published audio and video segments", monitor_retention)
        publication_time = time.monotonic()
        if (replacement_monitor is not None
                and not _pid_is_running(monitor_handles[replacement_monitor])):
            raise BenchmarkError(f"{name}: replacement relay exited before publication")
        if fault == "silence":
            _wait_for(
                lambda: any(pid != initial_monitor and _pid_is_running(pidfd)
                            for pid, pidfd in monitor_handles.items()),
                manager, source, TIMEOUT_SECONDS, f"{name} monitor reattachment",
                observe_monitors)
            _wait_for(
                lambda: _worker_reaped(initial_monitor, monitor_handles[initial_monitor]),
                manager, source, 5, f"{name} old monitor reaping", observe_monitors)
        published_after = observed["published_after"]
        publication_seconds = publication_time - fault_time
        resume_publication_seconds = (
            publication_time - resume_time if resume_time is not None else None)
        rotated = current["shaka"] != initial["shaka"]
        if rotated:
            _check_retained(output_dir, retained, verify_hash=True)
        probe = _probe_output(
            output_dir, after, before, published_after,
            require_discontinuity=fault == "silence" and not rotated,
            directory=directory, commands=commands)

        if rotated:
            retention_deadline = max(item["expires"] for item in retained.values())
            _wait_for(
                lambda: time.time() >= retention_deadline,
                manager, source, RETENTION_SECONDS + 2,
                f"{name} retention interval", monitor_retention)
        for pid, pidfd in list(handles.items()):
            if pid not in current.values():
                _wait_for(
                    lambda pid=pid, pidfd=pidfd: _worker_reaped(pid, pidfd),
                    manager, source, 5, f"{name} old worker {pid} reaping")
        result = {
            "scenario": name,
            "manager_pid": manager.pid,
            "input_port": input_port,
            "initial_monitor_pid": initial_monitor,
            "observed_monitor_pids": list(monitor_handles),
            "replacement_monitor_pid": replacement_monitor,
            "fault_to_monitor_reattachment_seconds": monitor_recovery_seconds,
            "initial_workers": initial,
            "recovered_workers": current,
            "worker_transitions": observed["transitions"],
            "fault_to_expected_workers_seconds": workers_seconds,
            "fault_to_published_audio_video_seconds": publication_seconds,
            "silence_to_stale_seconds": stale_seconds,
            "resume_to_published_audio_video_seconds": resume_publication_seconds,
            "initial_tracks": before["tracks"],
            "recovered_tracks": after["tracks"],
            "stable_master_and_mpd_paths": [
                str(output_dir / f"{CHANNEL}.m3u8"),
                str(output_dir / f"{CHANNEL}.mpd"),
            ],
            "retired_files_verified_until_retention_expired":
                retained if rotated else {},
            "retention_seconds": RETENTION_SECONDS if rotated else None,
            "recovered_media_probe": probe,
        }
        return result
    finally:
        if source is not None and source.poll() is None:
            source.send_signal(signal.SIGCONT)
        cleanup_verified = False
        try:
            if manager.pid is not None:
                _stop_manager(manager, {**handles, **monitor_handles})
                log_path = directory / "logs" / "avpipeline.log"
                if log_path.is_file():
                    log = log_path.read_text(encoding="utf-8")
                    if ("worker thread failed" in log
                            or "I/O operation on closed file" in log):
                        raise BenchmarkError(f"{name}: manager worker shutdown failed")
                if result is not None:
                    result["manager_exit_code"] = manager.exitcode
                    result["all_observed_workers_reaped"] = True
                    cleanup_verified = True
        finally:
            _stop_source(source)
            if source_log is not None:
                source_log.close()
            if cleanup_verified:
                result["source_exit_code"] = source.returncode
                write_json(directory / "result.json", result)
            for pidfd in handles.values():
                os.close(pidfd)
            for pidfd in monitor_handles.values():
                os.close(pidfd)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-dir", default="/tmp/avpipeline-manager-recovery")
    parser.add_argument("--scenario", choices=(
        "passthrough-shaka", "transcode-shaka", "transcode-ffmpeg",
        "transcode-silence", "transcode-relay"))
    parser.add_argument("--inside-namespace", type=int, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.inside_namespace is None:
        netns = os.stat("/proc/self/ns/net").st_ino
        command = [
            "unshare", "--user", "--map-root-user", "--net", "--",
            sys.executable, str(Path(__file__).resolve()),
            "--work-dir", args.work_dir, "--inside-namespace", str(netns),
        ]
        if args.scenario:
            command.extend(("--scenario", args.scenario))
        os.execvp("unshare", command)
    current_namespace = os.stat("/proc/self/ns/net").st_ino
    if current_namespace == args.inside_namespace:
        raise BenchmarkError("manager recovery requires an isolated network namespace")

    commands = []
    interfaces, _ = run_capture(
        "check isolated interfaces", ["ip", "-j", "link", "show"], commands)
    if {entry["ifname"] for entry in json.loads(interfaces)} != {"lo"}:
        raise BenchmarkError("manager recovery requires a loopback-only network namespace")
    run_capture("enable isolated loopback", ["ip", "link", "set", "lo", "up"],
                commands)
    run_dir = safe_run_directory(args.work_dir)
    print(f"Evidence directory: {run_dir}", flush=True)
    versions = tool_versions(commands)
    fixture = run_dir / "synthetic.ts"
    run_capture(
        "generate synthetic fixture", source_command(fixture, FIXTURE_SECONDS),
        commands, timeout=180)
    results = []
    try:
        for mode, fault in (
                ("passthrough", "shaka"),
                ("transcode", "shaka"),
                ("transcode", "ffmpeg"),
                ("transcode", "silence"),
                ("transcode", "relay")):
            if args.scenario is not None and args.scenario != f"{mode}-{fault}":
                continue
            print(f"Running {mode}-{fault}", flush=True)
            results.append(_run_scenario(run_dir, fixture, mode, fault, commands))
    finally:
        write_json(run_dir / "commands.json", commands)
        write_json(run_dir / "results.json", {
            "tool_versions": versions,
            "fixture_seconds": FIXTURE_SECONDS,
            "retention_seconds": RETENTION_SECONDS,
            "network_namespace": os.stat("/proc/self/ns/net").st_ino,
            "parent_network_namespace": args.inside_namespace,
            "scenarios": results,
        })
    print(json.dumps({"output_directory": str(run_dir),
                      "scenarios": [item["scenario"] for item in results]},
                     indent=2))


if __name__ == "__main__":
    try:
        main()
    except (BenchmarkError, OSError, subprocess.SubprocessError) as error:
        print(f"manager recovery test failed: {error}", file=sys.stderr)
        sys.exit(1)
