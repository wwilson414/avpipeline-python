#!/usr/bin/env python3
"""Cadence measurements used by the isolated media benchmark runner."""

import json
import math
import re
import threading
import time
from pathlib import Path

from media_benchmark import (
    BenchmarkError, _playlist_segments, build_ffmpeg_command, build_shaka_command,
    create_topology, hls_segment_published, make_child, percentile, reserve_port,
    run_capture, source_command, stop_children, udp_drop_counters,
    validate_integrated_output, write_json,
)
from media_component_benchmark import _child_io, _metric_summary, _stream_udp


def _sample_publication(directory, state):
    now = time.monotonic_ns()
    if state["first_video_file_ns"] is None:
        for path in directory.glob("synthetic_video*.m4s"):
            try:
                if path.stat().st_size:
                    state["first_video_file_ns"] = now
                    break
            except FileNotFoundError:
                continue
    for name, filename in (
            ("video", "synthetic_video.m3u8"),
            ("audio", "synthetic_audio-1.m3u8"),
            ("dash", "synthetic.mpd")):
        path = directory / filename
        try:
            stat = path.stat()
            signature = (stat.st_mtime_ns, stat.st_size)
            changed = signature != state["signatures"].get(name)
            already_seen = (state["first_dash_segment_ns"] is not None
                            if name == "dash" else name in state["first_track_ns"])
            if not changed and already_seen:
                continue
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            continue
        state["signatures"][name] = signature
        segments = []
        if name != "dash":
            segments = [line.strip() for line in text.splitlines()
                        if line and not line.startswith("#")]
            if (segments and hls_segment_published(path)
                    and all((directory / segment).is_file() for segment in segments)):
                state["first_track_ns"].setdefault(name, now)
        elif (state["first_video_file_ns"] is not None
              and re.search(r"<(?:\w+:)?S(?:\s|/|>)", text)):
            if state["first_dash_segment_ns"] is None:
                state["first_dash_segment_ns"] = now
        if changed:
            state["events"][name].append({
                "observed_ns": now, "mtime_ns": stat.st_mtime_ns,
                "size_bytes": stat.st_size, "referenced_segments": len(segments),
            })


def _probe_video(path, label, commands):
    probe, _ = run_capture(
        label,
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_packets",
         "-show_entries", "packet=pts_time,size,flags", "-of", "json", str(path)],
        commands, timeout=30)
    packets = json.loads(probe).get("packets", [])
    if not packets or any("pts_time" not in item or "size" not in item for item in packets):
        raise BenchmarkError(f"{label}: missing video packets or timestamps")
    times = [float(item["pts_time"]) for item in packets]
    if any(right <= left for left, right in zip(times, times[1:])):
        raise BenchmarkError(f"{label}: non-monotonic video timestamps")
    return packets


def _packaged_video(media, directory, commands):
    init, segments = _playlist_segments(media / "synthetic_video.m3u8")
    init_data = (media / init).read_bytes()
    combined = directory / "packaged-video.mp4"
    with combined.open("wb") as target:
        target.write(init_data)
        for index, segment in enumerate(segments):
            data = (media / segment["name"]).read_bytes()
            target.write(data)
            individual = directory / f"keyframe-{index}.mp4"
            individual.write_bytes(init_data + data)
            packets = _probe_video(
                individual, f"{directory.name} video segment {index}", commands)
            if "K" not in packets[0].get("flags", ""):
                raise BenchmarkError(
                    f"{directory.name}: video segment {index} is not keyframe-aligned")
    packets = _probe_video(combined, f"{directory.name} packaged video", commands)
    times = [float(item["pts_time"]) for item in packets]
    duration = times[-1] - times[0] + 1 / 25
    return {
        "video_segments": segments, "video_frame_count": len(packets),
        "first_video_pts_seconds": times[0], "last_video_pts_seconds": times[-1],
        "video_bitrate_bits_per_second": (
            sum(int(item["size"]) for item in packets) * 8 / duration),
        "all_video_segments_start_with_keyframe": True, "combined_video": str(combined),
    }


def _shaka_quality(fixture, combined, source_first_pts, video, directory, commands):
    offset = round((video["first_video_pts_seconds"] - source_first_pts) * 25)
    if offset < 0 or abs(
            video["first_video_pts_seconds"] - source_first_pts - offset / 25) > 0.02:
        raise BenchmarkError(f"{directory.name}: cannot align source and packaged video")
    frames = video["video_frame_count"]
    psnr_file = directory / "quality-psnr.log"
    ssim_file = directory / "quality-ssim.log"
    filters = (
        f"[0:v]trim=start_frame={offset}:end_frame={offset + frames},"
        "setpts=PTS-STARTPTS,split=2[r1][r2];"
        f"[1:v]trim=end_frame={frames},setpts=PTS-STARTPTS,split=2[d1][d2];"
        f"[r1][d1]psnr=stats_file={psnr_file}:shortest=1[p];"
        f"[r2][d2]ssim=stats_file={ssim_file}:shortest=1[s]"
    )
    _, stderr = run_capture(
        f"{directory.name} matched-frame PSNR and SSIM",
        ["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "info",
         "-i", str(fixture), "-i", str(combined), "-filter_complex", filters,
         "-map", "[p]", "-map", "[s]", "-f", "null", "-"],
        commands, timeout=120)
    (directory / "quality.stderr.log").write_text(stderr, encoding="utf-8")
    for path in (psnr_file, ssim_file):
        if len(path.read_text(encoding="utf-8").splitlines()) != frames:
            raise BenchmarkError(f"{directory.name}: quality frame count differs")
    psnr = re.search(r"\bPSNR .*?\baverage:(inf|[0-9.eE+-]+)", stderr, re.I)
    ssim = re.search(r"\bSSIM .*?\bAll:([0-9.eE+-]+)", stderr)
    if psnr is None or ssim is None:
        raise BenchmarkError(f"{directory.name}: quality metrics are missing")
    psnr_value = psnr.group(1)
    ssim_value = float(ssim.group(1))
    if not math.isfinite(ssim_value):
        raise BenchmarkError(f"{directory.name}: SSIM is not finite")
    return {
        "matched_frame_count": frames, "source_start_frame": offset,
        "psnr_db": "inf" if psnr_value.lower() == "inf" else float(psnr_value),
        "ssim": ssim_value,
    }


def _run_shaka_trial(fixture, source_first_pts, duration, mode, segment, update,
                     directory, commands, quality=False):
    directory.mkdir(mode=0o700)
    media = directory / "media"
    media.mkdir()
    source_port, encoded_port = reserve_port(), reserve_port()
    while encoded_port == source_port:
        encoded_port = reserve_port()
    topology, selection = create_topology()
    config = {
        "id": "synthetic", "transcode_mode": mode, "segment_duration": segment,
        "live_window_size": 15, "preserved_segments_outside_live_window": 10,
        "video_average_bitrate": 8_500_000, "video_gop_size": 60,
        "video_keyint_min": 60,
    }
    packager_command = build_shaka_command(
        config, topology, encoded_port, str(media),
        source_url=f"udp://127.0.0.1:{source_port}")
    packager_command[packager_command.index("--minimum_update_period") + 1] = str(update)
    children = []
    sender = None
    stop = threading.Event()
    sender_info, sender_errors = {}, []
    observations = {
        "first_video_file_ns": None, "first_track_ns": {},
        "first_dash_segment_ns": None, "signatures": {},
        "events": {"video": [], "audio": [], "dash": []},
    }
    last_io, drops = {}, {}
    ports = [source_port] if mode == "passthrough" else [source_port, encoded_port]

    def sample():
        for child in children:
            child.sample()
            last_io[child.label] = _child_io(child.pid) or last_io.get(child.label)
        counters = udp_drop_counters(ports)
        if counters is not None:
            for port, count in counters.items():
                drops[port] = max(drops.get(port, 0), count)
        _sample_publication(media, observations)

    try:
        packager = make_child("shaka", packager_command, directory, commands)
        children.append(packager)
        if mode == "transcode":
            ffmpeg = make_child("ffmpeg", build_ffmpeg_command(
                f"udp://127.0.0.1:{source_port}?timeout=2000000",
                selection, encoded_port, config), directory, commands)
            children.append(ffmpeg)
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            sample()
            if any(child.finished is not None for child in children):
                raise BenchmarkError(f"{directory.name}: consumer exited before source")
            if all(str(port) in drops for port in ports):
                break
            time.sleep(0.01)
        else:
            raise BenchmarkError(f"{directory.name}: consumers did not bind input ports")
        payload = fixture.read_bytes()
        sender = threading.Thread(
            target=_stream_udp,
            args=(payload, source_port, 10_000_000, stop, sender_info, sender_errors))
        sender.start()
        deadline = time.monotonic() + duration + 15
        while sender.is_alive():
            if time.monotonic() >= deadline:
                raise BenchmarkError(f"{directory.name}: source exceeded its deadline")
            if sender_errors:
                raise BenchmarkError(f"{directory.name}: {sender_errors[0]}")
            sample()
            if any(child.finished is not None for child in children):
                raise BenchmarkError(f"{directory.name}: consumer exited during source")
            time.sleep(0.02)
        sender.join()
        deadline = time.monotonic() + 2.5
        while time.monotonic() < deadline:
            sample()
            time.sleep(0.02)
        stop_children(children, commands, sample)
        sample()
    finally:
        stop.set()
        if sender is not None:
            sender.join(2)
            if sender.is_alive():
                raise BenchmarkError(f"{directory.name}: source did not stop")
        stop_children(children, commands, sample)
    if sender_errors:
        raise BenchmarkError(f"{directory.name}: {sender_errors[0]}")
    if (sender_info["bytes_sent"] != len(payload)
            or sender_info["max_pacing_lateness_seconds"] >= 0.5):
        raise BenchmarkError(f"{directory.name}: source pacing or byte count failed")
    if set(drops) != {str(port) for port in ports} or any(drops.values()):
        raise BenchmarkError(f"{directory.name}: socket-drop evidence is missing or nonzero")
    if (set(observations["first_track_ns"]) != {"video", "audio"}
            or observations["first_video_file_ns"] is None
            or observations["first_dash_segment_ns"] is None):
        raise BenchmarkError(f"{directory.name}: publication phase evidence is incomplete")
    correctness = validate_integrated_output(
        media, media / "synthetic_video.m3u8", commands, directory.name)
    video = _packaged_video(media, directory, commands)
    _, audio_segments = _playlist_segments(media / "synthetic_audio-1.m3u8")
    quality_result = (_shaka_quality(
        fixture, video["combined_video"], source_first_pts, video, directory, commands)
        if quality else None)
    source_ns = sender_info["first_send_ns"]
    video_ns = observations["first_track_ns"]["video"]
    audio_ns = observations["first_track_ns"]["audio"]
    return {
        "mode": mode, "segment_seconds": segment, "dash_update_seconds": update,
        "sender": sender_info, "udp_drops": drops,
        "source_to_video_publication_seconds": (video_ns - source_ns) / 1e9,
        "source_to_both_tracks_seconds": (max(video_ns, audio_ns) - source_ns) / 1e9,
        "video_file_to_hls_seconds": (
            video_ns - observations["first_video_file_ns"]) / 1e9,
        "video_file_to_dash_seconds": (
            observations["first_dash_segment_ns"]
            - observations["first_video_file_ns"]) / 1e9,
        "publication_events": observations["events"],
        "video": video, "audio_segments": audio_segments,
        "media_file_count": len(list(media.glob("*.m4s"))),
        "media_file_bytes": sum(path.stat().st_size for path in media.glob("*.m4s")),
        "processes": [child.result() for child in children], "last_process_io": last_io,
        "correctness": correctness, "quality": quality_result,
    }


def run_shaka_case(args, run_dir, commands):
    fixture = run_dir / "shaka-source.ts"
    run_capture("generate Shaka cadence fixture",
                source_command(fixture, args.duration_seconds), commands, timeout=120)
    source_packets = _probe_video(fixture, "Shaka cadence source video", commands)
    source_first_pts = float(source_packets[0]["pts_time"])
    arms = [
        ("passthrough", 4, 4), ("passthrough", 2, 2), ("passthrough", 4, 1),
        ("transcode", 4, 4), ("transcode", 2, 2),
    ]
    results = []
    for mode, segment, update in arms:
        if args.mode not in ("both", mode):
            continue
        for number in range(args.trials + 1):
            kind = "warmup" if number == 0 else f"trial-{number}"
            label = f"{mode}-segment{segment}-update{update}-{kind}"
            print(f"Running Shaka {label}", flush=True)
            directory = run_dir / label
            result = _run_shaka_trial(
                fixture, source_first_pts, args.duration_seconds, mode, segment, update,
                directory, commands, quality=number == 1 and segment == update)
            result["kind"] = kind
            results.append(result)
            write_json(directory / "result.json", result)
            write_json(run_dir / "commands.json", commands)
    summary = {}
    for mode, segment, update in arms:
        trials = [item for item in results if item["mode"] == mode
                  and item["segment_seconds"] == segment
                  and item["dash_update_seconds"] == update and item["kind"] != "warmup"]
        if not trials:
            continue
        key = f"{mode}-segment{segment}-update{update}"
        summary[key] = {
            "source_to_both_tracks_seconds": _metric_summary(
                [item["source_to_both_tracks_seconds"] for item in trials]),
            "video_file_to_hls_seconds": _metric_summary(
                [item["video_file_to_hls_seconds"] for item in trials]),
            "video_file_to_dash_seconds": _metric_summary(
                [item["video_file_to_dash_seconds"] for item in trials]),
            "video_segment_count": _metric_summary(
                [len(item["video"]["video_segments"]) for item in trials]),
            "video_bitrate_bits_per_second": _metric_summary(
                [item["video"]["video_bitrate_bits_per_second"] for item in trials]),
            "pipeline_cpu_seconds": _metric_summary([
                sum(process["cpu_seconds"] for process in item["processes"])
                for item in trials]),
            "sum_process_peak_rss_bytes": _metric_summary([
                sum(process["max_rss_bytes"] for process in item["processes"])
                for item in trials]),
            "hls_video_playlist_writes": _metric_summary(
                [len(item["publication_events"]["video"]) for item in trials]),
            "dash_manifest_writes": _metric_summary(
                [len(item["publication_events"]["dash"]) for item in trials]),
            "media_file_bytes": _metric_summary(
                [item["media_file_bytes"] for item in trials]),
        }
    return {
        "case": "shaka", "trials_per_arm": args.trials, "warmups_per_arm": 1,
        "fixture_bytes": fixture.stat().st_size, "source_first_video_pts_seconds": source_first_pts,
        "source_video_frames": len(source_packets), "results": results, "summary": summary,
        "limits": [
            "Publication is measured by 20 ms local filesystem polling, not client playback.",
            "A two-second FFmpeg UDP input timeout is used only to finish finite transcode trials.",
            "Quality is a single matched-frame observation per cadence/mode, not certification.",
            "The 2.4-second source GOP constrains passthrough segment boundaries.",
            "Peak RSS is summed per-process peaks, not simultaneous aggregate RSS.",
            "No HTTP request costs, player delays, or production workload are measured.",
        ],
    }
