---
role: archive
---

# Archived Tasks

> Completed task entries archived from `.github/ai/tasks.md`.

## Archive Policy

When a milestone is completed, preserve its task IDs, title/status records, and acceptance notes in
this archive. The active `tasks.md` contains only the current milestone and may retain no completed
milestone section after the locked Orchestrator archive transaction.

- Order: newest milestone first (by closing time). Insert new sections immediately below the insert-point marker, never at the end.

<!-- ARCHIVE-INSERT-POINT: newest first. Insert new `## Archived Mxx:` sections immediately below this line. -->

## Archived M1: Review Implemented Fixes and Establish Synthetic Baseline

| ID | Task | Executor | Priority | Status | Depends On | Acceptance Gate |
| ------ | ----- | -------- | -------- | ------ | ---------- | --------------- |
| TASK-CORE-001 | Review Shaka PID selection and selected-codec fail-fast | coder | P0 | done | NONE | Formally review the implementation already present; correct only identified defects and record the disposition.; Passthrough track indexes follow supported PID ordering, including when PMT/source order differs. Selected unsupported codecs fail before launch; discarded unsupported audio neither fails selection nor shifts retained track indexes.; For selected MPEG-1 audio (`0x03`), use bounded payload probing keyed by selected PID to preserve valid Layer III while rejecting Layer I/II before Shaka starts. For unicast, probe only the existing local TSDuck relay, never create a second receiver on the external input port.; Maintained Shaka v3.9.3 patch rejects selected non-Layer-III MPEG audio at runtime, including configuration changes after preflight, without rejecting discarded MPEG audio; provide actionable PID/layer error and avoid publishing invalid audio.; Probe timeout, missing/ambiguous PID, malformed results, and non-MP3 codec fail closed with explicit diagnostics; subprocess lifetime is bounded and reaped. Valid MP3, other codecs, track indexes, ordinals and metadata remain unchanged.; Source audio ordinals, labels/languages, video-only selection, and transcode mappings remain correct. Preserve existing multicast/unicast configuration. |
| TASK-CORE-002 | Review segment-aligned FFmpeg keyframes | reviewer | P0 | done | NONE | Formally review the existing forced-keyframe implementation, not redevelop it.; Keyframe scheduling uses configured segment duration independently of GOP/frame-rate divisibility and remains transcode-only.; Protect the reported 25 fps/GOP 60/4-second case and another non-dividing combination; report measured full-segment durations separately from initial/final partial segments. The reported 4.000-second full segments are prior evidence, not a new verification claim. |
| TASK-CORE-003 | Review Shaka restart generations and retention | reviewer | P0 | done | NONE | Formally review existing restart-generation implementation and fix only discovered gaps.; Restart generates new init/media names while public manifest URLs remain stable; old referenced files survive for `time_shift_buffer_depth + preserved_segments * segment_duration + segment_duration`.; Periodic cleanup removes only eligible retired-generation artifacts, retaining each init file until all its media segments expire; restart/shutdown reaping, discontinuity signaling, and the maintained Shaka v3.9.3 patch remain intact. |
| TASK-CORE-004 | Review TSDuck unchanged-table and transient-read fixes | coder | P0 | done | NONE | Formally review the implemented unchanged-table parsing skip, transient XML/OS read retry, and optional-label warning deduplication.; Unchanged valid/invalid content avoids repeated parsing; partial writes and transient errors remain retryable and real topology changes are detected.; Track PAT and PMT liveness independently after initial topology acceptance; stale input emits an unavailable event and resumed updates clear it without treating unchanged PSI as a topology change.; Retry transient `os.stat` OSErrors without silently killing the monitor thread.; Bound collision-warning deduplication state under unbounded source label churn without recurring warnings for keys still cached. |
| TASK-CORE-005 | Implement isolated synthetic benchmark recipe and capture baseline | coder | P0 | done | NONE | Provide a bounded standalone-tool runner and recipes for `baseline`, `keyframes`, `ts-monitor`, `encoder`, `mpegts`, `relay`, `udp`, `shaka`, and `integrated` cases. Use standard tools plus existing builders rather than a new metrics platform or production instrumentation.; Generate timestamp-identifiable synthetic MPEG-TS with FFmpeg; use TSDuck for controlled forwarding and continuity observation, FFmpeg or direct passthrough as appropriate, patched Shaka for packaging, and ffprobe/output observation for media correctness. Record required tool availability/version checks and exact invocations.; Cover transcode/passthrough, existing multicast/unicast, supported video/audio combinations, bursts, and single-/multi-channel load with the repeatable case matrix. Unexecuted matrix cases and the unavailable Python binding are stated explicitly; no production feature was added.; Capture component/aggregate CPU and RSS, source-to-output median/p95 segment-publication latency, UDP drops, TS continuity-counter errors, startup and standalone-Packager recovery. Separate unavailable source-to-packager delay from measured publication timing; source-to-display remains unmeasured. State clock/timestamp method, sample definition, and unavailable counters explicitly.; Record revision/dirty-diff identity, host/tool/patch versions, source resolution/fps and total TS bitrate, selected/unselected streams, encoder/lookahead/thread settings, topology, channel count, burst pattern, storage, socket limits, run length, warm-up, and sampling procedure.; Capture at least three equal-duration baseline trials per compared workload with identical settings/warm-up; retain raw samples and commands in isolated output and summarize observed variability/bottlenecks. Baseline labels describe current unreviewed implementation; recapture affected cases if review changes it.; Synthetic work proceeded without representative production traffic or completed fix reviews. Missing tools/measurements are explicit limitations, not invented results or performance thresholds. |

### M1 Acceptance Evidence

#### [x] TASK-CORE-001: Review Shaka PID selection and selected-codec fail-fast

- **Status**: `done`
- **Priority**: `high`
- **Depends On**: `NONE`
- **Assigned Role**: `Coder`
- **Scope / Files**:
  - `src/shaka_command.py`
  - `src/avpipeline.py`
  - `patches/shaka-v3.9.3-hls-discontinuity.patch`
  - `pytest/test_shaka_command.py`
  - `pytest/test_channel_supervisor.py`
  - `README.md`
- **Acceptance Criteria**:
  - [x] Formally review the implementation already present; correct only identified defects and record the disposition.
  - [x] Passthrough track indexes follow supported PID ordering, including when PMT/source order differs. Selected unsupported codecs fail before launch; discarded unsupported audio neither fails selection nor shifts retained track indexes.
  - [x] For selected MPEG-1 audio (`0x03`), use bounded payload probing keyed by selected PID to preserve valid Layer III while rejecting Layer I/II before Shaka starts. For unicast, probe only the existing local TSDuck relay, never create a second receiver on the external input port.
  - [x] Maintained Shaka v3.9.3 patch rejects selected non-Layer-III MPEG audio at runtime, including configuration changes after preflight, without rejecting discarded MPEG audio; provide actionable PID/layer error and avoid publishing invalid audio.
  - [x] Probe timeout, missing/ambiguous PID, malformed results, and non-MP3 codec fail closed with explicit diagnostics; subprocess lifetime is bounded and reaped. Valid MP3, other codecs, track indexes, ordinals and metadata remain unchanged.
  - [x] Source audio ordinals, labels/languages, video-only selection, and transcode mappings remain correct. Preserve existing multicast/unicast configuration.
- **Verification**:
  - `PYTHONPATH=src python3 -m unittest discover -s pytest -p 'test_shaka_command.py' -v` and `PYTHONPATH=src python3 -m unittest discover -s pytest -p 'test_channel_supervisor.py' -v` — passed.
  - `PYTHONPATH=src python3 -m unittest discover -s pytest -v` — 161 tests passed.
  - Patched Shaka v3.9.3 built; isolated synthetic MP2/MP3 tests verified early probe rejection, runtime selected MP2 rejection, valid MP3 packaging, and discarded MP2 not blocking output.
  - Reviewer found no actionable issues. Separate packetless selected AAC behavior remains explicitly outside this task.

#### [x] TASK-CORE-002: Review segment-aligned FFmpeg keyframes

- **Status**: `done`
- **Priority**: `high`
- **Depends On**: `NONE`
- **Assigned Role**: `Reviewer`
- **Scope / Files**:
  - `src/ffmpeg_command.py`
  - `pytest/test_ffmpeg_command.py`
- **Acceptance Criteria**:
  - [x] Formally review the existing forced-keyframe implementation, not redevelop it.
  - [x] Keyframe scheduling uses configured segment duration independently of GOP/frame-rate divisibility and remains transcode-only.
  - [x] Protect the reported 25 fps/GOP 60/4-second case and another non-dividing combination; report measured full-segment durations separately from initial/final partial segments. The reported 4.000-second full segments are prior evidence, not a new verification claim.
- **Verification**:
  - `PYTHONPATH=src python3 -m unittest discover -s pytest -p 'test_ffmpeg_command.py' -v` — 24 tests passed.
  - Isolated FFmpeg/Shaka tests: 25 fps/GOP 60 produced seven full 4.000 s segments; 30000/1001 fps/GOP 50 produced six full 4.004 s segments (frame-quantized), initial partial 3.337 s and final partial 0.667 s. Confirmed long GOP 250 does not suppress forced keyframes.
  - Reviewer found no actionable issues. Full suite passed 161 tests during TASK-CORE-001; no production code changed for this task.

#### [x] TASK-CORE-003: Review Shaka restart generations and retention

- **Status**: `done`
- **Priority**: `high`
- **Depends On**: `NONE`
- **Assigned Role**: `Reviewer`
- **Scope / Files**:
  - `src/avpipeline.py`
  - `src/shaka_command.py`
  - `pytest/test_channel_supervisor.py`
  - `pytest/test_shaka_command.py`
- **Acceptance Criteria**:
  - [x] Formally review existing restart-generation implementation and fix only discovered gaps.
  - [x] Restart generates new init/media names while public manifest URLs remain stable; old referenced files survive for `time_shift_buffer_depth + preserved_segments * segment_duration + segment_duration`.
  - [x] Periodic cleanup removes only eligible retired-generation artifacts, retaining each init file until all its media segments expire; restart/shutdown reaping, discontinuity signaling, and the maintained Shaka v3.9.3 patch remain intact.
- **Verification**:
  - `PYTHONPATH=src python3 -m unittest discover -s pytest -p 'test_channel_supervisor.py' -v` — 72 tests passed.
  - `PYTHONPATH=src python3 -m unittest discover -s pytest -p 'test_shaka_command.py' -v` — 14 tests passed.
  - Aged init plus fresh same-generation segment remained; after segment expiry both were removed. Reviewer confirmed per-track/generation grouping and found no residual issue. Live Shaka/client-cache behavior remains for TASK-CORE-012.

#### [x] TASK-CORE-004: Review TSDuck unchanged-table and transient-read fixes

- **Status**: `done`
- **Priority**: `high`
- **Depends On**: `NONE`
- **Assigned Role**: `Coder`
- **Scope / Files**:
  - `src/ts_topology.py`
  - `pytest/test_ts_topology.py`
- **Acceptance Criteria**:
  - [x] Formally review the implemented unchanged-table parsing skip, transient XML/OS read retry, and optional-label warning deduplication.
  - [x] Unchanged valid/invalid content avoids repeated parsing; partial writes and transient errors remain retryable and real topology changes are detected.
  - [x] Track PAT and PMT liveness independently after initial topology acceptance; stale input emits an unavailable event and resumed updates clear it without treating unchanged PSI as a topology change.
  - [x] Retry transient `os.stat` OSErrors without silently killing the monitor thread.
  - [x] Bound collision-warning deduplication state under unbounded source label churn without recurring warnings for keys still cached.
- **Verification**:
  - `PYTHONPATH=src python3 -m unittest discover -s pytest -p 'test_ts_topology.py' -v` — 36 tests passed.
  - `PYTHONPATH=src python3 -m unittest discover -s pytest -v` — 165 tests passed.
  - Deterministic regressions confirm per-table stale detection after acceptance, recovery with unchanged topology only after both tables resume, retry after `os.stat` OSError, and bounded collision-key retention with one warning per retained key.
  - A later deterministic regression found repeated parsing after an invalid-topology error was published and repeated invalid/stale events during PSI loss. The fix reparses only when stale PSI resumes; the isolated topology suite passed 38 tests.

#### [x] TASK-CORE-005: Implement isolated synthetic benchmark recipe and capture baseline

- **Status**: `done`
- **Priority**: `high`
- **Depends On**: `NONE`
- **Assigned Role**: `Coder`
- **Scope / Files**:
  - `scripts/media_benchmark.py` (new, minimal benchmark-only runner/tracing)
  - `docs/media-performance.md` (new recipe and results)
- **Acceptance Criteria**:
  - [x] Provide a bounded standalone-tool runner and recipes for `baseline`, `keyframes`, `ts-monitor`, `encoder`, `mpegts`, `relay`, `udp`, `shaka`, and `integrated` cases. Use standard tools plus existing builders rather than a new metrics platform or production instrumentation.
  - [x] Generate timestamp-identifiable synthetic MPEG-TS with FFmpeg; use TSDuck for controlled forwarding and continuity observation, FFmpeg or direct passthrough as appropriate, patched Shaka for packaging, and ffprobe/output observation for media correctness. Record required tool availability/version checks and exact invocations.
  - [x] Cover transcode/passthrough, existing multicast/unicast, supported video/audio combinations, bursts, and single-/multi-channel load with the repeatable case matrix. Unexecuted matrix cases and the unavailable Python binding are stated explicitly; no production feature was added.
  - [x] Capture component/aggregate CPU and RSS, source-to-output median/p95 segment-publication latency, UDP drops, TS continuity-counter errors, startup and standalone-Packager recovery. Separate unavailable source-to-packager delay from measured publication timing; source-to-display remains unmeasured. State clock/timestamp method, sample definition, and unavailable counters explicitly.
  - [x] Record revision/dirty-diff identity, host/tool/patch versions, source resolution/fps and total TS bitrate, selected/unselected streams, encoder/lookahead/thread settings, topology, channel count, burst pattern, storage, socket limits, run length, warm-up, and sampling procedure.
  - [x] Capture at least three equal-duration baseline trials per compared workload with identical settings/warm-up; retain raw samples and commands in isolated output and summarize observed variability/bottlenecks. Baseline labels describe current unreviewed implementation; recapture affected cases if review changes it.
  - [x] Synthetic work proceeded without representative production traffic or completed fix reviews. Missing tools/measurements are explicit limitations, not invented results or performance thresholds.
- **Verification**:
    - `python3 -m py_compile scripts/media_benchmark.py` — passed.
    - `PYTHONPATH=src python3 scripts/media_benchmark.py --help` — passed.
    - `PYTHONPATH=src python3 scripts/media_benchmark.py --case baseline --trials 3 --work-dir /tmp/avpipeline-core-baseline` — passed; three baseline and three recovery trials per mode.
    - Repeated with `--work-dir /tmp/avpipeline-core-baseline-repeat` — passed; independent output, identical fixture/settings/worktree identity, closely repeated metrics.
    - Raw outputs/commands inspected: both modes produced probeable output, 0 TSDuck continuity errors and 0 sampled loopback UDP drops; all child outputs remained in the unique `/tmp` run directories and child process groups were reaped.
    - `python3 -c 'import tsduck'` — unavailable (`ModuleNotFoundError`); Python TSDuck-monitor CPU/I/O comparison is blocked and documented. TSDuck CLI and the other media tools were available.

## Archived M2: Implement Measured Component Optimizations

| ID | Task | Executor | Priority | Status | Depends On | Acceptance Gate |
| ------ | ----- | -------- | -------- | ------ | ---------- | --------------- |
| TASK-CORE-006 | Reduce TSDuck monitor CPU, I/O, and duplicate-log cost | coder | P0 | done | TASK-CORE-004, TASK-CORE-005 | Attribute remaining native processor, table emission/rewrite, polling/read, XML parsing, and logging cost beyond the existing unchanged-file guard.; Compare supported TSDuck table emission controls first; implement the smallest measured redundant-work/I/O reduction without replacing the monitoring architecture.; Consider warning-dedup state growth under PID/topology churn; if changed, bound/reset state without reintroducing recurring optional-label spam.; Retain topology-change detection, repeated-table liveness, transient retries, stale-input detection and recovery. Record CPU, RSS, I/O operations/bytes, log counts, detection/recovery behavior and tradeoffs versus identical baseline runs.; Meet the shared optimization gate, including evidence-based no-change if candidates provide no benefit. |
| TASK-CORE-007 | Optimize FFmpeg encoder latency and CPU/quality tradeoffs | coder | P0 | done | TASK-CORE-002, TASK-CORE-005 | Compare current `veryfast`, no-B-frame/no-explicit-zerolatency baseline against supported encoder lookahead, threading, preset and tune candidates one factor at a time.; Implement justified encoder-specific improvements or validated opt-in settings, not blanket `zerolatency`/low-delay flags. Preserve fail-fast validation and passthrough behavior.; Measure input-to-encoded-output median/p95 latency, CPU/RSS, quality and bitrate tradeoffs with a declared comparison method; retain defaults where budgets/acceptance are unresolved.; Preserve keyframe/segment coupling for non-dividing GOP/fps combinations and A/V sync/timestamps. Do not mix probe/mux experiments into encoder comparisons.; Meet the shared optimization gate; document candidate rejection if no safe improvement is demonstrated. |
| TASK-CORE-008 | Optimize MPEG-TS probing and mux buffering independently | coder | P0 | done | TASK-CORE-005 | Run separate input probe/analyze and output MPEG-TS interleave/mux-delay/flush experiments with encoder settings fixed; distinguish startup discovery from steady-state buffering.; Implement measured supported controls/improvements, explicitly opt-in for resilience/latency tradeoffs; validate option placement, types/ranges and retained defaults.; Test delayed PSI/audio discovery, supported layouts, discontinuous timestamps and damaged-input recovery. Preserve all selected streams, A/V sync and bounded recovery; do not assume smaller probe/buffer values are universally safe.; Report median/p95 phase latency, startup, CPU/I/O and recovery for each independent experiment. Meet the shared optimization gate, allowing separate evidence-based no-change decisions for probing and muxing. |
| TASK-CORE-009 | Optimize single-receiver unicast startup and forwarding batches | coder | P0 | done | TASK-CORE-005 | Measure spawn/readiness, first packet, native batching, local forwarding and consumer startup separately before selecting supported startup/batching improvements.; Retain one external unicast receiver in an isolated spawn process, packet ordering, port ownership, bounded startup/restart and orderly shutdown/reaping. Existing multicast/unicast configuration is preserved, not reimplemented.; Implement the smallest justified improvement without a second receiver or relay service; report latency/CPU/packet-loss/CC and startup/recovery comparisons.; Coordinate batch/burst assumptions with TASK-CORE-010 through shared baseline settings; neither stream requires the other's implementation. Combined effects are checked in TASK-CORE-012.; Meet the shared optimization gate, including documented no-change when unsupported or unhelpful. |
| TASK-CORE-010 | Size UDP receive/FIFO buffers using total input and bursts | coder | P0 | done | TASK-CORE-005 | Compare current video-only estimate with actual TOTAL incoming TS bitrate/bursts, including audio, TS overhead and unselected traffic reaching each receiver; account for relay batching and kernel socket limits.; Implement a justified bounded sizing policy or approved validated controls; distinguish socket bytes from FFmpeg FIFO units of 188-byte TS packets. If reliable total bitrate is unavailable, document a conservative fallback or obtain approval for explicit source assumptions.; Preserve explicit source URL overrides without duplicate options and fail-fast validation. Do not revive rejected `ffmpeg_udp_fifo_size`.; Measure RSS, latency/backlog or occupancy where observable, UDP drops and CC under steady/burst loads. Do not equate FIFO capacity with steady-state latency or reduce burst resilience without acceptance.; Document relay receive settings as part of the measured path; any required relay code change stays owned by TASK-CORE-009 rather than duplicating that work.; Meet the shared optimization gate; a measured no-change decision must explain why proposed sizing/controls do not safely improve the baseline. |
| TASK-CORE-011 | Optimize Shaka segment/update/publication cadence | coder | P0 | done | TASK-CORE-002, TASK-CORE-003, TASK-CORE-005 | Measure actual segment completion and HLS/DASH publication versus configured segment/update cadence; do not assume the DASH update flag controls HLS or claim LL-HLS/subsecond playback.; Implement justified cadence improvements/validated opt-in controls while preserving defaults unless explicitly approved. Account for shorter-segment CPU/I/O/request cost and bitrate/quality changes.; Reuse existing FFmpeg coupling to configured segment duration; verify transcode keyframe boundaries and document passthrough source-GOP constraints. Encoder optimization is not a prerequisite.; Preserve stable manifest URLs, discontinuity patch behavior, live window/preserved-segment semantics, retention formula and generation cleanup across tested durations.; Meet the shared optimization gate with measured publication/phase latency and overhead comparisons or evidence-based no-change. |

### M2 Acceptance Evidence

#### [x] TASK-CORE-006: Reduce TSDuck monitor CPU, I/O, and duplicate-log cost

- **Status**: `done`
- **Priority**: `high`
- **Depends On**: `TASK-CORE-004`, `TASK-CORE-005`
- **Assigned Role**: `Coder`
- **Scope / Files**:
  - `src/ts_topology.py`
  - `pytest/test_ts_topology.py`
  - `scripts/media_benchmark.py`
  - `scripts/media_component_benchmark.py`
  - `pytest/test_media_benchmark.py`
  - `docs/media-performance.md`
- **Acceptance Criteria**:
  - [x] Attribute remaining native processor, table emission/rewrite, polling/read, XML parsing, and logging cost beyond the existing unchanged-file guard.
  - [x] Compare supported TSDuck table emission controls first; implement the smallest measured redundant-work/I/O reduction without replacing the monitoring architecture.
  - [x] Consider warning-dedup state growth under PID/topology churn; if changed, bound/reset state without reintroducing recurring optional-label spam.
  - [x] Retain topology-change detection, repeated-table liveness, transient retries, stale-input detection and recovery. Record CPU, RSS, I/O operations/bytes, log counts, detection/recovery behavior and tradeoffs versus identical baseline runs.
  - [x] Meet the shared optimization gate, including evidence-based no-change if candidates provide no benefit.
- **Verification**:
  - `PYTHONPATH=src python3 -m unittest discover -s pytest -p 'test_ts_topology.py' -v` — 36 passed with private runtime paths and network namespace.
  - `PYTHONPATH=src python3 scripts/media_benchmark.py --case ts-monitor --trials 3 --work-dir /tmp/avpipeline-core-ts-monitor` — passed; three trials per variant. `--all-once` caused false stale detection and missed topology/recovery in all trials, so the shared gate permits measured no-change.
  - Raw metrics, worker events, commands, limitations, and the decision are documented in `docs/media-performance.md`; focused benchmark evidence tests passed.

#### [x] TASK-CORE-007: Optimize FFmpeg encoder latency and CPU/quality tradeoffs

- **Status**: `done`
- **Priority**: `high`
- **Depends On**: `TASK-CORE-002`, `TASK-CORE-005`
- **Assigned Role**: `Coder`
- **Scope / Files**:
  - `src/ffmpeg_command.py`
  - `src/channel_config.py`
  - `pytest/test_ffmpeg_command.py`
  - `pytest/test_channel_config.py`
  - `scripts/media_benchmark.py`
  - `scripts/media_component_benchmark.py`
  - `pytest/test_media_benchmark.py`
  - `docs/media-performance.md`
- **Acceptance Criteria**:
  - [x] Compare current `veryfast`, no-B-frame/no-explicit-zerolatency baseline against supported encoder lookahead, threading, preset and tune candidates one factor at a time.
  - [x] Implement justified encoder-specific improvements or validated opt-in settings, not blanket `zerolatency`/low-delay flags. Preserve fail-fast validation and passthrough behavior.
  - [x] Measure input-to-encoded-output median/p95 latency, CPU/RSS, quality and bitrate tradeoffs with a declared comparison method; retain defaults where budgets/acceptance are unresolved.
  - [x] Preserve keyframe/segment coupling for non-dividing GOP/fps combinations and A/V sync/timestamps. Do not mix probe/mux experiments into encoder comparisons.
  - [x] Meet the shared optimization gate; document candidate rejection if no safe improvement is demonstrated.
- **Verification**:
  - `PYTHONPATH=src python3 -m unittest discover -s pytest -p 'test_ffmpeg_command.py' -v` — 25 passed.
  - `PYTHONPATH=src python3 -m unittest discover -s pytest -p 'test_channel_config.py' -v` — 20 passed.
  - `PYTHONPATH=src python3 scripts/media_benchmark.py --case encoder --trials 3 --work-dir /tmp/avpipeline-core-encoder` — passed; six single-factor arms, three 12-second trials and one warm-up per arm. A second capture passed strict video PTS correlation; all 18 measured captures were independently checked for audio continuity and A/V offsets.
  - Baseline input-to-encoded median/p95 was 1,360/1,361 ms; faster candidates changed bitrate, quality, CPU or memory. No tradeoff budgets were approved, so the shared gate permits documented no-change. Raw commands, quality logs, results and limits are in `docs/media-performance.md`.

#### [x] TASK-CORE-008: Optimize MPEG-TS probing and mux buffering independently

- **Status**: `done`
- **Priority**: `high`
- **Depends On**: `TASK-CORE-005`
- **Assigned Role**: `Coder`
- **Scope / Files**:
  - `src/ffmpeg_command.py`
  - `src/channel_config.py`
  - `pytest/test_ffmpeg_command.py`
  - `pytest/test_channel_config.py`
  - `docs/media-performance.md`
- **Acceptance Criteria**:
  - [x] Run separate input probe/analyze and output MPEG-TS interleave/mux-delay/flush experiments with encoder settings fixed; distinguish startup discovery from steady-state buffering.
  - [x] Implement measured supported controls/improvements, explicitly opt-in for resilience/latency tradeoffs; validate option placement, types/ranges and retained defaults.
  - [x] Test delayed PSI/audio discovery, supported layouts, discontinuous timestamps and damaged-input recovery. Preserve all selected streams, A/V sync and bounded recovery; do not assume smaller probe/buffer values are universally safe.
  - [x] Report median/p95 phase latency, startup, CPU/I/O and recovery for each independent experiment. Meet the shared optimization gate, allowing separate evidence-based no-change decisions for probing and muxing.
- **Verification**:
  - `PYTHONPATH=src python3 -m unittest discover -s pytest -p 'test_ffmpeg_command.py' -v` — 25 passed.
  - `PYTHONPATH=src python3 -m unittest discover -s pytest -p 'test_channel_config.py' -v` — 20 passed.
  - `PYTHONPATH=src python3 scripts/media_benchmark.py --case mpegts --trials 3 --work-dir /tmp/avpipeline-core-mpegts` — passed; three trials and one warm-up per live arm. Reduced probing failed all delayed-input trials; no mux candidate demonstrated a material latency benefit. The shared gate permits separate no-change decisions.
  - Three offline recovery trials per fault/setting and six video-only checks retained selected layouts and continuous PTS; all 42 outputs subsequently decoded video and available audio after the fault. The runner now includes the decode check; evidence and limits are in `docs/media-performance.md`.

#### [x] TASK-CORE-009: Optimize single-receiver unicast startup and forwarding batches

- **Status**: `done`
- **Priority**: `high`
- **Depends On**: `TASK-CORE-005`
- **Assigned Role**: `Coder`
- **Scope / Files**:
  - `src/ts_topology.py`
  - `src/avpipeline.py`
  - `pytest/test_ts_topology.py`
  - `pytest/test_channel_supervisor.py`
  - `docs/media-performance.md`
- **Acceptance Criteria**:
  - [x] Measure spawn/readiness, first packet, native batching, local forwarding and consumer startup separately before selecting supported startup/batching improvements.
  - [x] Retain one external unicast receiver in an isolated spawn process, packet ordering, port ownership, bounded startup/restart and orderly shutdown/reaping. Existing multicast/unicast configuration is preserved, not reimplemented.
  - [x] Implement the smallest justified improvement without a second receiver or relay service; report latency/CPU/packet-loss/CC and startup/recovery comparisons.
  - [x] Coordinate batch/burst assumptions with TASK-CORE-010 through shared baseline settings; neither stream requires the other's implementation. Combined effects are checked in TASK-CORE-012.
  - [x] Meet the shared optimization gate, including documented no-change when unsupported or unhelpful.
- **Verification**:
  - Topology and supervisor suites passed 37 and 73 tests in isolated runtime/network namespaces. A live-worker crash regression failed before replacing the cross-process stop event with a pipe and passed afterward.
  - `PYTHONPATH=src python3 scripts/media_benchmark.py --case relay --trials 3 --work-dir /tmp/avpipeline-core-relay-fixed` — passed; default and burst-16 healthy, crash and Shaka-consumer comparisons each used three measurements. Healthy output was byte-identical with zero drops/CC; crash-window loss and continuity events were recorded. No batching change was justified.
  - `PYTHONPATH=src python3 scripts/manager_recovery_test.py --scenario transcode-relay --work-dir /tmp/avpipeline-manager-relay-crash` — the real isolated manager reattached the relay in 4.015 s and published decoded new audio/video in 10.811 s after one injected worker crash.

#### [x] TASK-CORE-010: Size UDP receive/FIFO buffers using total input and bursts

- **Status**: `done`
- **Priority**: `high`
- **Depends On**: `TASK-CORE-005`
- **Assigned Role**: `Coder`
- **Scope / Files**:
  - `src/ffmpeg_command.py`
  - `src/channel_config.py`
  - `pytest/test_ffmpeg_command.py`
  - `pytest/test_channel_config.py`
  - `docs/media-performance.md`
- **Acceptance Criteria**:
  - [x] Compare current video-only estimate with actual TOTAL incoming TS bitrate/bursts, including audio, TS overhead and unselected traffic reaching each receiver; account for relay batching and kernel socket limits.
  - [x] Implement a justified bounded sizing policy or approved validated controls; distinguish socket bytes from FFmpeg FIFO units of 188-byte TS packets. If reliable total bitrate is unavailable, document a conservative fallback or obtain approval for explicit source assumptions.
  - [x] Preserve explicit source URL overrides without duplicate options and fail-fast validation. Do not revive rejected `ffmpeg_udp_fifo_size`.
  - [x] Measure RSS, latency/backlog or occupancy where observable, UDP drops and CC under steady/burst loads. Do not equate FIFO capacity with steady-state latency or reduce burst resilience without acceptance.
  - [x] Document relay receive settings as part of the measured path; any required relay code change stays owned by TASK-CORE-009 rather than duplicating that work.
  - [x] Meet the shared optimization gate; a measured no-change decision must explain why proposed sizing/controls do not safely improve the baseline.
- **Verification**:
  - FFmpeg command and configuration suites passed 25 and 20 tests.
  - `PYTHONPATH=src python3 scripts/media_benchmark.py --case udp --trials 3 --work-dir /tmp/avpipeline-core-udp` — passed; direct and actual spawned-relay arms compared 65,536 versus 66,423 FIFO units under 7/16-packet source bursts. All socket drops and relay/output continuity events were zero; 300 selected video frames were correlated per trial.
  - The measured total 9.990 Mb/s fixture included two audio PIDs and PSI/stuffing. The larger FIFO did not materially reduce latency; existing bounded fallback and URL overrides remain. Direct FFmpeg raw input byte counts, internal FIFO occupancy and a production burst envelope were unavailable.

#### [x] TASK-CORE-011: Optimize Shaka segment/update/publication cadence

- **Status**: `done`
- **Priority**: `high`
- **Depends On**: `TASK-CORE-002`, `TASK-CORE-003`, `TASK-CORE-005`
- **Assigned Role**: `Coder`
- **Scope / Files**:
  - `src/shaka_command.py`
  - `src/channel_config.py`
  - `pytest/test_shaka_command.py`
  - `pytest/test_channel_config.py`
  - `docs/media-performance.md`
- **Acceptance Criteria**:
  - [x] Measure actual segment completion and HLS/DASH publication versus configured segment/update cadence; do not assume the DASH update flag controls HLS or claim LL-HLS/subsecond playback.
  - [x] Implement justified cadence improvements/validated opt-in controls while preserving defaults unless explicitly approved. Account for shorter-segment CPU/I/O/request cost and bitrate/quality changes.
  - [x] Reuse existing FFmpeg coupling to configured segment duration; verify transcode keyframe boundaries and document passthrough source-GOP constraints. Encoder optimization is not a prerequisite.
  - [x] Preserve stable manifest URLs, discontinuity patch behavior, live window/preserved-segment semantics, retention formula and generation cleanup across tested durations.
  - [x] Meet the shared optimization gate with measured publication/phase latency and overhead comparisons or evidence-based no-change.
- **Verification**:
  - Shaka, configuration, FFmpeg, supervisor and benchmark suites passed 156 tests in a private runtime/network namespace.
  - `PYTHONPATH=src python3 scripts/media_benchmark.py --case shaka --trials 3 --work-dir /tmp/avpipeline-core-shaka` — five cadence arms passed, with one warm-up and three trials each. All sampled UDP drops were zero and every segment began with a keyframe.
  - Shorter targets improved local publication but increased segment/manifest work and CPU; passthrough remained source-GOP-limited. Changing only DASH update period did not improve HLS/MPD write cadence. Retained existing defaults; single-run quality and player/production limits are documented.

## Archived M3: Integrated Acceptance and Tradeoff Selection

| ID | Task | Executor | Priority | Status | Depends On | Acceptance Gate |
| ------ | ----- | -------- | -------- | ------ | ---------- | --------------- |
| TASK-CORE-012 | Run integrated comparisons and full regression; document supported settings | tester | P0 | done | TASK-CORE-001, TASK-CORE-002, TASK-CORE-003, TASK-CORE-004, TASK-CORE-005, TASK-CORE-006, TASK-CORE-007, TASK-CORE-008, TASK-CORE-009, TASK-CORE-010, TASK-CORE-011 | Compare the captured correctness baseline and selected combined settings with at least three equal-duration trials each under identical workload/warm-up/settings except the tested changes. Identify review-driven baseline changes and retain comparable records.; Report median/p95 end-to-end and phase latency, component/aggregate CPU/RSS, startup/recovery, UDP drops/CC, bitrate/quality, and segment/manifest correctness. Report controlled-player delay separately or explicitly unavailable.; Exercise topology changes, transient XML errors, loss/bursts, Shaka crash/restart, discontinuities and retired-generation cleanup; published references remain available throughout promised retention. Check relay/buffer interactions and encoder/keyframe/cadence combinations.; Accept an improvement only when reproducible beyond observed run variability, with unchanged correctness and explicitly accepted tradeoff budgets. Retain defaults when acceptance is unresolved; document rejected candidates and supported opt-in settings without invented evidence or absolute targets.; Run full regression; the reported 153 prior passes are not formal review or current certification. Route failures to their owning implementation tasks rather than expanding this task into unrelated production work.; Document representative-load validation as a later external dependency on authorized traffic/environment. Its absence does not block synthetic work or falsely certify production performance; explicitly identify any resulting acceptance limitation. |

### M3 Acceptance Evidence

#### [x] TASK-CORE-012: Run integrated comparisons and full regression; document supported settings

- **Status**: `done`
- **Priority**: `high`
- **Depends On**: `TASK-CORE-001`, `TASK-CORE-002`, `TASK-CORE-003`, `TASK-CORE-004`, `TASK-CORE-005`, `TASK-CORE-006`, `TASK-CORE-007`, `TASK-CORE-008`, `TASK-CORE-009`, `TASK-CORE-010`, `TASK-CORE-011`
- **Assigned Role**: `Tester`
- **Scope / Files**:
  - `scripts/media_benchmark.py` (integrated-case harness required by this task's verification command)
  - `docs/media-performance.md`
  - `README.md` (supported configuration/operator guidance)
- **Acceptance Criteria**:
  - [x] Compare the captured correctness baseline and selected combined settings with at least three equal-duration trials each under identical workload/warm-up/settings except the tested changes. Identify review-driven baseline changes and retain comparable records.
  - [x] Report median/p95 end-to-end and phase latency, component/aggregate CPU/RSS, startup/recovery, UDP drops/CC, bitrate/quality, and segment/manifest correctness. Report controlled-player delay separately or explicitly unavailable.
  - [x] Exercise topology changes, transient XML errors, loss/bursts, Shaka crash/restart, discontinuities and retired-generation cleanup; published references remain available throughout promised retention. Check relay/buffer interactions and encoder/keyframe/cadence combinations.
  - [x] Accept an improvement only when reproducible beyond observed run variability, with unchanged correctness and explicitly accepted tradeoff budgets. Retain defaults when acceptance is unresolved; document rejected candidates and supported opt-in settings without invented evidence or absolute targets.
  - [x] Run full regression; the reported 153 prior passes are not formal review or current certification. Route failures to their owning implementation tasks rather than expanding this task into unrelated production work.
  - [x] Document representative-load validation as a later external dependency on authorized traffic/environment. Its absence does not block synthetic work or falsely certify production performance; explicitly identify any resulting acceptance limitation.
- **Verification**:
  - `PYTHONPATH=src python3 -m unittest discover -s pytest -v` — 205 tests passed with isolated runtime paths and network namespace.
  - `PYTHONPATH=src python3 scripts/media_benchmark.py --case integrated --trials 3 --work-dir /tmp/avpipeline-core-integrated-final-20261204` — two modes and two identical-settings cohorts used one hashed fixture, one warm-up and three trials each. No optimization A/B or performance improvement is claimed.
  - All 24 outputs had 150 nonempty HLS and 150 nonempty DASH init/media references. Normal/recovery trials had zero observed socket drops and continuity events; both intentional-loss runs detected 15 omitted video packets. Component cases covered topology changes, transient XML errors, bursts, relay/buffer interactions and cadence/keyframe combinations.
  - `PYTHONPATH=src python3 scripts/manager_recovery_test.py --work-dir /tmp/avpipeline-manager-recovery` — single isolated unicast recovery trials per fault passed, including decoded post-recovery audio/video, stable paths, 12-second test retention and process reaping. A separate relay-crash trial and simulated 104/52-second retention checks are documented.
  - Results, rejected candidates, review-driven fixes and measurement limits are in `docs/media-performance.md`. Steady-state source-to-Packager delay, controlled-player delay, real network/multi-channel behavior and representative production load remain unavailable or unverified.

## Archived Mxx: <Milestone title>

| ID | Task | Executor | Priority | Status | Depends On | Acceptance Gate |
| ------ | ----- | -------- | -------- | ------ | ---------- | --------------- |
| TASK-... | <Task title> | <executor> | <priority> | done | <dependencies> | <acceptance criteria> |

### Mxx Acceptance Evidence

#### [x] TASK-...: <Task title>

- <Preserve the full recorded task details, acceptance criteria and verification evidence.>
