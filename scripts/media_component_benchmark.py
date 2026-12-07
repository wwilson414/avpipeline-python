#!/usr/bin/env python3
"""Run isolated, reproducible media-component comparisons."""

import argparse
import functools
import json
import logging
import math
import multiprocessing
import os
from pathlib import Path
import platform
import re
import resource
import select
import selectors
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch

from media_benchmark import (
    BenchmarkError, MAX_DURATION_SECONDS, MAX_TRIALS, MIN_DURATION_SECONDS,
    build_ffmpeg_command, build_shaka_command, continuity_diagnostics,
    create_topology, git_evidence, make_child, percentile, proc_settings, reserve_port,
    run_capture, safe_run_directory, source_command, stop_children,
    udp_drop_counters, validate_integrated_output, write_json,
)

import ts_topology


def _crc(data):
    value = 0xffffffff
    for byte in data:
        value ^= byte << 24
        for _ in range(8):
            value = (((value << 1) ^ 0x04c11db7) if value & 0x80000000
                     else value << 1) & 0xffffffff
    return value.to_bytes(4, "big")


def _section(table_id, header, body):
    data = bytes([table_id, 0xb0, 0]) + header + body
    length = len(data) - 3 + 4
    data = data[:1] + bytes([0xb0 | ((length >> 8) & 15), length & 255]) + data[3:]
    return data + _crc(data)


def _packet(pid, section, counter):
    packet = bytes([0x47, 0x40 | (pid >> 8), pid & 255, 0x10 | counter, 0]) + section
    return packet + bytes([0xff]) * (188 - len(packet))


def _proc_io():
    values = {}
    for line in Path("/proc/self/io").read_text(encoding="ascii").splitlines():
        name, value = line.split(":", 1)
        values[name] = int(value.strip())
    return values


def _child_io(pid):
    try:
        lines = Path(f"/proc/{pid}/io").read_text(encoding="ascii").splitlines()
    except FileNotFoundError:
        return None
    return {name: int(value.strip())
            for name, value in (line.split(":", 1) for line in lines)}


def _thread_cpu(excluded):
    ticks = os.sysconf("SC_CLK_TCK")
    threads = []
    for path in Path("/proc/self/task").iterdir():
        tid = int(path.name)
        if tid in excluded:
            continue
        try:
            stat = (path / "stat").read_text(encoding="ascii")
        except FileNotFoundError:
            continue
        name = stat[stat.index("(") + 1:stat.rindex(")")]
        fields = stat[stat.rindex(")") + 2:].split()
        threads.append({
            "tid": tid,
            "name": name,
            "cpu_seconds": (int(fields[11]) + int(fields[12])) / ticks,
        })
    return threads


def _monitor_outcome(events, change_at, silence_at, resume_at):
    return {
        "initial_topology": any(
            event.get("video_pid") == 257 and event["seconds"] < change_at
            for event in events),
        "changed_topology": any(
            event.get("video_pid") == 258
            and change_at <= event["seconds"] < silence_at for event in events),
        "false_stale_during_live_input": any(
            event.get("stale")
            and (event["seconds"] < silence_at or event["seconds"] >= resume_at)
            for event in events),
        "stale_during_silence": any(
            event.get("stale") and silence_at <= event["seconds"] < resume_at
            for event in events),
        "recovered_after_resume": any(
            event.get("video_pid") == 258 and event["seconds"] >= resume_at
            for event in events),
        "unexpected_errors": [
            event["error"] for event in events
            if "error" in event and not event.get("stale")],
    }


def _sender_gaps(sent_times, silence_at, resume_at):
    phases = (
        [value for value in sent_times if value < silence_at],
        [value for value in sent_times if value >= resume_at],
    )
    if any(len(phase) < 2 for phase in phases):
        raise BenchmarkError("synthetic PSI sender did not run in both live phases")
    gaps = [max(right - left for left, right in zip(phase, phase[1:]))
            for phase in phases]
    if max(gaps) >= 0.5:
        raise BenchmarkError(f"synthetic PSI sender had a live-input gap: {gaps}")
    return gaps


def _run_monitor_trial(variant, duration):
    tsduck = ts_topology._load_tsduck()
    processor_class = tsduck.TSProcessor

    class MeasuredProcessor(processor_class):
        def start(self):
            if "--all-sections" not in self.plugins[0]:
                raise BenchmarkError("monitor event plugin no longer uses --all-sections")
            if variant == "all-once":
                self.plugins[0] = [
                    "--all-once" if item == "--all-sections" else item
                    for item in self.plugins[0]]
            return super().start()

    pat = _section(0, bytes.fromhex("0001c10000"), bytes.fromhex("0001e100"))
    pmt_initial = _section(2, bytes.fromhex("0001c10000e101f000"),
                           bytes.fromhex("1be101f000"))
    pmt_changed = _section(2, bytes.fromhex("0001c30000e102f000"),
                           bytes.fromhex("1be102f000"))
    change_at = duration * 0.32
    silence_at = duration * 0.60
    resume_at = silence_at + 1.5
    port = reserve_port()
    sender_stop = threading.Event()
    sender_error = []
    sender_metrics = {"datagrams": 0, "cpu_seconds": 0.0}
    sent_times = []
    measurements = {
        "stat_calls": 0, "stat_cpu_seconds": 0.0,
        "table_reads": 0, "table_read_cpu_seconds": 0.0,
        "table_bytes": 0, "topology_reads": 0,
        "topology_read_cpu_seconds": 0.0, "monitor_thread_cpu_seconds": 0.0,
    }
    monitored_paths = set()
    latest_sizes = {}
    logs = []

    class CaptureLogs(logging.Handler):
        def emit(self, record):
            logs.append(self.format(record))

    real_stat = os.stat
    real_read_table = ts_topology.TopologyMonitor._read_table
    real_read_topology = ts_topology.TopologyMonitor._read_topology
    real_monitor_run = ts_topology.TopologyMonitor._run

    def measured_stat(path, *args, **kwargs):
        key = os.fspath(path) if isinstance(path, (str, bytes, os.PathLike)) else None
        if key not in monitored_paths:
            return real_stat(path, *args, **kwargs)
        started = time.thread_time()
        try:
            result = real_stat(path, *args, **kwargs)
            latest_sizes[key] = result.st_size
            return result
        finally:
            measurements["stat_calls"] += 1
            measurements["stat_cpu_seconds"] += time.thread_time() - started

    def measured_read_table(path, table_name):
        started = time.thread_time()
        try:
            return real_read_table(path, table_name)
        finally:
            measurements["table_reads"] += 1
            measurements["table_bytes"] += latest_sizes.get(path, 0)
            measurements["table_read_cpu_seconds"] += time.thread_time() - started

    def measured_read_topology(monitor, pat_path, pmt_path):
        started = time.thread_time()
        try:
            return real_read_topology(monitor, pat_path, pmt_path)
        finally:
            measurements["topology_reads"] += 1
            measurements["topology_read_cpu_seconds"] += time.thread_time() - started

    def measured_monitor_run(monitor):
        started = time.thread_time()
        try:
            return real_monitor_run(monitor)
        finally:
            measurements["monitor_thread_cpu_seconds"] = time.thread_time() - started

    def sender():
        started_cpu = time.thread_time()
        counters = [0, 0]
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                while not sender_stop.is_set():
                    elapsed = time.monotonic() - started
                    if elapsed >= duration:
                        return
                    if not silence_at <= elapsed < resume_at:
                        pmt = pmt_changed if elapsed >= change_at else pmt_initial
                        payload = (_packet(0, pat, counters[0])
                                   + _packet(0x100, pmt, counters[1]))
                        sock.sendto(payload, ("127.0.0.1", port))
                        sender_metrics["datagrams"] += 1
                        sent_times.append(elapsed)
                        counters = [(counter + 1) & 15 for counter in counters]
                    sender_stop.wait(0.05)
        except OSError as exc:
            sender_error.append(str(exc))
        finally:
            sender_metrics["cpu_seconds"] = time.thread_time() - started_cpu

    logger = ts_topology._LOG
    capture = CaptureLogs()
    logger.addHandler(capture)
    monitor = None
    sender_thread = None
    io_before = _proc_io()
    usage_before = resource.getrusage(resource.RUSAGE_SELF)
    events = []
    native_threads = []
    processor_config = {}
    drops_before = None
    drops_after = None
    try:
        with patch.object(tsduck, "TSProcessor", MeasuredProcessor), \
                patch.object(os, "stat", measured_stat), \
                patch.object(ts_topology.TopologyMonitor, "_read_table",
                             staticmethod(measured_read_table)), \
                patch.object(ts_topology.TopologyMonitor, "_read_topology",
                             measured_read_topology), \
                patch.object(ts_topology.TopologyMonitor, "_run", measured_monitor_run):
            started = time.monotonic()
            sender_thread = threading.Thread(target=sender, name="synthetic-psi-sender")
            sender_thread.start()
            monitor = ts_topology.TopologyMonitor(
                "ip", [str(port), "--no-reuse-port"],
                poll_interval=0.05, stale_timeout=1.0)
            monitored_paths.update((monitor.pat_path, monitor.pmt_path))
            processor_config = {
                "input": monitor._processor.input,
                "plugins": monitor._processor.plugins,
                "output": monitor._processor.output,
            }
            drops_before = udp_drop_counters((port,))
            while time.monotonic() - started < duration:
                event = monitor.poll()
                if event is not None:
                    entry = {"seconds": time.monotonic() - started}
                    if event.topology is not None:
                        entry["video_pid"] = event.topology.video.pid
                    if event.error is not None:
                        entry["error"] = str(event.error)
                        entry["stale"] = (
                            isinstance(event.error, ts_topology.TopologyUnavailableError)
                            and str(event.error) == "PAT/PMT updates stopped")
                    events.append(entry)
                if sender_error:
                    raise BenchmarkError(f"synthetic PSI sender failed: {sender_error[0]}")
                time.sleep(0.02)
            excluded = {os.getpid(), sender_thread.native_id, monitor._thread.native_id}
            if monitor._termination_thread is not None:
                excluded.add(monitor._termination_thread.native_id)
            native_threads = _thread_cpu(excluded)
            drops_after = udp_drop_counters((port,))
    finally:
        sender_stop.set()
        if sender_thread is not None:
            sender_thread.join(2)
            if sender_thread.is_alive():
                raise BenchmarkError("synthetic PSI sender did not stop")
        try:
            if monitor is not None:
                monitor.close()
        finally:
            logger.removeHandler(capture)
            capture.close()
    if sender_error:
        raise BenchmarkError(f"synthetic PSI sender failed: {sender_error[0]}")
    if not sender_metrics["datagrams"]:
        raise BenchmarkError("synthetic PSI sender produced no datagrams")
    sender_metrics["max_live_gaps_seconds"] = _sender_gaps(
        sent_times, silence_at, resume_at)
    if (drops_before is None or drops_after is None
            or str(port) not in drops_before or str(port) not in drops_after):
        raise BenchmarkError("monitor input socket drop counters are unavailable")
    drops = drops_after[str(port)] - drops_before[str(port)]
    if drops:
        raise BenchmarkError(f"monitor input socket dropped {drops} datagrams")
    io_after = _proc_io()
    usage_after = resource.getrusage(resource.RUSAGE_SELF)
    outcome = _monitor_outcome(events, change_at, silence_at, resume_at)
    return {
        "variant": variant,
        "duration_seconds": duration,
        "schedule_seconds": {
            "topology_change": change_at,
            "input_silence": silence_at,
            "input_resume": resume_at,
        },
        "event_plugin": (
            "--all-once" if variant == "all-once" else "--all-sections"),
        "processor_config": processor_config,
        "events": events,
        "outcome": outcome,
        "sender": sender_metrics,
        "input_socket_drops": drops,
        "process_cpu_seconds": (
            usage_after.ru_utime + usage_after.ru_stime
            - usage_before.ru_utime - usage_before.ru_stime),
        "process_peak_rss_bytes": usage_after.ru_maxrss * 1024,
        "io_delta": {name: io_after[name] - value for name, value in io_before.items()},
        "other_threads": native_threads,
        "measurements": measurements,
        "log_records": logs,
    }


def _monitor_worker(connection, variant, duration):
    try:
        connection.send(_run_monitor_trial(variant, duration))
    finally:
        connection.close()


def _run_worker(variant, duration):
    context = multiprocessing.get_context("spawn")
    receiver, sender = context.Pipe(duplex=False)
    process = context.Process(target=_monitor_worker, args=(sender, variant, duration))
    process.start()
    sender.close()
    try:
        if not receiver.poll(duration + 20):
            raise BenchmarkError(f"{variant} monitor trial exceeded its deadline")
        try:
            result = receiver.recv()
        except EOFError as exc:
            raise BenchmarkError(f"{variant} monitor worker exited without results") from exc
        process.join(5)
        if process.is_alive() or process.exitcode != 0:
            raise BenchmarkError(
                f"{variant} monitor worker did not exit cleanly: {process.exitcode}")
        return result
    finally:
        receiver.close()
        if process.is_alive():
            process.terminate()
            process.join(5)
            if process.is_alive():
                process.kill()
                process.join(5)
            if process.is_alive():
                raise BenchmarkError(f"failed to reap monitor worker {process.pid}")
        process.close()


def _run_monitor_case(args, run_dir):
    results = []
    for variant in ("all-sections", "all-once"):
        for number in range(1, args.trials + 1):
            print(f"Running {variant} monitor trial {number}/{args.trials}", flush=True)
            result = _run_worker(variant, args.duration_seconds)
            result["trial"] = number
            results.append(result)
            write_json(run_dir / f"{variant}-{number}.json", result)
            if variant == "all-sections":
                outcome = result["outcome"]
                if (not outcome["initial_topology"] or not outcome["changed_topology"]
                        or outcome["false_stale_during_live_input"]
                        or not outcome["stale_during_silence"]
                        or not outcome["recovered_after_resume"]
                        or outcome["unexpected_errors"]):
                    raise BenchmarkError(
                        f"baseline monitor failed liveness validation: {outcome}")
    summary = {}
    for variant in ("all-sections", "all-once"):
        trials = [result for result in results if result["variant"] == variant]
        cpu = [result["process_cpu_seconds"] for result in trials]
        rss = [result["process_peak_rss_bytes"] for result in trials]
        summary[variant] = {
            "trials": len(trials),
            "process_cpu_seconds_median": percentile(cpu, 0.5),
            "process_cpu_seconds_range": [min(cpu), max(cpu)],
            "peak_rss_bytes_median": percentile(rss, 0.5),
            "false_stale_trials": sum(
                result["outcome"]["false_stale_during_live_input"] for result in trials),
            "changed_topology_trials": sum(
                result["outcome"]["changed_topology"] for result in trials),
            "recovered_after_resume_trials": sum(
                result["outcome"]["recovered_after_resume"] for result in trials),
        }
    return {
        "case": "ts-monitor",
        "trials_per_variant": args.trials,
        "results": results,
        "summary": summary,
        "limits": [
            "Process CPU and I/O include the synthetic sender and instrumentation.",
            "Other-thread CPU includes TSDuck native threads and is sampled at Linux clock-tick resolution.",
            "Only synthetic PAT/PMT traffic is measured; production load and media forwarding are not represented.",
        ],
    }


ENCODER_VARIANTS = {
    "baseline": {},
    "lookahead-zero": {"x264_params": "rc-lookahead=0"},
    "single-thread": {"threads": "1"},
    "superfast": {"preset": "superfast"},
    "faster": {"preset": "faster"},
    "zerolatency": {"tune": "zerolatency"},
}
ENCODER_FPS = 25
_DEMUX_VIDEO_PTS = re.compile(
    r"demuxer -> ist_index:0(?::0)? type:video .*?pkt_pts_time:([-+0-9.eE]+)")


def _encoder_command(port, duration, variant, mux_options=()):
    _, selection = create_topology()
    built = build_ffmpeg_command(
        "synthetic-input", selection, port, {
            "id": "benchmark", "video_average_bitrate": 8_500_000,
            "video_gop_size": 60, "video_keyint_min": 60, "segment_duration": 4,
        })
    output = built[built.index("-c:v"):]
    options = ENCODER_VARIANTS[variant]
    if "preset" in options:
        output[output.index("-preset") + 1] = options["preset"]
    additions = []
    for key, option in (("x264_params", "-x264-params"),
                        ("threads", "-threads:v"), ("tune", "-tune")):
        if key in options:
            additions.extend((option, options[key]))
    output[output.index("-f"):output.index("-f")] = [*additions, *mux_options]
    return [
        "ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "debug",
        "-debug_ts", "-nostats",
        "-re", "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=25",
        "-re", "-f", "lavfi", "-i", "sine=frequency=1000:sample_rate=48000",
        "-t", str(duration), "-map", "0:v:0", "-map", "1:a:0",
        *output,
    ]


def _video_pes_pts(datagram):
    if len(datagram) % 188:
        raise BenchmarkError("encoded UDP datagram is not TS-packet aligned")
    values = []
    for pos in range(0, len(datagram), 188):
        packet = datagram[pos:pos + 188]
        if packet[0] != 0x47:
            raise BenchmarkError("encoded UDP datagram has an invalid TS sync byte")
        if not packet[1] & 0x40:
            continue
        control = (packet[3] >> 4) & 3
        if not control & 1:
            continue
        offset = 4
        if control & 2:
            offset += 1 + packet[4]
        if (offset + 14 > len(packet)
                or packet[offset:offset + 3] != b"\x00\x00\x01"
                or not 0xe0 <= packet[offset + 3] <= 0xef
                or not packet[offset + 7] & 0x80):
            continue
        pts = packet[offset + 9:offset + 14]
        values.append(
            (((pts[0] >> 1) & 7) << 30) | (pts[1] << 22)
            | (((pts[2] >> 1) & 0x7f) << 15) | (pts[3] << 7)
            | ((pts[4] >> 1) & 0x7f))
    return values


def _encoder_latencies(input_events, output_events, duration):
    expected = duration * ENCODER_FPS
    if len(output_events) != expected:
        raise BenchmarkError(
            f"expected {expected} encoded video frames, observed {len(output_events)}")
    first_pts = min(output_events)
    samples = []
    for frame, (pts, arrival_ns) in enumerate(sorted(output_events.items())):
        index = round((pts - first_pts) * ENCODER_FPS / 90000)
        if index != frame or pts - first_pts != frame * (90000 // ENCODER_FPS):
            raise BenchmarkError(f"encoded video PTS is not continuous at frame {frame}")
        if index not in input_events:
            raise BenchmarkError(f"encoded video frame {index} has no input timing")
        latency_ms = (arrival_ns - input_events[index]) / 1_000_000
        if latency_ms < 0:
            raise BenchmarkError(f"encoded frame {index} has negative measured latency")
        samples.append(latency_ms)
    return samples


def _quality_values(stderr):
    psnr = re.search(r"\bPSNR .*?\baverage:([0-9.eE+-]+)", stderr)
    ssim = re.search(r"\bSSIM .*?\bAll:([0-9.eE+-]+)", stderr)
    if psnr is None or ssim is None:
        raise BenchmarkError("FFmpeg did not report aggregate PSNR and SSIM")
    result = {"psnr_db": float(psnr.group(1)), "ssim": float(ssim.group(1))}
    if not all(math.isfinite(value) for value in result.values()):
        raise BenchmarkError("FFmpeg reported non-finite quality metrics")
    return result


def _encoder_av_timestamps(video_pts, audio_pts):
    if not video_pts or len(audio_pts) < 2:
        raise BenchmarkError("missing encoded audio/video packet timestamps")
    if any(right <= left for left, right in zip(audio_pts, audio_pts[1:])):
        raise BenchmarkError("encoded audio PTS is not strictly increasing")
    max_audio_gap = max(right - left for left, right in zip(audio_pts, audio_pts[1:]))
    audio_frame = 1024 / 48000
    tolerance = 1 / ENCODER_FPS + audio_frame
    start_offset = audio_pts[0] - video_pts[0]
    end_offset = audio_pts[-1] - video_pts[-1]
    if max_audio_gap > audio_frame * 1.5:
        raise BenchmarkError("encoded audio contains a timestamp gap")
    if max(abs(start_offset), abs(end_offset)) > tolerance:
        raise BenchmarkError("encoded audio/video timestamps diverge")
    return {
        "audio_packet_count": len(audio_pts),
        "audio_max_pts_gap_seconds": max_audio_gap,
        "audio_video_start_offset_seconds": start_offset,
        "audio_video_end_offset_seconds": end_offset,
    }


def _encoder_quality(capture, directory, expected_frames, commands):
    psnr_file = directory / "psnr.log"
    ssim_file = directory / "ssim.log"
    filters = (
        "[0:v]setpts=PTS-STARTPTS,split=2[d1][d2];"
        "[1:v]setpts=PTS-STARTPTS,split=2[r1][r2];"
        f"[d1][r1]psnr=stats_file={psnr_file}:shortest=1[p];"
        f"[d2][r2]ssim=stats_file={ssim_file}:shortest=1[s]"
    )
    _, stderr = run_capture(
        f"{directory.name} PSNR and SSIM",
        ["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "info",
         "-i", str(capture), "-f", "lavfi", "-i",
         f"testsrc2=size=1280x720:rate={ENCODER_FPS}:"
         f"duration={expected_frames / ENCODER_FPS}",
         "-filter_complex", filters, "-map", "[p]", "-map", "[s]",
         "-shortest", "-f", "null", "-"],
        commands, timeout=90)
    (directory / "quality.stderr.log").write_text(stderr, encoding="utf-8")
    for path in (psnr_file, ssim_file):
        count = len(path.read_text(encoding="utf-8").splitlines())
        if count != expected_frames:
            raise BenchmarkError(
                f"{directory.name}: {path.name} has {count} frames, expected {expected_frames}")
    return _quality_values(stderr)


def _probe_encoder(capture, directory, duration, commands):
    output, _ = run_capture(
        f"{directory.name} encoded stream probe",
        ["ffprobe", "-v", "error", "-show_entries",
         "stream=index,codec_type,codec_name,start_time:"
         "packet=stream_index,pts_time,size,flags",
         "-of", "json", str(capture)],
        commands, timeout=30)
    (directory / "probe.json").write_text(output, encoding="utf-8")
    data = json.loads(output)
    video = [item for item in data["streams"] if item.get("codec_type") == "video"]
    audio = [item for item in data["streams"] if item.get("codec_type") == "audio"]
    if (len(video) != 1 or len(audio) != 1 or video[0].get("codec_name") != "h264"
            or audio[0].get("codec_name") != "aac"):
        raise BenchmarkError(f"{directory.name}: expected one H.264 and one AAC stream")
    packets = [packet for packet in data.get("packets", [])
               if packet["stream_index"] == video[0]["index"]
               and "pts_time" in packet]
    pts = [float(packet["pts_time"]) for packet in packets]
    expected_frames = duration * ENCODER_FPS
    if (len(pts) != expected_frames
            or any(right <= left for left, right in zip(pts, pts[1:]))):
        raise BenchmarkError(f"{directory.name}: incomplete or non-monotonic video PTS")
    audio_pts = [
        float(packet["pts_time"]) for packet in data.get("packets", [])
        if packet["stream_index"] == audio[0]["index"] and "pts_time" in packet]
    av_timestamps = _encoder_av_timestamps(pts, audio_pts)
    keyframes = [float(packet["pts_time"]) - pts[0] for packet in packets
                 if "K" in packet.get("flags", "")]
    targets = list(range(0, duration, 4))
    if any(not any(abs(point - target) <= 1 / ENCODER_FPS + 0.001
                   for point in keyframes) for target in targets):
        raise BenchmarkError(f"{directory.name}: missing segment-aligned keyframes")
    return {
        "video_frame_count": len(pts),
        "video_pts_strictly_increasing": True,
        "keyframe_seconds_from_start": keyframes,
        **av_timestamps,
        "video_bitrate_bits_per_second": (
            sum(int(packet["size"]) for packet in packets) * 8 / duration),
        "total_ts_bitrate_bits_per_second": capture.stat().st_size * 8 / duration,
    }


def _run_encoder_trial(
        variant, duration, directory, commands, quality, mux_options=(), sample_io=False):
    directory.mkdir(mode=0o700)
    capture = directory / "encoded.ts"
    log_path = directory / "ffmpeg.stderr.log"
    receiver = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    receiver.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 * 1024 * 1024)
    receiver.bind(("127.0.0.1", 0))
    receiver.settimeout(0.1)
    port = receiver.getsockname()[1]
    receive_buffer_bytes = receiver.getsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF)
    drops_before = udp_drop_counters((port,))
    if drops_before is None or str(port) not in drops_before:
        receiver.close()
        raise BenchmarkError("encoder receiver drop counters are unavailable")
    stop = threading.Event()
    receiver_errors = []
    output_events = {}

    def collect():
        try:
            with capture.open("wb") as target:
                while not stop.is_set():
                    try:
                        datagram, _ = receiver.recvfrom(65536)
                    except socket.timeout:
                        continue
                    now = time.monotonic_ns()
                    target.write(datagram)
                    for pts in _video_pes_pts(datagram):
                        output_events.setdefault(pts, now)
        except (BenchmarkError, OSError) as exc:
            receiver_errors.append(str(exc))

    thread = threading.Thread(target=collect, name="encoded-ts-receiver")
    thread.start()
    command = _encoder_command(port, duration, variant, mux_options)
    commands.append({"label": directory.name, "argv": command, "log": str(log_path)})
    process = None
    usage = None
    last_io = None
    input_events = {}
    started_ns = time.monotonic_ns()
    try:
        with log_path.open("wb") as log:
            process = subprocess.Popen(
                command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE, bufsize=0)
            if process.stderr is None:
                raise BenchmarkError("FFmpeg stderr pipe was not created")
            pending = b""
            eof = False
            deadline = time.monotonic() + duration + 30
            with selectors.DefaultSelector() as selector:
                selector.register(process.stderr, selectors.EVENT_READ)
                while not eof or process.returncode is None:
                    if time.monotonic() >= deadline:
                        raise BenchmarkError(f"{directory.name}: FFmpeg exceeded its deadline")
                    if receiver_errors:
                        raise BenchmarkError(f"{directory.name}: {receiver_errors[0]}")
                    if sample_io and process.returncode is None:
                        last_io = _child_io(process.pid) or last_io
                    for key, _ in selector.select(0.05):
                        chunk = os.read(key.fd, 65536)
                        if not chunk:
                            selector.unregister(key.fileobj)
                            eof = True
                            continue
                        now = time.monotonic_ns()
                        log.write(chunk)
                        lines = (pending + chunk).split(b"\n")
                        pending = lines.pop()
                        for line in lines:
                            match = _DEMUX_VIDEO_PTS.search(line.decode("utf-8", "replace"))
                            if match:
                                index = round(float(match.group(1)) * ENCODER_FPS)
                                input_events.setdefault(index, now)
                    if process.returncode is None:
                        pid, status, usage = os.wait4(process.pid, os.WNOHANG)
                        if pid:
                            process.returncode = os.waitstatus_to_exitcode(status)
            if process.returncode:
                raise BenchmarkError(
                    f"{directory.name}: FFmpeg exited {process.returncode}; see {log_path}")
        time.sleep(0.2)
    finally:
        if process is not None:
            if process.returncode is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
            if process.stderr is not None:
                process.stderr.close()
        stop.set()
        thread.join(2)
        drops_after = udp_drop_counters((port,))
        receiver.close()
        if thread.is_alive():
            raise BenchmarkError("encoded TS receiver did not stop")
    if receiver_errors:
        raise BenchmarkError(f"{directory.name}: {receiver_errors[0]}")
    if drops_after is None or str(port) not in drops_after:
        raise BenchmarkError("encoder receiver drop counters disappeared")
    drops = drops_after[str(port)] - drops_before[str(port)]
    if drops:
        raise BenchmarkError(f"{directory.name}: receiver dropped {drops} datagrams")
    if usage is None:
        raise BenchmarkError(f"{directory.name}: FFmpeg resource usage is unavailable")
    if sample_io and last_io is None:
        raise BenchmarkError(f"{directory.name}: FFmpeg I/O accounting is unavailable")
    latencies = _encoder_latencies(input_events, output_events, duration)
    probe = _probe_encoder(capture, directory, duration, commands)
    result = {
        "variant": variant,
        "duration_seconds": duration,
        "candidate_options": ENCODER_VARIANTS[variant],
        "latency_samples_ms": latencies,
        "latency_ms_median": percentile(latencies, 0.5),
        "latency_ms_p95": percentile(latencies, 0.95),
        "cpu_seconds": usage.ru_utime + usage.ru_stime,
        "peak_rss_bytes": usage.ru_maxrss * 1024,
        "io_before_exit": last_io,
        "startup_to_first_video_pes_seconds": (
            min(output_events.values()) - started_ns) / 1_000_000_000,
        "video_pes_delivery_span_seconds": (
            max(output_events.values()) - min(output_events.values())) / 1_000_000_000,
        "receiver_buffer_bytes": receive_buffer_bytes,
        "receiver_drops": drops,
        "encoded_stream": probe,
        "capture": str(capture),
    }
    if quality:
        result["quality"] = _encoder_quality(
            capture, directory, duration * ENCODER_FPS, commands)
    return result


def _run_encoder_case(args, run_dir, commands):
    results = []
    for variant in ENCODER_VARIANTS:
        for number in range(args.trials + 1):
            kind = "warmup" if number == 0 else f"trial-{number}"
            print(f"Running {variant} {kind}", flush=True)
            directory = run_dir / f"{variant}-{kind}"
            result = _run_encoder_trial(
                variant, args.duration_seconds, directory, commands, quality=number != 0)
            result["kind"] = kind
            results.append(result)
            write_json(directory / "result.json", result)
            write_json(run_dir / "commands.json", commands)
    baseline_offsets = [
        item["encoded_stream"]["audio_video_start_offset_seconds"]
        for item in results if item["variant"] == "baseline" and item["kind"] != "warmup"]
    baseline_offset = percentile(baseline_offsets, 0.5)
    tolerance = 1 / ENCODER_FPS + 1024 / 48000
    for result in results:
        offset = result["encoded_stream"]["audio_video_start_offset_seconds"]
        if abs(offset - baseline_offset) > tolerance:
            raise BenchmarkError(
                f"{result['variant']} A/V start offset differs from baseline by "
                f"more than one video plus one AAC frame")
    summary = {}
    for variant in ENCODER_VARIANTS:
        trials = [item for item in results
                  if item["variant"] == variant and item["kind"] != "warmup"]
        pooled = [sample for trial in trials for sample in trial["latency_samples_ms"]]
        summary[variant] = {
            "trials": len(trials),
            "latency_ms_median": percentile(pooled, 0.5),
            "latency_ms_p95": percentile(pooled, 0.95),
            "cpu_seconds_median": percentile([trial["cpu_seconds"] for trial in trials], 0.5),
            "peak_rss_bytes_median": percentile(
                [trial["peak_rss_bytes"] for trial in trials], 0.5),
            "video_bitrate_bits_per_second_median": percentile(
                [trial["encoded_stream"]["video_bitrate_bits_per_second"]
                 for trial in trials], 0.5),
            "ts_bitrate_bits_per_second_median": percentile(
                [trial["encoded_stream"]["total_ts_bitrate_bits_per_second"]
                 for trial in trials], 0.5),
            "psnr_db_median": percentile(
                [trial["quality"]["psnr_db"] for trial in trials], 0.5),
            "ssim_median": percentile(
                [trial["quality"]["ssim"] for trial in trials], 0.5),
        }
    return {
        "case": "encoder",
        "trials_per_variant": args.trials,
        "warmups_per_variant": 1,
        "results": results,
        "summary": summary,
        "av_offset_tolerance_seconds": tolerance,
        "limits": [
            "Latency is input demux debug-event receipt to first output TS packet for each frame, not player or end-to-end delay.",
            "The live synthetic input is lavfi rather than MPEG-TS; encoder output options come from the production command builder.",
            "PSNR and SSIM compare decoded output to deterministic synthetic source frames, not representative production quality.",
        ],
    }


MPEGTS_PROBES = {
    "default": (),
    "reduced": ("-probesize", "32768", "-analyzeduration", "250000"),
}
MPEGTS_MUXES = {
    "default": (),
    "muxdelay-zero": ("-muxdelay", "0"),
    "interleave-100ms": ("-max_interleave_delta", "100000"),
    "flush-packets": ("-flush_packets", "1"),
}


def _ts_packets(path):
    payload = path.read_bytes()
    if not payload or len(payload) % 188:
        raise BenchmarkError(f"{path}: invalid MPEG-TS packet alignment")
    packets = [payload[index:index + 188] for index in range(0, len(payload), 188)]
    if any(packet[0] != 0x47 for packet in packets):
        raise BenchmarkError(f"{path}: invalid MPEG-TS sync byte")
    return packets


def _packet_pid(packet):
    return ((packet[1] & 0x1f) << 8) | packet[2]


def _delay_psi(source, target, cutoff):
    packets = _ts_packets(source)
    if not 0 < cutoff < len(packets):
        raise BenchmarkError("invalid PSI delay boundary")
    early = packets[:cutoff]
    moved = [packet for packet in early if _packet_pid(packet) in (0, 4096)]
    if {_packet_pid(packet) for packet in moved} != {0, 4096}:
        raise BenchmarkError("source fixture lacks early PAT or PMT packets")
    target.write_bytes(b"".join(
        [packet for packet in early if _packet_pid(packet) not in (0, 4096)]
        + moved + packets[cutoff:]))
    return {"delay_boundary_packets": cutoff, "moved_pat_pmt_packets": len(moved)}


def _damage_video(source, target):
    packets = _ts_packets(source)
    changed = []
    for index in range(len(packets) // 2, len(packets)):
        packet = packets[index]
        control = (packet[3] >> 4) & 3
        if (_packet_pid(packet) != 256 or packet[1] & 0x40
                or not control & 1):
            continue
        offset = 4 + (1 + packet[4] if control & 2 else 0)
        if offset >= 188:
            continue
        packets[index] = packet[:offset] + bytes(188 - offset)
        changed.append(index)
        if len(changed) == 30:
            break
    if len(changed) != 30:
        raise BenchmarkError("could not find 30 video payload packets to damage")
    target.write_bytes(b"".join(packets))
    return {"pid": 256, "damaged_packet_indices": changed}


def _mpegts_fixtures(duration, directory, commands):
    source = directory / "delayed-audio.ts"
    psi = directory / "delayed-psi-audio.ts"
    damage = directory / "damaged-video.ts"
    discontinuity = directory / "timestamp-discontinuity.ts"
    run_capture(
        "generate delayed-audio MPEG-TS fixture",
        ["ffmpeg", "-hide_banner", "-nostdin", "-y", "-loglevel", "warning",
         "-f", "lavfi", "-i", f"testsrc2=size=640x360:rate=25:duration={duration}",
         "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={duration}",
         "-itsoffset", "1.5", "-f", "lavfi", "-i",
         f"sine=frequency=880:sample_rate=48000:duration={duration - 1.5}",
         "-map", "0:v:0", "-map", "1:a:0", "-map", "2:a:0",
         "-c:v", "libx264", "-preset", "veryfast", "-b:v", "1000k",
         "-g", "50", "-bf", "0", "-c:a", "aac", "-b:a", "96k",
         "-t", str(duration), "-f", "mpegts", str(source)],
        commands, timeout=90)
    source_probe, _ = run_capture(
        "probe delayed-audio MPEG-TS fixture",
        ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json",
         str(source)], commands, timeout=30)
    (directory / "fixture-probe.json").write_text(source_probe, encoding="utf-8")
    info = json.loads(source_probe)
    streams = info.get("streams", [])
    videos = [item for item in streams if item.get("codec_type") == "video"]
    audios = [item for item in streams if item.get("codec_type") == "audio"]
    if (len(videos) != 1 or len(audios) != 2
            or [item.get("id") for item in streams] != ["0x100", "0x101", "0x102"]
            or float(audios[1]["start_time"]) - float(audios[0]["start_time"]) < 1.4):
        raise BenchmarkError("delayed-audio fixture has an unexpected layout or timing")
    actual_duration = float(info["format"]["duration"])
    bitrate = source.stat().st_size * 8 / actual_duration
    psi_info = _delay_psi(
        source, psi, int(source.stat().st_size / 188 * 1.5 / actual_duration))
    damage_info = _damage_video(source, damage)
    jump = duration / 2
    filters = (
        f"[0:v]setpts=PTS+if(gte(T\\,{jump})\\,1/TB\\,0)[v];"
        f"[1:a]asetpts=PTS+if(gte(T\\,{jump})\\,1/TB\\,0)[a]")
    run_capture(
        "generate timestamp-discontinuity MPEG-TS fixture",
        ["ffmpeg", "-hide_banner", "-nostdin", "-y", "-loglevel", "warning",
         "-f", "lavfi", "-i", f"testsrc2=size=640x360:rate=25:duration={duration}",
         "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={duration}",
         "-filter_complex", filters, "-map", "[v]", "-map", "[a]",
         "-c:v", "libx264", "-preset", "veryfast", "-b:v", "1000k",
         "-g", "50", "-bf", "0", "-c:a", "aac", "-b:a", "96k",
         "-fps_mode:v", "passthrough", "-f", "mpegts", str(discontinuity)],
        commands, timeout=90)
    return {
        "delayed-audio": source, "delayed-psi-audio": psi,
        "damaged-video": damage, "timestamp-discontinuity": discontinuity,
    }, {
        "duration_seconds": actual_duration, "total_bitrate_bits_per_second": bitrate,
        "audio_start_delay_seconds": (
            float(audios[1]["start_time"]) - float(audios[0]["start_time"])),
        "psi_delay": psi_info, "damage": damage_info,
    }


def _stream_udp(payload, port, bitrate, stop, metrics, errors, packet_times=None,
                burst_packets=7):
    started = time.monotonic()
    sent = 0
    max_lateness = 0.0
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
            for offset in range(0, len(payload), burst_packets * 188):
                deadline = started + offset * 8 / bitrate
                if stop.wait(max(0, deadline - time.monotonic())):
                    break
                max_lateness = max(max_lateness, time.monotonic() - deadline)
                end = min(offset + burst_packets * 188, len(payload))
                for position in range(offset, end, 1316):
                    chunk = payload[position:min(position + 1316, end)]
                    now = time.monotonic_ns()
                    if "first_send_ns" not in metrics:
                        metrics["first_send_ns"] = now
                    sent += sender.sendto(chunk, ("127.0.0.1", port))
                    if packet_times is not None:
                        packet_times.extend([now] * (len(chunk) // 188))
    except OSError as exc:
        errors.append(str(exc))
    metrics.update({
        "bytes_sent": sent, "elapsed_seconds": time.monotonic() - started,
        "max_pacing_lateness_seconds": max_lateness,
    })


def _probe_mapping(stderr):
    mapped = re.findall(r"^\s*Stream #0:(\d+) -> #0:\d+ \(copy\)", stderr, re.M)
    return len(set(mapped))


def _run_probe_trial(fixture, bitrate, duration, variant, directory, commands):
    directory.mkdir(mode=0o700)
    port = reserve_port()
    url = (f"udp://127.0.0.1:{port}?pkt_size=1316&overrun_nonfatal=1"
           "&fifo_size=65536&timeout=1000000")
    command = [
        "ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "info",
        "-nostats", "-stats_period", "0.05", "-progress", "pipe:1",
        *MPEGTS_PROBES[variant], "-i", url,
        "-map", "0:i:256", "-map", "0:i:257", "-map", "0:i:258",
        "-c", "copy", "-f", "null", "-",
    ]
    log_path = directory / "ffmpeg.stderr.log"
    commands.append({"label": directory.name, "argv": command, "log": str(log_path)})
    payload = fixture.read_bytes()
    sender_stop = threading.Event()
    sender_metrics, sender_errors = {}, []
    thread = None
    process = None
    usage = None
    last_io = None
    drops = None
    progress = []
    started = time.monotonic()
    try:
        with log_path.open("wb") as log:
            process = subprocess.Popen(
                command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=log)
            if process.stdout is None:
                raise BenchmarkError("FFmpeg progress pipe was not created")
            ready_deadline = time.monotonic() + 5
            while time.monotonic() < ready_deadline:
                counters = udp_drop_counters((port,))
                if counters is not None and str(port) in counters:
                    drops = counters[str(port)]
                    break
                pid, status, usage = os.wait4(process.pid, os.WNOHANG)
                if pid:
                    process.returncode = os.waitstatus_to_exitcode(status)
                    raise BenchmarkError(f"{directory.name}: FFmpeg exited before binding")
                time.sleep(0.01)
            if drops is None:
                raise BenchmarkError(f"{directory.name}: FFmpeg UDP socket did not bind")
            thread = threading.Thread(
                target=_stream_udp,
                args=(payload, port, bitrate, sender_stop, sender_metrics, sender_errors))
            thread.start()
            deadline = time.monotonic() + duration + 15
            pending = b""
            eof = False
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                while not eof or process.returncode is None:
                    if time.monotonic() >= deadline:
                        raise BenchmarkError(f"{directory.name}: FFmpeg exceeded its deadline")
                    if sender_errors:
                        raise BenchmarkError(f"{directory.name}: {sender_errors[0]}")
                    if process.returncode is None:
                        last_io = _child_io(process.pid) or last_io
                        counters = udp_drop_counters((port,))
                        if counters is not None and str(port) in counters:
                            drops = max(drops, counters[str(port)])
                    for key, _ in selector.select(0.05):
                        chunk = os.read(key.fd, 65536)
                        if not chunk:
                            selector.unregister(key.fileobj)
                            eof = True
                            continue
                        now = time.monotonic() - started
                        lines = (pending + chunk).split(b"\n")
                        pending = lines.pop()
                        for line in lines:
                            if line.startswith(b"out_time_us="):
                                raw = line.split(b"=", 1)[1]
                                if raw.isdigit() and int(raw) > 0:
                                    progress.append({
                                        "elapsed_seconds": now,
                                        "output_time_microseconds": int(raw),
                                    })
                    if process.returncode is None:
                        pid, status, usage = os.wait4(process.pid, os.WNOHANG)
                        if pid:
                            process.returncode = os.waitstatus_to_exitcode(status)
        finished = time.monotonic()
    finally:
        sender_stop.set()
        if thread is not None:
            thread.join(2)
            if thread.is_alive():
                raise BenchmarkError(f"{directory.name}: sender did not stop")
        if process is not None:
            if process.returncode is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
            if process.stdout is not None:
                process.stdout.close()
    if sender_errors:
        raise BenchmarkError(f"{directory.name}: {sender_errors[0]}")
    if sender_metrics["max_pacing_lateness_seconds"] >= 0.5:
        raise BenchmarkError(
            f"{directory.name}: paced sender fell behind by 0.5s or more")
    if usage is None or last_io is None:
        raise BenchmarkError(f"{directory.name}: FFmpeg accounting is unavailable")
    if drops:
        raise BenchmarkError(f"{directory.name}: receiver dropped {drops} datagrams")
    stderr = log_path.read_text(encoding="utf-8", errors="replace")
    mapped = _probe_mapping(stderr)
    result = {
        "variant": variant, "exit_code": process.returncode,
        "mapped_stream_count": mapped,
        "all_selected_mapped": mapped == 3 and process.returncode == 0,
        "first_output_seconds": progress[0]["elapsed_seconds"] if progress else None,
        "first_to_last_output_seconds": (
            progress[-1]["elapsed_seconds"] - progress[0]["elapsed_seconds"]
            if progress else None),
        "progress_samples": progress,
        "wall_seconds": finished - started,
        "cpu_seconds": usage.ru_utime + usage.ru_stime,
        "peak_rss_bytes": usage.ru_maxrss * 1024,
        "io_before_exit": last_io,
        "receiver_drops": drops,
        "sender": sender_metrics,
        "source_bytes": len(payload),
        "stderr_log": str(log_path),
    }
    if variant == "default" and (
            process.returncode != 0 or mapped != 3 or not progress
            or sender_metrics["bytes_sent"] != len(payload)):
        raise BenchmarkError(f"{directory.name}: baseline did not retain all selected streams")
    return result


def _selection_with_audio(count):
    topology, selection = create_topology()
    audio = list(selection.audio[:count])
    if count == 2:
        audio.append(audio[0]._replace(pid=258, audio_ordinal=2))
    if count not in (0, 1, 2):
        raise BenchmarkError(f"unsupported synthetic audio count: {count}")
    audio = tuple(audio)
    topology = topology._replace(audio=audio, streams=(topology.video, *audio))
    return ts_topology.AudioSelection(topology, audio)


def _profile_file_command(command, directory, commands):
    log_path = directory / "ffmpeg.stderr.log"
    commands.append({"label": directory.name, "argv": command, "log": str(log_path)})
    started = time.monotonic()
    process = None
    usage = None
    last_io = None
    try:
        with log_path.open("wb") as log:
            process = subprocess.Popen(
                command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=log)
            deadline = started + 90
            while process.returncode is None:
                if time.monotonic() >= deadline:
                    raise BenchmarkError(f"{directory.name}: FFmpeg exceeded its deadline")
                last_io = _child_io(process.pid) or last_io
                pid, status, usage = os.wait4(process.pid, os.WNOHANG)
                if pid:
                    process.returncode = os.waitstatus_to_exitcode(status)
                else:
                    time.sleep(0.01)
    finally:
        if process is not None and process.returncode is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
    if usage is None or last_io is None:
        raise BenchmarkError(f"{directory.name}: FFmpeg accounting is unavailable")
    return {
        "exit_code": process.returncode,
        "wall_seconds": time.monotonic() - started,
        "cpu_seconds": usage.ru_utime + usage.ru_stime,
        "peak_rss_bytes": usage.ru_maxrss * 1024,
        "io_before_exit": last_io,
        "stderr_log": str(log_path),
    }


def _media_pts(path, directory, commands, label):
    output, _ = run_capture(
        f"{directory.name} {label} packet timestamps",
        ["ffprobe", "-v", "error", "-show_entries",
         "stream=index,codec_type,codec_name,start_time:packet=stream_index,pts_time",
         "-of", "json", str(path)], commands, timeout=30)
    (directory / f"{label}-probe.json").write_text(output, encoding="utf-8")
    data = json.loads(output)
    streams = data.get("streams", [])
    for stream in streams:
        stream["pts"] = [
            float(packet["pts_time"]) for packet in data.get("packets", [])
            if packet["stream_index"] == stream["index"] and "pts_time" in packet]
    return streams


def _pts_outcome(streams, audio_count, delayed_audio=False, min_video_span_seconds=0):
    video = [item for item in streams if item.get("codec_type") == "video"]
    audio = [item for item in streams if item.get("codec_type") == "audio"]
    if len(video) != 1 or len(audio) != audio_count:
        raise BenchmarkError(
            f"expected one video and {audio_count} audio streams, got "
            f"{len(video)} and {len(audio)}")
    if (len(video[0]["pts"]) < 2
            or video[0]["pts"][-1] - video[0]["pts"][0] < min_video_span_seconds):
        raise BenchmarkError("video output did not continue sufficiently after the fault")
    result = []
    for stream in video + audio:
        pts = stream["pts"]
        if len(pts) < 2 or any(right <= left for left, right in zip(pts, pts[1:])):
            raise BenchmarkError("missing or non-monotonic recovery output PTS")
        max_gap = max(right - left for left, right in zip(pts, pts[1:]))
        limit = 0.081 if stream["codec_type"] == "video" else 0.033
        if max_gap > limit:
            raise BenchmarkError(f"{stream['codec_type']} recovery PTS gap {max_gap:.3f}s")
        result.append({
            "type": stream["codec_type"], "packet_count": len(pts),
            "max_pts_gap_seconds": max_gap, "first_pts_seconds": pts[0],
            "last_pts_seconds": pts[-1],
        })
    if audio:
        offset = audio[0]["pts"][0] - video[0]["pts"][0]
        end_offset = audio[0]["pts"][-1] - video[0]["pts"][-1]
        if max(abs(offset), abs(end_offset)) > 0.1:
            raise BenchmarkError("first audio/video timestamps diverged during recovery")
    if delayed_audio:
        offset = audio[1]["pts"][0] - audio[0]["pts"][0]
        end_offset = audio[1]["pts"][-1] - video[0]["pts"][-1]
        if not 1.3 <= offset <= 1.7 or abs(end_offset) > 0.1:
            raise BenchmarkError(f"delayed audio start offset changed to {offset:.3f}s")
    return result


def _continuity_check(path, directory, commands, label):
    stdout, stderr = run_capture(
        f"{directory.name} {label} continuity",
        ["tsp", "-I", "file", str(path), "-P", "continuity", "--json-line=BENCH_",
         "-O", "drop"], commands, timeout=30)
    (directory / f"{label}-continuity.log").write_text(stdout + stderr, encoding="utf-8")
    return continuity_diagnostics(stdout + stderr)


def _decoded_frames(progress):
    frames = [int(line.split("=", 1)[1]) for line in progress.splitlines()
              if re.fullmatch(r"frame=\s*\d+", line)]
    if "progress=end" not in progress.splitlines() or not frames or frames[-1] < 20:
        raise BenchmarkError("post-fault decode produced fewer than 20 video frames")
    return frames[-1]


def _decode_after_fault(output, duration, directory, commands):
    progress, stderr = run_capture(
        f"{directory.name} post-fault decode",
        ["ffmpeg", "-hide_banner", "-nostdin", "-v", "error", "-xerror",
         "-i", str(output), "-ss", str(duration * 0.75),
         "-map", "0:v:0", "-map", "0:a?", "-t", "1",
         "-progress", "pipe:1", "-f", "null", "-"],
        commands, timeout=30)
    (directory / "post-fault-decode.log").write_text(
        progress + stderr, encoding="utf-8")
    return _decoded_frames(progress)


def _run_recovery_trial(fixture, scenario, group, variant, duration, directory, commands):
    directory.mkdir(mode=0o700)
    audio_count = {"video-only": 0, "timestamp-discontinuity": 1,
                   "damaged-video": 2}[scenario]
    selection = _selection_with_audio(audio_count)
    output = directory / "recovered.ts"
    command = build_ffmpeg_command(str(fixture), selection, 12345, {
        "id": "benchmark", "video_average_bitrate": 1_000_000,
        "video_gop_size": 50, "video_keyint_min": 50, "segment_duration": 4,
    })
    command.insert(1, "-y")
    if group == "probe":
        position = command.index("-i")
        command[position:position] = MPEGTS_PROBES[variant]
    else:
        position = command.index("-f")
        command[position:position] = MPEGTS_MUXES[variant]
    command[-1] = str(output)
    result = _profile_file_command(command, directory, commands)
    result.update({"scenario": scenario, "group": group, "variant": variant})
    valid = False
    validation_error = None
    if result["exit_code"] == 0 and output.exists() and output.stat().st_size:
        try:
            streams = _media_pts(output, directory, commands, "output")
            result["timestamps"] = _pts_outcome(
                streams, audio_count, delayed_audio=scenario == "damaged-video",
                min_video_span_seconds=duration * 0.9)
            continuity = _continuity_check(output, directory, commands, "output")
            if continuity["event_count"]:
                raise BenchmarkError("recovery output has TS continuity errors")
            result["continuity"] = continuity
            result["decoded_post_fault_video_frames"] = _decode_after_fault(
                output, duration, directory, commands)
            valid = True
        except BenchmarkError as exc:
            validation_error = str(exc)
    else:
        validation_error = f"FFmpeg exited {result['exit_code']} or produced no output"
    result["valid_output"] = valid
    result["validation_error"] = validation_error
    if variant == "default" and not valid:
        raise BenchmarkError(f"{directory.name}: baseline recovery failed: {validation_error}")
    return result


def _metric_summary(values):
    available = [value for value in values if value is not None]
    return {
        "median": percentile(available, 0.5),
        "p95": percentile(available, 0.95),
    }


def _run_mpegts_case(args, run_dir, commands):
    fixtures, fixture_info = _mpegts_fixtures(args.duration_seconds, run_dir, commands)
    fixture_info["continuity"] = {
        name: _continuity_check(path, run_dir, commands, name)
        for name, path in fixtures.items()}
    if any(value["event_count"] for value in fixture_info["continuity"].values()):
        raise BenchmarkError("synthetic MPEG-TS fixture has unexpected continuity errors")
    input_streams = _media_pts(
        fixtures["timestamp-discontinuity"], run_dir, commands, "discontinuity-input")
    video = next(item for item in input_streams if item["codec_type"] == "video")
    input_gap = max(right - left for left, right in zip(video["pts"], video["pts"][1:]))
    if input_gap < 0.9:
        raise BenchmarkError("synthetic timestamp-discontinuity fixture has no video PTS jump")
    fixture_info["discontinuity_max_video_pts_gap_seconds"] = input_gap
    video_only = run_dir / "video-only.ts"
    run_capture(
        "generate video-only fixture",
        ["ffmpeg", "-hide_banner", "-nostdin", "-y", "-loglevel", "error",
         "-i", str(fixtures["delayed-audio"]), "-map", "0:v:0", "-c", "copy",
         "-f", "mpegts", str(video_only)], commands, timeout=30)
    results = {"probe": [], "mux": [], "recovery": []}
    for fixture_name in ("delayed-audio", "delayed-psi-audio"):
        for variant in MPEGTS_PROBES:
            for number in range(args.trials + 1):
                kind = "warmup" if number == 0 else f"trial-{number}"
                print(f"Running probe {fixture_name} {variant} {kind}", flush=True)
                directory = run_dir / f"probe-{fixture_name}-{variant}-{kind}"
                result = _run_probe_trial(
                    fixtures[fixture_name], fixture_info["total_bitrate_bits_per_second"],
                    args.duration_seconds, variant, directory, commands)
                result.update({"kind": kind, "fixture": fixture_name})
                results["probe"].append(result)
                write_json(directory / "result.json", result)
                write_json(run_dir / "commands.json", commands)
    for variant, options in MPEGTS_MUXES.items():
        for number in range(args.trials + 1):
            kind = "warmup" if number == 0 else f"trial-{number}"
            print(f"Running mux {variant} {kind}", flush=True)
            directory = run_dir / f"mux-{variant}-{kind}"
            result = _run_encoder_trial(
                "baseline", args.duration_seconds, directory, commands, quality=False,
                mux_options=options, sample_io=True)
            result.update({"kind": kind, "mux_variant": variant})
            result["continuity"] = _continuity_check(
                directory / "encoded.ts", directory, commands, "output")
            if result["continuity"]["event_count"]:
                raise BenchmarkError(f"{directory.name}: output has TS continuity errors")
            results["mux"].append(result)
            write_json(directory / "result.json", result)
            write_json(run_dir / "commands.json", commands)
    for group, variants in (("probe", MPEGTS_PROBES), ("mux", MPEGTS_MUXES)):
        for variant in variants:
            for scenario in ("video-only", "timestamp-discontinuity", "damaged-video"):
                repetitions = 1 if scenario == "video-only" else args.trials
                fixture = video_only if scenario == "video-only" else fixtures[scenario]
                for number in range(1, repetitions + 1):
                    print(f"Running {group} {variant} {scenario} {number}", flush=True)
                    directory = run_dir / f"recovery-{group}-{variant}-{scenario}-{number}"
                    result = _run_recovery_trial(
                        fixture, scenario, group, variant, args.duration_seconds,
                        directory, commands)
                    results["recovery"].append(result)
                    write_json(directory / "result.json", result)
                    write_json(run_dir / "commands.json", commands)
    summary = {"probe": {}, "mux": {}, "recovery": {}}
    for fixture_name in ("delayed-audio", "delayed-psi-audio"):
        for variant in MPEGTS_PROBES:
            trials = [item for item in results["probe"] if item["fixture"] == fixture_name
                      and item["variant"] == variant and item["kind"] != "warmup"]
            summary["probe"][f"{fixture_name}/{variant}"] = {
                "first_output_seconds": _metric_summary(
                    [item["first_output_seconds"] for item in trials]),
                "output_phase_seconds": _metric_summary(
                    [item["first_to_last_output_seconds"] for item in trials]),
                "cpu_seconds": _metric_summary([item["cpu_seconds"] for item in trials]),
                "peak_rss_bytes": _metric_summary([item["peak_rss_bytes"] for item in trials]),
                "rchar_bytes": _metric_summary(
                    [item["io_before_exit"]["rchar"] for item in trials]),
                "exit_codes": [item["exit_code"] for item in trials],
                "mapped_stream_counts": [item["mapped_stream_count"] for item in trials],
            }
    for variant in MPEGTS_MUXES:
        trials = [item for item in results["mux"]
                  if item["mux_variant"] == variant and item["kind"] != "warmup"]
        pooled = [sample for item in trials for sample in item["latency_samples_ms"]]
        summary["mux"][variant] = {
            "input_to_output_ms": _metric_summary(pooled),
            "startup_seconds": _metric_summary(
                [item["startup_to_first_video_pes_seconds"] for item in trials]),
            "delivery_span_seconds": _metric_summary(
                [item["video_pes_delivery_span_seconds"] for item in trials]),
            "cpu_seconds": _metric_summary([item["cpu_seconds"] for item in trials]),
            "peak_rss_bytes": _metric_summary([item["peak_rss_bytes"] for item in trials]),
            "wchar_bytes": _metric_summary(
                [item["io_before_exit"]["wchar"] for item in trials]),
            "ts_bitrate_bits_per_second": _metric_summary(
                [item["encoded_stream"]["total_ts_bitrate_bits_per_second"]
                 for item in trials]),
        }
    for item in results["recovery"]:
        key = f"{item['group']}/{item['variant']}/{item['scenario']}"
        summary["recovery"].setdefault(key, []).append(item)
    for key, trials in summary["recovery"].items():
        summary["recovery"][key] = {
            "valid_outputs": sum(item["valid_output"] for item in trials),
            "trials": len(trials),
            "wall_seconds": _metric_summary([item["wall_seconds"] for item in trials]),
            "cpu_seconds": _metric_summary([item["cpu_seconds"] for item in trials]),
            "rchar_bytes": _metric_summary(
                [item["io_before_exit"]["rchar"] for item in trials]),
        }
    return {
        "case": "mpegts", "trials_per_variant": args.trials,
        "warmups_per_probe_and_mux_variant": 1,
        "fixture": fixture_info, "results": results, "summary": summary,
        "limits": [
            "Probe startup uses live paced UDP and FFmpeg progress; timeout marks synthetic end of input.",
            "Mux latency includes the unchanged encoder and local UDP; it is not mux-only or player latency.",
            "Recovery trials read local files offline; bounded completion and timestamps do not certify visual recovery.",
            "Only synthetic H.264/AAC layouts are covered; production source and capacity are not represented.",
        ],
    }


def _relay_candidate_worker(*args, burst, instrument=False):
    module = ts_topology._load_tsduck()
    processor_class = module.TSProcessor

    class BurstProcessor(processor_class):
        def start(self):
            if burst is not None:
                output = list(self.output)
                if len(output) != 2 or output[0] != "ip":
                    raise BenchmarkError("unexpected unicast processor output configuration")
                self.output = ["ip", "--packet-burst", str(burst), output[1]]
            if instrument:
                self.plugins = [
                    *self.plugins, ["continuity", "--json-line=UDP_BENCH_"],
                    ["count", "--tag", "UDP_BENCH"],
                ]
            return super().start()

    with patch.object(module, "TSProcessor", BurstProcessor):
        ts_topology._unicast_monitor_worker(*args)


def _relay_input_owner(port, pid):
    inodes = set()
    for line in Path("/proc/net/udp").read_text(encoding="ascii").splitlines()[1:]:
        fields = line.split()
        if len(fields) >= 10 and int(fields[1].rsplit(":", 1)[1], 16) == port:
            inodes.add(fields[9])
    if not inodes:
        return False
    if len(inodes) != 1:
        raise BenchmarkError(f"unicast input port {port} has {len(inodes)} sockets")
    try:
        links = [os.readlink(path) for path in Path(f"/proc/{pid}/fd").iterdir()
                 if path.is_symlink()]
    except FileNotFoundError:
        return False
    return f"socket:[{next(iter(inodes))}]" in links


def _relay_usage(pid):
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="ascii")
        status = Path(f"/proc/{pid}/status").read_text(encoding="ascii")
    except FileNotFoundError:
        return None
    fields = stat[stat.rindex(")") + 2:].split()
    rss = re.search(r"^VmHWM:\s+(\d+)\s+kB$", status, re.M)
    if rss is None:
        raise BenchmarkError(f"relay worker {pid} has no RSS accounting")
    ticks = os.sysconf("SC_CLK_TCK")
    return {
        "cpu_seconds": (int(fields[11]) + int(fields[12])) / ticks,
        "peak_rss_bytes": int(rss.group(1)) * 1024,
    }


def _open_relay(port, output_port, variant, log, commands, instrument=False):
    started = time.monotonic_ns()
    worker = (ts_topology._unicast_monitor_worker
              if variant == "default" and not instrument
              else functools.partial(
                  _relay_candidate_worker,
                  burst=None if variant == "default" else 16, instrument=instrument))
    with patch.object(ts_topology, "_unicast_monitor_worker", worker):
        monitor = ts_topology.UnicastTopologyMonitor(
            "ip", [str(port), "--no-reuse-port"], out_fp=log,
            forward_port=output_port)
    spawned = time.monotonic_ns()
    pid = monitor._process.pid
    pidfd = os.pidfd_open(pid)
    commands.append({
        "label": f"spawn unicast relay {variant}", "api": "UnicastTopologyMonitor",
        "input_args": [str(port), "--no-reuse-port"], "forward_port": output_port,
        "output_packet_burst": "native-default" if variant == "default" else 16,
        "continuity_and_count_instrumented": instrument,
        "pid": pid, "log": log.name,
    })
    try:
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            if _relay_input_owner(port, pid):
                return monitor, pid, pidfd, {
                    "spawn_call_seconds": (spawned - started) / 1e9,
                    "input_ready_seconds": (time.monotonic_ns() - started) / 1e9,
                }
            if not monitor._process.is_alive():
                raise BenchmarkError(f"relay worker {pid} exited before binding")
            time.sleep(0.01)
        raise BenchmarkError(f"relay worker {pid} did not bind input port {port}")
    except BaseException:
        try:
            monitor.close()
        finally:
            os.close(pidfd)
        raise


def _close_relay(monitor, pid, pidfd):
    started = time.monotonic()
    try:
        monitor.close()
        if not select.select([pidfd], [], [], 0)[0] or Path(f"/proc/{pid}").exists():
            raise BenchmarkError(f"relay worker {pid} was not reaped")
        return time.monotonic() - started
    finally:
        os.close(pidfd)


def _collect_relay(receiver, capture, stop, arrivals, stats, errors):
    try:
        with capture.open("wb") as target:
            while not stop.is_set():
                try:
                    payload, _ = receiver.recvfrom(65536)
                except socket.timeout:
                    continue
                if not payload or len(payload) % 188:
                    raise BenchmarkError("relay output datagram is not TS-packet aligned")
                now = time.monotonic_ns()
                target.write(payload)
                arrivals.extend([now] * (len(payload) // 188))
                stats["bytes"] += len(payload)
                size = str(len(payload) // 188)
                stats["datagram_packet_counts"][size] = (
                    stats["datagram_packet_counts"].get(size, 0) + 1)
    except (OSError, BenchmarkError) as exc:
        errors.append(str(exc))


def _packet_subsequence(source, received):
    if len(source) % 188 or len(received) % 188:
        raise BenchmarkError("relay packet-order check requires aligned streams")
    index = 0
    for position in range(0, len(received), 188):
        packet = received[position:position + 188]
        while index < len(source) and source[index:index + 188] != packet:
            index += 188
        if index >= len(source):
            return False
        index += 188
    return True


def _relay_event(event, events, generation, started):
    if event is None:
        return
    item = {
        "generation": generation, "seconds": time.monotonic() - started,
        "video_pid": event.topology.video.pid if event.topology else None,
        "error": str(event.error) if event.error else None,
    }
    events.append(item)
    if event.error is not None:
        raise BenchmarkError(f"unexpected live unicast monitor event: {event.error}")


def _run_relay_trial(fixture, duration, variant, directory, commands, crash=False):
    directory.mkdir(mode=0o700)
    payload = fixture.read_bytes()
    if not payload or len(payload) % 188:
        raise BenchmarkError("relay source is not TS-packet aligned")
    input_port, output_port = reserve_port(), reserve_port()
    while input_port == output_port:
        output_port = reserve_port()
    receiver = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    receiver.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 * 1024 * 1024)
    receiver.bind(("127.0.0.1", output_port))
    receiver.settimeout(0.1)
    sender_stop, receiver_stop = threading.Event(), threading.Event()
    sender_info, sender_errors, send_times = {}, [], []
    receiver_info = {"bytes": 0, "datagram_packet_counts": {}}
    receiver_errors, arrivals = [], []
    capture = directory / "forwarded.ts"
    collector = threading.Thread(
        target=_collect_relay,
        args=(receiver, capture, receiver_stop, arrivals, receiver_info, receiver_errors))
    collector.start()
    sender = None
    monitor = None
    pidfd = None
    events, worker_samples, readiness, shutdowns = [], [], [], []
    input_drops = output_drops = 0
    fault_ns = restarted_ns = None
    detection_seconds = None
    generation = 1
    started = time.monotonic()
    try:
        with (directory / "relay.log").open("a", encoding="utf-8") as log:
            monitor, pid, pidfd, ready = _open_relay(
                input_port, output_port, variant, log, commands)
            readiness.append(ready)
            sender = threading.Thread(
                target=_stream_udp,
                args=(payload, input_port, 10_000_000, sender_stop, sender_info,
                      sender_errors, send_times))
            sender.start()
            deadline = time.monotonic() + duration + 15
            while sender.is_alive():
                if time.monotonic() >= deadline:
                    raise BenchmarkError(f"{directory.name}: sender exceeded its deadline")
                if sender_errors or receiver_errors:
                    raise BenchmarkError(
                        f"{directory.name}: {(sender_errors + receiver_errors)[0]}")
                _relay_event(monitor.poll(), events, generation, started)
                sample = _relay_usage(pid)
                if sample is not None:
                    if len(worker_samples) < generation:
                        worker_samples.append(sample)
                    else:
                        worker_samples[generation - 1] = sample
                counters = udp_drop_counters((input_port, output_port))
                if counters is not None:
                    input_drops = max(input_drops, counters.get(str(input_port), 0))
                    output_drops = max(output_drops, counters.get(str(output_port), 0))
                if crash and fault_ns is None and (
                        time.monotonic() - started >= duration * 0.35
                        and any(item["generation"] == 1 for item in events)):
                    fault_ns = time.monotonic_ns()
                    signal.pidfd_send_signal(pidfd, signal.SIGKILL)
                    deadline_fault = time.monotonic() + 5
                    while time.monotonic() < deadline_fault:
                        event = monitor.poll()
                        if event is not None and event.error is not None:
                            detection_seconds = (time.monotonic_ns() - fault_ns) / 1e9
                            break
                        time.sleep(0.01)
                    if detection_seconds is None:
                        raise BenchmarkError("killed relay was not reported unavailable")
                    shutdowns.append(_close_relay(monitor, pid, pidfd))
                    monitor = None
                    pidfd = None
                    generation = 2
                    monitor, pid, pidfd, ready = _open_relay(
                        input_port, output_port, variant, log, commands)
                    readiness.append(ready)
                    restarted_ns = time.monotonic_ns()
                time.sleep(0.02)
            sender.join()
            settle_deadline = time.monotonic() + 2
            while time.monotonic() < settle_deadline:
                _relay_event(monitor.poll(), events, generation, started)
                sample = _relay_usage(pid)
                if sample is not None:
                    if len(worker_samples) < generation:
                        worker_samples.append(sample)
                    else:
                        worker_samples[generation - 1] = sample
                if not crash and receiver_info["bytes"] >= len(payload):
                    break
                if crash and time.monotonic() >= settle_deadline - 1.5:
                    break
                time.sleep(0.02)
            counters = udp_drop_counters((input_port, output_port))
            if counters is None or any(str(port) not in counters
                                       for port in (input_port, output_port)):
                raise BenchmarkError("relay socket drop counters are unavailable")
            input_drops = max(input_drops, counters[str(input_port)])
            output_drops = max(output_drops, counters[str(output_port)])
            shutdowns.append(_close_relay(monitor, pid, pidfd))
            monitor = None
            pidfd = None
    finally:
        sender_stop.set()
        if sender is not None:
            sender.join(2)
            if sender.is_alive():
                raise BenchmarkError(f"{directory.name}: sender did not stop")
        if monitor is not None:
            _close_relay(monitor, pid, pidfd)
        receiver_stop.set()
        collector.join(2)
        receiver.close()
        if collector.is_alive():
            raise BenchmarkError(f"{directory.name}: receiver did not stop")
    if sender_errors or receiver_errors:
        raise BenchmarkError(f"{directory.name}: {(sender_errors + receiver_errors)[0]}")
    if sender_info["bytes_sent"] != len(payload):
        raise BenchmarkError(f"{directory.name}: source did not send the complete fixture")
    if sender_info["max_pacing_lateness_seconds"] >= 0.5:
        raise BenchmarkError(f"{directory.name}: source pacing fell behind")
    if input_drops or output_drops:
        raise BenchmarkError(f"{directory.name}: relay socket drops were observed")
    output = capture.read_bytes()
    if (not crash and output != payload) or (crash and not _packet_subsequence(payload, output)):
        raise BenchmarkError(f"{directory.name}: relay changed packet order or contents")
    if not any(item["generation"] == 1 and item["video_pid"] == 256 for item in events):
        raise BenchmarkError(f"{directory.name}: initial topology was not discovered")
    continuity = _continuity_check(capture, directory, commands, "forwarded")
    if not crash and continuity["event_count"]:
        raise BenchmarkError(f"{directory.name}: healthy relay has continuity errors")
    result = {
        "variant": variant, "crash_injected": crash, "readiness": readiness,
        "topology_events": events, "worker_samples": worker_samples,
        "worker_cpu_seconds": sum(item["cpu_seconds"] for item in worker_samples),
        "worker_peak_rss_bytes": max(item["peak_rss_bytes"] for item in worker_samples),
        "shutdown_seconds": shutdowns, "sender": sender_info,
        "receiver": receiver_info, "input_socket_drops": input_drops,
        "output_socket_drops": output_drops, "continuity": continuity,
        "sent_packets": len(payload) // 188, "received_packets": len(output) // 188,
        "missing_packets": (len(payload) - len(output)) // 188,
    }
    if crash:
        resumed = [event for event in events
                   if event["generation"] == 2 and event["video_pid"] == 256]
        after = [value for value in arrivals if restarted_ns is not None
                 and value >= restarted_ns]
        if fault_ns is None or not resumed or not after:
            raise BenchmarkError(f"{directory.name}: relay did not recover after the crash")
        result.update({
            "failure_detection_seconds": detection_seconds,
            "failure_to_new_input_ready_seconds": (restarted_ns - fault_ns) / 1e9,
            "failure_to_first_post_restart_datagram_seconds": (after[0] - fault_ns) / 1e9,
            "failure_to_new_topology_seconds": (
                started + resumed[0]["seconds"] - fault_ns / 1e9),
        })
    else:
        if len(send_times) != len(arrivals):
            raise BenchmarkError(f"{directory.name}: missing per-packet timing evidence")
        latency = [(received - sent) / 1e6 for sent, received in zip(send_times, arrivals)]
        if not latency or min(latency) < 0:
            raise BenchmarkError(f"{directory.name}: invalid packet timing")
        result.update({
            "latency_samples_ms": latency,
            "first_packet_latency_ms": latency[0],
            "first_topology_after_send_seconds": (
                started + next(item["seconds"] for item in events
                               if item["generation"] == 1 and item["video_pid"] == 256)
                - sender_info["first_send_ns"] / 1e9),
            "forwarding_latency_ms_median": percentile(latency, 0.5),
            "forwarding_latency_ms_p95": percentile(latency, 0.95),
        })
    return result


def _published_relay_tracks(directory):
    for track in ("video", "audio-1"):
        playlist = directory / f"synthetic_{track}.m3u8"
        try:
            lines = playlist.read_text(encoding="utf-8").splitlines()
        except FileNotFoundError:
            return False
        segments = [line.strip() for line in lines if line and not line.startswith("#")]
        if not segments or not all((directory / name).is_file() for name in segments):
            return False
    return True


def _run_relay_consumer(fixture, duration, variant, directory, commands):
    directory.mkdir(mode=0o700)
    media = directory / "media"
    media.mkdir()
    payload = fixture.read_bytes()
    input_port, output_port = reserve_port(), reserve_port()
    while input_port == output_port:
        output_port = reserve_port()
    topology, _ = create_topology()
    command = build_shaka_command({
        "id": "synthetic", "transcode_mode": "passthrough", "segment_duration": 4,
        "live_window_size": 15, "preserved_segments_outside_live_window": 10,
    }, topology, output_port, str(media), source_url=f"udp://127.0.0.1:{output_port}")
    consumer = make_child("shaka", command, directory, commands)
    monitor = None
    pidfd = None
    sender_stop = threading.Event()
    sender = None
    sender_info, sender_errors = {}, []
    events = []
    worker_sample = None
    drops = {str(input_port): 0, str(output_port): 0}
    published_ns = None
    started = time.monotonic()
    try:
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            consumer.sample()
            if consumer.finished is not None:
                raise BenchmarkError(f"{directory.name}: Shaka exited before binding")
            counters = udp_drop_counters((output_port,))
            if counters is not None and str(output_port) in counters:
                break
            time.sleep(0.01)
        else:
            raise BenchmarkError(f"{directory.name}: Shaka did not bind its input port")
        with (directory / "relay.log").open("a", encoding="utf-8") as log:
            monitor, pid, pidfd, ready = _open_relay(
                input_port, output_port, variant, log, commands)
            sender = threading.Thread(
                target=_stream_udp,
                args=(payload, input_port, 10_000_000, sender_stop, sender_info,
                      sender_errors))
            sender.start()
            deadline = time.monotonic() + duration + 15
            while sender.is_alive():
                if time.monotonic() >= deadline:
                    raise BenchmarkError(f"{directory.name}: source exceeded its deadline")
                if sender_errors:
                    raise BenchmarkError(f"{directory.name}: {sender_errors[0]}")
                consumer.sample()
                if consumer.finished is not None:
                    raise BenchmarkError(f"{directory.name}: Shaka exited during input")
                _relay_event(monitor.poll(), events, 1, started)
                worker_sample = _relay_usage(pid) or worker_sample
                counters = udp_drop_counters((input_port, output_port))
                if counters is not None:
                    for port, value in counters.items():
                        drops[port] = max(drops[port], value)
                if published_ns is None and _published_relay_tracks(media):
                    published_ns = time.monotonic_ns()
                time.sleep(0.02)
            sender.join()
            deadline = time.monotonic() + 1
            while time.monotonic() < deadline:
                consumer.sample()
                _relay_event(monitor.poll(), events, 1, started)
                if published_ns is None and _published_relay_tracks(media):
                    published_ns = time.monotonic_ns()
                time.sleep(0.02)
            counters = udp_drop_counters((input_port, output_port))
            if counters is None or any(str(port) not in counters
                                       for port in (input_port, output_port)):
                raise BenchmarkError("consumer socket drop counters are unavailable")
            for port, value in counters.items():
                drops[port] = max(drops[port], value)
            shutdown = _close_relay(monitor, pid, pidfd)
            monitor = None
            pidfd = None
    finally:
        sender_stop.set()
        if sender is not None:
            sender.join(2)
            if sender.is_alive():
                raise BenchmarkError(f"{directory.name}: sender did not stop")
        if monitor is not None:
            _close_relay(monitor, pid, pidfd)
        stop_children([consumer], commands, consumer.sample)
    if sender_errors:
        raise BenchmarkError(f"{directory.name}: {sender_errors[0]}")
    if (sender_info["bytes_sent"] != len(payload)
            or sender_info["max_pacing_lateness_seconds"] >= 0.5):
        raise BenchmarkError(f"{directory.name}: source pacing or byte count failed")
    if any(drops.values()):
        raise BenchmarkError(f"{directory.name}: relay or consumer socket dropped packets")
    if published_ns is None or worker_sample is None:
        raise BenchmarkError(f"{directory.name}: Shaka did not publish both tracks")
    if not any(item["video_pid"] == 256 for item in events):
        raise BenchmarkError(f"{directory.name}: consumer relay did not discover topology")
    correctness = validate_integrated_output(
        media, media / "synthetic_video.m3u8", commands, directory.name)
    return {
        "variant": variant, "readiness": ready, "sender": sender_info,
        "topology_events": events, "worker_sample": worker_sample,
        "worker_shutdown_seconds": shutdown,
        "consumer": consumer.result(), "socket_drops": drops,
        "source_to_both_tracks_seconds": (
            published_ns - sender_info["first_send_ns"]) / 1e9,
        "consumer_launch_to_both_tracks_seconds": published_ns / 1e9 - consumer.started,
        "correctness": correctness,
    }


def _run_relay_case(args, run_dir, commands):
    fixture = run_dir / "relay-source.ts"
    run_capture("generate relay fixture", source_command(fixture, args.duration_seconds),
                commands, timeout=120)
    fixture_continuity = _continuity_check(fixture, run_dir, commands, "source")
    if fixture_continuity["event_count"]:
        raise BenchmarkError("relay source fixture has continuity errors")
    results = {"forwarding": [], "crash": [], "consumer": []}
    for variant in ("default", "burst16"):
        for number in range(args.trials + 1):
            kind = "warmup" if number == 0 else f"trial-{number}"
            print(f"Running relay {variant} forwarding {kind}", flush=True)
            directory = run_dir / f"forwarding-{variant}-{kind}"
            result = _run_relay_trial(
                fixture, args.duration_seconds, variant, directory, commands)
            result["kind"] = kind
            results["forwarding"].append(result)
            write_json(directory / "result.json", result)
            write_json(run_dir / "commands.json", commands)
        for scenario in ("crash", "consumer"):
            for number in range(1, args.trials + 1):
                print(f"Running relay {variant} {scenario} {number}", flush=True)
                directory = run_dir / f"{scenario}-{variant}-{number}"
                if scenario == "crash":
                    result = _run_relay_trial(
                        fixture, args.duration_seconds, variant, directory, commands,
                        crash=True)
                else:
                    result = _run_relay_consumer(
                        fixture, args.duration_seconds, variant, directory, commands)
                results[scenario].append(result)
                write_json(directory / "result.json", result)
                write_json(run_dir / "commands.json", commands)
    summary = {}
    for variant in ("default", "burst16"):
        normal = [item for item in results["forwarding"]
                  if item["variant"] == variant and item["kind"] != "warmup"]
        faults = [item for item in results["crash"] if item["variant"] == variant]
        consumers = [item for item in results["consumer"] if item["variant"] == variant]
        summary[variant] = {
            "spawn_seconds": _metric_summary(
                [item["readiness"][0]["spawn_call_seconds"] for item in normal]),
            "input_ready_seconds": _metric_summary(
                [item["readiness"][0]["input_ready_seconds"] for item in normal]),
            "first_packet_latency_ms": _metric_summary(
                [item["first_packet_latency_ms"] for item in normal]),
            "topology_after_first_send_seconds": _metric_summary(
                [item["first_topology_after_send_seconds"] for item in normal]),
            "forwarding_latency_ms": _metric_summary(
                [sample for item in normal for sample in item["latency_samples_ms"]]),
            "worker_cpu_seconds": _metric_summary(
                [item["worker_cpu_seconds"] for item in normal]),
            "worker_peak_rss_bytes": _metric_summary(
                [item["worker_peak_rss_bytes"] for item in normal]),
            "crash_to_first_forwarded_seconds": _metric_summary(
                [item["failure_to_first_post_restart_datagram_seconds"] for item in faults]),
            "crash_to_topology_seconds": _metric_summary(
                [item["failure_to_new_topology_seconds"] for item in faults]),
            "crash_missing_packets": _metric_summary(
                [item["missing_packets"] for item in faults]),
            "consumer_startup_seconds": _metric_summary(
                [item["source_to_both_tracks_seconds"] for item in consumers]),
        }
    return {
        "case": "relay", "trials_per_variant": args.trials,
        "warmups_per_variant": 1, "fixture_bytes": fixture.stat().st_size,
        "source_bitrate_bits_per_second": 10_000_000,
        "source_packet_burst": 7, "fixture_continuity": fixture_continuity,
        "results": results, "summary": summary,
        "limits": [
            "Forwarding timing is measured per ordered TS packet over local UDP, not playback.",
            "Worker CPU/RSS are sampled before shutdown and omit sender/collector overhead.",
            "The crash intentionally loses packets while the input port is unavailable.",
            "Shaka consumer trials do not invoke manager lifecycle or a player.",
        ],
    }


def _transport_counts(payload):
    if not payload or len(payload) % 188:
        raise BenchmarkError("transport composition requires aligned TS packets")
    counts = {}
    for offset in range(0, len(payload), 188):
        packet = payload[offset:offset + 188]
        if packet[0] != 0x47:
            raise BenchmarkError("transport composition contains an invalid sync byte")
        key = str(_packet_pid(packet))
        counts[key] = counts.get(key, 0) + 1
    return counts


def _udp_socket_stats(ports, receiver_inodes=None):
    wanted = {int(port) for port in ports}
    stats = {}
    for line in Path("/proc/net/udp").read_text(encoding="ascii").splitlines()[1:]:
        fields = line.split()
        if len(fields) < 13:
            raise BenchmarkError("unexpected /proc/net/udp format")
        port = int(fields[1].rsplit(":", 1)[1], 16)
        if port in wanted:
            key = str(port)
            inode = int(fields[9])
            if receiver_inodes is not None and receiver_inodes.get(key) != inode:
                continue
            if key in stats:
                raise BenchmarkError(f"multiple receiver sockets found on UDP port {port}")
            stats[key] = {
                "inode": inode,
                "receive_queue_bytes": int(fields[4].split(":")[1], 16),
                "drops": int(fields[12]),
            }
    return stats


def _udp_socket_buffer(port, commands):
    output, _ = run_capture(
        f"UDP receive buffer for port {port}",
        ["ss", "-u", "-a", "-m", "-n", f"sport = :{port}"], commands)
    values = re.findall(r"\bskmem:\(r\d+,rb(\d+),", output)
    if len(values) != 1:
        raise BenchmarkError(f"cannot determine effective UDP receive buffer for port {port}")
    return int(values[0])


def _relay_count_log(text):
    counts = {}
    for match in re.finditer(
            r"UDP_BENCH:\s+PID\s+(\d+)\s+\(0x[0-9A-Fa-f]+\):\s+([\d,]+)\s+packets",
            text):
        pid, count = match.groups()
        if pid in counts:
            raise BenchmarkError(f"duplicate relay packet count for PID {pid}")
        counts[pid] = int(count.replace(",", ""))
    if not counts:
        raise BenchmarkError("relay packet-count instrumentation produced no counts")
    return counts


def _video_event_times(payload, packet_times):
    if len(payload) != len(packet_times) * 188:
        raise BenchmarkError("video timing lacks per-packet observations")
    events = {}
    for index, timestamp in enumerate(packet_times):
        packet = payload[index * 188:(index + 1) * 188]
        for pts in _video_pes_pts(packet):
            if pts in events:
                raise BenchmarkError("duplicate video PTS in transport timing")
            events[pts] = timestamp
    return events


def _run_udp_trial(fixture, duration, path, burst, fifo, directory, commands):
    directory.mkdir(mode=0o700)
    payload = fixture.read_bytes()
    fixture_counts = _transport_counts(payload)
    input_port, ffmpeg_port, output_port = (reserve_port(), reserve_port(), reserve_port())
    while len({input_port, ffmpeg_port, output_port}) != 3:
        input_port, ffmpeg_port, output_port = (reserve_port(), reserve_port(), reserve_port())
    receiver = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    receiver.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 * 1024 * 1024)
    receiver.bind(("127.0.0.1", output_port))
    receiver.settimeout(0.1)
    topology_selection = _selection_with_audio(2)
    selection = ts_topology.AudioSelection(
        topology_selection.topology, (topology_selection.audio[0],))
    source_url = f"udp://127.0.0.1:{ffmpeg_port}?timeout=2000000"
    if fifo is not None:
        source_url += f"&fifo_size={fifo}"
    built = build_ffmpeg_command(source_url, selection, output_port, {
        "id": "benchmark", "video_average_bitrate": 8_500_000,
    })
    input_url = built[built.index("-i") + 1]
    command = [
        "ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "info",
        "-i", input_url, "-map", "0:i:256", "-map", "0:i:257", "-c", "copy",
        "-f", "mpegts", f"udp://127.0.0.1:{output_port}?pkt_size=1316",
    ]
    stop, receiver_stop = threading.Event(), threading.Event()
    sender_info, sender_errors, send_times = {}, [], []
    receiver_info = {"bytes": 0, "datagram_packet_counts": {}}
    receiver_errors, arrivals = [], []
    capture = directory / "ffmpeg-output.ts"
    collector = threading.Thread(
        target=_collect_relay,
        args=(receiver, capture, receiver_stop, arrivals, receiver_info, receiver_errors))
    collector_started = False
    consumer = None
    monitor = None
    pidfd = None
    sender = None
    events = []
    worker_sample = None
    queue_peaks, drops = {}, {}
    socket_buffers = {}
    receiver_inodes = {str(output_port): os.fstat(receiver.fileno()).st_ino}
    started = time.monotonic()
    monitored_ports = [ffmpeg_port, output_port]
    if path == "relay":
        monitored_ports.append(input_port)

    def sample():
        nonlocal worker_sample
        consumer.sample()
        if monitor is not None:
            _relay_event(monitor.poll(), events, 1, started)
            worker_sample = _relay_usage(pid) or worker_sample
        for port, values in _udp_socket_stats(monitored_ports, receiver_inodes).items():
            queue_peaks[port] = max(queue_peaks.get(port, 0), values["receive_queue_bytes"])
            drops[port] = max(drops.get(port, 0), values["drops"])

    try:
        consumer = make_child("ffmpeg", command, directory, commands)
        collector.start()
        collector_started = True
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            consumer.sample()
            if consumer.finished is not None:
                raise BenchmarkError(f"{directory.name}: FFmpeg exited before input")
            stats = _udp_socket_stats((ffmpeg_port,))
            if str(ffmpeg_port) in stats:
                receiver_inodes[str(ffmpeg_port)] = stats[str(ffmpeg_port)]["inode"]
                break
            time.sleep(0.01)
        else:
            raise BenchmarkError(f"{directory.name}: FFmpeg did not bind its input port")
        with (directory / "relay.log").open("a", encoding="utf-8") as log:
            if path == "relay":
                monitor, pid, pidfd, _ = _open_relay(
                    input_port, ffmpeg_port, "default", log, commands, instrument=True)
                stats = _udp_socket_stats((input_port,))
                if str(input_port) not in stats:
                    raise BenchmarkError(f"{directory.name}: relay input socket is missing")
                receiver_inodes[str(input_port)] = stats[str(input_port)]["inode"]
            for port in monitored_ports:
                socket_buffers[str(port)] = _udp_socket_buffer(port, commands)
            sender = threading.Thread(
                target=_stream_udp,
                args=(payload, input_port if path == "relay" else ffmpeg_port,
                      10_000_000, stop, sender_info, sender_errors, send_times, burst))
            sender.start()
            deadline = time.monotonic() + duration + 15
            while sender.is_alive():
                if time.monotonic() >= deadline:
                    raise BenchmarkError(f"{directory.name}: source exceeded its deadline")
                if sender_errors or receiver_errors:
                    raise BenchmarkError(
                        f"{directory.name}: {(sender_errors + receiver_errors)[0]}")
                sample()
                if consumer.finished is not None:
                    raise BenchmarkError(f"{directory.name}: FFmpeg exited during input")
                time.sleep(0.01)
            sender.join()
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline and consumer.finished is None:
                sample()
                time.sleep(0.01)
            if set(drops) != {str(port) for port in monitored_ports}:
                raise BenchmarkError(f"{directory.name}: not all UDP sockets were observed")
            if monitor is not None:
                shutdown = _close_relay(monitor, pid, pidfd)
                monitor = None
                pidfd = None
            else:
                shutdown = None
            stop_children([consumer], commands, lambda: consumer.sample())
    finally:
        stop.set()
        if sender is not None:
            sender.join(2)
            if sender.is_alive():
                raise BenchmarkError(f"{directory.name}: sender did not stop")
        if monitor is not None:
            _close_relay(monitor, pid, pidfd)
        if consumer is not None:
            stop_children([consumer], commands, lambda: consumer.sample())
        receiver_stop.set()
        if collector_started:
            collector.join(2)
        receiver.close()
        if collector_started and collector.is_alive():
            raise BenchmarkError(f"{directory.name}: output receiver did not stop")
    if sender_errors or receiver_errors:
        raise BenchmarkError(f"{directory.name}: {(sender_errors + receiver_errors)[0]}")
    if (sender_info["bytes_sent"] != len(payload)
            or sender_info["max_pacing_lateness_seconds"] >= 0.5):
        raise BenchmarkError(f"{directory.name}: source pacing or byte count failed")
    log_text = consumer.log_path.read_text(encoding="utf-8", errors="replace")
    if re.search(r"circular buffer overrun|fifo overrun", log_text, re.I):
        raise BenchmarkError(f"{directory.name}: FFmpeg UDP FIFO overran")
    if any(drops.values()):
        raise BenchmarkError(f"{directory.name}: UDP socket drops were observed")
    relay_counts = None
    relay_continuity = None
    if path == "relay":
        relay_log = (directory / "relay.log").read_text(encoding="utf-8", errors="replace")
        relay_counts = _relay_count_log(relay_log)
        relay_continuity = continuity_diagnostics(relay_log)
        if relay_counts != fixture_counts or relay_continuity["event_count"]:
            raise BenchmarkError(f"{directory.name}: relay input counts or continuity changed")
        if not any(item["video_pid"] == 256 for item in events):
            raise BenchmarkError(f"{directory.name}: relay topology was not discovered")
    output = capture.read_bytes()
    output_continuity = _continuity_check(capture, directory, commands, "ffmpeg-output")
    if output_continuity["event_count"]:
        raise BenchmarkError(f"{directory.name}: remuxed output has continuity errors")
    probe, _ = run_capture(
        f"{directory.name} selected-stream probe",
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,codec_name",
         "-of", "json", str(capture)], commands, timeout=30)
    streams = json.loads(probe).get("streams", [])
    if sorted((item["codec_type"], item["codec_name"]) for item in streams) != [
            ("audio", "aac"), ("video", "h264")]:
        raise BenchmarkError(f"{directory.name}: selected stream layout changed")
    source_events = _video_event_times(payload, send_times)
    output_events = _video_event_times(output, arrivals)
    source_first = min(source_events)
    input_frames = {
        round((pts - source_first) * ENCODER_FPS / 90000): observed
        for pts, observed in source_events.items()
    }
    latencies = _encoder_latencies(input_frames, output_events, duration)
    return {
        "path": path, "source_burst_packets": burst, "input_url": input_url,
        "sender": sender_info, "receiver": receiver_info,
        "source_packet_counts_by_pid": fixture_counts,
        "relay_packet_counts_by_pid": relay_counts,
        "relay_continuity": relay_continuity, "output_continuity": output_continuity,
        "udp_receive_queue_peak_sampled_bytes": queue_peaks, "udp_drops": drops,
        "effective_udp_receive_buffer_bytes": socket_buffers,
        "udp_receiver_socket_inodes": receiver_inodes,
        "ports": {
            "source": input_port if path == "relay" else ffmpeg_port,
            "ffmpeg_input": ffmpeg_port, "output_collector": output_port,
        },
        "ffmpeg": consumer.result(), "relay_worker": worker_sample,
        "relay_shutdown_seconds": shutdown, "topology_events": events,
        "input_to_remuxed_video_ms": _metric_summary(latencies),
        "video_latency_samples_ms": latencies,
        "selected_streams": streams,
    }


def _run_udp_case(args, run_dir, commands):
    fixture = run_dir / "udp-two-audio.ts"
    command = source_command(fixture, args.duration_seconds)
    command[command.index("-t"):command.index("-t")] = [
        "-f", "lavfi", "-i", "sine=frequency=880:sample_rate=48000"]
    command[command.index("-c:v"):command.index("-c:v")] = ["-map", "2:a:0"]
    command[command.index("-muxrate"):command.index("-muxrate")] = ["-b:a:1", "192000"]
    run_capture("generate two-audio UDP fixture", command, commands, timeout=120)
    probe, _ = run_capture(
        "probe two-audio UDP fixture",
        ["ffprobe", "-v", "error", "-show_entries",
         "stream=codec_type,id:format=duration", "-of", "json", str(fixture)],
        commands, timeout=30)
    data = json.loads(probe)
    streams = data.get("streams", [])
    if [stream.get("id") for stream in streams] != ["0x100", "0x101", "0x102"]:
        raise BenchmarkError("UDP fixture does not have video and two audio PIDs")
    duration = float(data["format"]["duration"])
    payload = fixture.read_bytes()
    counts = _transport_counts(payload)
    source_bitrate = len(payload) * 8 / duration
    source_fifo = math.ceil(source_bitrate * 10 / (188 * 8))
    if source_fifo <= 65536:
        raise BenchmarkError("UDP fixture did not exceed the current video-only FIFO minimum")
    continuity = _continuity_check(fixture, run_dir, commands, "udp-source")
    if continuity["event_count"]:
        raise BenchmarkError("UDP source fixture has continuity errors")
    results = []
    for path in ("direct", "relay"):
        for burst in (7, 16):
            for label, fifo in (("default", None), ("source-estimate", source_fifo)):
                for number in range(args.trials + 1):
                    kind = "warmup" if number == 0 else f"trial-{number}"
                    print(f"Running UDP {path} burst-{burst} {label} {kind}", flush=True)
                    directory = run_dir / f"{path}-burst{burst}-{label}-{kind}"
                    result = _run_udp_trial(
                        fixture, args.duration_seconds, path, burst, fifo,
                        directory, commands)
                    result.update({"fifo_variant": label, "kind": kind})
                    results.append(result)
                    write_json(directory / "result.json", result)
                    write_json(run_dir / "commands.json", commands)
    summary = {}
    for path in ("direct", "relay"):
        for burst in (7, 16):
            for label in ("default", "source-estimate"):
                trials = [item for item in results if item["path"] == path
                          and item["source_burst_packets"] == burst
                          and item["fifo_variant"] == label and item["kind"] != "warmup"]
                key = f"{path}-burst{burst}-{label}"
                summary[key] = {
                    "input_to_remuxed_video_ms": _metric_summary(
                        [value for item in trials for value in item["video_latency_samples_ms"]]),
                    "ffmpeg_cpu_seconds": _metric_summary(
                        [item["ffmpeg"]["cpu_seconds"] for item in trials]),
                    "ffmpeg_peak_rss_bytes": _metric_summary(
                        [item["ffmpeg"]["max_rss_bytes"] for item in trials]),
                    "max_sampled_receive_queue_bytes": max(
                        max(item["udp_receive_queue_peak_sampled_bytes"].values())
                        for item in trials),
                    "max_sampled_ffmpeg_input_queue_bytes": max(
                        item["udp_receive_queue_peak_sampled_bytes"][
                            str(item["ports"]["ffmpeg_input"])] for item in trials),
                    "max_sampled_output_collector_queue_bytes": max(
                        item["udp_receive_queue_peak_sampled_bytes"][
                            str(item["ports"]["output_collector"])] for item in trials),
                    "observed_socket_drops": sum(
                        sum(item["udp_drops"].values()) for item in trials),
                }
    return {
        "case": "udp", "trials_per_arm": args.trials, "warmups_per_arm": 1,
        "fixture": {
            "bytes": len(payload), "duration_seconds": duration,
            "total_bitrate_bits_per_second": source_bitrate,
            "packet_counts_by_pid": counts,
            "bitrate_by_pid_bits_per_second": {
                pid: count * 188 * 8 / duration for pid, count in counts.items()},
            "continuity": continuity,
        },
        "fifo_sizes_188_byte_units": {"default": 65536, "source_estimate": source_fifo},
        "test_only_input_timeout_microseconds": 2_000_000,
        "kernel_socket_settings": proc_settings(), "results": results, "summary": summary,
        "limits": [
            "Synthetic source has one selected and one unselected audio PID; it is not production.",
            "Relay count and continuity plugins add measurement overhead.",
            "FFmpeg stream-copy remux isolates input buffering; it is not transcode latency.",
            "The same two-second input timeout ends every finite UDP trial.",
            "Receive queues are sampled and FFmpeg internal FIFO occupancy is not exposed.",
            "FIFO capacity is not steady-state latency; socket buffer limits are separate.",
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--case", choices=("ts-monitor", "encoder", "mpegts", "relay", "udp", "shaka"),
        required=True)
    parser.add_argument("--trials", type=int, default=3)
    parser.add_argument("--duration-seconds", type=int, default=12)
    parser.add_argument("--mode", choices=("both", "transcode", "passthrough"),
                        default="both")
    parser.add_argument("--work-dir", default="/tmp/avpipeline-media-benchmark")
    parser.add_argument("--parent-netns", type=int, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not 3 <= args.trials <= MAX_TRIALS:
        raise BenchmarkError(f"--trials must be from 3 through {MAX_TRIALS}")
    if not MIN_DURATION_SECONDS <= args.duration_seconds <= MAX_DURATION_SECONDS:
        raise BenchmarkError(
            f"--duration-seconds must be from {MIN_DURATION_SECONDS} "
            f"through {MAX_DURATION_SECONDS}")
    if args.mode != "both" and not (
            args.case == "shaka"
            or args.case in ("encoder", "mpegts") and args.mode == "transcode"):
        raise BenchmarkError(f"--mode {args.mode} is not applicable to the {args.case} case")
    if args.parent_netns is None:
        namespace = os.stat("/proc/self/ns/net").st_ino
        os.execvp("unshare", [
            "unshare", "--user", "--map-root-user", "--net", "--",
            sys.executable, str(Path(__file__).resolve()),
            "--parent-netns", str(namespace), *sys.argv[1:],
        ])
    if os.stat("/proc/self/ns/net").st_ino == args.parent_netns:
        raise BenchmarkError("component comparisons require an isolated network namespace")
    commands = []
    interfaces, _ = run_capture(
        "check isolated interfaces", ["ip", "-j", "link", "show"], commands)
    if {entry["ifname"] for entry in json.loads(interfaces)} != {"lo"}:
        raise BenchmarkError("component comparisons require a loopback-only network namespace")
    run_capture("enable isolated loopback", ["ip", "link", "set", "lo", "up"], commands)
    run_dir = safe_run_directory(args.work_dir)
    os.environ["TMPDIR"] = str(run_dir)
    tempfile.tempdir = str(run_dir)
    print(f"Evidence directory: {run_dir}", flush=True)
    identity = git_evidence(commands)
    write_json(run_dir / "commands.json", commands)
    if args.case == "ts-monitor":
        tsp_version, _ = run_capture("tsp version", ["tsp", "--version"], commands)
        tsduck = ts_topology._load_tsduck()
        result = _run_monitor_case(args, run_dir)
        result.update({
            "tsp_version": tsp_version.strip(),
            "tsduck_python_version": tsduck.version(),
            "tsduck_python_path": tsduck.__file__,
        })
    else:
        ffmpeg_version, _ = run_capture("ffmpeg version", ["ffmpeg", "-version"], commands)
        ffprobe_version, _ = run_capture("ffprobe version", ["ffprobe", "-version"], commands)
        if args.case in ("mpegts", "relay", "udp"):
            tsp_version, _ = run_capture("tsp version", ["tsp", "--version"], commands)
            if args.case == "mpegts":
                result = _run_mpegts_case(args, run_dir, commands)
            elif args.case == "relay":
                shaka_version, _ = run_capture("shaka version", ["packager", "--version"],
                                               commands)
                tsduck = ts_topology._load_tsduck()
                result = _run_relay_case(args, run_dir, commands)
                result.update({
                    "shaka_version": shaka_version.strip(),
                    "tsduck_python_version": tsduck.version(),
                    "tsduck_python_path": tsduck.__file__,
                })
            else:
                tsduck = ts_topology._load_tsduck()
                result = _run_udp_case(args, run_dir, commands)
                result.update({
                    "tsduck_python_version": tsduck.version(),
                    "tsduck_python_path": tsduck.__file__,
                })
            result["tsp_version"] = tsp_version.strip()
        elif args.case == "shaka":
            from media_shaka_benchmark import run_shaka_case

            shaka_version, _ = run_capture("shaka version", ["packager", "--version"],
                                           commands)
            result = run_shaka_case(args, run_dir, commands)
            result["shaka_version"] = shaka_version.strip()
        else:
            result = _run_encoder_case(args, run_dir, commands)
        result.update({
            "ffmpeg_version": ffmpeg_version.splitlines()[0],
            "ffprobe_version": ffprobe_version.splitlines()[0],
        })
    result.update({
        "python_version": platform.python_version(),
        "network_namespace": os.stat("/proc/self/ns/net").st_ino,
        "parent_network_namespace": args.parent_netns,
        "git": identity,
    })
    write_json(run_dir / "commands.json", commands)
    write_json(run_dir / "results.json", result)
    print(json.dumps({"output_directory": str(run_dir), "summary": result["summary"]},
                     indent=2))


if __name__ == "__main__":
    try:
        main()
    except (BenchmarkError, OSError, subprocess.SubprocessError) as error:
        print(f"component benchmark: ERROR: {error}", file=sys.stderr)
        sys.exit(2)
