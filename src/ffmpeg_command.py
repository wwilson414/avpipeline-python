"""Build the single-process FFmpeg pipeline for one channel."""

import logging
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from channel_config import (
    DEFAULT_VIDEO_AVERAGE_BITRATE, positive_integer, validate_ffmpeg_input_options,
)


_LOG = logging.getLogger("avpipeline.ffmpeg_command")
_ENCODER_MAPPINGS = {
    "video": {
        "avc": "libx264",
        "h264": "libx264",
        "h.264": "libx264",
        "libx264": "libx264",
        "libx265": "libx265",
    },
    "audio": {
        "aac": "aac",
        "libfdk_aac": "libfdk_aac",
        "opus": "opus",
    },
}

FFMPEG_PROGRESS_INTERVAL_SEC = 10
_UDP_FIFO_SECONDS = 10
_UDP_FIFO_MIN_UNITS = 65536
_UDP_FIFO_MAX_UNITS = 1048576
_TS_PACKET_BITS = 188 * 8


def _encoder_name(value, media_type):
    if not isinstance(value, str):
        raise ValueError(f"{media_type}_encoder must be a non-empty encoder name")
    normalized = value.strip().lower()
    try:
        return _ENCODER_MAPPINGS[media_type][normalized]
    except KeyError:
        raise ValueError(
            f"{media_type}_encoder must be a supported encoder name") from None


def build_ffmpeg_command(source_url, selection, udp_port, channel_config=None):
    """Return FFmpeg argv for the selected program streams and shared input."""
    if not isinstance(source_url, str) or not source_url.strip():
        raise ValueError("source URL must be a non-empty string")
    if isinstance(udp_port, bool) or not isinstance(udp_port, int) or not 1 <= udp_port <= 65535:
        raise ValueError("UDP port must be an integer from 1 through 65535")
    if channel_config is None:
        channel_config = {}
    if not isinstance(channel_config, dict):
        raise ValueError("channel configuration must be a mapping")

    validate_ffmpeg_input_options(channel_config, source_url)
    video_encoder = _encoder_name(
        channel_config.get("video_encoder", "avc"), "video")
    audio_encoder = _encoder_name(
        channel_config.get("audio_encoder", "aac"), "audio")
    video_average_bitrate = positive_integer(
        channel_config, "video_average_bitrate", DEFAULT_VIDEO_AVERAGE_BITRATE)
    video_gop_size = positive_integer(channel_config, "video_gop_size", 60)
    segment_duration = positive_integer(
        channel_config, "segment_duration", 4)
    video_keyint_min = min(
        positive_integer(channel_config, "video_keyint_min", video_gop_size),
        video_gop_size)
    debug_progress = channel_config.get("debug_ffmpeg_timestamps", False)
    if not isinstance(debug_progress, bool):
        raise ValueError("debug_ffmpeg_timestamps must be a boolean")

    source_parts = urlsplit(source_url)
    if source_parts.scheme == "udp":
        existing_options = {
            key for key, _ in parse_qsl(
                source_parts.query, keep_blank_values=True)
        }
        options = []
        if "pkt_size" not in existing_options:
            options.append(("pkt_size", "1316"))
        if "overrun_nonfatal" not in existing_options:
            options.append(("overrun_nonfatal", "1"))
        if "fifo_size" not in existing_options:
            fifo_size = max(
                _UDP_FIFO_MIN_UNITS,
                (video_average_bitrate * _UDP_FIFO_SECONDS
                 + _TS_PACKET_BITS - 1) // _TS_PACKET_BITS)
            if fifo_size > _UDP_FIFO_MAX_UNITS:
                _LOG.warning(
                    "Channel [%s] estimated FFmpeg UDP FIFO of %d units "
                    "exceeds the limit of %d; using the limit",
                    channel_config.get("id", "<unknown>"),
                    fifo_size, _UDP_FIFO_MAX_UNITS)
                fifo_size = _UDP_FIFO_MAX_UNITS
            options.append(("fifo_size", str(fifo_size)))
        if options:
            query = source_parts.query
            if query and not query.endswith("&"):
                query += "&"
            query += urlencode(options)
            source_url = urlunsplit(source_parts._replace(query=query))

    pids = [selection.topology.video.pid] + [
        stream.pid for stream in selection.audio]
    if any(not isinstance(pid, int) or not 0 <= pid <= 0x1FFF for pid in pids):
        raise ValueError("topology contains an invalid elementary-stream PID")
    if len(set(pids)) != len(pids):
        raise ValueError("topology contains duplicate elementary-stream PIDs")

    command = [
        "ffmpeg", "-hide_banner", "-nostdin", "-loglevel",
        "warning",
        # Keep FFmpeg's 10-second tolerance: tighter correction can oscillate
        # the shared input offset when only one audio track jumps.
        "-dts_delta_threshold", "10",
        # Continue from damaged startup frames and expose frames before the first keyframe.
        "-err_detect:v", "ignore_err",
        "-flags:v", "+output_corrupt",
        "-flags2:v", "+showall",
    ]
    if debug_progress:
        command.extend((
            "-nostats",
            "-stats_period", str(FFMPEG_PROGRESS_INTERVAL_SEC),
            "-progress", "pipe:2",
        ))
    command.extend((
        # "-use_wallclock_as_timestamps", "1",
        "-correct_ts_overflow", "0",
        "-i", source_url,
        ))
    # PID selectors avoid mapping unrelated programs, unrecognized transport
    # streams, or audio excluded by the shared selection.
    for pid in pids:
        command.extend(("-map", f"0:i:{pid}"))

    command.extend((
        "-c:v", video_encoder, "-c:a", audio_encoder,
        "-af", "aresample=async=1",
    ))
    if video_encoder != "none":
        video_peak_bitrate = max(
            2000000, (video_average_bitrate * 120 + 42) // 85)
        command.extend((
            "-preset", "veryfast", "-sc_threshold", "0",
            "-b:v", str(video_average_bitrate),
            "-maxrate:v", str(video_peak_bitrate),
            "-bufsize:v", str(video_peak_bitrate * 2),
            "-g:v", str(video_gop_size),
            "-keyint_min:v", str(video_keyint_min),
            "-force_key_frames:v",
            f"expr:gte(t,n_forced*{segment_duration})",

            # Predictable low-delay encoded output for Shaka.
            "-bf:v", "0",
        ))
    command.extend((
        # Preserve decoded frames across timestamp discontinuities.
        "-fps_mode:v", "cfr",
        "-f", "mpegts",
        # "/tmp/encoded.ts",
        f"udp://127.0.0.1:{udp_port}?pkt_size=1316",
    ))
    return command