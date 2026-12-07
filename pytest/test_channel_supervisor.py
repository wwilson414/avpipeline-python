import io
import importlib
import json
import logging
import multiprocessing
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr
from urllib.parse import parse_qsl, urlsplit
from unittest.mock import patch

import avpipeline

from avpipeline import (
    ChannelSupervisor, InputRecovery, check_packager_version, compute_backoff,
    main, resolve_transcode_mode, topology_input,
    validate_selected_mpeg_audio,
)
from ts_topology import (
    ElementaryStream, Topology, TopologyError, TopologyMonitorEvent,
    TopologyUnavailableError,
)


class LoggingIsolationTests(unittest.TestCase):
    def test_simulator_and_channel_logs_ignore_preconfigured_root_file_handler(self):
        root_logger = logging.getLogger()
        root_handlers = list(root_logger.handlers)
        named_logger = logging.getLogger("avpipeline")
        old_named_handlers = list(named_logger.handlers)
        old_level = named_logger.level
        old_propagate = named_logger.propagate

        with tempfile.TemporaryDirectory() as directory:
            main_log = os.path.join(directory, "avpipeline.log")
            unrelated_log = os.path.join(directory, "unrelated.log")
            channel_log = os.path.join(directory, "channel-1.log")
            unrelated_handler = logging.FileHandler(unrelated_log)
            root_logger.addHandler(unrelated_handler)
            for handler in old_named_handlers:
                named_logger.removeHandler(handler)

            original_file_handler = logging.FileHandler
            configured_paths = []

            def temporary_file_handler(configured_path, *args, **kwargs):
                configured_paths.append(configured_path)
                return original_file_handler(main_log, *args, **kwargs)

            try:
                with patch.object(avpipeline.logging, "FileHandler",
                                  side_effect=temporary_file_handler), \
                        patch.object(avpipeline.os, "makedirs"):
                    importlib.reload(avpipeline)

                with patch.object(avpipeline, "load_config",
                                  return_value={"multiviewChannels": []}), \
                        patch.object(avpipeline, "generate_url_list"):
                    avpipeline.start_tasks()

                with patch.object(avpipeline.shutil, "which", return_value=None), \
                        redirect_stderr(io.StringIO()), \
                        self.assertRaises(SystemExit):
                    avpipeline.check_dependencies()

                class FakeRecoverySupervisor:
                    input_lost = False

                    def step(self, now):
                        pass

                    def close(self):
                        pass

                discovery_count = [0]

                def discoverer(plugin, input_args):
                    discovery_count[0] += 1
                    if discovery_count[0] == 1:
                        raise TopologyUnavailableError("input not ready")
                    return ("topology",)

                with open(channel_log, "w", encoding="utf-8") as channel_output:
                    recovery = avpipeline.InputRecovery(
                        "channel-1", "plugin", [], lambda topology: {},
                        channel_output, discoverer=discoverer,
                        supervisor_factory=lambda *args: FakeRecoverySupervisor())
                    recovery.step(now=0)
                    retry_at = recovery.next_probe_ts
                    recovery.step(now=retry_at)
                    recovery.close()

                for handler in named_logger.handlers:
                    handler.flush()
                unrelated_handler.flush()

                self.assertEqual(configured_paths, [
                    os.path.join(avpipeline.LOG_DIR, "avpipeline.log")])
                with open(main_log, encoding="utf-8") as log_file:
                    main_contents = log_file.read()
                with open(channel_log, encoding="utf-8") as log_file:
                    channel_contents = log_file.read()
                with open(unrelated_log, encoding="utf-8") as log_file:
                    unrelated_contents = log_file.read()

                self.assertIn("Starting main channel avpipeline tasks", main_contents)
                self.assertIn("CRITICAL ERROR: Required tool(s) not found", main_contents)
                self.assertIn("input topology unavailable", main_contents)
                self.assertIn(
                    "[WARNING] channel-1 manager: waiting:", channel_contents)
                self.assertIn(
                    "[INFO] channel-1 manager: running:", channel_contents)
                self.assertEqual(unrelated_contents, "")
                self.assertIn(unrelated_handler, root_logger.handlers)
            finally:
                for handler in list(named_logger.handlers):
                    named_logger.removeHandler(handler)
                    handler.close()
                for handler in old_named_handlers:
                    named_logger.addHandler(handler)
                named_logger.setLevel(old_level)
                named_logger.propagate = old_propagate
                root_logger.removeHandler(unrelated_handler)
                unrelated_handler.close()
                self.assertEqual(root_logger.handlers, root_handlers)


class OutputCleanupTests(unittest.TestCase):
    def test_retired_init_is_retained_until_all_segments_expire(self):
        with tempfile.TemporaryDirectory() as directory:
            channel_dir = os.path.join(directory, "ch1")
            os.makedirs(channel_dir)
            init = os.path.join(channel_dir, "ch1_video_gold_init.mp4")
            segment = os.path.join(channel_dir, "ch1_video_gold_13.m4s")
            for path in (init, segment):
                with open(path, "w", encoding="utf-8") as output_file:
                    output_file.write("test")

            old_time = time.time() - 120
            os.utime(init, (old_time, old_time))
            removed = avpipeline.cleanup_retired_channel_generation_files(
                channel_dir, "ch1", "active", min_age_sec=60)

            self.assertEqual(removed, 0)
            self.assertTrue(os.path.exists(init))
            self.assertTrue(os.path.exists(segment))

            old_time = time.time() - 120
            os.utime(segment, (old_time, old_time))
            removed = avpipeline.cleanup_retired_channel_generation_files(
                channel_dir, "ch1", "active", min_age_sec=60)

            self.assertEqual(removed, 2)
            self.assertFalse(os.path.exists(init))
            self.assertFalse(os.path.exists(segment))

    def test_removes_generated_segments_manifests_and_init_files_only(self):
        with tempfile.TemporaryDirectory() as directory:
            channel_dir = os.path.join(directory, "ch1")
            os.makedirs(channel_dir)
            generated = (
                "ch1.m3u8", "ch1_master.m3u8", "ch1.mpd",
                "ch1_video.m3u8", "ch1_video_init.mp4", "ch1_video_12.m4s",
                "ch1_audio-0.m3u8", "ch1_audio-0_init.mp4",
                "ch1_audio-0_3.m4s", "ch1_video_gold_init.mp4",
                "ch1_video_gold_13.m4s", "ch1_audio-0_gold_init.mp4",
                "ch1_audio-0_gold_4.m4s",
            )
            for name in generated + ("notes.txt", "other_video_1.m4s",
                                     "ch1_unrelated.m4s"):
                with open(os.path.join(channel_dir, name), "w",
                          encoding="utf-8") as output_file:
                    output_file.write("test")

            removed = avpipeline.cleanup_channel_output_files(directory, "ch1")

            self.assertEqual(removed, len(generated))
            self.assertFalse(any(os.path.exists(os.path.join(channel_dir, name))
                                 for name in generated))
            self.assertTrue(os.path.exists(os.path.join(channel_dir, "notes.txt")))
            self.assertTrue(os.path.exists(
                os.path.join(channel_dir, "other_video_1.m4s")))
            self.assertTrue(os.path.exists(
                os.path.join(channel_dir, "ch1_unrelated.m4s")))

    def test_shaka_start_retires_previous_generation_files_only(self):
        with tempfile.TemporaryDirectory() as directory:
            channel_dir = os.path.join(directory, "ch1")
            os.makedirs(channel_dir)
            old_files = (
                "ch1_video_gold_init.mp4", "ch1_video_gold_13.m4s",
                "ch1_audio-0_gold_init.mp4", "ch1_audio-0_gold_4.m4s",
            )
            active_files = (
                "ch1_video_gactive_init.mp4", "ch1_video_gactive_20.m4s",
                "ch1_audio-0_gactive_init.mp4", "ch1_audio-0_gactive_5.m4s",
            )
            for name in old_files + active_files + ("ch1.m3u8", "keep.txt"):
                with open(os.path.join(channel_dir, name), "w",
                          encoding="utf-8") as output_file:
                    output_file.write("test")

            command = [
                "packager",
                f"in=udp://127.0.0.1:12000,stream=0,"
                f"init_segment={os.path.join(channel_dir, 'ch1_video_gactive_init.mp4')},"
                f"segment_template={os.path.join(channel_dir, 'ch1_video_gactive_$Time$.m4s')}",
            ]

            def start_worker(process_command, **kwargs):
                self.assertTrue(all(os.path.exists(
                    os.path.join(channel_dir, name)) for name in old_files))
                return FakeProcess(process_command, [])

            supervisor = ChannelSupervisor(
                "ch1", {"shaka": command}, io.StringIO(),
                popen=start_worker)
            with patch("avpipeline.WORKER_PID_DIR", directory):
                supervisor.step(now=0)
                try:
                    self.assertFalse(any(os.path.exists(
                        os.path.join(channel_dir, name))
                                         for name in old_files))
                    self.assertTrue(all(os.path.exists(
                        os.path.join(channel_dir, name))
                                        for name in active_files))
                    self.assertTrue(os.path.exists(
                        os.path.join(channel_dir, "ch1.m3u8")))
                    self.assertTrue(os.path.exists(
                        os.path.join(channel_dir, "keep.txt")))
                finally:
                    supervisor.close()

    def test_stop_tasks_cleans_configured_outputs_after_workers_stop(self):
        with tempfile.TemporaryDirectory() as directory:
            channel_dir = os.path.join(directory, "ch1")
            os.makedirs(channel_dir)
            generated = os.path.join(channel_dir, "ch1_video_1.m4s")
            unrelated = os.path.join(channel_dir, "keep.txt")
            for path in (generated, unrelated):
                with open(path, "w", encoding="utf-8") as output_file:
                    output_file.write("test")
            config = {
                "baseDir": directory,
                "multiviewChannels": [{"id": "ch1", "enabled": False}],
            }
            with patch.object(avpipeline, "load_config", return_value=config), \
                    patch.object(avpipeline, "PID_DIR",
                                 os.path.join(directory, "pids")), \
                    patch.object(avpipeline, "WORKER_PID_DIR",
                                 os.path.join(directory, "worker-pids")), \
                    patch.object(avpipeline.time, "sleep"), \
                    patch.object(avpipeline.subprocess, "run",
                                 return_value=subprocess.CompletedProcess(
                                     [], 1, stdout="", stderr="")):
                avpipeline.stop_tasks()

            self.assertFalse(os.path.exists(generated))
            self.assertTrue(os.path.exists(unrelated))

    def test_rejects_channel_ids_that_escape_output_root(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ValueError, "path component"):
                avpipeline.cleanup_channel_output_files(directory, "../outside")


class ConfigArgumentTests(unittest.TestCase):
    def test_url_index_lists_both_manifests(self):
        with tempfile.TemporaryDirectory() as directory:
            config = {
                "baseDir": directory,
                "multiviewChannels": [{"id": "ch1", "outputFormat": "dash"}],
            }
            with patch.object(avpipeline, "load_config", return_value=config):
                avpipeline.generate_url_list()

            with open(os.path.join(directory, "main_urls.json"),
                      encoding="utf-8") as url_file:
                urls = json.load(url_file)

        channel = urls["channels"][0]
        self.assertEqual(channel["format"], "cmaf")
        self.assertEqual(channel["playlist"], "ch1/ch1.m3u8")
        self.assertEqual(channel["master_playlist"], "ch1/ch1.m3u8")
        self.assertEqual(channel["dash_playlist"], "ch1/ch1.mpd")

    def test_config_argument_before_or_after_command(self):
        with tempfile.TemporaryDirectory() as directory:
            config_path = os.path.join(directory, "custom-mvc.json")
            for arguments in (
                    ["--config", config_path, "start"],
                    ["start", "--config", config_path]):
                selected = []
                with self.subTest(arguments=arguments), \
                        patch.object(avpipeline, "JSON_FILE", "mvc.json"), \
                        patch.object(sys, "argv", ["avpipeline.py", *arguments]), \
                        patch.object(avpipeline, "check_dependencies"), \
                        patch.object(avpipeline, "start_tasks",
                                     side_effect=lambda: selected.append(
                                         avpipeline.JSON_FILE)):
                    avpipeline.main()
                self.assertEqual(selected, [os.path.abspath(config_path)])

    def test_selected_config_is_passed_to_manager_process(self):
        config_path = "/tmp/custom-mvc.json"
        manager_process = type("ManagerProcess", (), {"pid": 4321})()
        with patch.object(avpipeline, "JSON_FILE", "mvc.json"), \
                patch.object(sys, "argv", [
                    "avpipeline.py", "--config", config_path, "start"]), \
                patch.object(avpipeline, "check_dependencies"), \
                patch.object(avpipeline, "load_config",
                             return_value={"multiviewChannels": [{
                                 "id": "ch1", "transcode_mode": "transcode",
                                 "input": {"source": "udp://127.0.0.1:5000"},
                             }]}), \
                patch.object(avpipeline, "get_pid", return_value=None), \
                patch.object(avpipeline, "save_pid"), \
                patch.object(avpipeline, "generate_url_list"), \
                patch.object(avpipeline.subprocess, "Popen",
                             return_value=manager_process) as popen:
            avpipeline.main()

        command = popen.call_args.args[0]
        self.assertIn("--config", command)
        config_index = command.index("--config")
        self.assertEqual(command[config_index + 1], config_path)
        self.assertIn("--manager", command)
        self.assertEqual(command[-1], "ch1")

    def test_start_tasks_only_starts_enabled_channels(self):
        manager_process = type("ManagerProcess", (), {"pid": 4321})()
        config = {
            "multiviewChannels": [
                {
                    "id": "disabled",
                    "enabled": False,
                    "transcode_mode": "invalid",
                    "video_encoder": "hevc",
                    "audio_encoder": "vorbis",
                },
                {
                    "id": "enabled",
                    "enabled": True,
                    "transcode_mode": "transcode",
                    "input": {"source": "udp://127.0.0.1:5000"},
                },
            ]
        }
        with patch.object(avpipeline, "load_config", return_value=config), \
                patch.object(avpipeline, "get_pid", return_value=None), \
                patch.object(avpipeline, "save_pid"), \
                patch.object(avpipeline, "generate_url_list"), \
                patch.object(avpipeline.subprocess, "Popen",
                             return_value=manager_process) as popen:
            avpipeline.start_tasks()

        self.assertEqual(popen.call_count, 1)
        self.assertEqual(popen.call_args.args[0][-1], "enabled")

    def test_start_tasks_rejects_invalid_enabled_config_before_any_launch(self):
        base = {"id": "ch1", "input": {"source": "udp://127.0.0.1:5000"}}
        invalid_channels = (
            ("missing mode", dict(base)),
            ("invalid mode", {**base, "transcode_mode": "unknown"}),
            ("invalid video encoder", {
                **base, "transcode_mode": "transcode",
                "video": {"encoder": "hevc"},
            }),
            ("invalid audio encoder", {
                **base, "transcode_mode": "transcode",
                "audio": {"encoder": "vorbis"},
            }),
            ("legacy FFmpeg UDP FIFO", {
                **base, "transcode_mode": "transcode",
                "ffmpeg_udp_fifo_size": 65536,
            }),
            ("invalid video bitrate", {
                **base, "transcode_mode": "transcode",
                "video": {"average_bitrate": 0},
            }),
            ("duplicate FFmpeg UDP FIFO", {
                "id": "ch1", "transcode_mode": "transcode",
                "input": {"source": "udp://127.0.0.1:5000?fifo_size=1&fifo_size=2"},
            }),
            ("legacy flat source", {
                "id": "ch1", "transcode_mode": "transcode",
                "source": "udp://127.0.0.1:5000",
            }),
            ("malformed video group", {
                **base, "transcode_mode": "transcode", "video": None,
            }),
            ("invalid audio selection", {
                **base, "transcode_mode": "passthrough",
                "audio": {"discard_first_audio": None},
            }),
        )
        for label, channel in invalid_channels:
            with self.subTest(configuration=label), \
                    patch.object(avpipeline, "load_config",
                                 return_value={"multiviewChannels": [channel]}), \
                    patch.object(avpipeline.subprocess, "Popen") as popen:
                with self.assertRaises(SystemExit) as exit_error:
                    avpipeline.start_tasks()

            self.assertEqual(exit_error.exception.code, 1)
            popen.assert_not_called()

    def test_start_tasks_later_invalid_enabled_channel_prevents_all_launches(self):
        config = {
            "multiviewChannels": [
                {"id": "valid", "transcode_mode": "transcode",
                 "input": {"source": "udp://127.0.0.1:5000"}},
                {
                    "id": "invalid", "transcode_mode": "transcode",
                    "input": {"source": "udp://127.0.0.1:5001"},
                    "audio": {"encoder": "vorbis"},
                },
            ]
        }
        with patch.object(avpipeline, "load_config", return_value=config), \
                patch.object(avpipeline.subprocess, "Popen") as popen:
            with self.assertRaises(SystemExit) as exit_error:
                avpipeline.start_tasks()

        self.assertEqual(exit_error.exception.code, 1)
        popen.assert_not_called()

    def test_start_tasks_preflights_valid_enabled_modes(self):
        manager_process = type("ManagerProcess", (), {"pid": 4321})()
        config = {
            "multiviewChannels": [
                {"id": "transcode", "transcode_mode": "transcode",
                 "input": {"source": "udp://127.0.0.1:5000"}},
                {
                    "id": "passthrough",
                    "transcode_mode": "passthrough",
                    "input": {"source": "udp://127.0.0.1:5001"},
                    "video": {"encoder": "hevc"},
                    "audio": {"encoder": "vorbis"},
                },
            ]
        }
        with patch.object(avpipeline, "load_config", return_value=config), \
                patch.object(avpipeline, "get_pid", return_value=None), \
                patch.object(avpipeline, "save_pid"), \
                patch.object(avpipeline, "generate_url_list"), \
                patch.object(avpipeline.subprocess, "Popen",
                             return_value=manager_process) as popen:
            avpipeline.start_tasks()

        self.assertEqual(
            [call.args[0][-1] for call in popen.call_args_list],
            ["transcode", "passthrough"],
        )

    def test_config_option_without_value_exits_before_startup(self):
        with patch.object(sys, "argv", ["avpipeline.py", "start", "--config"]), \
                patch.object(avpipeline, "check_dependencies") as check_dependencies, \
                patch.object(avpipeline, "start_tasks") as start_tasks, \
                patch("sys.stderr", new_callable=io.StringIO):
            with self.assertRaises(SystemExit) as exit_error:
                avpipeline.main()

        self.assertEqual(exit_error.exception.code, 2)
        check_dependencies.assert_not_called()
        start_tasks.assert_not_called()


class FakeProcess:
    next_pid = 100

    def __init__(self, command, events):
        self.command = command
        self.events = events
        self.pid = FakeProcess.next_pid
        FakeProcess.next_pid += 1
        self.returncode = None
        events.append(("start", command[0], self.pid))

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        if self.returncode is None:
            self.returncode = 0
        return self.returncode

    def terminate(self):
        self.events.append(("terminate", self.command[0], self.pid))
        self.returncode = 0

    def kill(self):
        self.events.append(("kill", self.command[0], self.pid))
        self.returncode = -9


class MpegAudioPreflightTests(unittest.TestCase):
    @staticmethod
    def audio(pid, stream_type=0x03, ordinal=1):
        return ElementaryStream(
            pid, stream_type, "audio", "MPEG-1 Audio", (), (), (),
            None, "en", ordinal)

    def test_non_mpeg_audio_and_discarded_mpeg_audio_do_not_probe(self):
        video = ElementaryStream(257, 0x1B, "video", "H.264/AVC", (), (), (),
                                 None, None)
        discarded = self.audio(258, ordinal=1)
        retained = self.audio(259, stream_type=0x0F, ordinal=2)
        topology = Topology(
            1, 42, 256, 257, video, (discarded, retained),
            (video, discarded, retained))
        selected = avpipeline.select_audio_streams(topology, True).audio

        with patch("avpipeline.shutil.which") as which, \
                patch("avpipeline.subprocess.run") as run:
            validate_selected_mpeg_audio("udp://127.0.0.1:5000", selected)

        which.assert_not_called()
        run.assert_not_called()

    def test_probes_selected_pid_with_bounded_ffprobe_options(self):
        audio = self.audio(258)
        result = subprocess.CompletedProcess(
            ["ffprobe"], 0,
            stdout=json.dumps({"streams": [
                {"id": "0x0102", "codec_name": "mp3"}]}),
            stderr="")
        with patch("avpipeline.shutil.which", return_value="/usr/bin/ffprobe"), \
                patch("avpipeline.subprocess.run", return_value=result) as run:
            validate_selected_mpeg_audio("udp://127.0.0.1:53123", [audio])

        command = run.call_args.args[0]
        self.assertIn("i:258", command)
        self.assertEqual(command[-1], "udp://127.0.0.1:53123")
        self.assertEqual(run.call_args.kwargs["timeout"],
                         avpipeline.MPEG_AUDIO_PROBE_TIMEOUT_SEC)
        self.assertIn(str(avpipeline.MPEG_AUDIO_PROBE_BYTES), command)
        self.assertIn("%+1", command)

    def test_missing_duplicate_malformed_and_mismatched_probe_ids_fail_closed(self):
        responses = (
            ("{}", "missing or duplicate stream IDs"),
            (json.dumps({"streams": [
                {"id": "0x0102", "codec_name": "mp3"},
                {"id": "0x0102", "codec_name": "mp3"}]}),
             "missing or duplicate stream IDs"),
            ("not-json", "malformed JSON"),
            (json.dumps({"streams": [
                {"codec_name": "mp3"}]}), "missing or mismatched stream ID"),
            (json.dumps({"streams": [
                {"id": "0x0103", "codec_name": "mp3"}]}),
             "missing or mismatched stream ID"),
        )
        audio = self.audio(258)
        for output, message in responses:
            with self.subTest(output=output), \
                    patch("avpipeline.shutil.which",
                          return_value="/usr/bin/ffprobe"), \
                    patch("avpipeline.subprocess.run",
                          return_value=subprocess.CompletedProcess(
                              ["ffprobe"], 0, stdout=output, stderr="")), \
                    self.assertRaisesRegex(ValueError, message):
                validate_selected_mpeg_audio("input.ts", [audio])

    def test_non_mp3_probe_and_failed_or_timed_out_ffprobe_fail_closed(self):
        audio = self.audio(258)
        mp2 = subprocess.CompletedProcess(
            ["ffprobe"], 0,
            stdout=json.dumps({"streams": [
                {"id": "0x0102", "codec_name": "mp2"}]}),
            stderr="")
        failures = (
            (mp2, "not Layer III MP3"),
            (subprocess.CompletedProcess(
                ["ffprobe"], 3, stdout="", stderr="probe error"),
             "exit status 3"),
            (subprocess.TimeoutExpired("ffprobe", 8), "timed out"),
        )
        for failure, message in failures:
            is_error = isinstance(failure, BaseException)
            with self.subTest(failure=failure), \
                    patch("avpipeline.shutil.which",
                          return_value="/usr/bin/ffprobe"), \
                    patch("avpipeline.subprocess.run",
                          side_effect=failure if is_error else None,
                          return_value=None if is_error else failure), \
                    self.assertRaisesRegex(ValueError, message):
                validate_selected_mpeg_audio("input.ts", [audio])

    def test_duplicate_selected_pids_and_missing_ffprobe_are_explicit(self):
        audio = self.audio(258)
        with patch("avpipeline.subprocess.run") as run, \
                self.assertRaisesRegex(ValueError, "duplicate PIDs"):
            validate_selected_mpeg_audio("input.ts", [audio, audio])
        run.assert_not_called()

        with patch("avpipeline.shutil.which", return_value=None), \
                self.assertRaisesRegex(ValueError, "ffprobe is required"):
            validate_selected_mpeg_audio("input.ts", [audio])


class ChannelSupervisorTests(unittest.TestCase):
    def setUp(self):
        FakeProcess.next_pid = 100
        self.directory = tempfile.TemporaryDirectory()
        self.events = []
        self.output = io.StringIO()
        self.supervisor = ChannelSupervisor(
            "test", {"shaka": ["packager"], "ffmpeg": ["ffmpeg"]},
            self.output,
            popen=lambda command, **kwargs: FakeProcess(command, self.events))
        self.pid_dir_patch = patch("avpipeline.WORKER_PID_DIR", self.directory.name)
        self.pid_dir_patch.start()

    def tearDown(self):
        self.pid_dir_patch.stop()
        self.supervisor.close()
        self.directory.cleanup()

    def test_explicit_transcode_mode_is_returned(self):
        self.assertEqual(resolve_transcode_mode({
            "transcode_mode": "transcode",
            "video_encoder": "none",
            "audio_encoder": "none",
        }), "transcode")
        self.assertEqual(resolve_transcode_mode({
            "transcode_mode": "passthrough",
            "video_encoder": "avc",
            "audio_encoder": "aac",
        }), "passthrough")

    def test_rejects_invalid_transcode_mode_values(self):
        for value in ("", "automatic", "TRANSCODE", 1, None, [], {}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                resolve_transcode_mode({"transcode_mode": value})

    def test_shared_channel_resolver_requires_explicit_mode(self):
        for config in (
                {},
                {"video_encoder": "avc"},
                {"audio_encoder": "aac"},
                {"video_encoder": "none", "audio_encoder": "none"},
                {"transcode_mode": None},
                {"transcode_mode": "automatic"}):
            with self.subTest(config=config), self.assertRaises(ValueError):
                avpipeline.resolve_channel_config(config)

    def test_passthrough_supervises_only_shaka_and_retries_it(self):
        supervisor = ChannelSupervisor(
            "passthrough", {"shaka": ["packager"]}, self.output,
            popen=lambda command, **kwargs: FakeProcess(command, self.events))
        shaka_pid_file = os.path.join(
            self.directory.name, "passthrough_shaka.pid")
        ffmpeg_pid_file = os.path.join(
            self.directory.name, "passthrough_ffmpeg.pid")

        try:
            self.assertEqual(tuple(supervisor.workers), ("shaka",))
            supervisor.step(now=0)
            self.assertEqual([event[1] for event in self.events
                              if event[0] == "start"], ["packager"])
            self.assertTrue(os.path.exists(shaka_pid_file))
            self.assertFalse(os.path.exists(ffmpeg_pid_file))

            supervisor.workers["shaka"]["proc"].returncode = 2
            supervisor.step(now=1)
            state = supervisor.workers["shaka"]
            self.assertEqual(state["exit_status"], 2)
            self.assertEqual(state["restart_count"], 1)
            supervisor.step(now=state["next_retry_ts"])

            supervisor.close()
            self.assertFalse(os.path.exists(shaka_pid_file))
            self.assertFalse(os.path.exists(ffmpeg_pid_file))
            self.assertEqual([event[1] for event in self.events
                              if event[0] == "terminate"], ["packager"])
            self.assertNotIn("ffmpeg", self.output.getvalue())
        finally:
            supervisor.close()

    def test_starts_packager_before_single_ffmpeg_and_stops_in_reverse_order(self):
        self.supervisor.step(now=0)
        self.assertEqual([event[1] for event in self.events if event[0] == "start"],
                         ["packager", "ffmpeg"])
        self.assertEqual(self.supervisor.workers["shaka"]["pid"], 100)
        self.assertEqual(self.supervisor.workers["ffmpeg"]["pid"], 101)
        self.assertTrue(os.path.exists(os.path.join(self.directory.name, "test_shaka.pid")))
        self.assertTrue(os.path.exists(os.path.join(self.directory.name, "test_ffmpeg.pid")))

        self.supervisor.close()
        self.assertEqual([event[1] for event in self.events if event[0] == "terminate"],
                         ["ffmpeg", "packager"])
        self.assertIsNone(self.supervisor.workers["ffmpeg"]["proc"])
        self.assertIsNone(self.supervisor.workers["shaka"]["proc"])

    def test_ffmpeg_uses_independent_source_without_tsdduck_stdin(self):
        popen_options = {}

        def fake_popen(command, **kwargs):
            popen_options[command[0]] = kwargs
            return FakeProcess(command, self.events)

        supervisor = ChannelSupervisor(
            "independent", {"shaka": ["packager"], "ffmpeg": [
                "ffmpeg", "-i", "udp://@239.1.1.1:5000?localaddr=192.0.2.25"]},
            self.output, popen=fake_popen)
        try:
            supervisor.step(now=0)
            self.assertIs(popen_options["ffmpeg"]["stdin"],
                          avpipeline.subprocess.DEVNULL)
            self.assertIs(popen_options["packager"]["stdin"],
                          avpipeline.subprocess.DEVNULL)
        finally:
            supervisor.close()

    def test_ffmpeg_log_forwarder_keeps_dts_evidence_and_compacts_repeats(self):
        first_warning = (
            "[vost#0:0/libx264] Non-monotonic DTS; previous: 100000, "
            "current: 1000. This may result in incorrect timestamps.")
        repeated_warning = (
            "[vost#0:0/libx264] Non-monotonic DTS; previous: 100001, "
            "current: 2000. This may result in incorrect timestamps.")
        lines = "\n".join((
            "[vist#0:0/mpeg2video] timestamp discontinuity (stream id=65)",
            first_warning,
            repeated_warning,
            "frame=1163",
            "out_time=00:00:38.805433",
            "drop_frames=212",
            "dup_frames=0",
            "speed=0.97x",
            "progress=continue",
        ))

        self.supervisor.step(now=0)
        self.supervisor._forward_ffmpeg_logs(io.StringIO(lines), True)
        output = self.output.getvalue()

        self.assertIn(first_warning, output)
        self.assertIn(
            "[WARNING] test ffmpeg: " + first_warning,
            output)
        self.assertNotIn(repeated_warning, output)
        self.assertIn(
            "[WARNING] test ffmpeg: "
            "[vist#0:0/mpeg2video] timestamp discontinuity (stream id=65)",
            output)
        self.assertIn("non_monotonic_dts_repeats=1", output)
        self.assertIn("latest_dts_previous=100001 latest_dts_current=2000", output)
        self.assertIn(
            "[DEBUG] test ffmpeg: frame=1163 out_time=00:00:38.805433 "
            "drop_frames=212 dup_frames=0 speed=0.97x",
            output)
        self.assertFalse(self.supervisor.timestamp_discontinuity_detected.is_set())
        self.supervisor.step(now=1)
        self.assertEqual(
            [event[:2] for event in self.events],
            [("start", "packager"), ("start", "ffmpeg")])

    def test_ffmpeg_dts_warnings_are_summarized_without_progress(self):
        first_warning = "Non-monotonic DTS; previous: -10, current: -20"
        repeated_warning = "Non-monotonic DTS; previous: -9, current: -21"
        snapshots = []
        output = self.output

        class LogStream(io.StringIO):
            def __iter__(self):
                yield first_warning
                yield repeated_warning
                snapshots.append(output.getvalue())

        with patch.object(avpipeline.time, "monotonic", side_effect=(
                0, avpipeline.FFMPEG_PROGRESS_INTERVAL_SEC)):
            self.supervisor._forward_ffmpeg_logs(LogStream(), False)

        self.assertEqual(len(snapshots), 1)
        self.assertIn(
            "[WARNING] test ffmpeg: suppressed 1 repeated Non-monotonic DTS "
            "warnings; latest previous=-9 current=-21",
            snapshots[0])
        self.assertNotIn(repeated_warning, output.getvalue())
        self.assertFalse(self.supervisor.timestamp_discontinuity_detected.is_set())

    def test_ffmpeg_exit_is_reaped_and_restarted_after_bounded_backoff(self):
        self.supervisor.step(now=0)
        process = self.supervisor.workers["ffmpeg"]["proc"]
        process.returncode = 1
        self.supervisor.step(now=1)
        state = self.supervisor.workers["ffmpeg"]
        self.assertEqual(state["exit_status"], 1)
        self.assertEqual(state["restart_count"], 1)
        self.assertEqual(state["next_retry_ts"], 1 + compute_backoff(1))

        self.supervisor.step(now=3)
        self.assertIsNone(state["proc"])
        self.supervisor.step(now=4)
        self.assertIsNotNone(state["proc"])
        self.assertEqual(state["pid"], 102)

    def test_packager_exit_stops_ffmpeg_before_restarting_both(self):
        self.supervisor.step(now=0)
        self.supervisor.workers["shaka"]["proc"].returncode = 2
        self.supervisor.step(now=1)
        self.assertEqual(self.events[-1][0:2], ("terminate", "ffmpeg"))
        self.assertIsNone(self.supervisor.workers["ffmpeg"]["proc"])
        retry_at = self.supervisor.workers["shaka"]["next_retry_ts"]

        self.supervisor.step(now=retry_at)
        starts = [event[1] for event in self.events if event[0] == "start"]
        self.assertEqual(starts, ["packager", "ffmpeg", "packager", "ffmpeg"])

    def test_packager_restart_rotates_generation_and_delays_retired_cleanup(self):
        with tempfile.TemporaryDirectory() as output_dir:
            init = os.path.join(output_dir, "test_video_gfirst_init.mp4")
            segment = os.path.join(output_dir, "test_video_gfirst_100.m4s")
            for path in (init, segment):
                with open(path, "w", encoding="utf-8") as output_file:
                    output_file.write("segment")
            command = [
                "packager",
                "in=udp://127.0.0.1:12000,stream=0,"
                f"init_segment={os.path.join(output_dir, 'test_video_gfirst_init.mp4')},"
                f"segment_template={os.path.join(output_dir, 'test_video_gfirst_$Time$.m4s')},"
                "playlist_name=test_video.m3u8",
                "--segment_duration", "4",
                "--time_shift_buffer_depth", "60",
                "--preserved_segments_outside_live_window", "10",
            ]
            supervisor = ChannelSupervisor(
                "test", {"shaka": command}, self.output,
                popen=lambda process_command, **kwargs:
                    FakeProcess(process_command, self.events))
            try:
                with patch("avpipeline.WORKER_PID_DIR", self.directory.name):
                    supervisor.step(now=0)
                    original_generation = avpipeline._shaka_output_generation(
                        supervisor.commands["shaka"], "test")[1]
                    supervisor.workers["shaka"]["proc"].returncode = 2
                    supervisor.step(now=1)
                    retry_at = supervisor.workers["shaka"]["next_retry_ts"]
                    supervisor.step(now=retry_at)

                    generation, new_id = avpipeline._shaka_output_generation(
                        supervisor.commands["shaka"], "test")
                    self.assertNotEqual(new_id, original_generation)
                    self.assertEqual(generation, output_dir)
                    self.assertIn("playlist_name=test_video.m3u8",
                                  supervisor.commands["shaka"][1])
                    self.assertTrue(os.path.exists(segment))
                    self.assertEqual(
                        avpipeline._shaka_generation_retention_sec(command), 104)

                    old_time = time.time() - 105
                    os.utime(segment, (old_time, old_time))
                    supervisor.step(now=retry_at + 60)
                    self.assertFalse(os.path.exists(segment))
                    self.assertTrue(os.path.exists(init))
            finally:
                supervisor.close()

    def test_manager_uses_json_local_multicast_addr_over_source_localaddr(self):
        config = {
            "baseDir": self.directory.name,
            "localMulticastAddr": "192.0.2.25",
            "multiviewChannels": [{
                "id": "test",
                "input": {
                    "source": "udp://@239.1.1.1:5000?buffer_size=65536&localaddr=192.0.2.9",
                },
                "transcode_mode": "passthrough",
            }],
        }
        config_path = os.path.join(self.directory.name, "mvc.json")
        with open(config_path, "w", encoding="utf-8") as config_file:
            json.dump(config, config_file)

        source_inputs = []
        original_source_input = avpipeline.source_input

        def capture_source_input(*args, **kwargs):
            result = original_source_input(*args, **kwargs)
            source_inputs.append(result)
            return result

        class StopAfterFirstStep:
            def __init__(self, *args, **kwargs):
                pass

            def step(self):
                avpipeline.signal.getsignal(avpipeline.signal.SIGTERM)(None, None)

            def close(self):
                pass

        with patch.object(avpipeline, "JSON_FILE", config_path), \
                patch.object(avpipeline, "LOG_DIR", self.directory.name), \
                patch.object(avpipeline, "source_input",
                             side_effect=capture_source_input), \
                patch.object(avpipeline, "InputRecovery", StopAfterFirstStep):
            avpipeline.run_manager_loop("test")

        self.assertEqual(len(source_inputs), 1)
        source_info = source_inputs[0]
        self.assertEqual(
            source_info["source"],
            config["multiviewChannels"][0]["input"]["source"],
        )
        self.assertEqual(
            source_info["topology"],
            ("ip", ["239.1.1.1:5000", "--local-address", "192.0.2.25"]),
        )

    def test_manager_keeps_channel_log_open_while_stopping_workers(self):
        config = {"baseDir": self.directory.name, "multiviewChannels": [{
            "id": "test", "transcode_mode": "passthrough",
            "input": {"mode": "unicast", "udp_port": 5000},
        }]}

        class Recovery:
            def __init__(self, _channel, _plugin, _args, _commands, out, **_kwargs):
                self.out = out

            def step(self):
                avpipeline.signal.getsignal(avpipeline.signal.SIGTERM)(None, None)

            def close(self):
                self.out.write("workers stopped\n")
                self.out.flush()

        with patch.object(avpipeline, "load_config", return_value=config), \
                patch.object(avpipeline, "LOG_DIR", self.directory.name), \
                patch.object(avpipeline, "InputRecovery", Recovery), \
                patch.object(avpipeline.time, "sleep"):
            avpipeline.run_manager_loop("test")

        with open(os.path.join(self.directory.name, "test.log"),
                  encoding="utf-8") as channel_log:
            self.assertIn("workers stopped", channel_log.read())

    def test_manager_builds_unicast_relay_for_both_modes(self):
        video = ElementaryStream(257, 0x1B, "video", "H.264/AVC", (), (), (),
                                 None, None)
        audio = ElementaryStream(258, 0x0F, "audio", "AAC", (), (), (),
                                 None, "en", 1)
        topology = Topology(1, 42, 256, 257, video, (audio,), (video, audio))
        captured = []

        class CaptureRecovery:
            def __init__(self, channel_id, plugin, args, build_commands, out,
                         topology_monitor_factory=None):
                captured.append((plugin, args, build_commands(topology),
                                 topology_monitor_factory))

            def step(self):
                avpipeline.signal.getsignal(avpipeline.signal.SIGTERM)(None, None)

            def close(self):
                pass

        for mode in ("passthrough", "transcode"):
            config = {"baseDir": self.directory.name, "multiviewChannels": [{
                "id": "test", "transcode_mode": mode,
                "input": {"mode": "unicast", "udp_port": 5000},
            }]}
            with self.subTest(mode=mode), \
                    patch.object(avpipeline, "load_config", return_value=config), \
                    patch.object(avpipeline, "LOG_DIR", self.directory.name), \
                    patch.object(avpipeline, "_unicast_relay_port", return_value=53123), \
                    patch.object(avpipeline, "InputRecovery", CaptureRecovery), \
                    patch.object(avpipeline.time, "sleep"):
                avpipeline.run_manager_loop("test")
            plugin, args, commands, monitor_factory = captured[-1]
            self.assertEqual((plugin, args), ("ip", ["5000", "--no-reuse-port"]))
            self.assertIs(monitor_factory.func, avpipeline.UnicastTopologyMonitor)
            self.assertEqual(monitor_factory.keywords["forward_port"], 53123)
            self.assertEqual("ffmpeg" in commands, mode == "transcode")
            if mode == "transcode":
                ffmpeg = commands["ffmpeg"]
                self.assertIn("udp://127.0.0.1:53123?", ffmpeg[ffmpeg.index("-i") + 1])
            else:
                self.assertIn("in=udp://127.0.0.1:53123?reuse=1,stream=0",
                              commands["shaka"][1])

    def test_manager_preflights_only_retained_mpeg_pid_from_unicast_relay(self):
        video = ElementaryStream(257, 0x1B, "video", "H.264/AVC", (), (), (),
                                 None, None)
        discarded = ElementaryStream(
            258, 0x03, "audio", "MPEG-1 Audio", (), (), (), None, "en", 1)
        retained = ElementaryStream(
            259, 0x03, "audio", "MPEG-1 Audio", (), (), (), None, "en", 2)
        topology = Topology(
            1, 42, 256, 257, video, (discarded, retained),
            (video, discarded, retained))
        config = {"baseDir": self.directory.name, "multiviewChannels": [{
            "id": "test", "transcode_mode": "passthrough",
            "input": {"mode": "unicast", "udp_port": 5000},
            "audio": {"discard_first_audio": True},
        }]}
        config_path = os.path.join(self.directory.name, "mvc.json")
        with open(config_path, "w", encoding="utf-8") as config_file:
            json.dump(config, config_file)
        events = []
        commands = []

        class CaptureRecovery:
            def __init__(self, channel_id, plugin, args, build_commands, out,
                         topology_monitor_factory=None):
                commands.extend(build_commands(topology).values())

            def step(self):
                avpipeline.signal.getsignal(avpipeline.signal.SIGTERM)(None, None)

            def close(self):
                pass

        original_build_shaka_command = avpipeline.build_shaka_command

        def capture_shaka(*args, **kwargs):
            events.append("shaka")
            return original_build_shaka_command(*args, **kwargs)

        def fake_probe(command, **kwargs):
            events.append("ffprobe")
            return subprocess.CompletedProcess(
                command, 0,
                stdout=json.dumps({"streams": [
                    {"id": "0x0103", "codec_name": "mp3"}]}),
                stderr="")

        with patch.object(avpipeline, "JSON_FILE", config_path), \
                patch.object(avpipeline, "LOG_DIR", self.directory.name), \
                patch.object(avpipeline, "_unicast_relay_port",
                             return_value=53123), \
                patch.object(avpipeline, "InputRecovery", CaptureRecovery), \
                patch.object(avpipeline, "build_shaka_command",
                             side_effect=capture_shaka), \
                patch("avpipeline.shutil.which",
                      return_value="/usr/bin/ffprobe"), \
                patch("avpipeline.subprocess.run",
                      side_effect=fake_probe) as run, \
                patch.object(avpipeline.time, "sleep"):
            avpipeline.run_manager_loop("test")

        self.assertEqual(events, ["ffprobe", "shaka"])
        self.assertEqual(run.call_count, 1)
        probe_command = run.call_args.args[0]
        self.assertIn("i:259", probe_command)
        self.assertEqual(probe_command[-1], "udp://127.0.0.1:53123")
        self.assertNotIn("udp://127.0.0.1:5000", probe_command)
        self.assertEqual(len(commands), 1)
        self.assertTrue(any("stream=2" in argument
                            for argument in commands[0]))

    def test_workers_stop_before_revalidation_after_simple_topology_change(self):
        first, changed = ("first",), ("changed",)
        events = []
        discoveries = []

        def discover(_plugin, _args):
            discoveries.append(None)
            return first if len(discoveries) == 1 else changed

        def build(topology):
            events.append(("validate", topology))
            return {"shaka": ["packager"]}

        class FakeSupervisor:
            input_lost = False

            def __init__(self, _channel, _commands, _out):
                pass

            def step(self, _now):
                pass

            def close(self):
                events.append(("stop", first))

        recovery = InputRecovery(
            "test", "file", ["input.ts"], build, self.output,
            discoverer=discover, supervisor_factory=FakeSupervisor)
        try:
            recovery.step(now=0)
            recovery.step(now=30)
            self.assertNotIn(("validate", changed), events)
            recovery.step(now=30 + avpipeline.TOPOLOGY_STABILITY_SEC)
            self.assertLess(events.index(("stop", first)),
                           events.index(("validate", changed)))
        finally:
            recovery.close()

    def test_workers_stop_before_revalidation_after_monitored_topology_change(self):
        first, changed = ("first",), ("changed",)
        events = []
        monitors = []

        class FakeMonitor:
            def __init__(self, *_args, **_kwargs):
                self.event = None
                monitors.append(self)

            def poll(self):
                event, self.event = self.event, None
                return event

            def close(self):
                pass

        class FakeSupervisor:
            input_lost = False

            def __init__(self, _channel, _commands, _out):
                pass

            def step(self):
                pass

            def close(self):
               events.append(("stop", first))

        def build(topology):
            events.append(("validate", topology))
            return {"shaka": ["packager"]}

        recovery = InputRecovery(
            "test", "ip", [], build, self.output,
            supervisor_factory=FakeSupervisor,
            topology_monitor_factory=FakeMonitor)
        try:
            recovery.step(now=0)
            monitors[0].event = TopologyMonitorEvent(first, None)
            recovery.step(now=1)
            monitors[0].event = TopologyMonitorEvent(changed, None)
            recovery.step(now=2)
            self.assertNotIn(("validate", changed), events)
            monitors[0].event = TopologyMonitorEvent(changed, None)
            recovery.step(now=2 + avpipeline.TOPOLOGY_STABILITY_SEC)
            self.assertLess(events.index(("stop", first)),
                            events.index(("validate", changed)))
        finally:
            recovery.close()

    def test_unicast_input_cannot_share_packager_port(self):
        config = {"multiviewChannels": [{
            "id": "test", "transcode_mode": "transcode",
            "input": {"mode": "unicast", "udp_port": 12000},
        }]}
        with patch.object(avpipeline, "load_config", return_value=config), \
                patch.object(avpipeline.subprocess, "Popen") as popen, \
                self.assertRaises(SystemExit):
            avpipeline.start_tasks()
        popen.assert_not_called()

    def _run_manager_with_topology(self, channel):
        config = {
            "baseDir": self.directory.name,
            "localMulticastAddr": "192.0.2.25",
            "multiviewChannels": [channel],
        }
        config_path = os.path.join(self.directory.name, "mvc.json")
        with open(config_path, "w", encoding="utf-8") as config_file:
            json.dump(config, config_file)

        video = ElementaryStream(257, 0x1B, "video", "H.264/AVC", (), (), (),
                                 None, None)
        audio = ElementaryStream(
            258, 0x0F, "audio", "AAC", (), (), (), None, "en", 1)
        audio2 = ElementaryStream(
            259, 0x0F, "audio", "AAC", (), (), (), None, "en", 2)
        topology = Topology(
            1, 42, 256, 257, video, (audio, audio2),
            (video, audio, audio2))
        events = []

        def discover(plugin, args):
            events.append(("topology", plugin, args))
            return topology

        class FakeSupervisor:
            input_lost = False

            def __init__(self, channel_id, commands, out):
                self.commands = commands
                events.append(("configured", commands))

            def step(self, now):
                events.append(("launch", self.commands))

            def close(self):
                pass

        class RecoveryAdapter:
            def __init__(self, channel_id, plugin, args, build_commands, out,
                         topology_monitor_factory=None):
                expected_monitor = (
                    avpipeline.TopologyMonitor
                    if resolve_transcode_mode(channel) == "transcode" else None)
                assert topology_monitor_factory is expected_monitor
                self.recovery = InputRecovery(
                    channel_id, plugin, args, build_commands, out,
                    discoverer=discover, supervisor_factory=FakeSupervisor)

            def step(self):
                self.recovery.step(now=0)

            def close(self):
                self.recovery.close()

        def stop_loop(_delay):
            avpipeline.signal.getsignal(avpipeline.signal.SIGTERM)(None, None)

        with patch.object(avpipeline, "JSON_FILE", config_path), \
                patch.object(avpipeline, "LOG_DIR", self.directory.name), \
                patch.object(avpipeline.subprocess, "run") as run, \
                patch.object(avpipeline, "InputRecovery", RecoveryAdapter), \
                patch.object(avpipeline.time, "sleep", side_effect=stop_loop):
            avpipeline.run_manager_loop(channel["id"])
        run.assert_not_called()
        return events

    def test_manager_passthrough_uses_direct_shaka_only_despite_encoder_settings(self):
        events = self._run_manager_with_topology({
            "id": "test", "input": {
                "source": "udp://@239.1.1.1:5000?buffer_size=65536&localaddr=192.0.2.9",
            },
            "transcode_mode": "passthrough",
            "video": {"encoder": {"opaque": "invalid"}},
            "audio": {"encoder": ["opaque", "invalid"]},
            "packager": {"udp_port": 1234},
        })

        self.assertEqual([event[0] for event in events],
                         ["topology", "configured", "launch"])
        commands = events[-1][1]
        self.assertEqual(tuple(commands), ("shaka",))
        descriptors = [arg for arg in commands["shaka"] if arg.startswith("in=")]
        self.assertEqual(len(descriptors), 3)
        for descriptor in descriptors:
            source = urlsplit(descriptor.split(",", 1)[0].removeprefix("in="))
            self.assertEqual((source.scheme, source.netloc),
                             ("udp", "239.1.1.1:5000"))
            self.assertCountEqual(
                parse_qsl(source.query),
                [("buffer_size", "65536"), ("reuse", "1"),
                 ("interface", "192.0.2.25")])
        self.assertFalse(any("127.0.0.1" in arg for arg in descriptors))

    def test_manager_transcode_defaults_encoders_and_builds_loopback_commands(self):
        events = self._run_manager_with_topology({
            "id": "test", "input": {"source": "udp://@239.1.1.1:5000"},
            "transcode_mode": "transcode",
            "video": {"average_bitrate": 20000000, "gop_size": 60,
                      "keyint_min": 45},
            "packager": {"udp_port": 1234},
        })

        self.assertEqual([event[0] for event in events],
                         ["topology", "configured", "launch"])
        commands = events[-1][1]
        self.assertEqual(tuple(commands), ("shaka", "ffmpeg"))
        ffmpeg = commands["ffmpeg"]
        self.assertEqual(ffmpeg[ffmpeg.index("-c:v") + 1], "libx264")
        self.assertEqual(ffmpeg[ffmpeg.index("-c:a") + 1], "aac")
        self.assertEqual(ffmpeg[ffmpeg.index("-b:v") + 1], "20000000")
        self.assertEqual(ffmpeg[ffmpeg.index("-g:v") + 1], "60")
        self.assertEqual(ffmpeg[ffmpeg.index("-keyint_min:v") + 1], "45")
        self.assertEqual(
            ffmpeg[ffmpeg.index("-i") + 1],
            "udp://@239.1.1.1:5000?localaddr=192.0.2.25"
            "&pkt_size=1316&overrun_nonfatal=1&fifo_size=132979")
        self.assertNotIn("pipe:0", ffmpeg)
        mapped = [ffmpeg[index + 1] for index, value in enumerate(ffmpeg[:-1])
                  if value == "-map"]
        self.assertEqual(mapped, ["0:i:257", "0:i:258", "0:i:259"])
        descriptors = [arg for arg in commands["shaka"] if arg.startswith("in=")]
        self.assertEqual(len(descriptors), 3)
        self.assertTrue(all("in=udp://127.0.0.1:1234," in arg
                            for arg in descriptors))
        self.assertEqual(ffmpeg[-1], "udp://127.0.0.1:1234?pkt_size=1316")

    def test_manager_applies_grouped_settings_to_both_workers(self):
        events = self._run_manager_with_topology({
            "id": "test", "transcode_mode": "transcode",
            "input": {"source": "udp://@239.1.1.1:5000"},
            "video": {
                "encoder": "libx265", "average_bitrate": 20000000,
                "gop_size": 48, "keyint_min": 24,
                "debug_ffmpeg_timestamps": True,
            },
            "audio": {"encoder": "opus", "discard_first_audio": True},
            "packager": {
                "segment_duration": 6, "live_window_size": 12,
                "preserved_segments_outside_live_window": 9, "udp_port": 2345,
            },
        })

        commands = events[-1][1]
        ffmpeg = commands["ffmpeg"]
        for option, expected in (
                ("-c:v", "libx265"), ("-c:a", "opus"),
                ("-b:v", "20000000"), ("-g:v", "48"),
                ("-keyint_min:v", "24"), ("-progress", "pipe:2")):
            self.assertEqual(ffmpeg[ffmpeg.index(option) + 1], expected)
        self.assertIn("fifo_size=132979", ffmpeg[ffmpeg.index("-i") + 1])
        self.assertEqual(
            [ffmpeg[index + 1] for index, value in enumerate(ffmpeg[:-1])
             if value == "-map"],
            ["0:i:257", "0:i:259"],
        )
        self.assertEqual(ffmpeg[-1], "udp://127.0.0.1:2345?pkt_size=1316")

        shaka = commands["shaka"]
        for option, expected in (
                ("--segment_duration", "6"),
                ("--time_shift_buffer_depth", "72"),
                ("--preserved_segments_outside_live_window", "9")):
            self.assertEqual(shaka[shaka.index(option) + 1], expected)
        descriptors = [arg for arg in shaka if arg.startswith("in=")]
        self.assertEqual(len(descriptors), 2)
        self.assertIn("in=udp://127.0.0.1:2345,stream=1", descriptors[1])
        self.assertIn("hls_name=audio-2", descriptors[1])

    def test_manager_shared_audio_selection_in_both_modes(self):
        for mode in ("transcode", "passthrough"):
            for option in (None, False, True):
                with self.subTest(mode=mode, discard_first_audio=option):
                    channel = {
                        "id": "test", "input": {"source": "udp://@239.1.1.1:5000"},
                        "transcode_mode": mode, "packager": {"udp_port": 1234},
                    }
                    if option is not None:
                        channel["audio"] = {"discard_first_audio": option}
                    events = self._run_manager_with_topology(channel)
                    commands = events[-1][1]
                    self.assertEqual(commands["shaka"][-2:], [
                        "--mpd_output",
                        os.path.join(self.directory.name, "test", "test.mpd"),
                    ])
                    expected = ["0:i:257", "0:i:259"] if option else [
                        "0:i:257", "0:i:258", "0:i:259"]

                    if mode == "transcode":
                        self.assertEqual(tuple(commands), ("shaka", "ffmpeg"))
                        ffmpeg = commands["ffmpeg"]
                        mapped = [
                            ffmpeg[index + 1]
                            for index, value in enumerate(ffmpeg[:-1])
                            if value == "-map"
                        ]
                        self.assertEqual(mapped, expected)
                    else:
                        self.assertEqual(tuple(commands), ("shaka",))

                    descriptors = [
                        arg for arg in commands["shaka"]
                        if arg.startswith("in=")]
                    expected_descriptor_count = 2 if option else 3
                    self.assertEqual(len(descriptors), expected_descriptor_count)
                    audio_descriptors = [
                        arg for arg in descriptors if "_audio-" in arg]
                    expected_names = (
                        ["_audio-2"] if option
                        else ["_audio-1", "_audio-2"])
                    for name in expected_names:
                        self.assertTrue(any(name in arg for arg in audio_descriptors))
                    if option:
                        self.assertFalse(any("_audio-1" in arg
                                             for arg in audio_descriptors))
                        expected_audio_index = "stream=2" if mode == "passthrough" \
                            else "stream=1"
                        self.assertTrue(any(
                            "_audio-2" in arg and expected_audio_index in arg
                            for arg in audio_descriptors))

    def test_manager_rejects_invalid_mode_and_encoders_before_startup(self):
        channel = {"id": "test", "input": {"source": "udp://239.1.1.1:5000"}}
        invalid_channels = [
            ("missing mode", dict(channel)),
            ("invalid mode", {**channel, "transcode_mode": "invalid"}),
        ]
        for section in ("video", "audio"):
            unsupported_name = (
                "hevc" if section == "video" else "vorbis")
            for value in (None, "", "   ", "NoNe", "copy", unsupported_name):
                invalid_channels.append((
                    f"{section}.encoder={value!r}",
                    {**channel, "transcode_mode": "transcode",
                     section: {"encoder": value}},
                ))

        config_path = os.path.join(self.directory.name, "mvc.json")
        for description, invalid_channel in invalid_channels:
            with self.subTest(configuration=description):
                config = {
                    "baseDir": self.directory.name,
                    "multiviewChannels": [invalid_channel],
                }
                with open(config_path, "w", encoding="utf-8") as config_file:
                    json.dump(config, config_file)

                with patch.object(avpipeline, "JSON_FILE", config_path), \
                        patch.object(avpipeline, "source_input") as source_input, \
                        patch.object(avpipeline, "InputRecovery") as recovery, \
                        patch.object(avpipeline, "TopologyMonitor") as monitor, \
                        self.assertRaises(SystemExit) as exit_error:
                    avpipeline.run_manager_loop("test")

                self.assertEqual(exit_error.exception.code, 1)
                source_input.assert_not_called()
                recovery.assert_not_called()
                monitor.assert_not_called()

    def test_manager_rejects_non_boolean_discard_first_audio(self):
        for value in (None, 1, "true"):
            with self.subTest(value=value):
                config = {
                    "baseDir": self.directory.name,
                    "multiviewChannels": [{
                        "id": "test", "input": {"source": "udp://239.1.1.1:5000"},
                        "transcode_mode": "passthrough",
                        "audio": {"discard_first_audio": value},
                    }],
                }
                config_path = os.path.join(self.directory.name, "mvc.json")
                with open(config_path, "w", encoding="utf-8") as config_file:
                    json.dump(config, config_file)

                with patch.object(avpipeline, "JSON_FILE", config_path), \
                        patch.object(avpipeline, "InputRecovery") as recovery, \
                        self.assertRaises(SystemExit):
                    avpipeline.run_manager_loop("test")

                recovery.assert_not_called()

    def test_source_url_maps_to_one_tSDuck_input(self):
        self.assertEqual(topology_input("udp://@239.1.1.1:5000"),
                         ("ip", ["239.1.1.1:5000"]))
        self.assertEqual(topology_input("file:///tmp/input.ts"),
                         ("file", ["/tmp/input.ts"]))

    def test_source_input_preserves_shaka_source_and_normalizes_ffmpeg_source(self):
        source = (
            "udp://@239.1.1.1:5000?buffer_size=65536&localaddr=192.0.2.9"
            "&timeout=1000000"
        )
        source_info = avpipeline.source_input(source, "192.0.2.25")

        self.assertEqual(source_info["source"], source)
        self.assertEqual(
            source_info["ffmpeg"],
            avpipeline.normalize_source_url(source, "192.0.2.25"),
        )

    def test_multicast_source_input_keeps_tsduck_local_address_option(self):
        source_info = avpipeline.source_input(
            "udp://@239.1.1.1:5000?buffer_size=65536&localaddr=192.0.2.9",
            "192.0.2.25",
        )

        self.assertEqual(
            source_info["topology"],
            ("ip", ["239.1.1.1:5000", "--local-address", "192.0.2.25"]),
        )

    def test_file_and_udp_unicast_source_input_omit_multicast_options(self):
        sources = (
            ("file:///tmp/input.ts", ("file", ["/tmp/input.ts"])),
            ("udp://@192.0.2.10:5000?reuse=1",
             ("ip", ["192.0.2.10:5000"])),
        )
        for source, expected_topology in sources:
            with self.subTest(source=source):
                source_info = avpipeline.source_input(source, "192.0.2.25")
                self.assertEqual(source_info["topology"], expected_topology)
                self.assertNotIn("--local-address", source_info["topology"][1])
                self.assertEqual(source_info["source"], source)

    def test_ffmpeg_transcode_command_uses_normalized_consumer_source(self):
        source = "udp://@239.1.1.1:5000?buffer_size=65536&localaddr=192.0.2.9"
        source_info = avpipeline.source_input(source, "192.0.2.25")
        video = type("Video", (), {"pid": 256})()
        topology = type("Topology", (), {"video": video, "audio": ()})()

        command = avpipeline.build_ffmpeg_command(
            source_info["ffmpeg"],
            avpipeline.select_audio_streams(topology), 1234
        )

        self.assertEqual(
            command[command.index("-i") + 1],
            source_info["ffmpeg"]
            + "&pkt_size=1316&overrun_nonfatal=1&fifo_size=65536")
        self.assertNotEqual(source_info["ffmpeg"], source)

    def test_multicast_source_normalization_sets_authoritative_localaddr(self):
        normalize = getattr(avpipeline, "normalize_source_url", None)
        self.assertTrue(callable(normalize),
                        "multicast input needs a shared source-normalization seam")
        source = ("udp://@239.1.1.1:5000?buffer_size=65536&localaddr=192.0.2.9"
                  "&ttl=4&empty=")
        normalized = normalize(source, "192.0.2.25")

        parts = urlsplit(normalized)
        query = parse_qsl(parts.query, keep_blank_values=True)
        self.assertEqual((parts.scheme, parts.netloc, parts.path),
                         ("udp", "@239.1.1.1:5000", ""))
        self.assertEqual([value for key, value in query if key == "localaddr"],
                         ["192.0.2.25"])
        self.assertEqual([(key, value) for key, value in query if key != "localaddr"],
                         [("buffer_size", "65536"), ("ttl", "4"), ("empty", "")])

    def test_non_multicast_sources_need_no_local_multicast_address(self):
        normalize = getattr(avpipeline, "normalize_source_url", None)
        self.assertTrue(callable(normalize),
                        "source normalization must be available for all input kinds")
        sources = (
            "udp://@192.0.2.10:5000?reuse=1",
            "file:///tmp/input.ts",
            "239.1.1.1:5000?buffer_size=65536",
        )
        for source in sources:
            with self.subTest(source=source):
                normalized = normalize(source, None)
                self.assertEqual(normalized, source)
                self.assertNotIn("localaddr", urlsplit(normalized).query)

    def test_non_multicast_sources_ignore_invalid_local_multicast_address(self):
        normalize = getattr(avpipeline, "normalize_source_url", None)
        self.assertTrue(callable(normalize),
                        "source normalization must be available for all input kinds")
        for source in ("udp://@192.0.2.10:5000", "file:///tmp/input.ts",
                       "input.ts"):
            with self.subTest(source=source):
                self.assertEqual(normalize(source, "not-an-ip"), source)

    def test_multicast_requires_valid_local_ipv4_configuration(self):
        normalize = getattr(avpipeline, "normalize_source_url", None)
        self.assertTrue(callable(normalize),
                        "multicast input needs a shared source-normalization seam")
        for address in (None, "not-an-ip", "2001:db8::1", "192.0.2.256"):
            with self.subTest(local_multicast_addr=address), \
                    self.assertRaisesRegex(ValueError, "(?i)local.?multicast.?addr|IPv4"):
                normalize("udp://@239.1.1.1:5000", address)

    def test_ffmpeg_exit_does_not_infer_source_loss_for_independent_input(self):
        first = ("topology-1",)
        discovered = []

        def discover(plugin, args):
            discovered.append((plugin, args))
            if len(discovered) == 1:
                raise TopologyError("expected exactly one complete PAT and PMT")
            return first

        recovery = InputRecovery(
            "test", "ip", ["239.1.1.1:5000"],
            lambda topology: {"shaka": ["packager", str(topology)],
                              "ffmpeg": ["ffmpeg", str(topology)]},
            self.output, discoverer=discover,
            supervisor_factory=lambda channel, commands, out:
                ChannelSupervisor(channel, commands, out,
                                  popen=lambda command, **kwargs:
                                      FakeProcess(command, self.events)))
        recovery.step(now=0)
        self.assertEqual(recovery.state, "waiting")
        recovery.step(now=2)
        self.assertEqual(len(discovered), 1)
        recovery.step(now=3)
        self.assertEqual(recovery.state, "running")
        self.assertEqual(len(self.events), 2)

        recovery.supervisor.workers["ffmpeg"]["proc"].returncode = 1
        recovery.step(now=4)
        self.assertEqual(recovery.state, "running")
        self.assertFalse(recovery.supervisor.input_lost)
        self.assertEqual(len(discovered), 2)
        retry_at = recovery.supervisor.workers["ffmpeg"]["next_retry_ts"]
        recovery.step(now=retry_at)
        self.assertEqual(recovery.state, "running")
        self.assertEqual(len(discovered), 2)
        self.assertEqual([event[1] for event in self.events
                          if event[0] == "start"],
                         ["packager", "ffmpeg", "ffmpeg"])
        recovery.close()

    def test_transcode_mode_rebuilds_workers_when_topology_changes(self):
        first, changed = ("topology-1",), ("topology-2",)
        discovered = []

        def discover(plugin, args):
            discovered.append(True)
            return first if len(discovered) == 1 else changed

        recovery = InputRecovery(
            "test", "ip", ["239.1.1.1:5000"],
            lambda topology: {"shaka": ["packager", str(topology)],
                              "ffmpeg": ["ffmpeg", str(topology)]},
            self.output, discoverer=discover,
            supervisor_factory=lambda channel, commands, out:
                ChannelSupervisor(channel, commands, out,
                                  popen=lambda command, **kwargs:
                                      FakeProcess(command, self.events)))
        recovery.step(now=0)
        self.assertEqual(recovery.state, "running")
        recovery.step(now=avpipeline.TRANSCODE_TOPOLOGY_PROBE_INTERVAL_SEC)
        self.assertEqual(recovery.topology, first)
        self.assertEqual(len(discovered), 2)
        self.assertEqual(
            [event[1] for event in self.events if event[0] == "start"],
            ["packager", "ffmpeg"])

        recovery.step(
            now=avpipeline.TRANSCODE_TOPOLOGY_PROBE_INTERVAL_SEC
            + avpipeline.TOPOLOGY_STABILITY_SEC - 0.1)
        self.assertEqual(recovery.topology, first)
        self.assertEqual(len(discovered), 2)

        recovery.step(
            now=avpipeline.TRANSCODE_TOPOLOGY_PROBE_INTERVAL_SEC
            + avpipeline.TOPOLOGY_STABILITY_SEC)

        self.assertEqual(recovery.topology, changed)
        self.assertEqual(len(discovered), 3)
        self.assertEqual([event[1] for event in self.events
                          if event[0] == "start"],
                         ["packager", "ffmpeg", "packager", "ffmpeg"])
        self.assertEqual([event[1] for event in self.events
                          if event[0] == "terminate"],
                         ["ffmpeg", "packager"])
        self.assertIn(
            "changes: ('topology-1',) -> ('topology-2',)",
            self.output.getvalue())
        recovery.close()

    def test_background_topology_update_rebuilds_workers(self):
        first, changed = ("topology-1",), ("topology-2",)
        monitors = []
        process_records = []
        reaped_processes = []

        class TrackedProcess(FakeProcess):
            def wait(self, timeout=None):
                result = super().wait(timeout)
                reaped_processes.append(self.pid)
                return result

        class FakeMonitor:
            def __init__(self, plugin, args, initial_topology, out_fp=None):
                self.event = None
                self.closed = False
                self.stdout = None
                monitors.append(self)

            def poll(self):
                event, self.event = self.event, None
                return event

            def close(self):
                self.closed = True

        def popen(command, **kwargs):
            process = TrackedProcess(command, self.events)
            process_records.append(
                (threading.get_ident(), command[0], process))
            return process

        recovery = InputRecovery(
            "test", "ip", ["239.1.1.1:5000"],
            lambda topology: {"shaka": ["packager", str(topology)],
                              "ffmpeg": ["ffmpeg", str(topology)]},
            self.output, discoverer=lambda plugin, args: first,
            supervisor_factory=lambda channel, commands, out:
                ChannelSupervisor(channel, commands, out, popen=popen),
            topology_monitor_factory=FakeMonitor)
        recovery.step(now=0)
        self.assertIsNone(monitors[0].stdout)
        monitors[0].event = TopologyMonitorEvent(first, None)
        recovery.step(now=1)
        deadline = time.monotonic() + 2
        while len([event for event in self.events if event[0] == "start"]) < 2 \
                and time.monotonic() < deadline:
            time.sleep(0.01)
        recovery.step(now=1.5)
        self.assertEqual(recovery.topology, first)
        self.assertIsNotNone(recovery.supervisor)
        self.assertEqual([event[1] for event in self.events if event[0] == "start"],
                         ["packager", "ffmpeg"])
        first_worker_thread = recovery.worker_thread
        self.assertIsNotNone(first_worker_thread)
        self.assertNotEqual(first_worker_thread.ident, threading.get_ident())
        self.assertIn("transcode-worker", first_worker_thread.name)
        self.assertIsNone(monitors[0].stdout)
        self.assertEqual(
            [(thread_id, name) for thread_id, name, _ in process_records],
            [(first_worker_thread.ident, "packager"),
             (first_worker_thread.ident, "ffmpeg")])
        monitors[0].event = TopologyMonitorEvent(first, None)
        recovery.step(now=1.5)
        self.assertIs(recovery.worker_thread, first_worker_thread)
        self.assertEqual(len(process_records), 2)
        monitors[0].event = TopologyMonitorEvent(changed, None)
        recovery.step(now=2)
        self.assertIs(recovery.worker_thread, first_worker_thread)
        self.assertEqual(len(process_records), 2)
        self.assertIn("topology candidate pending", self.output.getvalue())

        monitors[0].event = TopologyMonitorEvent(first, None)
        recovery.step(now=2.5)
        self.assertIs(recovery.worker_thread, first_worker_thread)
        self.assertIn("topology candidate reverted", self.output.getvalue())

        monitors[0].event = TopologyMonitorEvent(changed, None)
        recovery.step(now=3)
        recovery.step(
            now=3 + avpipeline.TOPOLOGY_STABILITY_SEC - 0.1)
        self.assertIs(recovery.worker_thread, first_worker_thread)
        self.assertEqual(len(process_records), 2)

        recovery.step(
            now=3 + avpipeline.TOPOLOGY_STABILITY_SEC)
        deadline = time.monotonic() + 2
        while len([event for event in self.events if event[0] == "start"]) < 4 \
                and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(recovery.topology, changed)
        self.assertFalse(first_worker_thread.is_alive())
        self.assertIsNot(recovery.worker_thread, first_worker_thread)
        self.assertEqual(len(monitors), 1)
        self.assertFalse(monitors[0].closed)
        self.assertEqual(recovery.supervisor.commands["ffmpeg"],
                         ["ffmpeg", str(changed)])
        replacement_worker_thread = recovery.worker_thread
        self.assertEqual([event[1] for event in self.events
                          if event[0] == "start"],
                         ["packager", "ffmpeg", "packager", "ffmpeg"])
        self.assertEqual(
            [(thread_id, name) for thread_id, name, _ in process_records],
            [(first_worker_thread.ident, "packager"),
             (first_worker_thread.ident, "ffmpeg"),
             (replacement_worker_thread.ident, "packager"),
             (replacement_worker_thread.ident, "ffmpeg")])
        self.assertEqual([event[1] for event in self.events
                          if event[0] == "terminate"],
                         ["ffmpeg", "packager"])
        self.assertIn("input topology stable for 3s",
                      self.output.getvalue())
        recovery.close()
        self.assertEqual(
            set(reaped_processes),
            {process.pid for _, _, process in process_records})
        self.assertTrue(monitors[0].closed)

    def test_timestamp_discontinuity_restarts_ffmpeg_with_shaka_running(self):
        topology = ("stable-topology",)
        monitors = []
        ffmpeg_commands = []
        with tempfile.TemporaryDirectory() as output_dir:
            class FakeMonitor:
                def __init__(self, plugin, args, initial_topology, out_fp=None):
                    self.event = None
                    self.closed = False
                    monitors.append(self)

                def poll(self):
                    event, self.event = self.event, None
                    return event

                def close(self):
                    self.closed = True

            def commands(current_topology):
                init_segment = os.path.join(output_dir, "test_video_g1_init.mp4")
                return {
                    "shaka": [
                        "packager",
                        "in=udp://127.0.0.1:12000,stream=video,"
                        f"init_segment={init_segment}",
                    ],
                    "ffmpeg": [
                        "ffmpeg", str(current_topology), "-f", "mpegts",
                        "udp://127.0.0.1:12000",
                    ],
                }

            def popen(command, **kwargs):
                ffmpeg_commands.append(list(command))
                return FakeProcess(command, self.events)

            recovery = InputRecovery(
                "test", "ip", [], commands, self.output,
                discoverer=lambda plugin, args: topology,
                supervisor_factory=lambda channel, worker_commands, out:
                    ChannelSupervisor(
                        channel, worker_commands, out,
                        popen=popen),
                topology_monitor_factory=FakeMonitor)
            try:
                recovery.step(now=0)
                monitors[0].event = TopologyMonitorEvent(topology, None)
                recovery.step(now=1)
                deadline = time.monotonic() + 2
                while len([event for event in self.events if event[0] == "start"]) < 2 \
                        and time.monotonic() < deadline:
                    time.sleep(0.01)

                first_supervisor = recovery.supervisor
                first_worker_thread = recovery.worker_thread
                shaka_process = first_supervisor.workers["shaka"]["proc"]
                ffmpeg_process = first_supervisor.workers["ffmpeg"]["proc"]
                generation = first_supervisor.commands["shaka"][1]
                first_supervisor.timestamp_discontinuity_detected.set()
                deadline = time.monotonic() + 2
                while len([event for event in self.events if event[0] == "start"]) < 3 \
                        and time.monotonic() < deadline:
                    time.sleep(0.01)

                self.assertTrue(first_worker_thread.is_alive())
                self.assertIs(recovery.supervisor, first_supervisor)
                self.assertIs(
                    first_supervisor.workers["shaka"]["proc"], shaka_process)
                self.assertIsNot(
                    first_supervisor.workers["ffmpeg"]["proc"], ffmpeg_process)
                self.assertEqual(
                    first_supervisor.commands["shaka"][1], generation)
                self.assertIn(
                    ("-mpegts_flags", "+initial_discontinuity"),
                    list(zip(ffmpeg_commands[-1], ffmpeg_commands[-1][1:])))
                self.assertEqual(os.listdir(output_dir), [])
                self.assertEqual(len(monitors), 1)
                self.assertFalse(monitors[0].closed)
                self.assertIn(
                    "timestamp discontinuity; restarting FFmpeg only",
                    self.output.getvalue())
            finally:
                recovery.close()

    def test_background_psi_version_only_update_preserves_workers(self):
        video = ElementaryStream(
            257, 0, "video", "H.264/AVC", (), (), (), None, None)
        first = Topology(1, 42, 256, 257, video, (), (video,), 0, 0)
        versioned = first._replace(pat_version=1, pmt_version=1)
        monitors = []

        class FakeMonitor:
            def __init__(self, plugin, args, initial_topology, out_fp=None):
                self.event = None
                monitors.append(self)

            def poll(self):
                event, self.event = self.event, None
                return event

            def close(self):
                pass

        recovery = InputRecovery(
            "test", "ip", ["239.1.1.1:5000"],
            lambda topology: {"shaka": ["packager", str(topology)],
                              "ffmpeg": ["ffmpeg", str(topology)]},
            self.output, discoverer=lambda plugin, args: first,
            supervisor_factory=lambda channel, commands, out:
                ChannelSupervisor(
                    channel, commands, out,
                    popen=lambda command, **kwargs:
                        FakeProcess(command, self.events)),
            topology_monitor_factory=FakeMonitor)
        try:
            recovery.step(now=0)
            monitors[0].event = TopologyMonitorEvent(first, None)
            recovery.step(now=1)
            deadline = time.monotonic() + 2
            while len([event for event in self.events if event[0] == "start"]) < 2 \
                    and time.monotonic() < deadline:
                time.sleep(0.01)

            supervisor = recovery.supervisor
            worker_pids = {
                name: state["pid"]
                for name, state in supervisor.workers.items()}
            monitors[0].event = TopologyMonitorEvent(versioned, None)
            recovery.step(now=2)

            self.assertIs(recovery.supervisor, supervisor)
            self.assertEqual(recovery.topology, versioned)
            self.assertEqual(
                {name: state["pid"]
                 for name, state in supervisor.workers.items()},
                worker_pids)
            self.assertEqual(
                [event[1] for event in self.events if event[0] == "start"],
                ["packager", "ffmpeg"])
            self.assertNotIn("input topology changed", self.output.getvalue())
            self.assertIn("PSI topology updated; media topology unchanged",
                          self.output.getvalue())
        finally:
            recovery.close()

    def test_worker_thread_retires_output_before_replacement_start(self):
        first, changed = ("topology-1",), ("topology-2",)
        starts = []
        with tempfile.TemporaryDirectory() as output_dir:
            retired = os.path.join(output_dir, "test_video_gold_init.mp4")
            with open(retired, "w", encoding="utf-8") as output_file:
                output_file.write("retired")

            def commands(topology):
                generation = "new" if topology == changed else "old"
                init_segment = os.path.join(
                    output_dir, f"test_video_g{generation}_init.mp4")
                return {
                    "shaka": ["packager",
                              f"in=udp://127.0.0.1:12000,stream=video,"
                              f"init_segment={init_segment}"],
                    "ffmpeg": ["ffmpeg", str(topology)],
                }

            class FakeMonitor:
                def __init__(self, *args, **kwargs):
                    self.event = None

                def poll(self):
                    event, self.event = self.event, None
                    return event

                def close(self):
                    pass

            def popen(command, **kwargs):
                starts.append((command[0], os.path.exists(retired)))
                return FakeProcess(command, self.events)

            recovery = InputRecovery(
                "test", "ip", ["239.1.1.1:5000"], commands, self.output,
                topology_monitor_factory=FakeMonitor,
                supervisor_factory=lambda channel, worker_commands, out:
                    ChannelSupervisor(channel, worker_commands, out, popen=popen))
            recovery.step(now=0)
            monitor = recovery.topology_monitor
            monitor.event = TopologyMonitorEvent(first, None)
            recovery.step(now=1)
            deadline = time.monotonic() + 2
            while len(starts) < 2 and time.monotonic() < deadline:
                time.sleep(0.01)
            monitor.event = TopologyMonitorEvent(changed, None)
            recovery.step(now=2)
            self.assertEqual(len(starts), 2)
            recovery.step(
                now=2 + avpipeline.TOPOLOGY_STABILITY_SEC)
            deadline = time.monotonic() + 2
            while len(starts) < 4 and time.monotonic() < deadline:
                time.sleep(0.01)
            recovery.close()

            self.assertFalse(os.path.exists(retired))
            self.assertEqual(starts[0:2], [("packager", True), ("ffmpeg", True)])
            self.assertEqual(starts[2:4], [("packager", False), ("ffmpeg", False)])

    def test_transient_monitor_timeout_preserves_workers_and_reattaches(self):
        first = ("topology-1",)
        monitors = []
        supervisors = []
        monitor_factory_attempts = []

        class FakeMonitor:
            def __init__(self, plugin, input_args, initial_topology, **kwargs):
                self.event = None
                self.closed = False
                self.initial_topology = initial_topology
                monitors.append(self)

            def poll(self):
                event, self.event = self.event, None
                return event

            def close(self):
                self.closed = True

        def supervisor_factory(channel, commands, out):
            supervisor = ChannelSupervisor(
                channel, commands, out,
                popen=lambda command, **kwargs:
                    FakeProcess(command, self.events))
            supervisors.append(supervisor)
            return supervisor

        def monitor_factory(plugin, input_args, initial_topology, **kwargs):
            monitor_factory_attempts.append(initial_topology)
            if len(monitor_factory_attempts) == 2:
                raise TopologyUnavailableError("TSDuck reattach failed")
            return FakeMonitor(plugin, input_args, initial_topology, **kwargs)

        recovery = InputRecovery(
            "test", "ip", ["239.1.1.1:5000"],
            lambda topology: {"shaka": ["packager"],
                              "ffmpeg": ["ffmpeg", str(topology)]},
            self.output,
            supervisor_factory=supervisor_factory,
            topology_monitor_factory=monitor_factory)
        recovery.step(now=0)
        monitors[0].event = TopologyMonitorEvent(first, None)
        recovery.step(now=1)
        deadline = time.monotonic() + 2
        while len(self.events) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        active_supervisor = recovery.supervisor
        worker_pids = {
            name: state["proc"].pid
            for name, state in active_supervisor.workers.items()
        }

        monitors[0].event = TopologyMonitorEvent(
            None, TopologyUnavailableError("TSDuck receive timeout"))
        recovery.step(now=2)
        self.assertEqual(recovery.state, "running")
        self.assertTrue(monitors[0].closed)
        self.assertIs(recovery.supervisor, active_supervisor)
        self.assertEqual(
            {name: state["proc"].pid
             for name, state in active_supervisor.workers.items()},
            worker_pids)

        retry_at = recovery.next_probe_ts
        recovery.step(now=retry_at)
        self.assertEqual(recovery.state, "running")
        self.assertIsNone(recovery.topology_monitor)
        self.assertIs(recovery.supervisor, active_supervisor)
        self.assertEqual(
            {name: state["proc"].pid
             for name, state in active_supervisor.workers.items()},
            worker_pids)

        retry_at = recovery.next_probe_ts
        recovery.step(now=retry_at)
        self.assertEqual(len(monitors), 2)
        self.assertEqual(monitors[1].initial_topology, first)
        self.assertIs(recovery.supervisor, active_supervisor)
        self.assertEqual(recovery.state, "running")
        monitors[1].event = TopologyMonitorEvent(first, None)
        recovery.step(now=retry_at + 0.1)
        self.assertEqual(recovery.supervisor, active_supervisor)
        self.assertEqual(
            {name: state["proc"].pid
             for name, state in active_supervisor.workers.items()},
            worker_pids)
        recovery.close()

    def test_topology_snapshots_retain_psi_versions(self):
        pat_v0 = ('<PAT transport_stream_id="1" version="0"><service '
                  'service_id="1" program_map_PID="256"/></PAT>')
        pmt_v0 = ('<PMT service_id="1" version="0" PCR_PID="257">'
                  '<metadata PID="256"/><component elementary_PID="257" '
                  'stream_type="0x1B"/></PMT>')
        pmt_v1 = pmt_v0.replace('version="0"', 'version="1"')
        from ts_topology import parse_topology_xml
        self.assertNotEqual(
            parse_topology_xml(f"<tsduck>{pat_v0}{pmt_v0}</tsduck>"),
            parse_topology_xml(f"<tsduck>{pat_v0}{pmt_v1}</tsduck>"))

    def test_tstoprocessor_is_started_in_manager_process_and_drops_media(self):
        created = []

        class FakeProcessor:
            def __init__(self, report):
                self.done = threading.Event()
                self.pid = os.getpid()
                created.append(self)

            def start(self):
                self.started_in = threading.get_ident()

            def waitForTermination(self):
                self.done.wait()

            def abort(self):
                self.done.set()

            def registerEventHandler(self, *args):
                pass

            def delete(self):
                pass

        class FakeReport:
            def delete(self):
                pass

        class FakeTSDuck:
            class AbstractPluginEventHandler:
                def __init__(self):
                    pass

                def delete(self):
                    pass

            @staticmethod
            def NullReport():
                return FakeReport()

            DuckContext = staticmethod(lambda report: FakeReport())
            SectionFile = staticmethod(lambda duck: FakeReport())
            TSProcessor = FakeProcessor

        manager_thread = threading.get_ident()
        with patch("ts_topology._load_tsduck", return_value=FakeTSDuck()):
            monitor = avpipeline.TopologyMonitor(
                "file", ["input.ts"], stale_timeout=30)
            try:
                self.assertEqual(created[0].started_in, manager_thread)
                self.assertEqual(created[0].pid, os.getpid())
                self.assertEqual(created[0].output, ["drop"])
                self.assertFalse(any(
                    child.name == "tsduck-input-pipeline"
                    for child in multiprocessing.active_children()))
            finally:
                monitor.close()

    def test_passthrough_probes_loss_and_restarts_only_after_topology_rediscovery(self):
        first, changed = ("topology-1",), ("topology-2",)
        discovered = []

        def discover(plugin, args):
            discovered.append((plugin, args))
            if len(discovered) == 2:
                raise TopologyUnavailableError("source unavailable")
            return first if len(discovered) == 1 else changed

        built = []

        def build(topology):
            built.append(topology)
            return {"shaka": ["packager", str(topology)]}

        recovery = InputRecovery(
            "test", "ip", [], build, self.output, discoverer=discover,
            supervisor_factory=lambda channel, commands, out:
                ChannelSupervisor(channel, commands, out,
                                  popen=lambda command, **kwargs:
                                      FakeProcess(command, self.events)))
        recovery.step(now=0)
        self.assertEqual(recovery.state, "running")
        recovery.step(now=avpipeline.SOURCE_PROBE_INTERVAL_SEC - 1)
        self.assertEqual(len(discovered), 1)

        recovery.step(now=avpipeline.SOURCE_PROBE_INTERVAL_SEC)
        self.assertEqual(recovery.state, "waiting")
        self.assertIsNone(recovery.supervisor)
        self.assertEqual(
            [event[0:2] for event in self.events],
            [("start", "packager"), ("terminate", "packager")])
        recovery.step(now=recovery.next_probe_ts - 1)
        self.assertEqual(len(discovered), 2)

        recovery.step(now=recovery.next_probe_ts)
        self.assertEqual(recovery.state, "running")
        self.assertEqual(built, [first, changed])
        self.assertEqual([event[1] for event in self.events
                          if event[0] == "start"],
                         ["packager", "packager"])
        self.assertEqual(tuple(recovery.supervisor.workers), ("shaka",))
        recovery.close()

    def test_shaka_exit_does_not_mark_direct_source_unavailable(self):
        discovered = []
        recovery = InputRecovery(
            "test", "ip", [], lambda topology: {"shaka": ["packager"]},
            self.output,
            discoverer=lambda plugin, args: discovered.append(True) or ("topology",),
            supervisor_factory=lambda channel, commands, out:
                ChannelSupervisor(channel, commands, out,
                                  popen=lambda command, **kwargs:
                                      FakeProcess(command, self.events)))
        recovery.step(now=0)
        recovery.supervisor.workers["shaka"]["proc"].returncode = 2
        recovery.step(now=1)
        self.assertEqual(recovery.state, "running")
        self.assertFalse(recovery.supervisor.input_lost)
        self.assertEqual(recovery.supervisor.workers["shaka"]["restart_count"], 1)
        self.assertEqual(len(discovered), 1)
        recovery.step(now=4)
        self.assertEqual(recovery.state, "running")
        self.assertEqual(len(discovered), 1)
        self.assertEqual([event[1] for event in self.events
                          if event[0] == "start"], ["packager", "packager"])
        recovery.close()

    def test_worker_exception_logs_traceback_cleans_up_and_keeps_manager_alive(self):
        closed = []

        class RaisingSupervisor:
            input_lost = False

            def step(self, now):
                raise RuntimeError("worker supervision failed")

            def close(self):
                closed.append(True)

        recovery = InputRecovery(
            "test", "ip", [], lambda topology: {},
            self.output, discoverer=lambda plugin, args: ("topology",),
            supervisor_factory=lambda channel, commands, out: RaisingSupervisor())
        with self.assertLogs("avpipeline", level="ERROR") as logs:
            recovery.step(now=0)
        self.assertIn("Traceback", "\n".join(logs.output))
        self.assertEqual(recovery.state, "waiting")
        self.assertEqual(closed, [True])
        recovery.step(now=2)
        self.assertEqual(recovery.state, "waiting")
        recovery.close()

    def test_packager_version_accepts_exact_393(self):
        result = subprocess.CompletedProcess(
            ["packager", "--version"], 0, stdout="packager version 3.9.3\n", stderr="")
        with patch("avpipeline.shutil.which", return_value="/usr/bin/packager"), \
                patch("avpipeline.subprocess.run", return_value=result) as run:
            check_packager_version()
        run.assert_called_once_with(
            ["/usr/bin/packager", "--version"],
            capture_output=True, text=True, timeout=15)

    def test_packager_version_accepts_build_suffix(self):
        result = subprocess.CompletedProcess(
            ["packager", "--version"], 0,
            stdout="packager version v3.9.3-0a8ba4f-release\n", stderr="")
        with patch("avpipeline.shutil.which", return_value="/usr/bin/packager"), \
                patch("avpipeline.subprocess.run", return_value=result):
            check_packager_version()

    def test_packager_version_rejects_mismatch_and_unknown_output(self):
        for output in (
                "packager version 3.9.2\n",
                "packager version 3.9.30\n",
                "packager version 3.10.3\n",
                "unrecognized output"):
            result = subprocess.CompletedProcess(
                ["packager", "--version"], 0, stdout=output, stderr="")
            with self.subTest(output=output), \
                    patch("avpipeline.shutil.which", return_value="/usr/bin/packager"), \
                    patch("avpipeline.subprocess.run", return_value=result), \
                    self.assertRaisesRegex(RuntimeError, "version|unrecognized"):
                check_packager_version()

    def test_packager_version_rejects_empty_output(self):
        result = subprocess.CompletedProcess(
            ["packager", "--version"], 0, stdout="", stderr="")
        with patch("avpipeline.shutil.which", return_value="/usr/bin/packager"), \
                patch("avpipeline.subprocess.run", return_value=result), \
                self.assertRaisesRegex(RuntimeError, "empty or unrecognized"):
            check_packager_version()

    def test_packager_version_reports_missing_executable(self):
        with patch("avpipeline.shutil.which", return_value=None), \
                self.assertRaisesRegex(RuntimeError, "not found in PATH"):
            check_packager_version()

    def test_packager_version_reports_nonzero_command_status(self):
        result = subprocess.CompletedProcess(
            ["packager", "--version"], 2, stdout="bad version output", stderr="")
        with patch("avpipeline.shutil.which", return_value="/usr/bin/packager"), \
                patch("avpipeline.subprocess.run", return_value=result), \
                self.assertRaisesRegex(RuntimeError, "exit status 2"):
            check_packager_version()

    def test_startup_dependency_failures_log_and_prevent_manager_workers(self):
        failures = (
            ("version mismatch", "/usr/bin/packager",
             subprocess.CompletedProcess(
                 ["packager", "--version"], 0,
                 stdout="packager version 3.9.2\n", stderr=""),
             "version mismatch"),
            ("missing executable", None, None, "not found in PATH"),
            ("nonzero version command", "/usr/bin/packager",
             subprocess.CompletedProcess(
                 ["packager", "--version"], 2,
                 stdout="bad version output", stderr=""),
             "exit status 2"),
        )
        for label, packager_path, result, error_text in failures:
            with self.subTest(failure=label), \
                    patch.object(sys, "argv", ["avpipeline.py", "--manager", "test"]), \
                    patch("avpipeline.shutil.which",
                          side_effect=lambda name: (packager_path if name == "packager"
                                                    else f"/usr/bin/{name}")), \
                    patch("avpipeline.subprocess.run", return_value=result) as run, \
                    patch("avpipeline.run_manager_loop") as run_manager, \
                    patch("avpipeline.subprocess.Popen") as popen:
                with self.assertLogs("avpipeline", level="ERROR") as logs, \
                        self.assertRaises(SystemExit) as exit_error:
                    main()
            self.assertEqual(exit_error.exception.code, 1)
            self.assertTrue(any("CRITICAL ERROR" in message for message in logs.output))
            self.assertTrue(any(error_text in message for message in logs.output))
            run_manager.assert_not_called()
            popen.assert_not_called()
            if result is None:
                run.assert_not_called()

    def test_startup_accepts_suffixed_version_and_hands_off_to_manager(self):
        result = subprocess.CompletedProcess(
            ["packager", "--version"], 0,
            stdout="packager version v3.9.3-0a8ba4f-release\n", stderr="")
        with patch.object(sys, "argv", ["avpipeline.py", "--manager", "test"]), \
                patch("avpipeline.shutil.which", side_effect=lambda name: f"/usr/bin/{name}"), \
                patch("avpipeline.subprocess.run", return_value=result), \
                patch("avpipeline.run_manager_loop") as run_manager, \
                patch("avpipeline.subprocess.Popen") as popen:
            with self.assertRaises(SystemExit) as exit_error:
                main()
        self.assertEqual(exit_error.exception.code, 0)
        run_manager.assert_called_once()
        popen.assert_not_called()

    def test_unsupported_topology_enters_explicit_fault_state(self):
        def discover(plugin, args):
            raise TopologyError("unsupported stream type")

        recovery = InputRecovery(
            "test", "ip", [], lambda topology: {},
            self.output, discoverer=discover)
        recovery.step(now=0)
        self.assertEqual(recovery.state, "fault")
        recovery.step(now=100)
        self.assertIn("manager: fault:", self.output.getvalue())


if __name__ == "__main__":
    unittest.main()
