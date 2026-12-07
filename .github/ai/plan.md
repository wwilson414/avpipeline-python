# Media Component Correctness and Performance Plan

## Goal and Boundaries

Consolidate the confirmed FFmpeg/TSDuck/Shaka fixes and implement evidence-based CPU, I/O, memory, and latency improvements for live MPEG-TS channels. Optimization is implementation work, not merely a validation exercise.

- Preserve existing uncommitted changes on `optimize-media-components`; review rather than replace them.
- Retain one source/program/video stream with supported optional audio, source audio ordinals and metadata, fail-fast configuration, bounded supervision, and orderly shutdown.
- Preserve transcode versus passthrough behavior, Shaka v3.9.3 compatibility, and the maintained discontinuity patch. Unicast keeps one TSDuck receiver forwarding local UDP in an isolated spawn process; multicast keeps its original model.
- Preserve default behavior unless an approved compatible improvement is demonstrated; expose latency/quality/resilience tradeoffs through explicit validated configuration.
- Exclude Opus work, encoding ladders, broad architecture/process-management rewrites, production services, and a general metrics platform. Do not claim LL-HLS or promise arbitrary subsecond latency.
- This Planner change owns only `plan.md`. The Decomposer proposes task definitions and acceptance criteria; only the Orchestrator records them in `.github/ai/tasks.md`; no task IDs or execution-state changes are created here.

## Current Implementation Baseline

These fixes were formally reviewed; review findings and verification evidence are preserved in the task archive:

- Shaka passthrough selects track indexes in supported PID order and rejects unsupported selected codecs.
- FFmpeg forces keyframes at configured segment boundaries. The reported 25 fps/GOP 60/4-second synthetic case produced 4.000-second full segments.
- Shaka crash recovery creates new segment generations while keeping public manifest URLs stable. Retired-generation retention is `time_shift_buffer_depth + preserved_segments * segment_duration + segment_duration`, with periodic cleanup.
- TSDuck skips unchanged table parsing, retries transient XML/OS read errors, and deduplicates optional-label warnings.
- Unicast uses the single-receiver forwarding model above. The integrated isolated regression passed 205 tests; this does not certify production performance.

Measured optimization candidates were rejected or left unchanged because of unsafe behavior, insufficient gains, or unresolved tradeoff budgets. Production defaults remain unchanged: FFmpeg `veryfast`, no B-frames, no explicit `zerolatency` tune, and the bounded UDP FIFO policy. Shaka defaults remain 4-second segments/update period, a 15-segment window, and 10 preserved segments. See the task archive for measurements and limitations.

## Delivery Phases

### M1: Consolidate Fixes and Establish a Comparable Baseline

**Status:** Complete and archived. Fix reviews and the synthetic baseline are documented in the task archive. Representative production traffic and player delay remain unverified.

- Review the existing correctness changes against supported PID selection, keyframe/segment coupling, restart generations/retention, topology retries, and single-receiver lifecycle. Apply only identified corrections through subsequent implementation work.
- Establish repeatable synthetic workloads now; representative production traffic is unavailable and is not a prerequisite. Include transcode/passthrough, unicast/multicast, supported video/audio combinations, controlled bitrate bursts, and single-/multi-channel load.
- Record environment, tool/patch versions, encoder settings, resolution/frame rate, total source bitrate, audio layout, channel count, burst pattern, storage, and run length. Use minimal benchmark-only tracing to isolate the dominant phases.
- Separate source-to-packager media delay from completed-segment/manifest publication delay and, where a controlled player is available, source-to-display delay. Measure startup and steady state separately; declare clock/timestamp methods and unavailable measurements explicitly.
- Exit: reviewed correctness baseline and reproducible benchmark recipe/results, with bottlenecks and candidate metrics identified. No fabricated absolute targets.

### M2: Implement Focused Optimization Workstreams

**Status:** Complete and archived. Component candidates were measured; no production tuning defaults were changed because benefits or tradeoff budgets were not established. Evidence and no-change decisions are in the task archive.

#### TSDuck CPU and I/O

- In `src/ts_topology.py`, identify remaining PSI table rewrite, filesystem polling/read, XML parsing, native processor, and log overhead beyond the existing unchanged-file guard.
- Implement the smallest supported reduction in redundant table work/I/O or polling overhead; evaluate TSDuck table emission controls before replacing the monitoring approach.
- Keep topology-change detection, repeated-table liveness, transient-read recovery, warning deduplication, and stale-input detection intact. Do not confuse unchanged table content with absent input.

#### FFmpeg Encoder and MPEG-TS Latency

- In `src/ffmpeg_command.py`, compare encoder lookahead, threading, preset/tune choices, input probe/analyze controls, and MPEG-TS mux/interleave/flush buffering independently before selecting changes.
- Implement measured improvements for supported encoders; do not blanket-enable low-delay flags or assume `zerolatency` is universally safe. Protect timestamps, A/V sync, startup stream discovery, bitrate/quality, and damaged-input recovery.
- Retain forced keyframe alignment with configured segment duration, including GOP/frame-rate combinations that do not naturally divide the segment interval.

#### Unicast Forwarder Startup and Packet Batching

- In `src/ts_topology.py` and focused supervision code in `src/avpipeline.py`, isolate spawn/readiness, first-packet, TSDuck batching, and local-forwarding overhead.
- Tune supported startup/batching controls where results justify it. Preserve one external receiver, native isolation, packet ordering, port ownership, bounded startup/restart, and shutdown/reaping. Do not introduce a second receiver or a new relay service.

#### UDP Receive and FIFO Sizing

- Replace or supplement video-only sizing only after measuring total incoming TS bitrate, bursts, socket limits, FIFO occupancy/backlog where observable, and packet loss. Include audio, TS overhead, and unselected traffic that still reaches the receiver.
- Implement bounded, documented receive/FIFO controls or a justified sizing policy in `src/ffmpeg_command.py`, `src/channel_config.py`, and relay configuration as needed. Distinguish kernel socket bytes from FFmpeg FIFO units of 188-byte packets.
- Preserve explicit source URL overrides and fail-fast validation; do not silently revive the rejected `ffmpeg_udp_fifo_size` field. If reliable total bitrate is unavailable, document a conservative fallback or propose explicit configuration for approval.
- Reduce memory/backlog only with evidence that burst tolerance, UDP drops, and TS continuity do not regress.

#### Shaka Segment and Publication Cadence

- In `src/shaka_command.py`, evaluate segment duration, DASH update period, and actual HLS/DASH publication timing rather than assuming an update-period flag controls all outputs.
- Implement justified configurable cadence changes with `src/channel_config.py` and FFmpeg keyframe coupling. Passthrough cannot manufacture keyframes and remains constrained by source GOPs.
- Account for shorter segments increasing CPU/I/O/request overhead and potentially changing quality/bitrate. Preserve stable public URLs, discontinuity signaling, window/retention semantics, and generation cleanup as duration changes.

For each stream, deliver a measured code improvement or an explicit evidence-based rejection of unsafe/unhelpful candidates, not an unexamined list of flags. Update focused tests and configuration/operator documentation alongside selected changes.

### M3: Integrated Acceptance and Tradeoff Selection

**Status:** Complete and archived. Integrated synthetic acceptance and the isolated 205-test regression passed; no optimization A/B or production improvement is claimed. Production traffic, real network/multi-channel behavior, and controlled-player delay remain unverified.

- Compare baseline and optimized configurations under identical workloads using at least three equal-duration runs each with the same warm-up and measurement procedure.
- Report median/p95 end-to-end and phase latency, component/aggregate CPU and RSS, UDP drops, TS continuity-counter errors, recovery behavior, and segment/manifest correctness. Report controlled playback separately; publication timing alone is not playback latency.
- Accept improvements only when the chosen metric reproducibly decreases beyond observed run variability, media correctness is unchanged, and CPU/memory/quality/bitrate tradeoffs fit explicitly accepted budgets. Retain defaults when that decision is unresolved.
- Exercise topology changes, transient XML failures, loss/bursts, Shaka crash/restart, and retired-generation cleanup. Ensure published references remain available for the promised retention interval.
- Run focused tests plus `PYTHONPATH=src python3 -m unittest discover -s pytest -v`. Use isolated synthetic tools/output paths; do not run manager start/stop/restart against production services without authorization.
- Exit: comparative results and supported settings documented, correctness regressions resolved, and no unexplained resource/loss/recovery regressions. Production representativeness remains a stated limitation until traffic is available.

## Decisions Requiring Explicit Acceptance

- Which observed metric is the primary optimization target, and what CPU, memory, visual-quality, bitrate, burst-loss, and startup/recovery budgets are acceptable?
- May default segment duration/update cadence change, or should lower-latency settings remain opt-in? What source GOP and client playback constraints must be supported?
- Should total-source bitrate/burst assumptions become explicit configuration when automatic observation is insufficient? Approve the configuration surface before introducing it.

Synthetic baseline and safe experiments can proceed without these answers. Default-changing or quality/resilience-reducing behavior cannot. No architecture decision is created by this plan.
