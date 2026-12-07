import re
import sys
import unittest
from copy import deepcopy
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from channel_config import normalize_channel_config, resolve_channel_config


class ResolveChannelConfigTests(unittest.TestCase):
    def test_enabled_channel_requires_explicit_supported_mode(self):
        for config in (
                {},
                {"transcode_mode": None},
                {"transcode_mode": "invalid"},
                {"transcode_mode": "Transcode"},
                {"transcode_mode": 1}):
            with self.subTest(config=config), self.assertRaisesRegex(
                    ValueError, "transcode_mode"):
                resolve_channel_config(config)

    def test_transcode_mode_defaults_absent_encoder_keys_independently(self):
        self.assertEqual(
            resolve_channel_config({"transcode_mode": "transcode"}),
            {"enabled": True, "transcode_mode": "transcode",
             "video_encoder": "avc", "audio_encoder": "aac"})
        self.assertEqual(
            resolve_channel_config({
                "transcode_mode": "transcode",
                "video_encoder": "h264"}),
            {"enabled": True, "transcode_mode": "transcode",
             "video_encoder": "libx264", "audio_encoder": "aac"})
        self.assertEqual(
            resolve_channel_config({
                "transcode_mode": "transcode",
                "audio_encoder": "opus"}),
            {"enabled": True, "transcode_mode": "transcode",
             "video_encoder": "avc", "audio_encoder": "opus"})

    def test_each_supported_encoder_name_is_normalized_and_mapped(self):
        supported = {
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
        defaults = {"video_encoder": "avc", "audio_encoder": "aac"}
        for key, names in supported.items():
            for name, expected in names.items():
                with self.subTest(encoder=key, name=name):
                    config = {
                        "transcode_mode": "transcode",
                        key: f" \t{name.swapcase()} \n",
                    }
                    result = resolve_channel_config(config)
                    self.assertEqual(result[key], expected)
                    other_key = "audio_encoder" if key == "video_encoder" \
                        else "video_encoder"
                    self.assertEqual(result[other_key], defaults[other_key])

    def test_explicit_null_encoder_is_rejected_independently(self):
        for key in ("video_encoder", "audio_encoder"):
            with self.subTest(encoder=key), self.assertRaisesRegex(
                    ValueError, re.escape(key.replace("_encoder", ".encoder"))):
                resolve_channel_config({
                    "transcode_mode": "transcode", key: None})

    def test_invalid_encoder_values_are_rejected_independently(self):
        invalid_values = (
            None, "", "   ", "NoNe", "COPY", "hevc", "not-an-encoder",
            0, 1, False, [], {},
        )
        for key in ("video_encoder", "audio_encoder"):
            for value in invalid_values:
                with self.subTest(encoder=key, value=value), \
                        self.assertRaisesRegex(
                            ValueError, re.escape(key.replace("_encoder", ".encoder"))):
                    resolve_channel_config({
                        "transcode_mode": "transcode", key: value})

    def test_video_average_bitrate_is_validated_for_enabled_transcode(self):
        for value in (None, 0, -1, True, 1.5, "8500000"):
            with self.subTest(value=value), self.assertRaisesRegex(
                    ValueError, r"video\.average_bitrate"):
                resolve_channel_config({
                    "transcode_mode": "transcode",
                    "video_average_bitrate": value,
                })

    def test_legacy_ffmpeg_udp_fifo_size_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "ffmpeg_udp_fifo_size.*remove"):
            resolve_channel_config({
                "transcode_mode": "transcode", "ffmpeg_udp_fifo_size": 65536})

    def test_invalid_udp_fifo_source_fails_during_channel_validation(self):
        for source in (
                "udp://127.0.0.1:5000?fifo_size=1&fifo_size=2",
                "udp://127.0.0.1:5000?fifo_size=",
                "udp://127.0.0.1:5000#fragment"):
            with self.subTest(source=source), self.assertRaises(ValueError):
                resolve_channel_config({
                    "transcode_mode": "transcode", "source": source})

    def test_explicit_udp_socket_and_fifo_options_remain_in_source_url(self):
        source = (
            "udp://127.0.0.1:5000?buffer_size=4194304&fifo_size=131072")
        normalized = normalize_channel_config({
            "transcode_mode": "transcode", "input": {"source": source}})

        self.assertEqual(normalized["source"], source)

    def test_disabled_channel_is_exempt_from_mode_and_encoder_validation(self):
        for config in (
                {"enabled": False},
                {"enabled": False, "transcode_mode": "invalid",
                 "video_encoder": None, "audio_encoder": "copy",
                 "ffmpeg_udp_fifo_size": -1}):
            with self.subTest(config=config):
                self.assertEqual(resolve_channel_config(config),
                                 {"enabled": False})

    def test_passthrough_ignores_and_omits_encoder_values(self):
        class UninspectableConfig(dict):
            def __getitem__(self, key):
                if key in ("video_encoder", "audio_encoder"):
                    raise AssertionError("passthrough inspected encoder field")
                return super().__getitem__(key)

        configs = (
            {"transcode_mode": "passthrough"},
            {"transcode_mode": "passthrough",
             "video_encoder": None, "audio_encoder": ""},
            {"transcode_mode": "passthrough",
             "video_encoder": "   ", "audio_encoder": "none"},
            {"transcode_mode": "passthrough",
             "video_encoder": "copy", "audio_encoder": "unsupported"},
            {"transcode_mode": "passthrough",
             "video_encoder": object(), "audio_encoder": [],
             "ffmpeg_udp_fifo_size": -1, "video_average_bitrate": None},
        )
        for config in configs:
            with self.subTest(config=config):
                self.assertEqual(
                    resolve_channel_config(UninspectableConfig(config)),
                    {"enabled": True, "transcode_mode": "passthrough"})


class NormalizeChannelConfigTests(unittest.TestCase):
    def test_explicit_multicast_and_unicast_inputs(self):
        for mode in ("transcode", "passthrough"):
            with self.subTest(mode=mode):
                multicast = normalize_channel_config({
                    "transcode_mode": mode,
                    "input": {"mode": "multicast",
                              "source": "udp://@239.1.1.1:5000"},
                })
                self.assertEqual(multicast["input_mode"], "multicast")
                self.assertEqual(multicast["source"], "udp://@239.1.1.1:5000")
                unicast = normalize_channel_config({
                    "transcode_mode": mode,
                    "input": {"mode": "unicast", "udp_port": 5000},
                })
                self.assertEqual(unicast["input_mode"], "unicast")
                self.assertEqual(unicast["input_udp_port"], 5000)
                self.assertNotIn("source", unicast)

    def test_invalid_input_modes_and_ports_fail_fast(self):
        inputs = (
            {"mode": None, "source": "udp://@239.1.1.1:5000"},
            {"mode": "other", "source": "udp://@239.1.1.1:5000"},
            {"mode": "multicast", "source": "udp://127.0.0.1:5000"},
            {"mode": "multicast", "source": "udp://@239.1.1.1"},
            {"mode": "multicast", "source": "file:///input.ts"},
            {"mode": "unicast"},
            {"mode": "unicast", "udp_port": 0},
            {"mode": "unicast", "udp_port": 65536},
            {"mode": "unicast", "udp_port": True},
            {"mode": "unicast", "udp_port": "5000"},
            {"mode": "unicast", "udp_port": 5000, "source": "file:///input.ts"},
            {"udp_port": 5000, "source": "file:///input.ts"},
        )
        for input_config in inputs:
            with self.subTest(input=input_config), self.assertRaisesRegex(ValueError, "input\\."):
                normalize_channel_config({
                    "transcode_mode": "transcode", "input": input_config})

    def test_grouped_options_are_normalized_without_mutating_input(self):
        config = {
            "id": "test", "enabled": True, "transcode_mode": "transcode",
            "input": {"source": "udp://@239.1.1.1:5000"},
            "video": {
                "encoder": "H.264", "average_bitrate": 20000000,
                "gop_size": 60, "keyint_min": 45,
                "debug_ffmpeg_timestamps": True,
            },
            "audio": {"encoder": "AAC", "discard_first_audio": True},
            "packager": {
                "segment_duration": 6, "live_window_size": 12,
                "preserved_segments_outside_live_window": 9, "udp_port": 1234,
            },
        }
        original = deepcopy(config)
        normalized = normalize_channel_config(config)

        self.assertEqual(normalized, {
            "id": "test", "enabled": True, "transcode_mode": "transcode",
            "source": "udp://@239.1.1.1:5000",
            "video_encoder": "H.264", "video_average_bitrate": 20000000,
            "video_gop_size": 60, "video_keyint_min": 45,
            "debug_ffmpeg_timestamps": True,
            "audio_encoder": "AAC", "discard_first_audio": True,
            "segment_duration": 6, "live_window_size": 12,
            "preserved_segments_outside_live_window": 9,
            "packagerUdpPort": 1234,
        })
        self.assertEqual(config, original)

    def test_optional_groups_keep_existing_transcode_defaults(self):
        normalized = normalize_channel_config({
            "transcode_mode": "transcode",
            "input": {"source": "file:///tmp/input.ts"},
        })

        self.assertEqual(normalized["source"], "file:///tmp/input.ts")
        self.assertEqual(resolve_channel_config(normalized), {
            "enabled": True, "transcode_mode": "transcode",
            "video_encoder": "avc", "audio_encoder": "aac",
        })

    def test_rejects_legacy_flat_fields_even_with_grouped_input(self):
        fields = (
            "source", "video_encoder", "video_average_bitrate", "video_gop_size",
            "video_keyint_min", "debug_ffmpeg_timestamps", "audio_encoder",
            "discard_first_audio", "segment_duration", "live_window_size",
            "preserved_segments_outside_live_window", "packagerUdpPort",
        )
        for field in fields:
            with self.subTest(field=field), self.assertRaisesRegex(
                    ValueError, "legacy channel field"):
                normalize_channel_config({
                    "transcode_mode": "transcode",
                    "input": {"source": "udp://127.0.0.1:5000"},
                    field: 1,
                })

    def test_requires_source_and_rejects_malformed_or_unknown_groups(self):
        base = {
            "transcode_mode": "transcode",
            "input": {"source": "udp://127.0.0.1:5000"},
        }
        for source in (None, "", " ", 0):
            with self.subTest(source=source), self.assertRaisesRegex(
                    ValueError, "input.source"):
                normalize_channel_config({
                    "transcode_mode": "transcode", "input": {"source": source}})
        with self.assertRaisesRegex(ValueError, "input.source"):
            normalize_channel_config({"transcode_mode": "transcode"})

        for section in ("input", "video", "audio", "packager"):
            for value in (None, [], "invalid"):
                with self.subTest(section=section, value=value), \
                        self.assertRaisesRegex(ValueError, "must be a mapping"):
                    normalize_channel_config({**base, section: value})
        with self.assertRaisesRegex(ValueError, "unsupported video option"):
            normalize_channel_config({**base, "video": {"video_encoder": "avc"}})

    def test_invalid_grouped_settings_fail_before_workers(self):
        base = {
            "transcode_mode": "transcode",
            "input": {"source": "udp://127.0.0.1:5000"},
        }
        invalid = (
            ("video", "encoder", ""),
            ("audio", "encoder", None),
            ("video", "average_bitrate", 0),
            ("video", "gop_size", 0),
            ("video", "keyint_min", False),
            ("video", "debug_ffmpeg_timestamps", 1),
            ("audio", "discard_first_audio", "true"),
            ("packager", "segment_duration", 0),
            ("packager", "live_window_size", None),
            ("packager", "preserved_segments_outside_live_window", False),
            ("packager", "udp_port", 65536),
            ("packager", "udp_port", "1234"),
        )
        for section, field, value in invalid:
            with self.subTest(section=section, field=field, value=value), \
                    self.assertRaisesRegex(
                        ValueError, re.escape(f"{section}.{field}")):
                normalize_channel_config({**base, section: {field: value}})

    def test_passthrough_ignores_transcode_values_but_keeps_audio_selection(self):
        normalized = normalize_channel_config({
            "transcode_mode": "passthrough",
            "input": {"source": "udp://127.0.0.1:5000"},
            "video": {
                "encoder": None, "average_bitrate": None,
                "gop_size": 0, "debug_ffmpeg_timestamps": "ignored",
            },
            "audio": {"encoder": None, "discard_first_audio": True},
        })

        self.assertTrue(normalized["discard_first_audio"])
        self.assertEqual(resolve_channel_config(normalized), {
            "enabled": True, "transcode_mode": "passthrough"})

    def test_disabled_channel_skips_group_validation(self):
        config = {
            "enabled": False, "source": "legacy", "input": None,
            "video": {"encoder": None},
        }
        self.assertEqual(normalize_channel_config(config), config)


if __name__ == "__main__":
    unittest.main()
