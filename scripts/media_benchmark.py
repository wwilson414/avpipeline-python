#!/usr/bin/env python3
"""Run an isolated, synthetic live baseline without invoking the manager."""

import argparse
from datetime import datetime, timedelta
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
import uuid


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ffmpeg_command import build_ffmpeg_command  # noqa: E402
from shaka_command import build_shaka_command  # noqa: E402
from ts_topology import (  # noqa: E402
    AudioSelection, ElementaryStream, Topology, discover_topology,
    select_audio_streams,
)


MAX_DURATION_SECONDS = 300
MAX_TRIALS = 10
MIN_DURATION_SECONDS = 10
PROCESS_TIMEOUT_SECONDS = 360
VIDEO_PID = 256
AUDIO_PID = 257
TS_PACKET_BYTES = 188
LOSS_PACKET_COUNT = 15
LOSS_START_FRACTION = 0.55


class BenchmarkError(RuntimeError):
    """A bounded benchmark command or validation failed."""


def percentile(values, fraction):
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, math.ceil(fraction * len(ordered)) - 1)]


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8")


def run_capture(label, argv, commands, timeout=15, ok_codes=(0,)):
    commands.append({"label": label, "argv": [str(item) for item in argv]})
    try:
        result = subprocess.run(
            argv, cwd=ROOT, capture_output=True, text=True, timeout=timeout,
            check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise BenchmarkError(f"{label} failed to run within {timeout}s: {exc}") from exc
    if result.returncode not in ok_codes:
        raise BenchmarkError(
            f"{label} exited {result.returncode}: "
            f"{(result.stderr or result.stdout).strip()[-1000:]}")
    return result.stdout, result.stderr


def tool_versions(commands):
    versions = {}
    version_commands = {
        "ffmpeg": ["ffmpeg", "-version"],
        "ffprobe": ["ffprobe", "-version"],
        "tsp": ["tsp", "--version"],
        "packager": ["packager", "--version"],
    }
    for tool, argv in version_commands.items():
        out, err = run_capture(f"{tool} version", argv, commands)
        versions[tool] = (out or err).splitlines()[0].strip()
    help_text, _ = run_capture(
        "packager feature check", ["packager", "--help"], commands,
        ok_codes=(0, 1))
    versions["packager_ingest_time_pdt_flag"] = (
        "--hls_pdt_use_ingest_time" in help_text)
    if not versions["packager_ingest_time_pdt_flag"]:
        raise BenchmarkError(
            "packager lacks --hls_pdt_use_ingest_time; use the maintained patched build")
    encoders, _ = run_capture(
        "ffmpeg encoder check", ["ffmpeg", "-hide_banner", "-encoders"], commands)
    if "libx264" not in encoders:
        raise BenchmarkError("ffmpeg does not expose libx264")
    return versions


class Child:
    """A single process-group member with wait4 CPU/RSS and bounded reaping."""

    def __init__(self, label, argv, log_path, commands):
        self.label = label
        self.argv = [str(item) for item in argv]
        self.log_path = Path(log_path)
        self.started = time.monotonic()
        self.pid = os.fork()
        if self.pid == 0:
            try:
                os.setsid()
                fd = os.open(self.log_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                os.dup2(fd, 1)
                os.dup2(fd, 2)
                os.close(fd)
                os.execvpe(self.argv[0], self.argv, os.environ.copy())
            except BaseException as exc:
                os.write(2, f"benchmark child exec failed: {exc}\n".encode())
                os._exit(127)
        commands.append({"label": label, "argv": self.argv, "log": str(self.log_path)})
        self.finished = None
        self.returncode = None
        self.cpu_seconds = None
        self.max_rss_bytes = None
        self.max_sampled_rss_bytes = 0

    def sample(self):
        if self.finished is not None:
            return 0
        current_rss_bytes = 0
        try:
            with open(f"/proc/{self.pid}/status", encoding="ascii") as status:
                match = re.search(r"^VmRSS:\s+(\d+)\s+kB$", status.read(), re.M)
                if match:
                    current_rss_bytes = int(match.group(1)) * 1024
                    self.max_sampled_rss_bytes = max(
                        self.max_sampled_rss_bytes, current_rss_bytes)
        except FileNotFoundError:
            pass
        try:
            result = os.wait4(self.pid, os.WNOHANG)
        except ChildProcessError:
            result = (self.pid, 0, None)
        if result[0] == 0:
            return current_rss_bytes
        _, status, usage = result
        self.finished = time.monotonic()
        self.returncode = os.waitstatus_to_exitcode(status)
        self.cpu_seconds = usage.ru_utime + usage.ru_stime
        self.max_rss_bytes = max(
            int(usage.ru_maxrss) * 1024, self.max_sampled_rss_bytes)
        return 0

    def signal_group(self, signum):
        if self.finished is None:
            try:
                os.killpg(self.pid, signum)
            except ProcessLookupError:
                pass

    def result(self):
        return {
            "label": self.label,
            "exit_code": self.returncode,
            "wall_seconds": (self.finished - self.started
                             if self.finished is not None else None),
            "cpu_seconds": self.cpu_seconds,
            "max_rss_bytes": self.max_rss_bytes,
            "log": str(self.log_path),
        }


def reserve_port():
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]
    finally:
        sock.close()


def udp_drop_counters(ports):
    path = Path("/proc/net/udp")
    if not path.exists():
        return None
    drops = {}
    try:
        lines = path.read_text(encoding="ascii").splitlines()[1:]
    except OSError:
        return None
    wanted = {int(port) for port in ports}
    for line in lines:
        fields = line.split()
        if len(fields) < 13:
            continue
        try:
            local_port = int(fields[1].rsplit(":", 1)[1], 16)
            if local_port in wanted:
                drops[str(local_port)] = max(drops.get(str(local_port), 0),
                                             int(fields[12]))
        except (ValueError, IndexError):
            continue
    return drops


def proc_settings():
    settings = {}
    for name in ("rmem_default", "rmem_max", "wmem_default", "wmem_max"):
        path = Path("/proc/sys/net/core") / name
        try:
            settings[name] = int(path.read_text(encoding="ascii").strip())
        except (OSError, ValueError):
            settings[name] = None
    return settings


def stop_children(children, commands, sample_callback):
    active = [child for child in children if child.finished is None]
    for child in active:
        child.signal_group(signal.SIGINT)
    deadline = time.monotonic() + 5
    while any(child.finished is None for child in active) and time.monotonic() < deadline:
        sample_callback()
        time.sleep(0.05)
    for child in active:
        child.signal_group(signal.SIGTERM)
    deadline = time.monotonic() + 2
    while any(child.finished is None for child in active) and time.monotonic() < deadline:
        sample_callback()
        time.sleep(0.05)
    for child in active:
        child.signal_group(signal.SIGKILL)
    deadline = time.monotonic() + 2
    while any(child.finished is None for child in active) and time.monotonic() < deadline:
        sample_callback()
        time.sleep(0.05)
    leaked = [child.pid for child in active if child.finished is None]
    if leaked:
        raise BenchmarkError(f"failed to reap benchmark child processes: {leaked}")


def create_topology():
    video = ElementaryStream(
        VIDEO_PID, 0x1B, "video", "H.264/AVC", (), (), (), None, None)
    audio = ElementaryStream(
        AUDIO_PID, 0x0F, "audio", "AAC", (), (), (), None, None, 1)
    topology = Topology(
        1, 1, 4096, VIDEO_PID, video, (audio,), (video, audio))
    return topology, AudioSelection(topology, (audio,))


def trial_topology(fixture, trial_name, run_dir, commands, integrated):
    if not integrated:
        topology, selection = create_topology()
        return topology, selection, None

    started = time.monotonic()
    request = {
        "label": f"{trial_name} TSDuck topology discovery",
        "api": "ts_topology.discover_topology",
        "input_plugin": "file",
        "input_args": [str(fixture)],
        "timeout_seconds": 10,
    }
    commands.append(request)
    topology = discover_topology("file", [str(fixture)], timeout=10)
    elapsed = time.monotonic() - started
    selection = select_audio_streams(topology)
    evidence = {
        "elapsed_seconds": elapsed,
        "transport_stream_id": topology.transport_stream_id,
        "program_number": topology.program_number,
        "pmt_pid": topology.pmt_pid,
        "pcr_pid": topology.pcr_pid,
        "video": topology.video._asdict(),
        "audio": [stream._asdict() for stream in topology.audio],
        "selected_pids": [topology.video.pid] + [
            stream.pid for stream in selection.audio],
    }
    request["result"] = evidence
    write_json(run_dir / trial_name / "topology.json", evidence)
    return topology, selection, evidence


def hls_segment_published(playlist, segment_prefix=""):
    try:
        lines = playlist.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return False
    has_duration = False
    for line in lines:
        if line.startswith("#EXTINF:"):
            has_duration = True
        elif line and not line.startswith("#"):
            if has_duration and Path(line).name == line and line.startswith(segment_prefix):
                try:
                    if (playlist.parent / line).stat().st_size > 0:
                        return True
                except FileNotFoundError:
                    pass
            has_duration = False
    return False


def _playlist_segments(path):
    text = path.read_text(encoding="utf-8")
    init = re.search(r'^#EXT-X-MAP:URI="([^"]+)"$', text, re.M)
    if init is None or Path(init.group(1)).name != init.group(1):
        raise BenchmarkError(f"{path}: missing initialization segment")
    pending = None
    segments = []
    for line in text.splitlines():
        if line.startswith("#EXTINF:"):
            try:
                pending = float(line.split(":", 1)[1].split(",", 1)[0])
            except ValueError as exc:
                raise BenchmarkError(f"{path}: invalid segment duration") from exc
        elif line and not line.startswith("#"):
            if (pending is None or not math.isfinite(pending) or pending <= 0
                    or Path(line).name != line):
                raise BenchmarkError(f"{path}: invalid segment reference")
            segments.append({"name": line, "duration_seconds": pending})
            pending = None
    if not segments or pending is not None:
        raise BenchmarkError(f"{path}: no complete media segments")
    return init.group(1), segments


def validate_manifest_references(output_dir, playlist, trial_name):
    """Validate all local HLS and finite DASH timeline references."""
    master = output_dir / "synthetic.m3u8"
    dash = output_dir / "synthetic.mpd"
    audio_playlist = output_dir / "synthetic_audio-1.m3u8"
    required = (playlist, master, dash, audio_playlist)
    missing = [str(path) for path in required if not path.is_file()]
    if missing:
        raise BenchmarkError(
            f"{trial_name}: Shaka did not publish required manifests: "
            + ", ".join(missing))

    def require_file(name, source):
        path = output_dir / name
        if (not name or Path(name).name != name or not path.is_file()
                or path.stat().st_size == 0):
            raise BenchmarkError(f"{trial_name}: {source} references missing or empty {name}")

    video_init, video_segments = _playlist_segments(playlist)
    audio_init, audio_segments = _playlist_segments(audio_playlist)
    for name in (video_init, audio_init):
        require_file(name, "HLS")
    for segment in video_segments + audio_segments:
        require_file(segment["name"], "HLS")

    master_lines = master.read_text(encoding="utf-8").splitlines()
    video_playlists = [line.strip() for line in master_lines
                       if line.strip() and not line.startswith("#")]
    audio_playlists = []
    for line in master_lines:
        if (line.startswith("#EXT-X-MEDIA:")
                and re.search(r"(?:^|[:,])TYPE=AUDIO(?:,|$)", line)):
            uri = re.search(r'(?:^|,)URI="([^"]+)"', line)
            if uri is None:
                raise BenchmarkError(f"{trial_name}: HLS audio has no playlist URI")
            audio_playlists.append(uri.group(1))
    if playlist.name not in video_playlists or audio_playlist.name not in audio_playlists:
        raise BenchmarkError(
            f"{trial_name}: HLS master manifest does not link selected tracks")
    for name in video_playlists + audio_playlists:
        require_file(name, "HLS master")
    try:
        mpd_root = ET.parse(dash).getroot()
    except ET.ParseError as exc:
        raise BenchmarkError(f"{trial_name}: malformed DASH manifest") from exc
    if not mpd_root.tag.endswith("MPD"):
        raise BenchmarkError(f"{trial_name}: DASH document root is not MPD")

    namespace = mpd_root.tag.split("}", 1)[0] + "}" if "}" in mpd_root.tag else ""
    seen_tracks = set()
    dash_reference_count = 0
    max_segments = len(list(output_dir.glob("*.m4s")))
    for adaptation in mpd_root.findall(f".//{namespace}AdaptationSet"):
        track = adaptation.get("contentType")
        if track not in ("video", "audio"):
            continue
        representations = adaptation.findall(f"{namespace}Representation")
        if not representations:
            raise BenchmarkError(f"{trial_name}: DASH {track} has no representation")
        for representation in representations:
            template = representation.find(f"{namespace}SegmentTemplate")
            if template is None:
                template = adaptation.find(f"{namespace}SegmentTemplate")
            if template is None:
                raise BenchmarkError(f"{trial_name}: DASH {track} has no segment template")
            initialization = template.get("initialization", "")
            media_template = template.get("media", "")
            if media_template.count("$Time$") != 1:
                raise BenchmarkError(f"{trial_name}: unsupported DASH media template")
            require_file(initialization, "DASH")
            dash_reference_count += 1
            timeline = template.find(f"{namespace}SegmentTimeline")
            entries = [] if timeline is None else timeline.findall(f"{namespace}S")
            if not entries:
                raise BenchmarkError(f"{trial_name}: DASH {track} has no segment timeline")
            next_time = None
            for entry in entries:
                try:
                    start = int(entry.get("t")) if entry.get("t") is not None else next_time
                    duration = int(entry.get("d", ""))
                    repeats = int(entry.get("r", "0"))
                except ValueError as exc:
                    raise BenchmarkError(f"{trial_name}: invalid DASH segment timeline") from exc
                if start is None or start < 0 or duration <= 0 or not 0 <= repeats < max_segments:
                    raise BenchmarkError(f"{trial_name}: unsupported DASH segment timeline")
                for index in range(repeats + 1):
                    name = media_template.replace("$Time$", str(start + index * duration))
                    require_file(name, "DASH")
                    dash_reference_count += 1
                next_time = start + (repeats + 1) * duration
            seen_tracks.add(track)
    if seen_tracks != {"video", "audio"}:
        raise BenchmarkError(f"{trial_name}: DASH does not reference both selected tracks")
    return {
        "video_init": video_init,
        "video_segments": video_segments,
        "hls_reference_count": 2 + len(video_segments) + len(audio_segments),
        "dash_reference_count": dash_reference_count,
    }


def validate_integrated_output(output_dir, playlist, commands, trial_name):
    """Check that Shaka published linked HLS/DASH manifests and keyframed media."""
    references = validate_manifest_references(output_dir, playlist, trial_name)
    first_segment = output_dir / references["video_segments"][0]["name"]
    keyframe_input = output_dir.parent / "keyframe-check.mp4"
    keyframe_input.write_bytes(
        (output_dir / references["video_init"]).read_bytes()
        + first_segment.read_bytes())
    frame_command = [
        "ffprobe", "-v", "error", "-select_streams", "v:0",
        "-show_frames", "-show_entries", "frame=key_frame",
        "-of", "json", str(keyframe_input),
    ]
    frame_output, _ = run_capture(
        f"{trial_name} packaged keyframe check", frame_command, commands,
        timeout=20)
    (output_dir.parent / "keyframe-probe.json").write_text(
        frame_output, encoding="utf-8")
    try:
        frames = json.loads(frame_output).get("frames", [])
    except json.JSONDecodeError as exc:
        raise BenchmarkError(
            f"{trial_name}: malformed packaged keyframe probe") from exc
    if not frames or frames[0].get("key_frame") != 1:
        raise BenchmarkError(
            f"{trial_name}: packaged video does not start on a keyframe")
    return {
        "video_segment_count": len(references["video_segments"]),
        "audio_playlist_exists": True,
        "master_manifest_valid": True,
        "dash_manifest_valid": True,
        "hls_reference_count": references["hls_reference_count"],
        "dash_reference_count": references["dash_reference_count"],
        "first_video_frame_is_keyframe": True,
        "keyframe_probe": str(output_dir.parent / "keyframe-probe.json"),
        "keyframe_input": str(keyframe_input),
    }


def create_loss_fixture(source_path, output_path):
    """Omit one fixed burst of video TS packets from a private fixture copy."""
    source_path = Path(source_path)
    output_path = Path(output_path)
    source = source_path.read_bytes()
    if not source or len(source) % TS_PACKET_BYTES:
        raise BenchmarkError("loss fixture source is not 188-byte packet aligned")
    packets = [
        source[offset:offset + TS_PACKET_BYTES]
        for offset in range(0, len(source), TS_PACKET_BYTES)
    ]
    if any(packet[0] != 0x47 for packet in packets):
        raise BenchmarkError("loss fixture source has an invalid TS sync byte")

    start_packet = int(len(packets) * LOSS_START_FRACTION)
    video_payload_packets = []
    for index, packet in enumerate(packets):
        pid = ((packet[1] & 0x1F) << 8) | packet[2]
        adaptation_control = (packet[3] >> 4) & 0x03
        if (index >= start_packet and pid == VIDEO_PID
                and adaptation_control in (1, 3)):
            video_payload_packets.append((index, packet[3] & 0x0F))

    selected = None
    for position in range(1, len(video_payload_packets) - LOSS_PACKET_COUNT):
        window = video_payload_packets[position:position + LOSS_PACKET_COUNT + 1]
        if all((right[1] - left[1]) % 16 == 1
               for left, right in zip(window, window[1:])):
            previous = video_payload_packets[position - 1]
            if (window[0][1] - previous[1]) % 16 == 1:
                selected = (previous, window[:LOSS_PACKET_COUNT],
                            window[LOSS_PACKET_COUNT])
                break
    if selected is None:
        raise BenchmarkError(
            "could not find a contiguous, continuity-valid video packet burst "
            "for deterministic omission")

    previous, dropped, following = selected
    missing_counter_count = (
        following[1] - ((previous[1] + 1) % 16)) % 16
    if missing_counter_count != LOSS_PACKET_COUNT:
        raise BenchmarkError(
            "selected packet burst would not expose its full continuity gap")
    dropped_indices = {index for index, _ in dropped}
    output_path.write_bytes(b"".join(
        packet for index, packet in enumerate(packets)
        if index not in dropped_indices))
    return {
        "operation": "omit source MPEG-TS packets in a local fixture copy",
        "application_level_only": True,
        "network_shaping_or_system_changes": False,
        "source_fixture": str(source_path),
        "loss_fixture": str(output_path),
        "pid": VIDEO_PID,
        "media": "video",
        "omitted_packet_count": LOSS_PACKET_COUNT,
        "omitted_bytes": LOSS_PACKET_COUNT * TS_PACKET_BYTES,
        "source_packet_indices": [index for index, _ in dropped],
        "source_byte_offsets": [
            index * TS_PACKET_BYTES for index, _ in dropped],
        "approximate_source_offset_seconds": round(
            dropped[0][0] * TS_PACKET_BYTES * 8 / 10_000_000, 6),
        "continuity_counter_before_loss": previous[1],
        "first_omitted_continuity_counter": dropped[0][1],
        "continuity_counter_after_loss": following[1],
        "expected_missing_continuity_counters": missing_counter_count,
        "source_bytes": len(source),
        "loss_fixture_bytes": output_path.stat().st_size,
        "source_packet_count": len(packets),
        "loss_fixture_packet_count": len(packets) - LOSS_PACKET_COUNT,
    }


def continuity_diagnostics(log_text):
    events = []
    fallback_errors = 0
    for line in log_text.splitlines():
        match = re.search(r"\{.*\}", line)
        if match:
            try:
                event = json.loads(match.group(0))
            except json.JSONDecodeError:
                event = None
            if isinstance(event, dict) and event.get("type") in (
                    "missing", "discontinuity", "error"):
                events.append(event)
                continue
        if re.search(
                r"(?i)(continuity (?:counter )?discontinu|continuity error|"
                r"counter discontinuity)", line):
            fallback_errors += 1
    return {
        "events": events,
        "event_count": len(events) + fallback_errors,
        "missing_packet_count": sum(
            item.get("packets", 0) for item in events
            if item.get("type") == "missing"
            and isinstance(item.get("packets"), int)),
    }


def source_command(path, duration):
    return [
        "ffmpeg", "-hide_banner", "-nostdin", "-y",
        "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=25",
        "-f", "lavfi", "-i", "sine=frequency=1000:sample_rate=48000",
        "-t", str(duration), "-map", "0:v:0", "-map", "1:a:0",
        "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency",
        "-b:v", "8500000", "-maxrate", "8500000", "-bufsize", "17000000",
        "-g", "60", "-keyint_min", "60", "-sc_threshold", "0", "-bf", "0",
        "-c:a", "aac", "-b:a", "128000", "-muxrate", "10000000",
        "-mpegts_start_pid", str(VIDEO_PID), "-f", "mpegts", str(path),
    ]


def make_child(label, argv, run_dir, commands):
    safe_label = re.sub(r"[^A-Za-z0-9_-]", "_", label)
    return Child(label, argv, run_dir / f"{safe_label}.log", commands)


def assert_children_running(children, trial_name):
    for child in children:
        if child.finished is not None:
            raise BenchmarkError(
                f"{trial_name}: {child.label} exited early with {child.returncode}; "
                f"see {child.log_path}")


def run_pipeline(mode, duration, trial_name, run_dir, fixture,
                 commands, segment_duration=4, integrated=False,
                 expected_loss=None):
    output_dir = run_dir / trial_name / "media"
    output_dir.mkdir(parents=True, mode=0o700)
    topology, selection, topology_probe = trial_topology(
        fixture, trial_name, run_dir, commands, integrated)
    relay_port = reserve_port()
    encoded_port = relay_port
    if mode == "transcode":
        encoded_port = reserve_port()
        while encoded_port == relay_port:
            encoded_port = reserve_port()

    channel_config = {
        "id": "synthetic",
        "transcode_mode": mode,
        "segment_duration": segment_duration,
        "live_window_size": 15,
        "preserved_segments_outside_live_window": 10,
        "video_average_bitrate": 8_500_000,
        "video_gop_size": 60,
        "video_keyint_min": 60,
    }
    relay_command = [
        "tsp", "-I", "file", str(fixture),
        "-P", "continuity", "--json-line=BENCH_",
        "-P", "regulate", "--bitrate", "10000000",
        "-O", "ip", f"127.0.0.1:{relay_port}",
    ]
    children = []
    try:
        if mode == "transcode":
            encode_command = build_ffmpeg_command(
                f"udp://127.0.0.1:{relay_port}", selection,
                encoded_port, channel_config)
            children.append(make_child(
                f"{trial_name}-ffmpeg", encode_command, run_dir, commands))
        package_command = build_shaka_command(
            channel_config, topology, encoded_port, str(output_dir),
            source_url=f"udp://127.0.0.1:{relay_port}")
        children.append(make_child(
            f"{trial_name}-packager", package_command, run_dir, commands))
        time.sleep(0.35)
        relay = make_child(
            f"{trial_name}-tsduck-forwarder", relay_command, run_dir, commands)
        children.append(relay)
        started = relay.started
        first_segment_seconds = None
        first_both_tracks_seconds = None
        max_aggregate_rss = 0
        max_udp_drops = {}
        sampled_udp = False

        def sample():
            nonlocal max_aggregate_rss, sampled_udp, first_segment_seconds
            nonlocal first_both_tracks_seconds
            current_rss = sum(child.sample() for child in children)
            max_aggregate_rss = max(max_aggregate_rss, current_rss)
            stats = udp_drop_counters((relay_port, encoded_port))
            if stats is not None:
                sampled_udp = True
                for port in (relay_port, encoded_port):
                    key = str(port)
                    if key in stats:
                        max_udp_drops[key] = max(
                            max_udp_drops.get(key, 0), stats[key])
            if first_segment_seconds is None or first_both_tracks_seconds is None:
                video_published = hls_segment_published(
                    output_dir / "synthetic_video.m3u8")
                if video_published and first_segment_seconds is None:
                    first_segment_seconds = time.monotonic() - started
                if (video_published and first_both_tracks_seconds is None
                        and hls_segment_published(
                            output_dir / "synthetic_audio-1.m3u8")):
                    first_both_tracks_seconds = time.monotonic() - started

        deadline = time.monotonic() + duration + PROCESS_TIMEOUT_SECONDS
        while relay.finished is None:
            sample()
            assert_children_running(children[:-1], trial_name)
            if time.monotonic() > deadline:
                raise BenchmarkError(f"{trial_name}: TSDuck source exceeded its time bound")
            time.sleep(0.05)
        sample()
        # Allow Packager to publish the final complete segments before shutdown.
        settle_until = time.monotonic() + 0.5
        while time.monotonic() < settle_until:
            sample()
            assert_children_running(children[:-1], trial_name)
            time.sleep(0.05)
        stop_children(children, commands, sample)
        sample()
        if relay.returncode:
            raise BenchmarkError(
                f"{trial_name}: TSDuck source exited {relay.returncode}; "
                f"see {relay.log_path}")

        playlist = output_dir / "synthetic_video.m3u8"
        if not playlist.is_file():
            raise BenchmarkError(
                f"{trial_name}: Shaka did not write the video playlist; "
                f"inspect logs under {run_dir}")
        if first_segment_seconds is None or first_both_tracks_seconds is None:
            raise BenchmarkError(f"{trial_name}: both HLS tracks were not published")
        observed_ports = set(max_udp_drops)
        expected_ports = {str(relay_port), str(encoded_port)}
        if integrated and (not sampled_udp or observed_ports != expected_ports):
            raise BenchmarkError(
                f"{trial_name}: missing UDP drop counters for "
                f"{sorted(expected_ports - observed_ports)}")
        ffprobe_command = [
            "ffprobe", "-v", "error", "-show_entries",
            "stream=codec_name,width,height,avg_frame_rate",
            "-of", "json", str(playlist),
        ]
        probe, _ = run_capture(
            f"{trial_name} packaged output probe", ffprobe_command, commands, timeout=20)
        output_probe_path = run_dir / trial_name / "output-probe.json"
        output_probe_path.write_text(probe, encoding="utf-8")
        try:
            streams = json.loads(probe).get("streams", [])
        except json.JSONDecodeError as exc:
            raise BenchmarkError(f"{trial_name}: malformed ffprobe output") from exc
        if not any(item.get("codec_name") in ("h264", "hevc") for item in streams):
            raise BenchmarkError(f"{trial_name}: packaged video was not probeable")

        output_correctness = (
            validate_integrated_output(
                output_dir, playlist, commands, trial_name)
            if integrated else None)
        playlist_text = playlist.read_text(encoding="utf-8", errors="replace")
        pdt = None
        segment_duration = None
        publication_latencies = []
        for line in playlist_text.splitlines():
            if line.startswith("#EXT-X-PROGRAM-DATE-TIME:"):
                pdt = datetime.fromisoformat(line.split(":", 1)[1].replace("Z", "+00:00"))
            elif line.startswith("#EXTINF:"):
                segment_duration = float(line.split(":", 1)[1].split(",", 1)[0])
            elif line and not line.startswith("#") and pdt is not None:
                segment = output_dir / line
                if segment.is_file():
                    publication_latencies.append(
                        segment.stat().st_mtime - pdt.timestamp())
                if segment_duration is not None:
                    pdt += timedelta(seconds=segment_duration)
                segment_duration = None
        log_text = Path(relay.log_path).read_text(
            encoding="utf-8", errors="replace")
        continuity = continuity_diagnostics(log_text)
        if expected_loss is not None and not any(
                item.get("pid") == expected_loss["pid"]
                and item.get("type") == "missing"
                and item.get("packets")
                == expected_loss["expected_missing_continuity_counters"]
                for item in continuity["events"]):
            raise BenchmarkError(
                f"{trial_name}: injected video packet loss was not observed "
                "by TSDuck continuity monitoring")
        if not sampled_udp:
            udp_drops = None
        else:
            udp_drops = max_udp_drops
        cpu = sum(child.cpu_seconds or 0 for child in children)
        process_metrics = [child.result() for child in children]
        return {
            "mode": mode,
            "trial": trial_name,
            "topology_discovery": topology_probe,
            "output_correctness": output_correctness,
            "impairment": (
                {
                    "classification": "intentionally impaired input",
                    "expected_output_corruption_or_loss": True,
                    "media_quality_or_bitrate_assessed": False,
                    "injected": expected_loss,
                    "observed_continuity": continuity,
                    "source_completed_after_loss": relay.returncode == 0,
                    "manifests_and_media_published_after_loss": (
                        output_correctness is not None),
                    "manager_or_automatic_recovery_tested": False,
                }
                if expected_loss is not None else None),
            "requested_stream_duration_seconds": duration,
            "startup_to_first_segment_seconds": first_segment_seconds,
            "startup_to_both_tracks_seconds": first_both_tracks_seconds,
            "source_to_completed_segment_publication_seconds": publication_latencies,
            "publication_latency_median_seconds": (
                percentile(publication_latencies, 0.50)
                if publication_latencies else None),
            "publication_latency_p95_seconds": (
                percentile(publication_latencies, 0.95)
                if publication_latencies else None),
            "packaged_video_probe_streams": streams,
            "ts_continuity_errors": continuity["event_count"],
            "ts_missing_packet_count": continuity["missing_packet_count"],
            "udp_socket_drop_counters": udp_drops,
            "pipeline_cpu_seconds": cpu,
            "pipeline_peak_rss_bytes": max_aggregate_rss,
            "processes": process_metrics,
            "ports": {
                "tsp_relay": relay_port,
                "encoded_to_packager": encoded_port,
            },
            "hls_playlist": str(playlist),
        }
    except BaseException:
        stop_children(children, commands, lambda: [child.sample() for child in children])
        raise


def measure_integrated_quality(trial, fixture, source_first_pts, run_dir, commands):
    import media_shaka_benchmark

    directory = run_dir / trial["trial"]
    media = Path(trial["hls_playlist"]).parent
    try:
        video = media_shaka_benchmark._packaged_video(media, directory, commands)
        quality = media_shaka_benchmark._shaka_quality(
            fixture, video["combined_video"], source_first_pts, video, directory, commands)
    except media_shaka_benchmark.BenchmarkError as exc:
        raise BenchmarkError(f"{trial['trial']}: media-quality verification failed: {exc}") from exc
    trial["video_bitrate_and_keyframes"] = video
    trial["matched_video_quality"] = quality


def run_recovery(mode, duration, trial_name, run_dir, fixture, commands,
                 integrated=False):
    """Crash and directly restart only the benchmark's Packager child."""
    output_dir = run_dir / trial_name / "media"
    output_dir.mkdir(parents=True, mode=0o700)
    topology, selection, topology_probe = trial_topology(
        fixture, trial_name, run_dir, commands, integrated)
    relay_port = reserve_port()
    encoded_port = relay_port
    if mode == "transcode":
        encoded_port = reserve_port()
        while encoded_port == relay_port:
            encoded_port = reserve_port()
    channel_config = {
        "id": "synthetic",
        "transcode_mode": mode,
        "segment_duration": 4,
        "live_window_size": 15,
        "preserved_segments_outside_live_window": 10,
        "video_average_bitrate": 8_500_000,
        "video_gop_size": 60,
        "video_keyint_min": 60,
    }
    children = []
    try:
        if mode == "transcode":
            encode_command = build_ffmpeg_command(
                f"udp://127.0.0.1:{relay_port}", selection,
                encoded_port, channel_config)
            children.append(make_child(
                f"{trial_name}-ffmpeg", encode_command, run_dir, commands))
        first_packager_command = build_shaka_command(
            channel_config, topology, encoded_port, str(output_dir),
            source_url=f"udp://127.0.0.1:{relay_port}",
            generation_id="before-restart")
        first_packager = make_child(
            f"{trial_name}-packager-before", first_packager_command,
            run_dir, commands)
        children.append(first_packager)
        time.sleep(0.35)
        relay_command = [
            "tsp", "-I", "file", str(fixture),
            "-P", "continuity", "--json-line=BENCH_",
            "-P", "regulate", "--bitrate", "10000000",
            "-O", "ip", f"127.0.0.1:{relay_port}",
        ]
        relay = make_child(
            f"{trial_name}-tsduck-forwarder", relay_command, run_dir, commands)
        children.append(relay)
        source_started = relay.started
        max_aggregate_rss = 0
        max_udp_drops = {}
        sampled_udp = False

        def sample():
            nonlocal max_aggregate_rss, sampled_udp
            rss = sum(child.sample() for child in children)
            max_aggregate_rss = max(max_aggregate_rss, rss)
            stats = udp_drop_counters((relay_port, encoded_port))
            if stats is not None:
                sampled_udp = True
                for port in (relay_port, encoded_port):
                    key = str(port)
                    if key in stats:
                        max_udp_drops[key] = max(
                            max_udp_drops.get(key, 0), stats[key])

        restart_after = min(2.5, duration / 3)
        deadline = source_started + restart_after
        while time.monotonic() < deadline:
            sample()
            assert_children_running(
                [child for child in children if child is not relay], trial_name)
            if relay.finished is not None:
                raise BenchmarkError(
                    f"{trial_name}: source ended before controlled restart")
            time.sleep(0.05)

        first_packager.signal_group(signal.SIGKILL)
        reap_deadline = time.monotonic() + 2
        while first_packager.finished is None and time.monotonic() < reap_deadline:
            sample()
            time.sleep(0.02)
        if first_packager.finished is None:
            raise BenchmarkError(f"{trial_name}: failed to reap crashed Packager")
        if first_packager.returncode != -signal.SIGKILL:
            raise BenchmarkError(
                f"{trial_name}: Packager exited before the controlled crash; "
                f"see {first_packager.log_path}")
        restart_started = time.monotonic()
        second_packager_command = build_shaka_command(
            channel_config, topology, encoded_port, str(output_dir),
            source_url=f"udp://127.0.0.1:{relay_port}",
            generation_id="after-restart")
        second_packager = make_child(
            f"{trial_name}-packager-after", second_packager_command,
            run_dir, commands)
        children.append(second_packager)

        recovery_seconds = None
        both_track_recovery_seconds = None
        generation_pattern = "synthetic_video_gafter-restart_*.m4s"

        def observe_recovery(check_workers=True):
            nonlocal recovery_seconds, both_track_recovery_seconds
            sample()
            if check_workers:
                assert_children_running(
                    [child for child in children
                     if child is not first_packager and child is not relay],
                    trial_name)
            video_ready = hls_segment_published(
                output_dir / "synthetic_video.m3u8", "synthetic_video_gafter-restart_")
            if video_ready and recovery_seconds is None:
                recovery_seconds = time.monotonic() - restart_started
            if (video_ready and both_track_recovery_seconds is None
                    and hls_segment_published(
                        output_dir / "synthetic_audio-1.m3u8",
                        "synthetic_audio-1_gafter-restart_")):
                both_track_recovery_seconds = time.monotonic() - restart_started

        deadline = time.monotonic() + duration + PROCESS_TIMEOUT_SECONDS
        while relay.finished is None:
            observe_recovery()
            if time.monotonic() > deadline:
                raise BenchmarkError(f"{trial_name}: recovery source exceeded its time bound")
            time.sleep(0.05)
        settle_until = time.monotonic() + 0.5
        while time.monotonic() < settle_until:
            observe_recovery()
            time.sleep(0.05)
        stop_children(children, commands, lambda: observe_recovery(False))
        observe_recovery(False)
        if relay.returncode:
            raise BenchmarkError(
                f"{trial_name}: TSDuck source exited {relay.returncode}; "
                f"see {relay.log_path}")
        if recovery_seconds is None or both_track_recovery_seconds is None:
            raise BenchmarkError(
                f"{trial_name}: restarted Packager did not publish both new-generation tracks")
        observed_ports = set(max_udp_drops)
        expected_ports = {str(relay_port), str(encoded_port)}
        if integrated and (not sampled_udp or observed_ports != expected_ports):
            raise BenchmarkError(
                f"{trial_name}: missing UDP drop counters for "
                f"{sorted(expected_ports - observed_ports)}")
        playlist = output_dir / "synthetic_video.m3u8"
        probe, _ = run_capture(
            f"{trial_name} recovered output probe",
            ["ffprobe", "-v", "error", "-show_entries",
             "stream=codec_name,width,height,avg_frame_rate",
             "-of", "json", str(playlist)],
            commands, timeout=20)
        (run_dir / trial_name / "output-probe.json").write_text(
            probe, encoding="utf-8")
        probe_streams = json.loads(probe).get("streams", [])
        if not any(item.get("codec_name") in ("h264", "hevc")
                   for item in probe_streams):
            raise BenchmarkError(f"{trial_name}: recovered video was not probeable")
        output_correctness = (
            validate_integrated_output(
                output_dir, playlist, commands, trial_name)
            if integrated else None)
        log_text = Path(relay.log_path).read_text(
            encoding="utf-8", errors="replace")
        continuity = continuity_diagnostics(log_text)
        return {
            "mode": mode,
            "trial": trial_name,
            "topology_discovery": topology_probe,
            "output_correctness": output_correctness,
            "controlled_restart_after_source_start_seconds": restart_after,
            "recovery_to_first_new_generation_segment_seconds": recovery_seconds,
            "recovery_to_both_new_generation_tracks_seconds": both_track_recovery_seconds,
            "new_generation_segment_count": len(list(output_dir.glob(
                generation_pattern))),
            "restarted_output_probe": probe_streams,
            "continuity_errors": continuity["event_count"],
            "udp_socket_drop_counters": max_udp_drops if sampled_udp else None,
            "aggregate_pipeline_cpu_seconds": sum(
                child.cpu_seconds or 0 for child in children),
            "aggregate_peak_rss_bytes": max_aggregate_rss,
            "processes": [child.result() for child in children],
            "hls_playlist": str(playlist),
        }
    except BaseException:
        stop_children(children, commands, lambda: [child.sample() for child in children])
        raise


def summarize(trials):
    summary = {}
    for mode in sorted({trial["mode"] for trial in trials}):
        selected = [trial for trial in trials if trial["mode"] == mode]
        cpu_samples = [trial["pipeline_cpu_seconds"] for trial in selected]
        rss_samples = [trial["pipeline_peak_rss_bytes"] for trial in selected]
        startup_samples = [
            trial["startup_to_first_segment_seconds"] for trial in selected
            if trial["startup_to_first_segment_seconds"] is not None]
        both_track_samples = [
            trial["startup_to_both_tracks_seconds"] for trial in selected
            if trial["startup_to_both_tracks_seconds"] is not None]
        drop_samples = [trial["udp_socket_drop_counters"] for trial in selected]
        summary[mode] = {
            "trial_count": len(selected),
            "pipeline_cpu_seconds_median": percentile(cpu_samples, 0.50),
            "pipeline_cpu_seconds_p95": percentile(cpu_samples, 0.95),
            "pipeline_cpu_seconds_min": min(cpu_samples),
            "pipeline_cpu_seconds_max": max(cpu_samples),
            "pipeline_peak_rss_bytes_median": percentile(rss_samples, 0.50),
            "pipeline_peak_rss_bytes_p95": percentile(rss_samples, 0.95),
            "pipeline_peak_rss_bytes_min": min(rss_samples),
            "pipeline_peak_rss_bytes_max": max(rss_samples),
            "startup_to_first_segment_median_seconds": percentile(startup_samples, 0.50),
            "startup_to_first_segment_p95_seconds": percentile(startup_samples, 0.95),
            "startup_to_first_segment_min_seconds": min(startup_samples),
            "startup_to_first_segment_max_seconds": max(startup_samples),
            "startup_to_both_tracks_median_seconds": percentile(both_track_samples, 0.50),
            "startup_to_both_tracks_p95_seconds": percentile(both_track_samples, 0.95),
            "publication_latency_median_of_trials_seconds": percentile(
                [trial["publication_latency_median_seconds"]
                 for trial in selected
                 if trial["publication_latency_median_seconds"] is not None], 0.50),
            "publication_latency_p95_seconds": percentile(
                [latency for trial in selected
                 for latency in trial["source_to_completed_segment_publication_seconds"]],
                0.95),
            "continuity_errors_total": sum(
                trial["ts_continuity_errors"] for trial in selected),
            "udp_socket_drops_total": (
                sum(sum(sample.values()) for sample in drop_samples)
                if all(sample is not None for sample in drop_samples) else None),
        }
        roles = ("ffmpeg", "packager", "tsduck-forwarder")
        summary[mode]["components"] = {}
        for role in roles:
            samples = [
                process for trial in selected for process in trial["processes"]
                if process["label"].endswith(f"-{role}")]
            if samples:
                summary[mode]["components"][role] = {
                    "cpu_seconds_median": percentile(
                        [item["cpu_seconds"] for item in samples], 0.5),
                    "cpu_seconds_p95": percentile(
                        [item["cpu_seconds"] for item in samples], 0.95),
                    "peak_rss_bytes_median": percentile(
                        [item["max_rss_bytes"] for item in samples], 0.5),
                    "peak_rss_bytes_p95": percentile(
                        [item["max_rss_bytes"] for item in samples], 0.95),
                }
        if all("matched_video_quality" in trial for trial in selected):
            bitrate = [trial["video_bitrate_and_keyframes"]["video_bitrate_bits_per_second"]
                       for trial in selected]
            ssim = [trial["matched_video_quality"]["ssim"] for trial in selected]
            summary[mode]["video_bitrate_bits_per_second"] = {
                "median": percentile(bitrate, 0.5), "p95": percentile(bitrate, 0.95)}
            summary[mode]["matched_video_quality"] = {
                "psnr_db_samples": [
                    trial["matched_video_quality"]["psnr_db"] for trial in selected],
                "ssim_median": percentile(ssim, 0.5),
                "ssim_p95": percentile(ssim, 0.95),
            }
    return summary


def summarize_recovery(trials):
    summary = {}
    for mode in sorted({trial["mode"] for trial in trials}):
        selected = [trial for trial in trials if trial["mode"] == mode]
        samples = [
            trial["recovery_to_first_new_generation_segment_seconds"]
            for trial in selected]
        both_track_samples = [
            trial["recovery_to_both_new_generation_tracks_seconds"]
            for trial in selected]
        summary[mode] = {
            "trial_count": len(selected),
            "recovery_median_seconds": percentile(samples, 0.50),
            "recovery_p95_seconds": percentile(samples, 0.95),
            "recovery_min_seconds": min(samples),
            "recovery_max_seconds": max(samples),
            "recovery_to_both_tracks_median_seconds": percentile(both_track_samples, 0.5),
            "recovery_to_both_tracks_p95_seconds": percentile(both_track_samples, 0.95),
            "continuity_errors_total": sum(
                trial["continuity_errors"] for trial in selected),
        }
    return summary


def git_evidence(commands):
    revision, _ = run_capture(
        "git revision", ["git", "rev-parse", "HEAD"], commands)
    diff = subprocess.run(
        ["git", "diff", "HEAD", "--binary"], cwd=ROOT,
        capture_output=True, check=False)
    untracked, _ = run_capture(
        "git untracked files",
        ["git", "ls-files", "--others", "--exclude-standard"], commands)
    identity = hashlib.sha256(diff.stdout)
    for relative in sorted(line for line in untracked.splitlines() if line):
        identity.update(relative.encode("utf-8"))
        try:
            identity.update((ROOT / relative).read_bytes())
        except OSError:
            identity.update(b"<unreadable>")
    status, _ = run_capture(
        "git status", ["git", "status", "--short", "--branch"], commands)
    return {
        "revision": revision.strip(),
        "tracked_and_untracked_worktree_sha256": identity.hexdigest(),
        "working_tree_status": status.splitlines(),
    }


def safe_run_directory(value):
    temp_root = Path(tempfile.gettempdir()).resolve()
    requested = Path(value).expanduser().resolve()
    if requested == temp_root or not requested.is_relative_to(temp_root):
        raise BenchmarkError(
            f"--work-dir must be a dedicated path below {temp_root}; "
            "service/system directories are not permitted")
    requested.mkdir(parents=True, exist_ok=True)
    if not requested.is_dir():
        raise BenchmarkError("--work-dir must be a directory")
    run_dir = requested / f"media-benchmark-{uuid.uuid4().hex}"
    run_dir.mkdir(mode=0o700)
    return run_dir


def parse_args():
    parser = argparse.ArgumentParser(
        description="Run isolated synthetic media pipeline trials.")
    parser.add_argument("--case", choices=(
        "baseline", "integrated", "ts-monitor", "encoder", "mpegts", "relay", "udp", "shaka"),
                        default="baseline")
    parser.add_argument("--trials", type=int, default=3)
    parser.add_argument("--duration-seconds", type=int, default=12)
    parser.add_argument("--mode", choices=("both", "transcode", "passthrough"),
                        default="both")
    parser.add_argument("--work-dir", default="/tmp/avpipeline-media-benchmark")
    parser.add_argument("--parent-netns", type=int, help=argparse.SUPPRESS)
    return parser.parse_args()


def main():
    args = parse_args()
    if not 3 <= args.trials <= MAX_TRIALS:
        raise BenchmarkError(f"--trials must be from 3 through {MAX_TRIALS}")
    if not MIN_DURATION_SECONDS <= args.duration_seconds <= MAX_DURATION_SECONDS:
        raise BenchmarkError(
            f"--duration-seconds must be from {MIN_DURATION_SECONDS} "
            f"through {MAX_DURATION_SECONDS}")
    if args.case in ("ts-monitor", "encoder", "mpegts", "relay", "udp", "shaka"):
        os.execv(
            sys.executable,
            [sys.executable, str(ROOT / "scripts" / "media_component_benchmark.py"),
             *sys.argv[1:]])
    if args.case == "integrated" and args.parent_netns is None:
        parent_netns = os.stat("/proc/self/ns/net").st_ino
        os.execvp("unshare", [
            "unshare", "--user", "--map-root-user", "--net", "--",
            sys.executable, str(Path(__file__).resolve()),
            "--parent-netns", str(parent_netns), *sys.argv[1:],
        ])
    run_dir = safe_run_directory(args.work_dir)
    commands = []
    if args.case == "integrated":
        if os.stat("/proc/self/ns/net").st_ino == args.parent_netns:
            raise BenchmarkError("integrated comparisons require an isolated network namespace")
        interfaces, _ = run_capture(
            "check isolated interfaces", ["ip", "-j", "link", "show"], commands)
        if {entry["ifname"] for entry in json.loads(interfaces)} != {"lo"}:
            raise BenchmarkError("integrated comparisons require a loopback-only network namespace")
        run_capture("enable isolated loopback", ["ip", "link", "set", "lo", "up"],
                    commands)
    versions = tool_versions(commands)
    fixture = run_dir / "synthetic-1280x720-h264-aac.ts"
    fixture_command = source_command(fixture, args.duration_seconds)
    fixture_child = make_child("synthetic-fixture-generation", fixture_command,
                               run_dir, commands)
    fixture_deadline = time.monotonic() + PROCESS_TIMEOUT_SECONDS
    while fixture_child.finished is None:
        fixture_child.sample()
        if time.monotonic() >= fixture_deadline:
            stop_children(
                [fixture_child], commands,
                lambda: fixture_child.sample())
            raise BenchmarkError(
                f"synthetic fixture generation exceeded "
                f"{PROCESS_TIMEOUT_SECONDS}s; see {fixture_child.log_path}")
        time.sleep(0.05)
    if fixture_child.returncode:
        raise BenchmarkError(
            f"fixture generation exited {fixture_child.returncode}; "
            f"see {fixture_child.log_path}")
    probe_command = [
        "ffprobe", "-v", "error", "-show_streams", "-show_format",
        "-of", "json", str(fixture),
    ]
    probe, _ = run_capture("synthetic source probe", probe_command, commands)
    source_info = json.loads(probe)
    (run_dir / "source-probe.json").write_text(probe, encoding="utf-8")
    duration = float(source_info["format"]["duration"])
    source_bitrate = int(Path(fixture).stat().st_size * 8 / duration)
    pts_output, _ = run_capture(
        "synthetic video packet timestamps",
        ["ffprobe", "-v", "error", "-select_streams", "v:0",
         "-show_entries", "packet=pts_time", "-of", "csv=p=0", str(fixture)],
        commands)
    try:
        pts_values = [
            float(line.strip().rstrip(","))
            for line in pts_output.splitlines()
            if line.strip() and line.strip().rstrip(",") != "N/A"]
    except ValueError as exc:
        raise BenchmarkError("ffprobe returned malformed synthetic video PTS") from exc
    (run_dir / "source-video-pts.csv").write_text(pts_output, encoding="utf-8")
    if not pts_values or any(right <= left
                             for left, right in zip(pts_values, pts_values[1:])):
        raise BenchmarkError("synthetic fixture has missing or non-monotonic video PTS")
    topology = {
        "resolution": "1280x720",
        "frame_rate": "25/1",
        "video_codec": "H.264/libx264",
        "audio_codec": "AAC",
        "audio_streams": 1,
        "selected_streams": ["video PID 256", "audio PID 257"],
        "unselected_streams": [],
        "synthetic_fixture_duration_seconds": duration,
        "total_transport_stream_bitrate_bits_per_second": source_bitrate,
        "configured_mux_rate_bits_per_second": 10_000_000,
        "fixture_bytes": fixture.stat().st_size,
        "fixture_sha256": hashlib.sha256(fixture.read_bytes()).hexdigest(),
        "video_packet_pts": {
            "count": len(pts_values),
            "first_seconds": pts_values[0],
            "last_seconds": pts_values[-1],
            "strictly_monotonic": True,
            "raw_samples_file": "source-video-pts.csv",
        },
    }
    modes = (["transcode", "passthrough"] if args.mode == "both"
             else [args.mode])
    all_trials = []
    warmups = []
    recovery_trials = []
    for mode in modes:
        cohorts = (("reference", "selected-default") if args.case == "integrated"
                   else ("baseline",))
        for cohort in cohorts:
            prefix = "" if cohort in ("reference", "baseline") else "repeat-"
            print(f"Running {mode} {cohort} warmup", flush=True)
            warmups.append(run_pipeline(
                mode, args.duration_seconds, f"{prefix}warmup-{mode}",
                run_dir, fixture, commands, integrated=args.case == "integrated"))
            for index in range(1, args.trials + 1):
                print(f"Running {mode} {cohort} trial {index}", flush=True)
                trial = run_pipeline(
                    mode, args.duration_seconds, f"{mode}-{prefix}trial-{index:02d}",
                    run_dir, fixture, commands, integrated=args.case == "integrated")
                trial["comparison_cohort"] = cohort
                if args.case == "integrated":
                    measure_integrated_quality(
                        trial, fixture, pts_values[0], run_dir, commands)
                all_trials.append(trial)
        for index in range(1, args.trials + 1):
            print(f"Running {mode} recovery trial {index}", flush=True)
            recovery_trials.append(run_recovery(
                mode, args.duration_seconds,
                f"{mode}-recovery-{index:02d}", run_dir, fixture, commands,
                integrated=args.case == "integrated"))

    loss_injection = None
    loss_trials = []
    if args.case == "integrated":
        loss_fixture = run_dir / "synthetic-1280x720-h264-aac-loss.ts"
        loss_injection = create_loss_fixture(fixture, loss_fixture)
        write_json(run_dir / "packet-loss.json", loss_injection)
        commands.append({
            "label": "deterministic application-level packet omission",
            "api": "scripts.media_benchmark.create_loss_fixture",
            "input": str(fixture),
            "output": str(loss_fixture),
            "parameters": {
                "pid": VIDEO_PID,
                "packet_count": LOSS_PACKET_COUNT,
                "start_fraction": LOSS_START_FRACTION,
                "network_or_system_impairment": False,
            },
            "result": loss_injection,
        })
        for mode in modes:
            print(f"Running {mode} packet-loss trial", flush=True)
            loss_trials.append(run_pipeline(
                mode, args.duration_seconds, f"loss-{mode}", run_dir,
                loss_fixture, commands, integrated=True,
                expected_loss=loss_injection))

    metadata = {
        "task": "TASK-CORE-012" if args.case == "integrated" else "TASK-CORE-005",
        "case": args.case,
        "created_utc": datetime.now().astimezone().isoformat(),
        "revision_and_worktree": git_evidence(commands),
        "host": {
            "platform": platform.platform(),
            "python": platform.python_version(),
            "logical_cpus": os.cpu_count(),
            "storage": shutil.disk_usage(run_dir)._asdict(),
            "udp_socket_limits_bytes": proc_settings(),
            "network_namespace": os.stat("/proc/self/ns/net").st_ino,
            "parent_network_namespace": args.parent_netns,
            "clock": "UTC wall clock for PDT-to-segment-mtime; monotonic clock for durations",
        },
        "tools": versions,
        "topology": topology,
        "integration_coverage": {
            "topology_discovery": (
                "Per-run ts_topology.discover_topology(file, fixture) using the installed TSDuck Python binding."
                if args.case == "integrated" else "Known synthetic topology object; no discovery call."),
            "relay": (
                "Bounded standalone tsp file-input continuity/regulate/loopback-UDP relay."
                if args.case == "integrated" else "Bounded standalone tsp file-input relay."),
            "transcode_and_packaging": (
                "Existing FFmpeg and Shaka command builders; transcode and passthrough each run."
                if args.case == "integrated" else "Existing FFmpeg and Shaka command builders."),
            "manager_supervision": (
                "Not invoked; the runtime UnicastTopologyMonitor and avpipeline manager lifecycle are not part of this harness."
                if args.case == "integrated" else "Not invoked."),
        },
        "settings": {
            "modes": modes,
            "channels_per_trial": 1,
            "trials_per_mode": args.trials,
            "trials_per_mode_per_cohort": args.trials,
            "comparison_cohorts": (
                ["reference", "selected-default"] if args.case == "integrated"
                else ["baseline"]),
            "comparison_description": (
                "Identical settings and one bit-identical fixture; no performance candidate was accepted."
                if args.case == "integrated" else "One baseline cohort."),
            "measurement_duration_seconds": args.duration_seconds,
            "warmup_duration_seconds": args.duration_seconds,
            "segment_duration_seconds": 4,
            "encoder_settings": {
                "video_encoder": "libx264",
                "preset": "veryfast (pipeline); ultrafast (synthetic source)",
                "lookahead": "default for veryfast; no production lookahead override",
                "threads": "ffmpeg automatic",
                "gop_frames": 60,
                "b_frames": 0,
                "video_bitrate_bits_per_second": 8_500_000,
                "audio_bitrate_bits_per_second": 128_000,
            },
            "topology": "loopback unicast: timestamped FFmpeg TS fixture -> TSDuck continuity/regulator/relay -> optional FFmpeg transcode -> Shaka",
            "burst_pattern": "no induced bursts; TSDuck regulate paced loopback forwarding at 10 Mb/s",
            "storage": str(run_dir),
            "measurement": {
                "cpu": "wait4 child user+system seconds; pipeline aggregate excludes one-time fixture generation",
                "rss": "wait4 per-child peak plus sampled concurrent /proc RSS aggregate",
                "startup": "monotonic seconds from TSDuck source-process launch to HLS-referenced video and audio segments",
                "publication_latency": "HLS EXT-X-PROGRAM-DATE-TIME to segment filesystem mtime; median and nearest-rank p95",
                "recovery": "monotonic seconds from Packager restart to referenced nonempty new-generation video and audio segments",
                "continuity": "TSDuck continuity plugin output retained in per-process raw logs",
                "udp_drops": "sampled /proc/net/udp per-socket drop counters; null if unavailable",
                "sample_definition": "one completed video segment per PDT/URI pair; no player/display measurement",
            },
        },
        "warmups_excluded_from_summary": warmups,
        "trials": all_trials,
        "summary": summarize(all_trials),
        "comparison_cohort_summaries": {
            cohort: summarize([trial for trial in all_trials
                               if trial["comparison_cohort"] == cohort])
            for cohort in (("reference", "selected-default")
                           if args.case == "integrated" else ("baseline",))
        },
        "recovery_trials": recovery_trials,
        "recovery_summary": summarize_recovery(recovery_trials),
        "packet_loss_injection": loss_injection,
        "packet_loss_trials": loss_trials,
        "known_limits": [
            "Synthetic single-host loopback results are not representative production traffic.",
            "Source-to-packager queue delay is not exposed by Packager and was not inferred from publication delay.",
            "Startup begins at source-process launch, not at an independently observed source-ingress packet.",
            "Publication latency is segment PDT to filesystem mtime, not source-to-display latency.",
            "Recovery trials kill and restart only a standalone Packager child; manager restart/recovery behavior was not measured.",
            "UDP drop counters are sampled namespace socket counters and may miss increments if a socket closes between polls.",
            "Only the H.264/AAC synthetic combination was executed; supported codec/track combinations are recipe variants.",
            "No multicast namespace or multi-channel workload was executed; no external interface or service was used.",
            "The integrated case exercises TSDuck file-based topology discovery and relay plus the component command builders, but does not invoke manager start/stop/restart or measure manager supervision.",
            "The packet-loss case removes a deterministic video-TS packet burst from a fixture copy; it does not inject network loss, measure output bitrate or quality, or verify manager/automatic recovery.",
        ],
        "raw_commands_file": "commands.json",
    }
    write_json(run_dir / "commands.json", commands)
    write_json(run_dir / "baseline.json", metadata)
    print(json.dumps({
        "output_directory": str(run_dir),
        "summary": metadata["summary"],
        "recovery_summary": metadata["recovery_summary"],
        "packet_loss_trials": [
            {
                "mode": trial["mode"],
                "observed_continuity": trial["impairment"]["observed_continuity"],
                "manifests_and_media_published_after_loss":
                    trial["impairment"]["manifests_and_media_published_after_loss"],
            }
            for trial in loss_trials
        ],
        "baseline_file": str(run_dir / "baseline.json"),
        "commands_file": str(run_dir / "commands.json"),
    }, indent=2))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except BenchmarkError as exc:
        print(f"media benchmark: ERROR: {exc}", file=sys.stderr)
        raise SystemExit(2)
