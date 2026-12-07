"""Pure validation and resolution for Python channel processing configuration."""

import ipaddress
from urllib.parse import parse_qsl, urlsplit


DEFAULT_VIDEO_AVERAGE_BITRATE = 8500000

_ENCODER_MAPPINGS = {
    "video_encoder": {
        "avc": "libx264",
        "h264": "libx264",
        "h.264": "libx264",
        "libx264": "libx264",
        "libx265": "libx265",
    },
    "audio_encoder": {
        "aac": "aac",
        "libfdk_aac": "libfdk_aac",
        "opus": "opus",
    },
}

_CHANNEL_SECTIONS = {
    "input": {
        "mode": "input_mode",
        "source": "source",
        "udp_port": "input_udp_port",
    },
    "video": {
        "encoder": "video_encoder",
        "average_bitrate": "video_average_bitrate",
        "gop_size": "video_gop_size",
        "keyint_min": "video_keyint_min",
        "debug_ffmpeg_timestamps": "debug_ffmpeg_timestamps",
    },
    "audio": {
        "encoder": "audio_encoder",
        "discard_first_audio": "discard_first_audio",
    },
    "packager": {
        "segment_duration": "segment_duration",
        "live_window_size": "live_window_size",
        "preserved_segments_outside_live_window":
            "preserved_segments_outside_live_window",
        "udp_port": "packagerUdpPort",
    },
}
_LEGACY_FIELD_PATHS = {
    internal: f"{section}.{field}"
    for section, fields in _CHANNEL_SECTIONS.items()
    for field, internal in fields.items()
}


def positive_integer(config, name, default, *, path=None):
    value = config.get(name, default)
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{path or name} must be a positive integer")
    return value


def _require_normalized_worker_config(channel_config):
    if any(section in channel_config for section in _CHANNEL_SECTIONS):
        raise ValueError(
            "grouped channel configuration must be normalized "
            "before building worker commands")


def validate_ffmpeg_input_options(channel_config, source_url=None):
    _require_normalized_worker_config(channel_config)
    if "ffmpeg_udp_fifo_size" in channel_config:
        raise ValueError(
            "ffmpeg_udp_fifo_size is no longer supported; remove it to use "
            "automatic FIFO sizing")
    if source_url is None:
        source_url = channel_config.get("source")
    if isinstance(source_url, str):
        parsed = urlsplit(source_url)
        if parsed.scheme == "udp":
            if parsed.fragment:
                raise ValueError("UDP source URL must not contain a fragment")
            sizes = [
                value for key, value in parse_qsl(
                    parsed.query, keep_blank_values=True)
                if key == "fifo_size"
            ]
            if len(sizes) > 1:
                raise ValueError("UDP source URL must not repeat fifo_size")
            if sizes:
                if not sizes[0].strip():
                    raise ValueError("UDP source URL fifo_size must not be empty")


def resolve_channel_config(channel_config):
    """Resolve mode and encoders from normalized worker configuration.

    Disabled channels return only their disabled status and are exempt from
    mode and encoder validation. Passthrough results deliberately omit encoder
    fields.
    """
    if not isinstance(channel_config, dict):
        raise ValueError("channel configuration must be a mapping")

    _require_normalized_worker_config(channel_config)
    if not channel_config.get("enabled", True):
        return {"enabled": False}

    mode = channel_config.get("transcode_mode")
    if not isinstance(mode, str) or mode not in ("transcode", "passthrough"):
        raise ValueError(
            "transcode_mode must be 'transcode' or 'passthrough'")

    resolved = {"enabled": True, "transcode_mode": mode}
    if mode == "passthrough":
        return resolved

    validate_ffmpeg_input_options(channel_config)
    for key, default in (("video_encoder", "avc"), ("audio_encoder", "aac")):
        if key not in channel_config:
            resolved[key] = default
            continue

        value = channel_config[key]
        if not isinstance(value, str):
            raise ValueError(
                f"{_LEGACY_FIELD_PATHS[key]} must be a non-empty encoder name")
        normalized = value.strip().lower()
        if normalized not in _ENCODER_MAPPINGS[key]:
            raise ValueError(
                f"{_LEGACY_FIELD_PATHS[key]} must be a supported encoder name")
        resolved[key] = _ENCODER_MAPPINGS[key][normalized]

    positive_integer(
        channel_config, "video_average_bitrate", DEFAULT_VIDEO_AVERAGE_BITRATE,
        path="video.average_bitrate")
    return resolved


def normalize_channel_config(channel_config):
    """Validate a grouped channel configuration and flatten it for workers."""
    if not isinstance(channel_config, dict):
        raise ValueError("channel configuration must be a mapping")
    if not channel_config.get("enabled", True):
        return dict(channel_config)

    for legacy, replacement in _LEGACY_FIELD_PATHS.items():
        if legacy in channel_config:
            raise ValueError(
                f"legacy channel field {legacy!r} is unsupported; "
                f"use {replacement}")

    normalized = {
        key: value for key, value in channel_config.items()
        if key not in _CHANNEL_SECTIONS
    }
    for section, fields in _CHANNEL_SECTIONS.items():
        values = channel_config.get(section, {})
        if not isinstance(values, dict):
            raise ValueError(f"{section} must be a mapping")
        for field, value in values.items():
            if field not in fields:
                raise ValueError(f"unsupported {section} option {field!r}")
            normalized[fields[field]] = value

    input_mode = normalized.get("input_mode")
    if "input_mode" in normalized and input_mode not in ("multicast", "unicast"):
        raise ValueError("input.mode must be 'multicast' or 'unicast'")
    if input_mode == "unicast":
        if "source" in normalized:
            raise ValueError("input.source cannot be combined with unicast input")
        port = normalized.get("input_udp_port")
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            raise ValueError("input.udp_port must be an integer from 1 through 65535")
    else:
        if "input_udp_port" in normalized:
            raise ValueError("input.udp_port requires input.mode 'unicast'")
        source = normalized.get("source")
        if not isinstance(source, str) or not source.strip():
            raise ValueError("input.source must be a non-empty source URL")
        if input_mode == "multicast":
            parsed = urlsplit(source)
            try:
                address = ipaddress.IPv4Address(parsed.hostname)
                port = parsed.port
            except (ValueError, TypeError):
                raise ValueError("input.source must be an IPv4 multicast UDP URL") from None
            if parsed.scheme != "udp" or not address.is_multicast or not port:
                raise ValueError("input.source must be an IPv4 multicast UDP URL")

    resolved = resolve_channel_config(normalized)
    if not isinstance(normalized.get("discard_first_audio", False), bool):
        raise ValueError("audio.discard_first_audio must be a boolean")
    if resolved["transcode_mode"] == "transcode":
        gop_size = positive_integer(
            normalized, "video_gop_size", 60, path="video.gop_size")
        positive_integer(
            normalized, "video_keyint_min", gop_size, path="video.keyint_min")
        if not isinstance(normalized.get("debug_ffmpeg_timestamps", False), bool):
            raise ValueError("video.debug_ffmpeg_timestamps must be a boolean")

    for name, default in (("segment_duration", 4), ("live_window_size", 15),
                          ("preserved_segments_outside_live_window", 10)):
        positive_integer(normalized, name, default, path=f"packager.{name}")
    if "packagerUdpPort" in normalized:
        port = normalized["packagerUdpPort"]
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            raise ValueError("packager.udp_port must be an integer from 1 through 65535")
    return normalized
