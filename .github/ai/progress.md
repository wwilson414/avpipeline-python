# Project Progress Log

> **Rules**:
> - **Single-Writer**: Only `Orchestrator` appends entries to this file.
> - **20-Entry Cap**: Never rotate or truncate this file manually. When entries exceed 20, prepare a snapshot, run `.github/workflow/scripts/ai-rotate-progress.py` on it, then apply the transaction with `ai-lock.py`.
> - **Format**: Every event header must strictly follow `## YYYY-MM-DD HH:MM - <Short Summary>`.

---

## 2026-12-07 03:07 - M1, M2 and M3 archived

- Archived TASK-CORE-001 through TASK-CORE-012 in dependency-safe order M3, M2, then M1, preserving all task details, acceptance criteria, and verification evidence.
- No active or schedulable tasks remain; M3 is the closed current milestone.
- Representative production traffic, real network and multi-channel behavior, and controlled-player delay remain unverified; no performance improvement is claimed.

## 2026-12-06 20:48 - Workflow lock lifecycle verified

- Isolated lifecycle checks passed for contention, SIGKILL release, 13/13 immediate TERM attempts, wait acquisition and timeout, stable lock inode, and cleanup of FIFO artifacts.
- Added focused lock regressions; `python3 -m pytest -q pytest/test_ai_lock.py` passed all five tests. The Decomposer plan wording now correctly assigns task-record writes to the Orchestrator.

## 2026-12-06 20:43 - Kernel-managed workflow lock added

- Replaced the expiring mkdir lock with a stable per-worktree `flock` under Git metadata. The lock is held by a live attached session and released by the kernel on exit or crash; an old holder cannot release a newer lock.
- Updated the milestone-archive and worktree-reconciliation workflows to retain and stop the exact lock-holder session.

## 2026-12-06 20:36 - Workflow lock purpose clarified

- The per-worktree lock serializes concurrent Orchestrator writes; it neither grants other roles write access nor synchronizes separate worktrees.

## 2026-12-06 20:35 - Single-writer permissions clarified

- Only the Orchestrator may create or modify task records, handoffs, progress and their task/progress archives. Other agents provide proposals and results for the Orchestrator to record.

## 2026-12-06 20:31 - Orchestrator reconciled task records

- The user confirmed that the Orchestrator should update task execution records; the project rules now distinguish that responsibility from the Decomposer's task definitions and acceptance-criterion wording.
- Recorded TASK-CORE-012 as done using the synthetic acceptance verified on 2026-12-04 05:13. All 12 tasks are done; no task is active. The required M3 archive remains pending.
- Representative production traffic, real network/multi-channel behavior and controlled-player delay remain unverified; no performance improvement is claimed.

## 2026-12-04 05:13 - Synthetic acceptance verified

- Completed the identical-fixture two-mode integrated comparison: each identical-settings cohort used one warm-up and three trials. No performance candidate was accepted and no optimization A/B is claimed.
- Revalidated all 24 outputs: 150 HLS and 150 DASH init/media references were nonempty. Normal/recovery trials had zero observed socket drops and continuity events; both intentional-loss runs detected exactly 15 omitted video packets.
- Component cases and separate actual-manager fault trials cover the remaining synthetic acceptance criteria, including topology changes, bursts, crashes, discontinuity, dual-track decode, test retention and reaping. Production traffic, real network/multi-channel behavior and player delay remain unverified.
- Added early-consumer-exit checks and full finite HLS/DASH reference validation to the benchmark after the formal capture; focused tests, live two-mode smokes and injected early-exit checks passed. The full isolated suite passed 205 tests; Python/shell syntax and whitespace checks passed.
- TASK-CORE-012 remains in progress in the records: the Decomposer could not execute the workflow lock/validation commands and did not update `tasks.md`. An authorized editor must reconcile task and scheduler state before formal closure.

## 2026-12-04 04:50 - Invalid topology polling corrected

- A deterministic check showed an unchanged invalid PMT was parsed repeatedly after its error was published, and stale PSI could alternate invalid/stale events on every poll.
- Changed the monitor to reparse unchanged tables only when stale PSI resumes and to suppress invalid-topology events while PSI is stale. The regression failed before the fix and passed afterward; 38 isolated topology tests passed.
- Stopped the in-progress integrated run cleanly before changing production code. Restart the complete comparison with a stable code identity; its interrupted partial artifacts are not acceptance evidence.

## 2026-12-04 04:42 - Shaka cadence comparisons verified

- Implemented the prescribed isolated `--case shaka` runner. Five cadence arms ran one warm-up and three trials each; 2-second targets improved dual-track publication but increased segment/manifest activity and CPU. Passthrough was bounded by its 2.4-second source GOP.
- Every measured video segment began with a keyframe; all sampled socket drops were zero. Single matched-frame quality observations, separate DASH-update comparisons, long-run window/discontinuity and generation-retention checks are documented. Defaults remain without accepted tradeoff budgets.
- Shaka, configuration, FFmpeg, supervisor and benchmark suites passed 156 isolated tests. TASK-CORE-012 is active; a two-cohort transcode smoke passed, and full identical-fixture comparisons remain.
- UDP evidence rechecking exposed a duplicate-local-port ambiguity in the test sampler. Receiver inode tracking and a focused regression fixed the sampler; real direct and spawned-relay smoke trials passed with distinct recorded roles and zero drops.

## 2026-12-04 04:30 - UDP buffer comparisons verified

- Implemented `--case udp`: direct FFmpeg and the actual spawned unicast relay, with 7/16-packet source bursts, each compare the 65,536-unit default with a measured-total-source 66,423-unit override using a warm-up and three trials.
- The 9.990 Mb/s multiplex included selected and unselected audio plus PSI/stuffing. All socket drops and relay/output continuity events were zero; relay per-PID counts matched all 79,919 fixture packets and selected output had 300 correlated video frames.
- Enlarging the FIFO did not materially reduce input-to-remux latency. Socket bytes and 188-byte FIFO units are separately recorded; FIFO occupancy and a production burst/memory budget remain unavailable, so defaults and URL overrides remain.
- FFmpeg command and configuration suites passed 25 and 20 tests. TASK-CORE-011 is active; a full isolated cadence comparison is running after successful passthrough/transcode smoke tests.

## 2026-12-04 04:19 - Relay crash recovery verified

- Implemented `--case relay`, measuring the real spawned single receiver against output burst 16. Three healthy trials per arm delivered 79,901 packets in order with zero socket drops and continuity events; the candidate showed no material consumer-startup benefit, so batching defaults remain.
- Crash injection exposed a deadlock in the cross-process stop event. Replaced that notification with a one-way pipe; the regression failed before the fix and passed afterward. Three direct restart trials per arm recorded crash-window packet loss/continuity events and reaped both workers.
- The isolated manager reattached a killed relay in 4.015 s and published decoded new audio/video in 10.811 s in one transcode trial, retaining FFmpeg/Shaka and stable manifests. Topology and supervisor suites passed 37 and 73 tests.
- TASK-CORE-010 is active. Results remain synthetic, not production capacity or player-continuity certification.

## 2026-12-04 03:52 - Reproducible MPEG-TS acceptance verified

- Implemented the isolated `--case mpegts` command with separate three-trial live probe and fixed-encoder mux comparisons. Reduced probing failed delayed selected-stream initialization/discovery; mux-delay, interleave and flush candidates did not materially lower phase/startup latency, so probe and mux defaults remain.
- Tested video-only and multi-audio layouts, a 1.040-second input PTS jump and 30 damaged video payload packets. All 42 offline recovery outputs retained timestamps/layouts and zero continuity errors; a separate post-fault `-xerror` decode verified video and available audio in each. The command now performs that decode automatically.
- FFmpeg command and configuration tests passed (25 and 20), as did focused benchmark tests. Results do not establish live-network recovery time, visual quality, other-codec behavior or production capacity. TASK-CORE-009 is active.

## 2026-12-04 03:33 - Reproducible encoder acceptance verified

- Implemented the isolated `--case encoder` comparison: one warm-up plus three 12-second trials for each single-factor lookahead, threading, preset and tune candidate. Baseline median/p95 input-to-first-encoded-PES latency was 1,360/1,361 ms; all arms retained 300 video frames and segment-boundary keyframes with zero observed socket drops.
- Repeated the comparison with strict PTS correlation and independently checked audio continuity and start/end A/V offsets for all 18 measured captures. Synthetic quality, bitrate, CPU and RSS differ between candidates; no tradeoff budgets were approved, so production defaults remain.
- FFmpeg command and configuration tests passed (25 and 20). Focused benchmark tests passed. The workflow validator now checks all 12 heading-style tasks, dependencies and unchecked acceptance criteria; five validator regression tests passed. TASK-CORE-008 is active.

## 2026-12-04 03:11 - Reproducible TSDuck monitor acceptance verified

- Implemented the exact `--case ts-monitor` command with fresh actual-monitor workers, a private loopback namespace, controlled PSI changes/silence/resume, sender-gap and socket-drop checks, and raw CPU/RSS/I/O/log/event evidence.
- Three 12-second trials per variant: median process CPU was 0.1538 s for `--all-sections` and 0.1204 s for `--all-once`. The latter falsely declared stale while input was live and missed topology change/recovery in all three trials, so no default change is justified.
- Baseline detected topology change, real silence, and recovery in every trial; observed socket drops and Python log records were zero. The focused topology suite passed 36 tests and benchmark evidence tests passed. TASK-CORE-007 is active.

## 2026-12-04 02:58 - Equivalent acceptance verification started

- The user requested per-item equivalent verification. TASK-CORE-006 is active; TASK-CORE-007 through TASK-CORE-012 remain pending until their unchecked criteria are verified.
- Existing measurements and no-change decisions remain evidence, not automatic completion. Implement reproducible component-case verification, preserve safe defaults, and do not operate deployed services.

## 2026-12-04 02:33 - Isolated manager recovery verified

- Exercised the actual internal manager, unicast monitor, Shaka, and FFmpeg in a private loopback network namespace with temporary configuration, PID, log, and output paths; no deployed service was operated.
- One trial each recovered dual-track output in 7.174 s after passthrough Shaka death, 9.213 s after transcode Shaka death, and 17.093 s after FFmpeg death. The FFmpeg case first restarted FFmpeg, then restarted Shaka and FFmpeg after a reported DTS regression.
- Input silence was detected in 5.923 s; after resume, new post-discontinuity audio/video were published in 7.195 s. Shaka/FFmpeg stayed running and the monitor was recreated. All eight selected post-recovery tracks decoded without errors.
- Stable HLS/MPD paths, old-generation files through their 12-second test retention, zero manager exit codes, and reaping of observed workers/monitors were checked. Fixed a shutdown exception by closing recovery before its channel log.
- Full isolated unit suite passed 173 tests. These single synthetic trials do not cover external manager restart, multicast, real network loss, multiple channels, player behavior, or production load.

## 2026-12-04 01:11 - TASK-CORE-012 completed with documented limits

- Added the missing `--case integrated` harness and ran the exact command independently. The component chain covered synthetic topology discovery, TSDuck relay, FFmpeg transcode/passthrough, and Shaka packaging; it does not invoke manager lifecycle.
- Two same-settings captures each ran three trials per mode. The latest run measured publication p50/p95 of 2.374/4.780 s passthrough and 1.550/1.554 s transcode; CPU medians were 0.746 and 8.775 CPU-s, with 0 CC errors and 0 sampled kernel drops. The other run differed in transcode CPU/publication results; fixtures were topology/bitrate matched but not bit-identical, so no improvement is claimed.
- The integrated loss scenario omitted 15 consecutive video PID 256 packets; TSDuck observed exactly one 15-packet continuity gap in both modes. Relays completed and published impaired outputs; this does not establish clean decoded output or automatic recovery. Separate buffer trials covered 7/16-packet bursts.
- The independent audit found 29 HLS and 66 DASH media references resolved; all 16 keyframe checks passed. Output bitrate/quality, network-level loss recovery, timestamp discontinuity in this run, multicast, multi-channel capacity, manager supervision, and player delay remain unmeasured or component-test-only.
- Full suite passed (169 tests); focused topology (36), supervisor (72), Shaka (14), FFmpeg (25), config (20), and integrated harness (2) tests passed. `git diff --check` passed.
- All candidate performance settings were rejected or left unchanged for insufficient/unsafe tradeoff evidence. No production settings changed; representative-load performance is not certified.

## 2026-12-04 00:16 - TASK-CORE-011 completed with no-change decision

- Three 115-second passthrough trials per cadence measured 4s→2s: first complete segment 5.166s→2.765s, steady HLS update interval 4.791s→2.403s, completed video segments 28→47, and aggregate TSDuck/Packager CPU 7.021s→10.011s. Shorter repeated trials showed `.m4s` files 8→16, CPU +34%, and Packager write bytes +0.84%.
- Source GOP was 2.4s, preventing uniform 2s passthrough segments. Transcode keyframes aligned with 4s/2s boundaries. Changing only DASH `minimum_update_period` changed the advertised MPD value but not HLS/MPD write counts.
- Discontinuity markers appeared in audio and video playlists; generation restart retained stable manifest paths. Retention formulas were 104s at 4s segments and 52s at 2s.
- No default/config change: CPU and segment costs increased, GOP constraints apply, and no tradeoff budgets were approved. No player/HTTP measurement; no LL-HLS/subsecond claim. `--case shaka` is unsupported; bounded direct harness evidence and limits are documented.
- Tests passed: Shaka command (14), channel config (20), FFmpeg command (25), supervisor (72). TASK-CORE-012 is now active.

## 2026-12-03 23:50 - TASK-CORE-010 completed with no-change decision

- The 12.032-second synthetic H.264/AAC transport was 15,028,720 bytes / 79,940 TS packets (9.9925 Mb/s by duration; TSDuck PCR rate 10 Mb/s); it included selected and unselected AAC plus PSI/stuffing. Unselected audio was 162.7 kb/s, total audio ~302.7 kb/s, and PSI/stuffing plus PMT ~590.3 kb/s.
- Three trials per path/profile at ~10 Mb/s compared direct and relay paths with 7- and 16-packet bursts. All had zero socket drops, zero relay continuity diagnostics, and no FFmpeg FIFO-overrun warnings. Peak sampled socket queues were 2,304–5,888 bytes; FFmpeg RSS was ~40–41 MiB and relay TSDuck RSS ~42.6–42.7 MiB.
- FFmpeg receive-buffer limit was 786,432 bytes; FIFO capacity is 65,536 units × 188 bytes (12,320,768 bytes, ~9.864 s at measured rate). These represent different buffers. No production sizing change was justified by this single synthetic source; real total-rate/burst/memory envelopes need approval.
- Added tests for 188-byte FIFO units and preservation of explicit URL options. FFmpeg command tests passed (25), channel config tests passed (20). The requested `--case udp` is unsupported; bounded standalone evidence and limitations are documented.
- TASK-CORE-011 is now active; its TASK-CORE-002, TASK-CORE-003, and TASK-CORE-005 dependencies are complete.

## 2026-12-03 23:29 - TASK-CORE-006 completed with measured no-change

- Three fresh-process trials per variant exercised the real monitor using the project TSDuck loader. `--all-sections` baseline median CPU/RSS was 0.114 s / 59.566 MiB; `--all-once` was 0.083 s / 59.621 MiB but falsely emitted stale during active input and missed recovery/topology updates, so the apparent savings were rejected.
- Baseline performed 339 PAT/PMT stat calls per trial (~7–8 ms CPU); XML parse cost was 0.8–1.2 ms, topology reads 2.0–2.9 ms, logs zero, process write counters unchanged. TSDuck disallows combining `--all-sections` with XML output, ruling out plugin merging.
- No production changes were justified. The benchmark runner still lacks `--case ts-monitor`; bounded standalone actual-monitor measurement and rejected candidate are documented in `docs/media-performance.md`.
- Focused TSDuck tests passed (36); full unit suite passed (166); `py_compile` and documentation formatting checks passed.
- TASK-CORE-010 is now active; its TASK-CORE-005 dependency is complete.
