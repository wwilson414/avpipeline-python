import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import mock_open, patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from media_benchmark import (  # noqa: E402
    Child, TS_PACKET_BYTES, assert_children_running, continuity_diagnostics,
    create_loss_fixture, hls_segment_published, summarize, validate_manifest_references,
)
from media_component_benchmark import (  # noqa: E402
    _damage_video, _decoded_frames, _delay_psi, _encoder_av_timestamps,
    _encoder_command, _encoder_latencies, _monitor_outcome, _packet_subsequence,
    _probe_mapping, _pts_outcome, _published_relay_tracks, _quality_values,
    _relay_count_log, _sender_gaps,     _transport_counts, _udp_socket_stats, _video_pes_pts,
)
from media_shaka_benchmark import _playlist_segments, _sample_publication  # noqa: E402
from manager_recovery_test import (  # noqa: E402
    BenchmarkError, _check_retained, _new_published_segments,
    _post_fault_snapshot, _retained_files,
)


class PacketLossScenarioTests(unittest.TestCase):
    def test_loss_fixture_omits_exact_video_packet_burst_and_records_gap(self):
        source_packets = []
        for counter in range(100):
            source_packets.append(
                bytes((0x47, 0x41, 0x00, 0x10 | (counter & 0x0F)))
                + bytes((counter,)) * (TS_PACKET_BYTES - 4))

        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source.ts"
            target = Path(directory) / "loss.ts"
            source.write_bytes(b"".join(source_packets))

            evidence = create_loss_fixture(source, target)

            self.assertEqual(evidence["omitted_packet_count"], 15)
            self.assertEqual(evidence["pid"], 256)
            self.assertEqual(evidence["expected_missing_continuity_counters"], 15)
            self.assertEqual(evidence["source_packet_indices"], list(range(56, 71)))
            self.assertEqual(
                target.read_bytes(),
                b"".join(packet for index, packet in enumerate(source_packets)
                         if index not in range(56, 71)))
            self.assertTrue(evidence["application_level_only"])
            self.assertFalse(evidence["network_shaping_or_system_changes"])

    def test_tsduck_missing_packet_json_is_counted_as_observed_loss(self):
        log_line = (
            '* continuity: BENCH_{ "index": 43946, "packets": 15, '
            '"pid": 256, "type": "missing" }')

        result = continuity_diagnostics(log_line)

        self.assertEqual(result["event_count"], 1)
        self.assertEqual(result["missing_packet_count"], 15)
        self.assertEqual(result["events"][0]["pid"], 256)


class IntegratedBenchmarkEvidenceTests(unittest.TestCase):
    def test_publication_requires_a_referenced_nonempty_hls_segment(self):
        with tempfile.TemporaryDirectory() as directory:
            media = Path(directory)
            playlist = media / "video.m3u8"
            segment = media / "video.m4s"
            segment.write_bytes(b"partial")
            self.assertFalse(hls_segment_published(playlist))
            playlist.write_text("#EXTM3U\nvideo.m4s\n", encoding="utf-8")
            self.assertFalse(hls_segment_published(playlist))
            playlist.write_text("#EXTM3U\n#EXTINF:4,\nvideo.m4s\n", encoding="utf-8")
            segment.write_bytes(b"")
            self.assertFalse(hls_segment_published(playlist))
            segment.write_bytes(b"complete")
            self.assertTrue(hls_segment_published(playlist))
            self.assertFalse(hls_segment_published(playlist, "new_"))
            playlist.write_text(
                "#EXTM3U\n#EXTINF:4,\nvideo.m4s\n#EXTINF:4,\nnew_video.m4s\n",
                encoding="utf-8")
            self.assertFalse(hls_segment_published(playlist, "new_"))
            (media / "new_video.m4s").write_bytes(b"new")
            self.assertTrue(hls_segment_published(playlist, "new_"))

    def test_child_sample_returns_current_rss_while_retaining_peak(self):
        child = object.__new__(Child)
        child.finished = None
        child.pid = 12345
        child.max_sampled_rss_bytes = 0
        status = mock_open()
        status.return_value.__enter__.return_value.read.side_effect = [
            "VmRSS:\t30 kB\n", "VmRSS:\t10 kB\n"]
        with patch("builtins.open", status), patch("os.wait4", return_value=(0, 0, None)):
            self.assertEqual(child.sample(), 30 * 1024)
            self.assertEqual(child.sample(), 10 * 1024)
        self.assertEqual(child.max_sampled_rss_bytes, 30 * 1024)

    def test_summary_retains_component_quality_and_unavailable_drop_evidence(self):
        trial = {
            "mode": "transcode",
            "pipeline_cpu_seconds": 2.0,
            "pipeline_peak_rss_bytes": 1000,
            "startup_to_first_segment_seconds": 4.0,
            "startup_to_both_tracks_seconds": 5.0,
            "source_to_completed_segment_publication_seconds": [6.0],
            "publication_latency_median_seconds": 6.0,
            "packager_output_bytes": 5000,
            "ts_continuity_errors": 0,
            "udp_socket_drop_counters": None,
            "processes": [
                {"label": "trial-ffmpeg", "cpu_seconds": 1.5, "max_rss_bytes": 700},
                {"label": "trial-packager", "cpu_seconds": 0.5, "max_rss_bytes": 500},
            ],
            "video_bitrate_and_keyframes": {"video_bitrate_bits_per_second": 2000000},
            "matched_video_quality": {"psnr_db": 35.0, "ssim": 0.99},
        }
        result = summarize([trial])["transcode"]
        self.assertEqual(result["components"]["ffmpeg"]["cpu_seconds_median"], 1.5)
        self.assertEqual(result["pipeline_peak_rss_bytes_p95"], 1000)
        self.assertEqual(result["startup_to_both_tracks_p95_seconds"], 5.0)
        self.assertEqual(result["video_bitrate_bits_per_second"]["median"], 2000000)
        self.assertEqual(result["matched_video_quality"]["psnr_db_samples"], [35.0])
        self.assertIsNone(result["udp_socket_drops_total"])

    def test_unexpected_consumer_exit_fails_the_trial_explicitly(self):
        worker = SimpleNamespace(
            label="trial-ffmpeg", finished=1.0, returncode=1,
            log_path=Path("/tmp/trial-ffmpeg.log"))
        with self.assertRaisesRegex(BenchmarkError, "trial-ffmpeg exited early with 1"):
            assert_children_running([worker], "trial")

    def test_hls_audio_and_every_dash_timeline_reference_must_exist(self):
        with tempfile.TemporaryDirectory() as directory:
            media = Path(directory)
            video_playlist = media / "synthetic_video.m3u8"
            audio_playlist = media / "synthetic_audio-1.m3u8"
            video_playlist.write_text(
                '#EXTM3U\n#EXT-X-MAP:URI="video_init.mp4"\n'
                '#EXTINF:4,\nvideo_1.m4s\n', encoding="utf-8")
            audio_playlist.write_text(
                '#EXTM3U\n#EXT-X-MAP:URI="audio_init.mp4"\n'
                '#EXTINF:4,\naudio_1.m4s\n', encoding="utf-8")
            master = media / "synthetic.m3u8"
            master_text = (
                '#EXTM3U\n#EXT-X-MEDIA:TYPE=AUDIO,URI="synthetic_audio-1.m3u8"\n'
                '#EXT-X-STREAM-INF:BANDWIDTH=1\nsynthetic_video.m3u8\n')
            master.write_text(master_text, encoding="utf-8")
            dash = media / "synthetic.mpd"
            dash_text = (
                '<MPD xmlns="urn:mpeg:dash:schema:mpd:2011"><Period>'
                '<AdaptationSet contentType="video"><Representation>'
                '<SegmentTemplate initialization="video_init.mp4" media="video_$Time$.m4s">'
                '<SegmentTimeline><S t="1" d="4" r="1"/></SegmentTimeline>'
                '</SegmentTemplate></Representation></AdaptationSet>'
                '<AdaptationSet contentType="audio"><Representation>'
                '<SegmentTemplate initialization="audio_init.mp4" media="audio_$Time$.m4s">'
                '<SegmentTimeline><S t="1" d="4"/></SegmentTimeline>'
                '</SegmentTemplate></Representation></AdaptationSet></Period></MPD>')
            dash.write_text(dash_text, encoding="utf-8")
            for name in ("video_init.mp4", "audio_init.mp4", "video_1.m4s",
                         "video_5.m4s", "audio_1.m4s"):
                (media / name).write_bytes(b"content")

            references = validate_manifest_references(media, video_playlist, "trial")
            self.assertEqual(references["hls_reference_count"], 4)
            self.assertEqual(references["dash_reference_count"], 5)

            master.write_text(
                "# synthetic_audio-1.m3u8\nsynthetic_video.m3u8\n", encoding="utf-8")
            with self.assertRaisesRegex(BenchmarkError, "does not link selected tracks"):
                validate_manifest_references(media, video_playlist, "trial")
            master.write_text(master_text, encoding="utf-8")
            (media / "audio_1.m4s").unlink()
            with self.assertRaisesRegex(BenchmarkError, "HLS.*audio_1.m4s"):
                validate_manifest_references(media, video_playlist, "trial")
            (media / "audio_1.m4s").write_bytes(b"content")
            (media / "video_5.m4s").write_bytes(b"")
            with self.assertRaisesRegex(BenchmarkError, "DASH.*video_5.m4s"):
                validate_manifest_references(media, video_playlist, "trial")
            (media / "video_5.m4s").write_bytes(b"content")
            dash.write_text(dash_text.replace('r="1"', 'r="-1"'), encoding="utf-8")
            with self.assertRaisesRegex(BenchmarkError, "unsupported DASH segment timeline"):
                validate_manifest_references(media, video_playlist, "trial")


class MonitorBenchmarkEvidenceTests(unittest.TestCase):
    def test_outcome_distinguishes_live_false_stale_from_silence_and_recovery(self):
        events = [
            {"seconds": 0.2, "video_pid": 257},
            {"seconds": 3.2, "video_pid": 258},
            {"seconds": 6.2, "stale": True},
            {"seconds": 7.6, "video_pid": 258},
        ]
        result = _monitor_outcome(events, change_at=3, silence_at=5, resume_at=7.5)
        self.assertTrue(result["initial_topology"])
        self.assertTrue(result["changed_topology"])
        self.assertTrue(result["stale_during_silence"])
        self.assertTrue(result["recovered_after_resume"])
        self.assertFalse(result["false_stale_during_live_input"])
        self.assertEqual(result["unexpected_errors"], [])

        rejected = _monitor_outcome(
            [{"seconds": 0.2, "video_pid": 257}, {"seconds": 1.2, "stale": True}],
            change_at=3, silence_at=5, resume_at=7.5)
        self.assertTrue(rejected["false_stale_during_live_input"])
        self.assertFalse(rejected["changed_topology"])
        self.assertFalse(rejected["recovered_after_resume"])
        resumed_stale = _monitor_outcome(
            [{"seconds": 8, "stale": True}], change_at=3, silence_at=5, resume_at=7.5)
        self.assertTrue(resumed_stale["false_stale_during_live_input"])

    def test_sender_timing_excludes_intended_silence_but_rejects_live_gaps(self):
        gaps = _sender_gaps([0.1, 0.15, 5.1, 5.15], silence_at=1, resume_at=5)
        self.assertAlmostEqual(max(gaps), 0.05)
        with self.assertRaisesRegex(BenchmarkError, "live-input gap"):
            _sender_gaps([0.1, 0.7, 5.1, 5.15], silence_at=1, resume_at=5)
        with self.assertRaisesRegex(BenchmarkError, "both live phases"):
            _sender_gaps([0.1, 0.15], silence_at=1, resume_at=5)


class RelayBenchmarkEvidenceTests(unittest.TestCase):
    def test_packet_order_accepts_loss_but_rejects_reordering_or_corruption(self):
        packets = [bytes((value,)) * TS_PACKET_BYTES for value in range(5)]
        source = b"".join(packets)
        self.assertTrue(_packet_subsequence(source, b"".join(packets[1:4])))
        self.assertTrue(_packet_subsequence(source, packets[0] + packets[3]))
        self.assertFalse(_packet_subsequence(source, packets[3] + packets[0]))
        self.assertFalse(_packet_subsequence(source, bytes((9,)) * TS_PACKET_BYTES))
        with self.assertRaisesRegex(BenchmarkError, "aligned"):
            _packet_subsequence(source, packets[0][:-1])

    def test_consumer_startup_requires_both_published_track_segments(self):
        with tempfile.TemporaryDirectory() as directory:
            media = Path(directory)
            for track in ("video", "audio-1"):
                (media / f"synthetic_{track}.m3u8").write_text(
                    f"#EXTM3U\n#EXTINF:4.0,\n{track}.m4s\n", encoding="utf-8")
            (media / "video.m4s").touch()
            self.assertFalse(_published_relay_tracks(media))
            (media / "audio-1.m4s").touch()
            self.assertTrue(_published_relay_tracks(media))


class UdpBenchmarkEvidenceTests(unittest.TestCase):
    def test_transport_composition_includes_selected_and_unselected_pids(self):
        packets = [
            bytes((0x47, pid >> 8, pid & 0xff, 0x10)) + bytes(184)
            for pid in (256, 257, 258, 256, 8191)
        ]
        self.assertEqual(_transport_counts(b"".join(packets)), {
            "256": 2, "257": 1, "258": 1, "8191": 1,
        })
        with self.assertRaisesRegex(BenchmarkError, "aligned"):
            _transport_counts(b"".join(packets)[:-1])

    def test_relay_count_log_requires_counts_and_parses_grouped_numbers(self):
        log = (
            "* count: UDP_BENCH: PID  256 (0x0100):     72,801 packets\n"
            "* count: UDP_BENCH: PID  258 (0x0102):      1,301 packets\n")
        self.assertEqual(_relay_count_log(log), {"256": 72801, "258": 1301})
        with self.assertRaisesRegex(BenchmarkError, "produced no counts"):
            _relay_count_log("* Error: missing log")
        with self.assertRaisesRegex(BenchmarkError, "duplicate"):
            _relay_count_log(log + log)

    def test_receive_stats_keep_bound_inode_when_a_sender_reuses_the_port(self):
        table = (
            "header\n"
            "0: 0100007F:DC13 00000000:0000 07 0:00000010 0:0 0 0 0 101 2 0 3\n"
            "1: 00000000:DC13 0100007F:1234 01 0:00000020 0:0 0 0 0 202 2 0 7\n")
        with patch("pathlib.Path.read_text", return_value=table):
            with self.assertRaisesRegex(BenchmarkError, "multiple receiver"):
                _udp_socket_stats([56339])
            self.assertEqual(_udp_socket_stats([56339], {"56339": 101}), {
                "56339": {"inode": 101, "receive_queue_bytes": 16, "drops": 3},
            })


class ShakaBenchmarkEvidenceTests(unittest.TestCase):
    def test_playlist_segments_require_positive_durations_and_local_references(self):
        with tempfile.TemporaryDirectory() as directory:
            playlist = Path(directory) / "video.m3u8"
            playlist.write_text(
                '#EXTM3U\n#EXT-X-MAP:URI="init.mp4"\n'
                '#EXTINF:2.4,\nvideo.m4s\n', encoding="utf-8")
            init, segments = _playlist_segments(playlist)
            self.assertEqual(init, "init.mp4")
            self.assertEqual(segments, [{"name": "video.m4s", "duration_seconds": 2.4}])
            playlist.write_text(
                '#EXTM3U\n#EXT-X-MAP:URI="init.mp4"\n'
                '#EXTINF:0,\n../video.m4s\n', encoding="utf-8")
            with self.assertRaisesRegex(BenchmarkError, "invalid segment"):
                _playlist_segments(playlist)

    def test_publication_requires_a_referenced_media_file(self):
        with tempfile.TemporaryDirectory() as directory:
            media = Path(directory)
            playlist = media / "synthetic_video.m3u8"
            playlist.write_text("#EXTM3U\n#EXTINF:4,\nvideo.m4s\n", encoding="utf-8")
            state = {
                "first_video_file_ns": None, "first_track_ns": {},
                "first_dash_segment_ns": None, "signatures": {},
                "events": {"video": [], "audio": [], "dash": []},
            }
            _sample_publication(media, state)
            self.assertNotIn("video", state["first_track_ns"])
            (media / "video.m4s").write_bytes(b"")
            _sample_publication(media, state)
            self.assertNotIn("video", state["first_track_ns"])
            (media / "video.m4s").write_bytes(b"segment")
            _sample_publication(media, state)
            self.assertIn("video", state["first_track_ns"])
            self.assertEqual(len(state["events"]["video"]), 1)


class EncoderBenchmarkEvidenceTests(unittest.TestCase):
    def test_candidates_change_only_the_declared_encoder_setting(self):
        baseline = _encoder_command(12345, 10, "baseline")
        for variant, option, value in (
                ("lookahead-zero", "-x264-params", "rc-lookahead=0"),
                ("single-thread", "-threads:v", "1"),
                ("zerolatency", "-tune", "zerolatency")):
            with self.subTest(variant=variant):
                candidate = _encoder_command(12345, 10, variant)
                index = candidate.index(option)
                self.assertEqual(candidate[index + 1], value)
                del candidate[index:index + 2]
                self.assertEqual(candidate, baseline)
        candidate = _encoder_command(12345, 10, "baseline", ("-muxdelay", "0"))
        index = candidate.index("-muxdelay")
        self.assertLess(index, candidate.index("-f", candidate.index("-c:v")))
        del candidate[index:index + 2]
        self.assertEqual(candidate, baseline)
        for variant in ("superfast", "faster"):
            with self.subTest(variant=variant):
                candidate = _encoder_command(12345, 10, variant)
                self.assertEqual(candidate[candidate.index("-preset") + 1], variant)
                candidate[candidate.index("-preset") + 1] = "veryfast"
                self.assertEqual(candidate, baseline)

    def test_video_pes_pts_and_frame_correlation_reject_missing_evidence(self):
        pts = 123456
        encoded_pts = bytes((
            0x21 | ((pts >> 29) & 0x0e), (pts >> 22) & 0xff,
            1 | ((pts >> 14) & 0xfe), (pts >> 7) & 0xff,
            1 | ((pts << 1) & 0xfe),
        ))
        packet = bytes((0x47, 0x41, 0, 0x10)) + (
            b"\x00\x00\x01\xe0\x00\x00\x80\x80\x05" + encoded_pts)
        packet += bytes(188 - len(packet))
        self.assertEqual(_video_pes_pts(packet), [pts])
        with self.assertRaisesRegex(BenchmarkError, "aligned"):
            _video_pes_pts(packet[:-1])

        inputs = {index: 1_000_000_000 + index * 40_000_000 for index in range(50)}
        outputs = {
            90_000 + index * 3600: inputs[index] + 100_000_000
            for index in range(50)}
        self.assertEqual(_encoder_latencies(inputs, outputs, 2), [100.0] * 50)
        outputs.pop(90_000)
        with self.assertRaisesRegex(BenchmarkError, "expected 50"):
            _encoder_latencies(inputs, outputs, 2)
        outputs[90_001] = inputs[0] + 100_000_000
        with self.assertRaisesRegex(BenchmarkError, "PTS is not continuous"):
            _encoder_latencies(inputs, outputs, 2)

    def test_quality_uses_aggregate_psnr_and_ssim(self):
        values = _quality_values(
            "PSNR y:31.2 u:35.0 v:34.0 average:32.4 min:22.0 max:41.0\n"
            "SSIM Y:0.91 U:0.97 V:0.96 All:0.925 (11.2)\n")
        self.assertEqual(values, {"psnr_db": 32.4, "ssim": 0.925})
        with self.assertRaisesRegex(BenchmarkError, "aggregate PSNR and SSIM"):
            _quality_values("PSNR y:31.2 average:32.4")

    def test_audio_timestamps_detect_missing_packets_and_track_drift(self):
        video = [0.0, 0.04, 0.08]
        audio = [0.0, 0.021333, 0.042667, 0.064, 0.085333]
        metrics = _encoder_av_timestamps(video, audio)
        self.assertAlmostEqual(metrics["audio_video_end_offset_seconds"], 0.005333)
        with self.assertRaisesRegex(BenchmarkError, "timestamp gap"):
            _encoder_av_timestamps(video, [0.0, 0.042667, 0.064, 0.085333])
        with self.assertRaisesRegex(BenchmarkError, "timestamps diverge"):
            _encoder_av_timestamps([0.0, 0.04, 0.16], audio)


class MpegTsBenchmarkEvidenceTests(unittest.TestCase):
    @staticmethod
    def packet(pid, counter):
        return bytes((0x47, pid >> 8, pid & 0xff, 0x10 | (counter & 15))) + bytes(
            (counter,)) * 184

    def test_delaying_psi_preserves_all_packets_and_per_pid_order(self):
        pids = (0, 4096, 256, 0, 4096, 256, 0, 4096, 256)
        packets = [self.packet(pid, index) for index, pid in enumerate(pids)]
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source.ts"
            target = Path(directory) / "delayed.ts"
            source.write_bytes(b"".join(packets))
            evidence = _delay_psi(source, target, 6)
            actual = [target.read_bytes()[index:index + 188]
                      for index in range(0, target.stat().st_size, 188)]
        self.assertEqual(evidence["moved_pat_pmt_packets"], 4)
        self.assertEqual(actual, [packets[index] for index in (2, 5, 0, 1, 3, 4, 6, 7, 8)])

    def test_damage_changes_only_video_payload_without_corrupting_headers(self):
        packets = [self.packet(256, index) for index in range(80)]
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source.ts"
            target = Path(directory) / "damaged.ts"
            source.write_bytes(b"".join(packets))
            evidence = _damage_video(source, target)
            result = target.read_bytes()
        self.assertEqual(len(evidence["damaged_packet_indices"]), 30)
        for index in evidence["damaged_packet_indices"]:
            packet = result[index * 188:(index + 1) * 188]
            self.assertEqual(packet[:4], packets[index][:4])
            self.assertEqual(packet[4:], bytes(184))
        self.assertEqual(result[:40 * 188], b"".join(packets[:40]))

    def test_probe_mapping_and_recovery_reject_missing_streams_or_pts_gaps(self):
        log = "Stream mapping:\n  Stream #0:0 -> #0:0 (copy)\n  Stream #0:1 -> #0:1 (copy)\n"
        self.assertEqual(_probe_mapping(log), 2)
        video = {"codec_type": "video", "pts": [0.0, 0.04, 0.08]}
        audio = {"codec_type": "audio", "pts": [0.0, 0.021333, 0.042667, 0.064, 0.085333]}
        self.assertEqual(len(_pts_outcome([video, audio], 1)), 2)
        with self.assertRaisesRegex(BenchmarkError, "expected one video and 2 audio"):
            _pts_outcome([video, audio], 2)
        with self.assertRaisesRegex(BenchmarkError, "PTS gap"):
            _pts_outcome([{"codec_type": "video", "pts": [0.0, 0.04, 0.2]}], 0)

    def test_post_fault_decode_requires_finished_nonempty_video(self):
        self.assertEqual(_decoded_frames("frame=25\nprogress=end\n"), 25)
        with self.assertRaisesRegex(BenchmarkError, "fewer than 20"):
            _decoded_frames("frame=0\nprogress=end\n")
        with self.assertRaisesRegex(BenchmarkError, "fewer than 20"):
            _decoded_frames("frame=25\nprogress=continue\n")


class ManagerRecoveryEvidenceTests(unittest.TestCase):
    def test_recovery_requires_new_published_segments_from_both_tracks(self):
        before = {"tracks": {
            "video": {"init": "video-old.mp4", "segments": ["video-old.m4s"]},
            "audio-1": {"init": "audio-old.mp4", "segments": ["audio-old.m4s"]},
        }}
        after = {"tracks": {
            "video": {"init": "video-new.mp4", "segments": ["video-new.m4s"]},
            "audio-1": {"init": "audio-new.mp4", "segments": ["audio-old.m4s"]},
        }}
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            (output / "video-new.m4s").write_bytes(b"video")
            (output / "audio-new.m4s").write_bytes(b"audio")
            with patch("manager_recovery_test._snapshot", return_value=after):
                self.assertIsNone(_post_fault_snapshot(output, before, True, 0))
                after["tracks"]["audio-1"]["segments"] = ["audio-new.m4s"]
                self.assertIsNone(
                    _post_fault_snapshot(output, before, True, time.time() + 60))
                self.assertIsNotNone(_post_fault_snapshot(output, before, True, 0))
                self.assertIsNone(_post_fault_snapshot(output, before, False, 0))

    def test_silence_recovery_requires_post_discontinuity_segments_on_both_tracks(self):
        before = {"tracks": {
            "video": {"init": "video.mp4", "segments": ["video-old.m4s"],
                      "playlist": "video-old.m4s\n"},
            "audio-1": {"init": "audio.mp4", "segments": ["audio-old.m4s"],
                        "playlist": "audio-old.m4s\n"},
        }}
        after = {"tracks": {
            "video": {"init": "video.mp4",
                      "segments": ["video-old.m4s", "video-tail.m4s"],
                      "playlist": "video-old.m4s\nvideo-tail.m4s\n"},
            "audio-1": {"init": "audio.mp4",
                        "segments": ["audio-old.m4s", "audio-resumed.m4s"],
                        "playlist": ("audio-old.m4s\n#EXT-X-DISCONTINUITY\n"
                                     "audio-resumed.m4s\n")},
        }}
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            for name in ("video-tail.m4s", "video-resumed.m4s", "audio-resumed.m4s"):
                (output / name).touch()
            with patch("manager_recovery_test._snapshot", return_value=after):
                self.assertIsNone(
                    _post_fault_snapshot(output, before, False, 0, True))
                video = after["tracks"]["video"]
                video["segments"].append("video-resumed.m4s")
                video["playlist"] += "#EXT-X-DISCONTINUITY\nvideo-resumed.m4s\n"
                self.assertIsNotNone(
                    _post_fault_snapshot(output, before, False, 0, True))
                self.assertEqual(
                    _new_published_segments(
                        output, before["tracks"]["video"], video, 0, True),
                    ["video-resumed.m4s"])

    def test_retired_init_remains_available_until_referenced_segment_expires(self):
        snapshot = {"tracks": {
            "video": {"init": "init.mp4", "segments": ["segment.m4s"]},
        }}
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            (output / "init.mp4").write_bytes(b"init")
            (output / "segment.m4s").write_bytes(b"segment")
            retained = _retained_files(output, snapshot)
            (output / "init.mp4").unlink()
            with self.assertRaisesRegex(BenchmarkError, "before retention expired"):
                _check_retained(output, retained)
            with patch("manager_recovery_test.time.time",
                       return_value=retained["segment.m4s"]["expires"] + 1):
                _check_retained(output, retained)


if __name__ == "__main__":
    unittest.main()
