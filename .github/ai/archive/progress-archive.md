---
role: archive
---

# Progress Archive

<!-- ARCHIVE-INSERT-POINT: newest first. Insert new progress records immediately below this line. -->

## YYYY-MM-DD HH:MM - <title>

<Progress entry summary>

## 2026-12-03 23:13 - TASK-CORE-009 completed; TASK-CORE-006 unblocked

- Reproduced a false stale event during continuous forwarding. TSDuck's `tables` plugin stores each complete table version once, so XML mtime does not signal repeated identical PAT/PMT sections.
- `TopologyMonitor` now observes repeated PAT/PMT section events independently from XML topology parsing. Regression coverage confirms unchanged PSI stays live, real silence becomes stale, and resumed same-version PSI recovers without an XML rewrite.
- Three actual spawned-relay trials forwarded 79,901 packets byte-for-byte in order with zero loss/continuity errors; live forwarding stayed healthy for 5.5 seconds, controlled-silence stale detection occurred at 5.062–5.086 seconds, and same-sender recovery succeeded. Workers exited 0 and were reaped in 22–23 ms.
- `ip: socket not open` remains visible on TSDuck abort; the worker exits 0 and is reaped. This native diagnostic was not suppressed.
- Topology tests passed (36), supervisor tests passed (72), changed modules compiled, and `git diff --check` passed. No commit or deployed-service operation.
- Although plain `import tsduck` fails, the project loader loads `/usr/share/tsduck/python/tsduck.py` with TSDuck 3.45-4798. TASK-CORE-006 is active again using this supported load path.

## 2026-12-03 22:49 - TASK-CORE-008 completed with no-change decisions

- Separate synthetic probe and mux experiments used three trials per arm. Lower probe/analyze limits reduced delayed-PSI startup but omitted a selected stream; they failed on delayed audio, so the defaults remain.
- Mux candidates gave no meaningful latency/resource improvement; `max_interleave_delta 100000` changed first-datagram median by about 2.3 ms, `muxdelay 0` increased output by 5.6%, and flush-packets was effectively unchanged. A/V nearest-PTS difference was 5.334 ms median / 10.666 ms p95; continuity was clean.
- Timestamp discontinuity and damaged-input experiments preserved selected streams and continuity, but visual recovery quality/bounds remain unverified. No production settings changed.
- Added one FFmpeg default-regression test. Focused command suite passed (25 tests), channel config suite passed (19 tests), and whitespace check passed. The requested `--case mpegts` is unsupported; bounded standalone measurements and raw evidence are documented in `docs/media-performance.md`.
- TASK-CORE-009 is now active; its TASK-CORE-005 dependency is complete.

## 2026-12-03 22:33 - TASK-CORE-007 completed with no-change decision

- Compared `veryfast` baseline against lookahead-zero, one thread, `superfast`, `faster`, and `zerolatency` on synthetic input; recorded repeated latency, CPU/RSS, bitrate, quality, timestamps, and A/V offset measurements in `docs/media-performance.md`.
- Median/p95 input-to-first-encoded-TS-packet latency was 1,359/1,412 ms at baseline, 959/960 ms for `superfast`, and 90/100 ms for `zerolatency`. The latency changes have resource/bitrate/quality tradeoffs; there are no accepted budgets to choose a new default or option.
- No production code, defaults, or config surface changed. Focused FFmpeg command tests (24) and channel config tests (19) passed. The requested `--case encoder` runner invocation is unsupported; bounded standalone comparison evidence was used and documented.
- TASK-CORE-008 is now active; its TASK-CORE-005 dependency is complete.

## 2026-12-03 22:18 - TASK-CORE-006 blocked; TASK-CORE-007 dispatched

- The TASK-CORE-005 baseline runner supports only the baseline case; it has no Python monitor case. `import tsduck` fails because the matching Python binding/native library is unavailable.
- A `tsp --all-once` CLI measurement would not preserve repeated PAT/PMT liveness and would not measure Python polling, file I/O, or XML parsing. No valid monitor-cost comparison or optimization is supported by current evidence.
- Marked TASK-CORE-006 blocked pending a matching binding or equivalent safe harness; no dependency was installed and no deployed service was operated.
- TASK-CORE-007 is active: its TASK-CORE-002 and TASK-CORE-005 dependencies are complete. Encoder candidates must be measured one factor at a time; retain defaults where tradeoff budgets are unresolved.

## 2026-12-03 22:14 - TASK-CORE-005 completed

- Added isolated `scripts/media_benchmark.py` and `docs/media-performance.md`; runner uses FFmpeg/TSDuck/Shaka/ffprobe standalone children, existing command builders, loopback-only ports, unique `/tmp` outputs, bounded trials, raw logs/commands, and child-only recovery.
- Captured two independent runs with three 12-second trials per mode after equal 12-second warm-ups. H.264/AAC 1280x720/25 fps fixture measured 9,996,487 b/s total TS; tool versions and worktree identity match between runs.
- Transcode median CPU/RSS/startup/publication: 8.711 s/504.1 MiB/4.946 s/1.562 s (run 1), 8.845 s/510.9 MiB/4.916 s/1.550 s (repeat); passthrough: 0.750 s/123.1 MiB/2.858 s/2.373 s, then 0.733 s/111.2 MiB/2.860 s/2.374 s. Pooled p95 publication: 1.567 s transcode, 4.779 s passthrough.
- Three isolated Packager kill/restart trials per mode: recovery median 3.623–3.684 s transcode and 4.848–4.851 s passthrough. Both runs reported zero continuity errors and sampled UDP drops.
- `py_compile`, `--help`, exact baseline command, and second-workdir repeat passed. TSDuck Python binding is missing; Python monitor cost, multicast, multi-channel, burst sweep, other codecs, source-to-packager delay and player delay remain explicit limitations.
- Next: TASK-CORE-006 can use this synthetic reference; acquire the matching system TSDuck Python binding before measuring Python monitor cost.

## 2026-12-03 21:54 - TASK-CORE-004 completed

- PAT and PMT liveness are tracked independently after topology acceptance; stale status is published when either table stops, and recovery waits until both resume. An unchanged topology is republished only to clear the unavailable state.
- Transient `os.stat` OSErrors now retry on the next poll. Collision-warning keys use a 1,024-entry FIFO cache and retained keys still warn only once.
- Focused TSDuck suite passed (36 tests); full unit suite passed (165 tests). Added deterministic per-table stale/recovery, stat retry, and warning-cache regressions.
- Next: implement the isolated synthetic benchmark baseline in TASK-CORE-005.

## 2026-12-03 21:45 - TASK-CORE-004 monitor defects found

- Review found stale-input detection is gated off after an initial topology is accepted; resumed PSI handling also needs to clear the stale state.
- A transient `os.stat` error can terminate the monitor thread without an event.
- Collision-warning deduplication stores unbounded source-derived label keys.
- The 33-test TSDuck suite passed before these edge cases were added; fixes and regression tests pending.

## 2026-12-03 21:42 - TASK-CORE-003 completed

- Fixed retired-generation cleanup to retain each init file while any same-track media segment remains within retention.
- Supervisor suite passed (72 tests); Shaka command suite passed (14 tests). Retested stale init/fresh segment followed by full expiry.
- Reviewer rechecked grouping, active generation, absent segments and symlink handling; no residual issue found.
- Live Shaka/client-cache behavior remains part of integrated acceptance.
- Next: review TSDuck monitor behavior in TASK-CORE-004.

## 2026-12-03 21:41 - TASK-CORE-003 init retention fix implemented

- Cleanup now groups matching media segments by track and generation and retains an aged init file while any associated segment remains inside its retention window.
- Added boundary regression: aged init plus fresh segment stay; once segment expires both are removed.
- Coder reports 72 supervisor tests and 77 subtests passed. Independent re-review and focused supervisor/Shaka suites pending.

## 2026-12-03 21:39 - TASK-CORE-003 cleanup defect found

- Review found cleanup could remove an aged init segment while a recent media segment from the same retired generation remained available.
- Fix cleanup to retain init data until the generation's segment references expire and cover this exact mtime boundary.
- Focused supervisor and Shaka suites passed before the fix (71 supervisor tests; 14 Shaka tests). No other review issue found; fix validation pending.

## 2026-12-03 21:37 - TASK-CORE-002 completed

- FFmpeg command unit suite passed (24 tests); full suite previously passed (161 tests).
- Synthetic FFmpeg/Shaka checks: 25 fps/GOP 60 gave seven full 4.000 s segments. At 30000/1001 fps/GOP 50, six full segments were 4.004 s due frame quantization, with separate initial/final partials of 3.337/0.667 s.
- Long GOP 250 retained forced boundaries; reviewer found no actionable issues.
- Next: review Shaka restart-generation retention and cleanup in TASK-CORE-003.

## 2026-12-03 21:35 - TASK-CORE-001 completed

- Selected Shaka tracks retain PID-sorted indexing and fail-fast handling. Added one-second/1-MiB bounded ffprobe preflight for selected MPEG-1 audio PIDs and a maintained Shaka runtime guard; unicast probes the existing local relay only.
- Focused supervisor and Shaka tests passed; the full unit suite passed (161 tests). The exact ffprobe command succeeded on a live synthetic UDP stream.
- Patched Shaka v3.9.3 built and synthetic MP2/MP3 checks passed, including discarded MP2 behavior. Independent review found no actionable issues.
- Packetless selected AAC remains a separate known issue and was not changed.
- Next: review TASK-CORE-002, segment-aligned FFmpeg keyframes.

## 2026-12-03 21:24 - TASK-CORE-001 implementation ready for review

- Added bounded ffprobe probing of selected MPEG-1 audio PIDs before Shaka command construction; unicast reads only the existing local relay.
- Added selected Layer I/II/unknown-configuration rejection to the maintained Shaka patch; discarded tracks remain unaffected.
- Focused supervisor and Shaka command tests passed; the exact probe command succeeded against live synthetic UDP. Coder reports patched Shaka build and isolated MP2/MP3 packaging checks passed.
- Independent review and complete regression remain.

## 2026-12-03 21:20 - TASK-CORE-001 implementation authorized

- User selected payload probing plus a Shaka runtime guard to distinguish valid MPEG Layer III from Layer I/II.
- Focused evidence: ffprobe reports `codec_name=mp2` and `codec_name=mp3` for synthetic MPEG-TS inputs; bounded UDP probing returns stream/PID metadata after analyze/probe limits.
- Implement bounded pre-launch checks for selected PIDs only and runtime checks in the maintained Shaka v3.9.3 patch; unicast probe must consume only the existing local relay.
