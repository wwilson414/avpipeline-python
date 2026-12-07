# Synthetic Media Pipeline Baseline

This is a repeatable, isolated baseline for comparing the current media-pipeline
implementation before component experiments. It is not a production-tuning
recommendation or a production-traffic performance claim.

## Safety and invocation

The baseline harness in `scripts/media_benchmark.py` runs standalone `ffmpeg`,
`ffprobe`, `tsp`, and `packager` children. It never invokes
`src/avpipeline.py`, accesses manager PID/log/output directories, or changes
service configuration. Ports are ephemeral loopback UDP ports;
outputs, logs, raw metrics, and commands stay in a unique directory below the
system temporary directory. The harness rejects work directories outside that
temporary directory, bounds trial duration/count and child lifetime, and reaps
only its own process groups. It retains results rather than deleting them.

Run from the repository root:

```bash
python3 -m py_compile scripts/media_benchmark.py
PYTHONPATH=src python3 scripts/media_benchmark.py --help
PYTHONPATH=src python3 scripts/media_benchmark.py \
  --case baseline --trials 3 --work-dir /tmp/avpipeline-core-baseline
```

Defaults are one 12-second warm-up plus three 12-second trials for each of
transcode and passthrough, followed by three controlled recovery trials per
mode. Minimums are three trials and ten seconds; duration is capped at five
minutes. Use a fresh `--work-dir` for an independent repeat. `--mode` may select
one pipeline mode, but each run still performs three baseline and three
recovery trials.

Every successful run has a unique `media-benchmark-<id>` child directory with:

- `baseline.json`: tool/host/configuration identity, warm-up, raw per-trial
  samples, summaries, recovery results, and known limits.
- `commands.json`: exact argument arrays and log paths for every executed tool.
- `source-probe.json`, `source-video-pts.csv`, and the synthetic MPEG-TS fixture.
- One isolated subdirectory per warm-up, baseline trial, and recovery trial,
  containing HLS/DASH output, ffprobe result, and raw child logs.

Do not delete or overwrite another run's directory. Keep both output
directories when comparing revisions.

## TASK-CORE-012 integrated synthetic case

The integrated case is implemented in the standalone harness and runs both
pipeline modes with the same generated input/settings in a private, loopback-only
network namespace. For each mode it uses the same hashed fixture for two
same-settings cohorts, each with a warm-up and three measurement trials; neither
cohort is an optimized candidate. It performs actual
`ts_topology.discover_topology("file", [fixture])` discovery for each warm-up,
trial, and recovery run, then exercises TSDuck continuity/regulation and a
loopback UDP relay, the existing FFmpeg command builder in transcode mode, and
the existing Shaka command builder in both modes. HLS/DASH manifests, referenced
segments, the first video segment's keyframe, continuity diagnostics, and
sampled UDP socket drops are checked. Recovery kills and directly restarts
only the benchmark's Packager child with a new segment generation.

Run the prescribed command:

```bash
PYTHONPATH=src python3 scripts/media_benchmark.py \
  --case integrated --trials 3 \
  --work-dir /tmp/avpipeline-core-integrated
```

### Current identical-fixture comparison

The final capture used one fixture for both pipeline modes and both cohorts;
its SHA-256 was
`4b2aa36680d81b7c9cffa58afbe236be555a3c1bf43645336e82b32b7a8aa6c1`.
Each cohort had one 12-second warm-up and three 12-second trials per mode.
The cohorts use **identical defaults**, not a hypothetical optimized
configuration: no candidate passed the existing tradeoff gate.

| Mode / cohort | Discovery median / p95, s | Both tracks median / p95, s | PDT-to-file median / p95, s | CPU median / p95, s | Concurrent RSS median / p95, MiB |
| --- | ---: | ---: | ---: | ---: | ---: |
| Passthrough / reference | 0.233 / 0.233 | 5.101 / 5.104 | 2.374 / 4.779 | 0.749 / 0.760 | 127.1 / 127.4 |
| Passthrough / selected default | 0.232 / 0.235 | 5.101 / 5.101 | 2.375 / 4.780 | 0.756 / 0.763 | 128.0 / 129.6 |
| Transcode / reference | 0.231 / 0.232 | 6.239 / 6.240 | 1.551 / 1.565 | 8.827 / 8.846 | 505.6 / 510.6 |
| Transcode / selected default | 0.232 / 0.233 | 6.235 / 6.238 | 1.553 / 1.559 | 8.808 / 8.940 | 506.0 / 506.0 |

Both-tracks startup is from the TSDuck source-process launch to referenced,
nonempty video and audio HLS media files, sampled every 50 ms. Discovery is
file-based and precedes startup; its CPU/RSS is excluded. The PDT metric is
Packager's ingest-time program-date-time to media-file mtime, with p95 pooled
over segment samples. Neither is source-to-display delay or an internal
source-to-Packager queue measurement. Nearest-rank p95 of three trials is the
largest sample; do not infer statistically stable tail behavior.

Per-component CPU and peak RSS median / p95 for the same trials:

| Mode / cohort / component | CPU, s | Peak RSS, MiB |
| --- | ---: | ---: |
| Passthrough / reference / TSDuck | 0.232 / 0.236 | 41.6 / 42.0 |
| Passthrough / reference / Shaka | 0.513 / 0.530 | 91.7 / 92.0 |
| Passthrough / selected / TSDuck | 0.232 / 0.233 | 41.8 / 42.3 |
| Passthrough / selected / Shaka | 0.523 / 0.532 | 91.6 / 91.6 |
| Transcode / reference / TSDuck | 0.239 / 0.241 | 42.4 / 42.8 |
| Transcode / reference / FFmpeg | 8.184 / 8.186 | 381.0 / 382.0 |
| Transcode / reference / Shaka | 0.404 / 0.428 | 87.4 / 87.4 |
| Transcode / selected / TSDuck | 0.231 / 0.236 | 42.7 / 42.8 |
| Transcode / selected / FFmpeg | 8.160 / 8.295 | 381.1 / 381.1 |
| Transcode / selected / Shaka | 0.414 / 0.417 | 87.4 / 87.8 |

Aggregate RSS is the largest simultaneously sampled sum, not a sum of the
individual `wait4` peaks. Per-component latency experiments used different
isolated workloads: actual-relay forwarding median/p95 was 0.173/0.303 ms;
FFmpeg input-to-encoded-PES was 1,360/1,361 ms. These phases must not be added
to the integrated PDT measurement.

Video bitrate medians were 9.046 Mb/s for passthrough in both cohorts and
8.006/8.005 Mb/s for transcode reference/selected. All six passthrough
matched-frame comparisons reported PSNR `inf` and SSIM 1.0; transcode PSNR
was 22.746643–22.746734 dB and SSIM approximately 0.934036. These compare
decoded output to the decoded synthetic H.264 source, not a raw studio source;
they are not production quality certification.

All normal and recovery trials had zero observed UDP socket drops and
continuity events. Independent post-validation resolved 150 HLS and 150 DASH
init/media references across 24 warm-up, measurement, recovery and loss runs;
all referenced files were nonempty. All measured video segments began with a
keyframe and all child exit states matched the controlled shutdown/restart.
The deliberate 15-packet video omission was observed in each mode; its output
is impaired and is not evidence of lossless recovery.

Three standalone Packager restarts per mode reached referenced new-generation
video **and** audio in 4.897/4.898 seconds median/p95 for passthrough and
3.631/3.631 seconds for transcode. This measures a direct Packager restart, not
the manager. The separate manager fault tests and their limits are documented
below. After this capture, the benchmark also gained an explicit early-consumer
exit guard and verifies every HLS and finite `$Time$` DASH timeline reference;
the captured children and all manifest references were checked afterward.

Raw evidence:
`/tmp/avpipeline-core-integrated-final-20261204/media-benchmark-68f1071ccafb42bcb48de19e268d0428/`
(`baseline.json`, `commands.json`, manifests, segments, probes and logs).
The capture's worktree identity predates these benchmark validation and
documentation/workflow updates; production media settings did not change.

### Historical integrated captures

The historical capture below completed on 2026-12-04, before the startup and
aggregate-RSS measurement corrections described in the current comparison.
Its timing and RSS values are not directly comparable with corrected captures.
Raw evidence is retained at
`/tmp/avpipeline-core-integrated/media-benchmark-037bc302f16c4cb0bd750f71cd8272a1/`:
`baseline.json` has the settings, topology discovery, results and limits;
`commands.json` has exact command argument arrays and topology API calls.
Each warm-up/trial/recovery directory retains process logs, manifests, segments,
ffprobe output and correctness evidence. The run used one 12-second warm-up
and three 12-second measurement trials per mode, plus three controlled Shaka
restart trials per mode. It used the fixture's discovered H.264 PID 256 and
AAC PID 257, 10 Mb/s regulated loopback relay, 4-second segments, GOP 60 and
8.5 Mb/s transcode target. TSDuck topology discovery took 0.232–0.238 seconds
per measured trial.

| Mode | Pipeline CPU median (range), s | Peak RSS median (range), MiB | Startup median (range), s | Publication latency median, s | Pooled p95, s | CC errors | Sampled UDP drops |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Passthrough | 0.729 (0.724–0.731) | 127.1 (105.1–129.1) | 2.860 (2.859–2.860) | 2.374 | 4.780 | 0 | 0 |
| Transcode | 9.099 (8.968–9.172) | 508.3 (498.6–511.3) | 4.962 (4.910–5.019) | 1.502 | 1.518 | 0 | 0 |

Controlled Packager-child recovery medians were 4.851 seconds
(4.851–4.852) for passthrough and 3.688 seconds (3.684–3.691) for transcode.
All six measured trials in each mode published video/audio HLS playlists,
master and DASH manifests; ffprobe confirmed the first frame of the first
video fragment was a keyframe. Each normal measurement trial published two
video CMAF segments; the restart trials published one or two new-generation
video segments. No sampled UDP drops or TSDuck continuity errors were
observed. Historical startup measured the first `.m4s` file appearing, not
verified publication; historical aggregate RSS summed each child's previous
peak rather than simultaneous samples. Per-process CPU/RSS and raw per-trial
samples are also in `baseline.json`.

### Independent Tester repeat and direct comparison

The independent Tester run also passed. Its separate raw capture is retained
at
`/tmp/avpipeline-core-integrated-verify/media-benchmark-bfbc24b5bad547e3b162c14c2dd6d4c5/`
(`baseline.json`, `commands.json`, manifests, segments, keyframe probes and
child logs). Its `baseline.json` confirms the same benchmark settings: one
12-second warm-up, three 12-second trials per mode, the same source profile,
segment/GOP and encoder settings, and three recovery trials per mode.

| Same-settings capture | Transcode CPU median (range), s | Transcode publication median / pooled p95, s |
| --- | ---: | ---: |
| First capture: `/tmp/avpipeline-core-integrated/media-benchmark-037bc302f16c4cb0bd750f71cd8272a1/` | 9.099 (8.968–9.172) | 1.502 / 1.518 |
| Independent Tester repeat: `/tmp/avpipeline-core-integrated-verify/media-benchmark-bfbc24b5bad547e3b162c14c2dd6d4c5/` | 8.811 (8.744–8.880) | 1.553 / 1.555 |

The transcode CPU ranges do not overlap, and publication latency also differs
between captures. These are **same-settings repeat runs**, not a
baseline-versus-optimized comparison: no candidate settings were accepted or
changed between these runs. The difference is repeat-to-repeat variation and
does not establish an improvement or regression attributable to a change.
Do not combine the two captures into an improvement claim.

Tester additionally verified 25 HLS references, 57 DASH references, 14
first-segment keyframe checks, zero continuity errors, zero sampled UDP drops,
and 41 benchmark pipeline child processes reaped (excluding the one-time
fixture generator). These checks supplement, rather than replace, the raw
per-trial artifacts.

Neither comparison capture tested manager lifecycle or supervision, output
bitrate or quality, packet-loss or timestamp-discontinuity injection,
multicast, or player delay. A separate bounded source-packet omission scenario
is documented below; it does not change those comparison runs. The captures
use a synthetic single-host loopback workload and do not certify production
behavior or capacity.

This is component-chain evidence, **not manager end-to-end integration**. The
topology probe reads the generated file, and the media relay uses standalone
`tsp -I file`; the harness does not run the manager's `UnicastTopologyMonitor`,
invoke manager start/stop/restart, test manager supervision, or touch `/run`,
`/var/log`, service config, or deployment paths. Recovery is a direct Packager
child restart, not manager recovery. Only H.264/AAC on loopback was tested;
results do not represent production or multi-channel capacity. These historical
captures did not measure output bitrate or quality. The source fixture generator and
topology-discovery process are not included in pipeline CPU/RSS totals;
topology-probe elapsed time is reported separately.

### Bounded application-level packet-loss scenario

The exact integrated benchmark now also creates one deterministic impaired
copy of the synthetic TS fixture. It omits 15 consecutive payload packets for
video PID 256 (2,820 bytes, near source offset 6.61 seconds) from packet
indices 43946–43960 in a local file copy. TSDuck then reads that impaired copy
through the same continuity/regulator/loopback relay and the same transcode or
passthrough consumer chain. This is application-level input omission only:
there is no `tc`, network/system setting change, service, or production
configuration. In that capture the normal warm-up, three measured trials, and
recovery trials were unchanged; the fault scenario ran separately once per mode.

The capture completed with:

```bash
PYTHONPATH=src python3 scripts/media_benchmark.py --case integrated \
  --trials 3 --work-dir /tmp/avpipeline-core-integrated
```

Its raw evidence is retained at
`/tmp/avpipeline-core-integrated/media-benchmark-a7758a3eaffb4e9baa9441670a9c0e7d/`.
`packet-loss.json` records packet indices, byte offsets and expected continuity
gap; `commands.json` records the omission operation; `baseline.json` has each
fault trial's raw outcome. Both transcode and passthrough observed one TSDuck
continuity event with `pid=256`, `type=missing`, `packets=15`, matching the
injection. Both source relays completed and published HLS audio/video and
master manifests, DASH manifests, and two video CMAF segments; the first video
fragment passed the keyframe probe. Sampled kernel UDP drops remained zero:
those are separate from the 15 intentionally omitted source packets.

These are **impaired-output continuation checks**, not clean-media success:
video packet loss and possible resulting decode corruption are expected and
explicitly marked in `baseline.json`. The benchmark did not measure output
bitrate/quality or certify decoded content. It confirms the source stream
completed and manifests/media remained publishable after the burst; it does
not demonstrate automatic, manager, or network recovery, nor isolate when a
post-loss segment became decodable. No timestamp-discontinuity or kernel-level
packet-loss injection was performed.

## Isolated manager recovery

The separate `scripts/manager_recovery_test.py` exercises the actual
`run_manager_loop`, `InputRecovery`, and spawned `UnicastTopologyMonitor`
with synthetic H.264/AAC UDP input. It creates a private user/network
namespace containing only loopback, redirects the manager's configuration,
PID files, logs, temporary files, and outputs to a unique temporary directory,
and does not invoke the CLI service lifecycle or touch deployed paths. Fault
signals target verified manager children using Linux pidfds; input silence
pauses only the harness's synthetic sender. The harness stops and checks its
own processes and retains the evidence directory.

The host needs Linux user/network namespaces and pidfds, `unshare`, `ip`,
FFmpeg/ffprobe with `libx264`, TSDuck with its Python binding, and the patched
Shaka Packager. Run from the repository root:

```bash
PYTHONPATH=src python3 scripts/manager_recovery_test.py \
  --work-dir /tmp/avpipeline-manager-recovery
```

The capture on 2026-12-04 used FFmpeg/ffprobe n8.1.2, TSDuck 3.45-4798,
Shaka v3.9.3-0a8ba4f, a 1280x720/25 fps fixture regulated to 10 Mb/s, and
4-second segments. Raw results, commands, logs, and outputs are retained under
`/tmp/avpipeline-manager-recovery-verified/media-benchmark-6baf677998d6480e8cf7c8e777d39601/`.
Each row is one synthetic run, not a statistical latency or capacity result:

| Fault | Observed manager behavior | Time to new audio and video |
| ----- | ------------------------- | --------------------------- |
| Passthrough Shaka killed | Replaced Shaka | 7.174 s after kill |
| Transcode Shaka killed | Replaced Shaka and FFmpeg | 9.213 s after kill |
| Transcode FFmpeg killed | Replaced FFmpeg, then Shaka and FFmpeg after a DTS regression | 17.093 s after kill |
| Transcode input paused and resumed | Recreated the TSDuck monitor; Shaka and FFmpeg remained running | 5.923 s to stale detection; 7.195 s from resume |

Publication timing is measured with a monotonic clock and 100 ms polling.
For FFmpeg failure and input silence the check deliberately waits for
segments written at least one segment duration after the observed worker
state, so it is a conservative observation rather than the earliest possible
recovery. When the input resumes without a Shaka restart, both playlists must
contain a new `#EXT-X-DISCONTINUITY` and a subsequent new segment; pre-resume
tail segments do not satisfy the check. The selected new video and audio
segments were each combined with their init data, checked with ffprobe, and
decoded with FFmpeg `-xerror` without errors.

For each Shaka generation change, referenced old video/audio segments and
their init files were checked until the segment age reached the test
configuration's 12-second retention interval; file content hashes were also
checked after restart. Master HLS and MPD paths remained stable. Every
manager exited 0, and all observed workers and monitor processes were reaped.
The FFmpeg failure exposed the expected two-stage recovery: its first restart
caused Shaka to report `DTS regressed` and exit, after which the manager
restarted both. The channel log remains open during worker shutdown, fixing
the closed-log exception observed in the initial run. TSDuck's abort-time
`ip: socket not open` diagnostic may still appear.

After the invalid-topology polling fix, a fresh `transcode-silence` manager
trial detected stale PSI in 5.924 seconds and published new, decodable video
and audio 7.292 seconds after source resume. Shaka and FFmpeg retained their
PIDs, the monitor was recreated, and all observed processes were reaped.
Raw evidence:
`/tmp/avpipeline-manager-silence-final-20261204/media-benchmark-a79215f4ccac4d52968608c7dd8abe12/`.

This validates the internal manager loop for one local unicast channel. It
does not validate the full CLI/service-manager lifecycle, a killed manager
being restarted externally, multicast, real network loss, multiple channels,
production load, or a player's continuity and display latency.

## Workload and measurement

The harness generates a deterministic `testsrc2` plus sine-wave MPEG-TS fixture
with FFmpeg. The observed fixture is 1280x720 at 25 fps, H.264 video (PID 256),
one mono AAC stream (PID 257), a 60-frame GOP, and a configured 10 Mb/s TS mux
rate. `ffprobe` records all 300 strictly increasing video packet PTS values,
the stream layout, duration, and measured total TS bitrate. TSDuck checks
continuity and regulates the file-driven fixture onto loopback UDP at the
configured mux rate. The transcode arm uses `build_ffmpeg_command`; both arms
use `build_shaka_command` and the patched Shaka binary. Passthrough sends the
TSDuck relay directly to Shaka.

The pipeline uses the existing defaults: 4-second segments, a 15-segment live
window, 10 preserved segments, 8.5 Mb/s target video bitrate, GOP/keyint 60,
`libx264`/`veryfast`, automatic FFmpeg threading, AAC at 128 kb/s, and the
existing default lookahead. The synthetic source encoder is separately
identified as `libx264`/`ultrafast`; its resource use is not included in the
pipeline CPU/RSS totals. There is one channel per trial, no deliberately
induced UDP burst in the normal comparison arms, and no production config or
parameter is changed. The deterministic source packet omission is a separate
fault scenario described above.

Measurement definitions for the current runner (the historical captures below
used first-file appearance and a sum of per-process RSS peaks):

- CPU is child `wait4` user+system time, summed across the TSDuck, optional
  FFmpeg transcode, and Shaka children. Per-process wall time, CPU, and peak RSS
  are retained. Aggregate peak RSS is the largest concurrently sampled sum of
  child RSS values.
- Startup is monotonic time from TSDuck source-process launch to an HLS
  reference to a nonempty media segment, reported for video and for both tracks.
- Segment publication latency is wall-clock time from the HLS PDT for a
  segment to that segment file's modification time. The first PDT is explicit
  in the playlist; subsequent PDT values are reconstructed from the preceding
  `EXTINF` duration when the playlist omits a repeated PDT tag. The report
  contains per-segment samples, per-trial medians, and the pooled nearest-rank
  p95.
- Continuity errors are counted from the TSDuck continuity-plugin log. UDP
  socket drops are sampled from `/proc/net/udp` for the loopback receive
  sockets. A missing proc counter is reported as unavailable, not zero.
- Recovery trials kill only the first standalone Shaka child at 2.5 seconds,
  restart Shaka with a distinct output generation, and measure time to
  referenced nonempty new-generation video and audio segments. The input fixture
  and (for transcode) FFmpeg child continue. This does not start, stop, or
  restart the manager.
- UTC wall time is used only for PDT-to-file-mtime; elapsed time uses the
  monotonic clock. No player/display measurement is attempted.

The publication metric is ingest-PDT-to-file-publication latency; it is not
source-to-packager queue delay or source-to-display latency. Packager does not
expose a source-to-packager queue-delay counter in this harness. UDP drops are
sampled and could miss increments if a socket closes between polls. The recovery
experiment is a controlled Shaka-child restart, not a manager-supervision or
host-failure test.

## Captured baseline

These historical startup/recovery values used first-file appearance, and the
aggregate RSS used a sum of earlier per-child peaks. Neither metric is directly
comparable with the corrected current runner.

Captured on branch `optimize-media-components`, revision `c43e285`, Linux
6.12.0-211.55.1.el10_2.x86_64, Python 3.12.14, 16 logical CPUs. Tool checks
passed:

| Tool | Recorded version |
| --- | --- |
| FFmpeg | `n8.1.2` |
| ffprobe | `n8.1.2` |
| TSDuck `tsp` | `3.45-4798` |
| Shaka Packager | `v3.9.3-0a8ba4f-release`; `--hls_pdt_use_ingest_time` present |

The temporary output used `/tmp` on `/dev/mapper/rl-root` (XFS), with about
59.1 GB available at capture. Linux UDP `rmem_default`, `rmem_max`,
`wmem_default`, and `wmem_max` each reported 2,147,483,647 bytes.
The fixture was 12.021333 seconds and 15,021,388 bytes: measured total TS
bitrate 9,996,487 b/s (configured mux rate 10,000,000 b/s). Both runs recorded
the same tracked/untracked worktree identity hash:
`2a532410751d01b0d7bafd59475e0dd1623d49b619c6e1ed7b40eb3c2925847f`.
Raw evidence and the exact invocations are retained outside the repository:

- `/tmp/avpipeline-core-baseline/media-benchmark-958bd2cd9dfe4720b356eadb582e60ad/`
- `/tmp/avpipeline-core-baseline-repeat/media-benchmark-4872d10579d84a38b7b75b8576fb785d/`

Each result directory contains a full warm-up, three equal-duration trials per
mode, three equal-duration recovery trials per mode, raw per-segment samples,
commands, logs, and ffprobe output. Summary values:

| Mode | Pipeline CPU median (range), s | Peak RSS median (range), MiB | Startup median (range), s | Segment publication latency median, s | Pooled p95, s | Continuity errors | Sampled UDP drops |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Passthrough, run 1 | 0.750 (0.746–0.762) | 123.1 (121.6–127.1) | 2.858 (2.858–2.859) | 2.373 | 4.778 | 0 | 0 |
| Passthrough, independent repeat | 0.733 (0.731–0.752) | 111.2 (103.2–120.4) | 2.860 (2.859–2.862) | 2.374 | 4.779 | 0 | 0 |
| Transcode, run 1 | 8.711 (8.606–8.740) | 504.1 (492.5–512.4) | 4.946 (4.945–4.948) | 1.562 | 1.567 | 0 | 0 |
| Transcode, independent repeat | 8.845 (8.756–8.998) | 510.9 (507.9–513.8) | 4.916 (4.912–4.962) | 1.550 | 1.567 | 0 | 0 |

Recovery was repeated three times per mode in each run. After the controlled
2.5-second Packager kill:

| Mode | Run 1 median (range), seconds | Independent repeat median (range), seconds | New-generation segments per trial | Continuity errors / sampled UDP drops |
| --- | ---: | ---: | ---: | ---: |
| Passthrough | 4.848 (4.847–4.848) | 4.851 (4.851–4.852) | 1 | 0 / 0 |
| Transcode | 3.623 (3.623–3.634) | 3.684 (3.644–3.691) | 2 | 0 / 0 |

Repeatability was strongest for startup and publication latency; transcode CPU
medians differed by about 1.5%. Passthrough RSS showed substantially more
between-run spread than its within-run spread. These are two synthetic
single-host captures, not a performance threshold or an optimization result.
Observed bottlenecks are the greater CPU/RSS cost of the transcode arm and
segment-cadence effects visible in startup/publication timing. No conclusion
about production traffic, multi-channel capacity, or visual quality follows.

## Repeatable component and workload recipes

The default harness executes the H.264/AAC, one-channel, loopback-unicast
baseline for both pipeline modes. Use the same fixture, duration, warm-up,
toolchain, and temporary-storage device for comparisons. Record each exact
command and retain all trial samples. The following matrix describes additional
isolated cases; only the baseline/recovery rows above were executed for this
baseline capture. Later component captures are identified separately.

| Case | Repeatable workload / measurement | Capture state |
| --- | --- | --- |
| `baseline` | Run the three-trial harness above for transcode and passthrough. | Executed, repeated in a second work directory |
| `keyframes` | Transcode with the existing builder; inspect output frame PTS/keyframe times and HLS segment durations. Compare 25 fps/GOP 60/4 s with a non-dividing frame-rate/GOP profile, without changing production config. | Recipe only |
| `ts-monitor` | Compare the actual Python monitor with controlled PSI activity, topology changes, silence, and recovery; record CPU, RSS, I/O, logs, and detection behavior. | Reproducible three-trial comparison documented below |
| `encoder` | Reuse the same input and builder command; compare one encoder setting at a time, retaining bitrate, quality, CPU, RSS, timestamps, and segment-boundary evidence. | Reproducible three-trial comparison documented below |
| `mpegts` | Compare input probing and output mux controls independently; check delayed discovery, timestamps, damage recovery and selected layouts. | Reproducible three-trial comparison documented below |
| `relay` | Measure the spawned unicast receiver, local forwarding, crashes, packet order, CPU/RSS, and drops. | Three trials per arm and crash case |
| `udp` | Compare direct and relay receivers with controlled 7/16-packet source bursts and FIFO sizing; capture queue, drop, and continuity evidence. | Three trials per arm |
| `shaka` | Use the existing Shaka command builder against the same source; record startup, publication, segment/manifest correctness, and resources. | Three trials per cadence arm in both modes |
| `integrated` | Compare transcode and passthrough with actual TSDuck fixture discovery/relay plus Shaka publication; report CPU/RSS, startup/recovery, correctness and drops. | Two same-fixture cohorts per mode; no manager supervision or multi-channel run |

Additional stream profiles for the case matrix: H.264/AAC (captured), H.265/AAC,
H.264 video-only, and H.264 with multiple supported AAC audio streams. Keep
selected/unselected PIDs and audio ordinals explicit. Opus is excluded. For
multicast, use a separately authorized isolated network namespace and reserved
test group/interface; the captured workload uses loopback unicast only and
does not touch an external interface.

For the examples below, use paths from a completed baseline output and create
a new private recipe-output directory:

```bash
RUN=/tmp/avpipeline-core-baseline/media-benchmark-<id>
FIXTURE="$RUN/synthetic-1280x720-h264-aac.ts"
OUT="$RUN/recipe-output"
mkdir -m 700 "$OUT"

# Separate repeated transcode and direct-passthrough workloads
PYTHONPATH=src python3 scripts/media_benchmark.py --mode transcode \
  --trials 3 --work-dir /tmp/avpipeline-encoder-baseline
PYTHONPATH=src python3 scripts/media_benchmark.py --mode passthrough \
  --trials 3 --work-dir /tmp/avpipeline-shaka-baseline

# Keyframe and source-timestamp observations
ffprobe -v error -select_streams v:0 \
  -show_entries frame=key_frame,best_effort_timestamp_time -of csv=p=0 "$FIXTURE"

# Transport-stream stream layout and timestamps
ffprobe -v error -show_streams -show_format -of json "$FIXTURE"

# TSDuck native PSI/table inspection (not the Python topology monitor)
tsp -I file "$FIXTURE" -P tables --xml-output "$OUT/tables.xml" -O drop

# TSDuck continuity-only inspection
tsp -I file "$FIXTURE" -P continuity --json-line=BENCH_ -O drop

# Isolated TSDuck relay; use a different reserved loopback port for each run
tsp -I file "$FIXTURE" -P continuity --json-line=BENCH_ \
  -P regulate --bitrate 10000000 --packet-burst 7 \
  -O ip 127.0.0.1:<RESERVED_UDP_PORT>
```

The full transcode command and the Packager descriptors/flags are already
captured per trial in `commands.json`; the corresponding standalone child logs
are adjacent. Do not hand-edit `mvc.json` or invoke the manager to make a
benchmark variant. For TASK-CORE-006, the project's loader resolves the
installed binding at `/usr/share/tsduck/python/tsduck.py` (TSDuck 3.45-4798);
plain `import tsduck` does not find it unless the loader adds that path.

## TASK-CORE-006 TSDuck Monitor Evaluation

The monitor was exercised through `ts_topology._load_tsduck()` and the actual
`TopologyMonitor("ip", [loopback_port], poll_interval=0.05, stale_timeout=1.0)`
path. Three fresh worker-process trials per variant used a separate bounded
loopback sender emitting one PAT and one PMT 20 times per second for 8.5
seconds. The PMT version/video PID changed at 2.8 seconds; the source was
silent from 5.0 to 6.3 seconds, then resumed. No media pipeline or manager was
started. Baseline used the existing `--all-sections --event-code` event plugin
plus the two `--rewrite-xml` PAT/PMT plugins. The comparison changed only that
event plugin to supported `--all-once`; the XML rewrite plugins were
unchanged.

Measurements were collected inside each fresh monitor process: aggregate
process CPU (`getrusage`), peak RSS, `/proc/self/io` read/write bytes and
syscall counts, Python monitor `stat`/read/parse call counts and thread CPU,
and Python log records. TSDuck plugin-thread CPU is from Linux per-thread
process accounting (10 ms tick resolution), so the aggregate process CPU is
the more reliable native-plus-Python comparison. The `stat` probe counted two
extra diagnostic existence checks per XML read; adjusted monitor stat counts
below exclude those checks; the reported stat CPU conservatively includes the
small cost of those checks. Process I/O counters include the measurement
instrumentation and are aggregate, not per-file counters. With logging at zero
and no other output files, the identical 669-byte/22-write-call totals are
consistent with the unchanged TSDuck XML rewrites; the counters do not split
the PAT and PMT files. Kernel-accounted `read_bytes` stayed at zero;
`write_bytes` was 16,384 and `cancelled_write_bytes` was 8,192 in every trial
for both variants.

| Variant | Process CPU median (range), s | Peak RSS median (range), MiB | TSDuck plugin-thread CPU, s | PAT/PMT stat calls per trial | Stat CPU, s | Topology reads / XML parse bytes | Topology-read CPU, s | XML parse CPU, s | `/proc/self/io` median: read bytes / read syscalls / write bytes / write syscalls | Log records |
| ------ | ------ | ------ | ------ | ------ | ------ | ------ | ------ | ------ | ------ | ------ |
| Baseline `--all-sections` | 0.114 (0.110–0.116) | 59.566 (59.441–59.578) | 0.02–0.03 | 339 | 0.007–0.008 | 3–4 / 1,320–1,760 | 0.0020–0.0029 | 0.0008–0.0012 | 41,466 / 64 / 669 / 22 | 0 |
| Comparison `--all-once` | 0.083 (0.083–0.084) | 59.621 (59.488–59.625) | <0.01 (tick resolution) | 339 | 0.007–0.008 | 1 / 440 | 0.0008–0.0009 | 0.0003–0.0004 | 39,562 / 51 / 669 / 22 | 0 |

Baseline detected the initial topology, the changed video PID at about 2.56
seconds, stale input at about 5.73 seconds, and recovery at about 6.08 seconds
in all three trials. `--all-once` reported stale input at about 1.01 seconds
while the source was still repeating unchanged PAT/PMT sections; it did not
recover or publish the later topology change because the PAT event was not
repeated. Its roughly 27% lower process CPU and fewer XML reads are therefore
invalid savings that break required liveness, not an acceptable optimization.
RSS and XML output writes did not improve.

TSDuck's installed `tsp -P tables --help` also states that `--all-sections`
is incompatible with XML/JSON output, so the event plugin cannot be merged
safely into either existing XML rewrite plugin. The event plugin already
filters to PAT/PMT; `--all-once` is the only compared emission control that
reduced duplicate events, and it failed the liveness check. The unchanged-file
guard already limits XML work to initial acquisition and table changes: the
poller made 339 PAT/PMT stat calls over each 8.5-second run, while baseline XML
parsing used under 1.3 ms CPU per trial; the enclosing topology read used
2.0–2.9 ms and topology conversion used under 0.6 ms. Warning logs remained
at zero. The monitor thread itself used about 0.01–0.02 s CPU per trial at the
same 10 ms procfs accounting resolution.
TASK-CORE-004's bounded warning-dedup cache remains in place and needs no
further change. No safe candidate provided a measured benefit; TASK-CORE-006
is an evidence-based no-change decision. No code, default, or dependency was
changed.

### Reproducible monitor comparison

The following command now executes the actual Python `TopologyMonitor` in
fresh spawned workers inside a private loopback-only network namespace:

```bash
PYTHONPATH=src python3 scripts/media_benchmark.py --case ts-monitor \
  --trials 3 --work-dir /tmp/avpipeline-core-ts-monitor
```

Each 12-second trial sends PAT/PMT every 50 ms, changes the PMT/video PID at
3.84 seconds, pauses input at 7.2 seconds, and resumes at 8.7 seconds. The
monitor uses 50 ms polling and a 1-second stale timeout. The script compares
the current `--all-sections` plugin with `--all-once`, validates continuous
sender timing and zero observed input-socket drops, and records processor
configuration, events, process CPU/RSS and I/O, polling and table-read costs,
and Python log records. Process CPU/I/O includes the synthetic sender and
measurement overhead; other-thread CPU is sampled from `/proc` at Linux
clock-tick resolution and is not an exact per-plugin attribution.

The exact command completed on 2026-12-04. Raw per-trial results and commands
are in
`/tmp/avpipeline-core-ts-monitor/media-benchmark-07723e279e354d139f043424fa8ec266/`.
For `--all-sections` versus `--all-once`, median process CPU was
0.1538 versus 0.1204 seconds and median peak RSS was 49.12 versus 51.11 MiB.
Each baseline trial detected the change, silence, and recovery without a
false stale event. All three `--all-once` trials falsely declared stale while
input was live and failed to publish the changed topology or recovery.
Socket drops and Python log records were zero in all six trials. The lower
candidate CPU does not justify breaking liveness; the no-change decision
remains. This synthetic PSI-only result is not a production-load comparison.

The `--packet-burst` example is a candidate workload, not an accepted
production setting. Compare it only with an explicitly recorded alternative,
such as 16 or 64 packets, and keep the total TS bitrate and duration constant.
For multi-channel comparisons, run isolated synthetic instances with distinct
temporary output roots and UDP ports; sum concurrent process resource samples
and retain per-channel measurements. Do not use a configured channel's ports,
multicast group, output directory, or manager.

## TASK-CORE-007 encoder evaluation

The reproducible component case creates a private loopback-only network
namespace and does not invoke the manager or services:

```bash
PYTHONPATH=src python3 scripts/media_benchmark.py \
  --case encoder --trials 3 --work-dir /tmp/avpipeline-core-encoder
```

The 2026-12-04 capture used FFmpeg/ffprobe n8.1.2 and Python 3.12.14. Raw
commands, per-frame measurements, encoded transport streams, probes and
per-frame quality logs are retained at
`/tmp/avpipeline-core-encoder/media-benchmark-d9bb54171ad149db82441eb6741be437/`.
An independent repeat with stricter frame-PTS correlation is retained at
`/tmp/avpipeline-core-encoder-verified/media-benchmark-ac430c68a3a14310a10d2991dbccd2c2/`;
its baseline median/p95 was 1,360/1,361 ms and the candidate ordering was
unchanged. The table below reports the first capture.
Each arm used one 12-second warm-up and three 12-second measurements. The
live input is deterministic 1280x720/25 fps `testsrc2` plus a 48 kHz sine
wave. The output encoding options are taken from the production FFmpeg builder:
`libx264`, `veryfast`, automatic threads, default lookahead, no tune, 8.5 Mb/s
video target, GOP 60, a forced keyframe every four seconds, no B-frames and
AAC. Each candidate changed just one encoder factor.

Latency is the monotonic interval from FFmpeg's `-debug_ts` video input event
to the first loopback UDP datagram containing that frame's encoded video PES
PTS. It includes fixed mux/loopback overhead and debug-log handling, not the
complete access unit, Shaka, a player, or end-to-end delivery. The table
reports the median and nearest-rank p95 over all 900 frames per arm. CPU and
peak RSS are FFmpeg's `wait4` accounting; PSNR and SSIM compare each decoded
output frame with the matching synthetic source frame. Video and total TS
bitrates are measured from captured output. The reference source is bounded
to exactly the captured 300 frames, and both quality filters stop at the
shortest input.

| Arm (one factor) | Input-to-encoded median / p95 (ms) | CPU median (s / 12 s) | Peak RSS median (MiB) | Video / TS bitrate (Mb/s) | PSNR / SSIM |
| --- | ---: | ---: | ---: | ---: | ---: |
| Baseline | 1,360 / 1,361 | 7.45 | 320.7 | 8.051 / 8.352 | 59.324 dB / 0.999812 |
| `rc-lookahead=0` | 960 / 961 | 7.32 | 290.0 | 8.217 / 8.522 | 59.646 dB / 0.999820 |
| One video thread | 499 / 501 | 7.18 | 88.3 | 8.306 / 8.613 | 60.100 dB / 0.999839 |
| `superfast` | 960 / 961 | 5.85 | 290.0 | 8.391 / 8.700 | 58.945 dB / 0.999772 |
| `faster` | 1,760 / 2,016 | 10.67 | 361.7 | 8.024 / 8.326 | 61.018 dB / 0.999861 |
| `zerolatency` | 90 / 101 | 8.14 | 78.9 | 8.417 / 8.726 | 59.670 dB / 0.999820 |

Every trial produced all 300 correlated frames with strictly increasing
video timestamps and zero observed receiver drops. The audio/video start
offset was -21.333 ms in every measured trial. Forced keyframes occurred at
0, 4 and 8 seconds despite the non-dividing 60-frame/25 fps GOP; intervening
natural GOP keyframes remained. The separate TASK-CORE-002 checks cover
29.97 fps segment boundaries. Re-probing all 18 measured repeat captures
confirmed strictly increasing audio PTS, a maximum 21.334 ms audio-packet gap,
and a 29.334 ms final-packet A/V offset; the commands and results are in that
run's `av-sync-audit.json`. The runner now enforces these continuity and
start/end sync checks itself. This does not exercise Shaka publication.

**Measured no-change decision:** several candidates lowered measured latency
but changed resource use, bitrate and/or quality; `faster` increased CPU,
memory and latency on this fixture. Single-thread and `zerolatency` results
do not establish behavior at other resolutions, content or channel counts.
No CPU, latency, quality or bitrate budgets or new configuration surface were
approved. Retain the existing defaults; these synthetic values are not
production-quality certification or evidence that the candidates never help.

## TASK-CORE-008 MPEG-TS probing and mux buffering

Run the isolated, reproducible comparison with:

```bash
PYTHONPATH=src python3 scripts/media_benchmark.py \
  --case mpegts --trials 3 --work-dir /tmp/avpipeline-core-mpegts
```

The 2026-12-04 capture is retained at
`/tmp/avpipeline-core-mpegts/media-benchmark-1a39e1773a12470084ad71572878679a/`.
Its `results.json`, `commands.json`, trial logs, captured streams, ffprobe
results and TSDuck continuity logs record one warm-up and three 12-second
trials per live comparison arm. FFmpeg/ffprobe were n8.1.2 and TSDuck was
3.45-4798. The case uses a private loopback-only network namespace and does
not invoke the manager or services.

The input experiment sends the same 640x360 H.264/two-AAC fixture at its
measured total TS rate of 1.256 Mb/s; audio PID 258 starts 1.5 seconds late.
The delayed-PSI variant moves the first 30 PAT/PMT packets in per-PID order to
the 1.5-second position. The receiver maps the three selected PIDs explicitly,
stream-copies to the null muxer, and records the first nonzero FFmpeg progress
event. A one-second UDP receive timeout ends the synthetic source; the reported
first-to-final progress phase includes draining and that timeout. The reduced
probe candidate changes only input probing/analyzing settings, to
`-probesize 32768 -analyzeduration 250000`.

| Input / probe | First output median / p95 (s) | First-to-final progress median / p95 (s) | CPU median / p95 (s) | Outcome |
| --- | ---: | ---: | ---: | --- |
| Delayed audio, default | 5.110 / 5.110 | 8.527 / 8.528 | 0.135 / 0.136 | All three selected streams mapped |
| Delayed audio, reduced | unavailable | unavailable | 0.029 / 0.030 | All trials failed: AAC sample rate unavailable |
| Delayed PSI/audio, default | 5.110 / 5.110 | 8.527 / 8.528 | 0.135 / 0.135 | All three selected streams mapped |
| Delayed PSI/audio, reduced | unavailable | unavailable | 0.029 / 0.030 | All trials failed: selected stream absent |

The mux experiment instead holds the production `veryfast` encoder settings
fixed and changes one output setting at a time. The 1280x720/25 fps lavfi
source, video/audio mapping, UDP path, GOP and timestamps are identical to
the encoder case. Phase latency runs from the input debug event to the first
output PES datagram for each frame; p95 is pooled over 900 frames. Startup is
FFmpeg launch to first video PES, and CPU is `wait4` user plus system time.

| Mux setting | Phase median / p95 (ms) | Startup median / p95 (s) | CPU median / p95 (s) | TS bitrate median (Mb/s) |
| --- | ---: | ---: | ---: | ---: |
| Default | 1,360 / 1,361 | 0.843 / 0.843 | 7.467 / 7.525 | 8.352 |
| `-muxdelay 0` | 1,360 / 1,361 | 0.845 / 0.845 | 7.537 / 7.561 | 8.416 |
| `-max_interleave_delta 100000` | 1,360 / 1,362 | 0.844 / 0.844 | 7.453 / 7.550 | 8.351 |
| `-flush_packets 1` | 1,360 / 1,361 | 0.843 / 0.844 | 7.421 / 7.458 | 8.352 |

All measured probe and mux receivers reported zero sampled socket drops; all
12 measured mux captures had zero TSDuck continuity errors. The sender's
maximum pacing lateness was under 1 ms. The raw results include per-trial
peak RSS and `/proc/<pid>/io` counters. Those I/O counters include debug-log
writes and do not count UDP bytes as file writes; captured TS bytes and bitrate
are recorded separately. Probe RSS from `wait4` can include the pre-exec child
high-water mark, so it is an upper bound rather than an isolated FFmpeg peak.
Neither phase timing is player-visible latency.

File-driven recovery checks exercised video-only, video plus one AAC stream,
and video plus two AAC streams for every probe and mux setting. The input
timestamp jump was 1.040 seconds; another fixture zeroed 30 video-payload
packets without changing TS headers. Each fault had three runs per setting,
plus one video-only run. All 42 outputs preserved the selected layouts, had
increasing timestamps and zero output continuity errors; the 36 fault outputs
continued after injection. Maximum video/audio packet gaps were 40/21.334 ms.
An independent `-xerror` decode of video and all available audio at 75% of each output passed
for all 42 captures, with at least 24 video frames in the one-second window;
the exact commands are in `post-fault-decode-audit.json`. The runner now
performs that decode automatically. These are bounded **offline file**
completion and decode checks, not a measured live-network recovery time or
perceptual-quality guarantee. Per-setting CPU, I/O, and completion median/p95
are retained in `results.json`.

**Decision:** retain default probe settings because reduced probing failed
selected-stream initialization/discovery on live delayed input. Retain the
mux defaults because no candidate showed a meaningful phase/startup reduction
and `muxdelay=0` increased output bytes. No production flags or configuration
surface changed; other codecs, real damaged streams and production load
remain untested.

### Earlier exploratory MPEG-TS capture

Before the reproducible case above, a standalone FFmpeg/ffprobe/TSDuck
experiment was run without the manager, services, or configuration changes.
The following six-second results are historical and use a different fixture
and measurement method; do not combine them with the 12-second capture. All
trials used
`ffmpeg n8.1.2`, `ffprobe n8.1.2`, TSDuck `3.45-4798`, Python `3.12.14`, Linux
`6.12.0-211.55.1.el10_2.x86_64`, 16 logical CPUs, and loopback UDP only.
FFmpeg's captured help reports `probesize=5000000`,
`formatprobesize=1048576`, `analyzeduration=0` (automatic),
`max_interleave_delta=10000000` microseconds, and `flush_packets=-1`.
Unspecified `muxdelay`/`muxpreload` were left at FFmpeg's muxer defaults.

The 6-second 640x360/25 fps fixture contains H.264 PID 256 and two AAC streams
(PIDs 257 and 258); the second AAC stream begins 1.5 seconds after the first.
For the delayed-PSI fixture, the early PAT (PID 0) and PMT (PID 4096) packets
were moved, in their original per-PID order, to the 1.5-second packet position.
The live trials paced each fixture's 924,020 bytes over loopback UDP at about
1.23 Mb/s. Each arm ran three times. Input probing was measured separately
from output muxing: the probe arms stream-copied all input streams to the null
muxer, while the mux arms used an identical fixed `libx264`/`veryfast`,
1 Mb/s, GOP-50, no-B-frame video configuration and AAC/96 kb/s audio. The
mux arms each changed only one output control.

The input startup phase is FFmpeg start to its first nonzero `-progress`
`out_time_us`; the following phase is first-to-last nonzero progress. For this
small live source, the latter includes processing buffered input after stream
discovery and is not a player-latency measure. UDP receiver timeout was one
second so the synthetic live input terminated without an EOS packet. CPU is
the child user+system time, RSS is sampled peak resident memory, and the UDP
sender byte count is recorded separately from `/proc` I/O. `/proc` reported
zero physical `read_bytes` for cached fixture reads. The table gives median /
nearest-rank p95 for three trials (so p95 is the largest sample); RSS is the
median.

| Input probe arm | Delayed layout | First output median / p95 (s) | First-to-last progress median / p95 (s) | CPU median / p95 (s) | Peak RSS median | Streams mapped |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| FFmpeg defaults | delayed audio | 5.367 / 5.367 | 2.105 / 2.107 | 0.084 / 0.084 | 26.2 MiB | 3/3 |
| `-probesize 32768 -analyzeduration 250000` | delayed audio | no output; failed after 0.376 s | — | 0.030 / 0.031 | 21.1 MiB | 3 detected, third lacks AAC parameters |
| FFmpeg defaults | delayed PSI and audio | 5.367 / 5.368 | 2.105 / 2.105 | 0.080 / 0.082 | 26.2 MiB | 3/3 |
| `-probesize 32768 -analyzeduration 250000` | delayed PSI and audio | 0.563 / 0.565 | 6.917 / 6.918 | 0.084 / 0.086 | 23.2 MiB | 2/3 |

The reduced probe settings were materially faster to first output only by
starting before late stream discovery completed: the delayed-PSI run omitted
the second AAC stream (73 KiB audio output versus 127 KiB for defaults), and
the delayed-audio run failed with “sample rate not set.” Defaults mapped all
three streams and completed all 150 video frames. The first progress event is
not the only success criterion; the full selected-stream mapping was checked.
The file-input `-re` probe smoke runs, also retained in the raw results, are
not used as live-startup evidence because file probing reads ahead before
`-re` pacing begins.

For output muxing, the receiver timestamped the first and last loopback UDP
datagrams. Delivery span is first-to-last datagram; UDP bytes are total
received. All trials retained video and both audio streams, with zero
continuity-counter errors in the packet-level check. One trial per arm also
passed TSDuck without continuity diagnostics.

| Output arm | First datagram median / p95 (ms) | First-to-last delivery median / p95 (s) | CPU median / p95 (s) | Peak RSS median | UDP bytes | CC errors |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Defaults | 1,144 / 1,144 | 4.446 / 4.447 | 1.608 / 1.617 | 87.6 MiB | 912,740 | 0 |
| `-muxdelay 0` | 1,145 / 1,146 | 4.452 / 4.453 | 1.602 / 1.627 | 88.0 MiB | 964,064 | 0 |
| `-max_interleave_delta 100000` | 1,141 / 1,141 | 4.449 / 4.450 | 1.594 / 1.612 | 87.5 MiB | 906,160 | 0 |
| `-flush_packets 1` | 1,144 / 1,145 | 4.445 / 4.446 | 1.604 / 1.611 | 88.0 MiB | 912,740 | 0 |

Each arm read about 2.03 MB according to process `rchar`; physical disk reads
were zero because the fixture was cached. Changing mux delay did not improve
first-packet or delivery-span latency and increased UDP output by 5.6%.
Reducing interleave delta changed first-packet time by about 2.3 ms and output
bytes by less than 1%, with no useful CPU/RSS change. Explicit packet flushing
was indistinguishable from default for this UDP output. These small differences
do not establish a repeatable, accepted improvement.

**Correctness and recovery checks:** all mux arms probed as H.264 plus both
AAC streams. Their audio-0/video nearest-PTS difference was 5.334 ms median
and 10.666 ms p95; the deliberately delayed audio-1 start offset remained
1,438.667 ms. The output timestamp discontinuity fixture had an input video
PTS gap of 1.040 s and audio gap of 1.021 s. With the existing
`-dts_delta_threshold 1` transcode path, three runs completed with a maximum
output video PTS gap of 40 ms, audio gap of 21.334 ms, both streams present,
zero continuity errors, and a -21.333 ms first audio/video PTS offset (5.334 ms
nearest-PTS median, 10.666 ms p95). Median / p95 process wall time was
0.284 / 0.293 s, CPU 1.285 / 1.293 s, peak RSS 88.4 MiB, and output 824 kB.
Median process `rchar`/`write_bytes` was 1.87/0.83 MB; physical `read_bytes`
was zero.

A separate damaged-input fixture zeroed payload bytes in 30 video-PID TS
packets beginning at video PTS 3.221 s while retaining TS headers and
continuity counters. Three existing-resilience-path runs completed; all three
selected streams remained, the output video PTS gap was at most 40 ms, audio
gap at most 21.334 ms, CC errors were zero, and audio/video sync was unchanged
at -21.333 ms first-PTS offset (5.334 ms nearest-PTS median, 10.666 ms p95).
Median / p95 wall time was 0.361 / 0.367 s, CPU 1.582 / 1.582 s, peak RSS
89.8 MiB, and output 935 kB. Median process `rchar`/`write_bytes` was
2.03/0.94 MB; physical `read_bytes` was zero.
This confirms bounded process completion and timestamp continuity for this
synthetic damage, not perceptual recovery: `+output_corrupt`/`+showall` can
emit damaged frames, and this fixture did not provide an objective clean-frame
marker. Do not infer a production recovery bound or visual-quality result.

**Measured no-change decision:** probing reductions risk early failure or
selected-stream loss, so retain the current probing defaults. None of the
independent mux/flush candidates showed a meaningful first-output, steady
delivery, CPU, or RSS gain; their packet-count/byte changes do not have an
accepted tradeoff budget. Retain current mux defaults as well. No new
configuration surface or production option/default change is justified.
`pytest/test_ffmpeg_command.py` now explicitly protects the absence of these
probe/mux overrides in the default command.

Exact per-trial argument arrays, tool versions/help, raw progress/logs, source
and output fixtures, ffprobe JSON, continuity checks, summaries, and exact
verification output are retained in
`/tmp/avpipeline-core-008-e7o4b5ua/`. The command arrays are in
`commands.json`, `probe-paced-results.json`, `mux-results.json`,
`mux-phase-results.json`, and `recovery-results.json`; aggregate statistics
are in `summary.json`. The exact requested benchmark command is recorded in
`environment-and-verification.json`; the then-current runner did not yet
accept `mpegts`. No dependency or system setting was changed.

## Limits and next measurements

The baseline did not execute multicast, multi-channel concurrency, induced
bursts, H.265, video-only, multiple/unselected audio tracks, or a controlled
player. It did not expose Packager's internal source-to-packager delay. These
are recorded limitations, not zero-valued measurements. Repeat those matrix
cases before using the baseline to accept component optimizations. Production
traffic is not available, and no absolute performance budget is implied.

## TASK-CORE-009 unicast relay startup and forwarding

### Reproducible relay comparison and crash recovery

The component runner now exercises the actual spawned
`UnicastTopologyMonitor` in a private loopback network namespace:

```bash
PYTHONPATH=src python3 scripts/media_benchmark.py --case relay --trials 3 \
  --work-dir /tmp/avpipeline-core-relay-fixed
```

Each arm used one warm-up and three 12-second trials at 10 Mb/s. The only
candidate change was applying TSDuck output `--packet-burst 16` inside the
spawned Python worker; the baseline uses the native default. Source and
collector record monotonic timestamps for each ordered 188-byte packet. The
worker exclusively owned the external input port. CPU and RSS refer to the
spawned worker; sender and collector overhead are excluded.

| Phase / result | Default median / p95 | Burst 16 median / p95 |
| --- | ---: | ---: |
| Spawn call | 1.035 / 1.274 ms | 0.974 / 1.165 ms |
| Spawn through input socket readiness | 264.250 / 264.397 ms | 265.779 / 277.176 ms |
| First input packet to first forwarded packet | 1.383 / 1.829 ms | 1.650 / 2.542 ms |
| First input packet to topology event | 104.156 / 104.844 ms | 209.049 / 209.304 ms |
| Per-packet forwarding delay, pooled | 0.173 / 0.303 ms | 0.157 / 0.288 ms |
| Worker CPU per trial | 1.41 / 1.45 s | 1.35 / 1.39 s |
| Worker sampled peak RSS | 65.21 / 65.35 MiB | 65.70 / 65.76 MiB |
| Source first packet to published audio and video | 5.010 / 5.016 s | 5.009 / 5.010 s |
| Injected crash to first post-restart output | 0.276 / 0.277 s | 0.277 / 0.278 s |
| Injected crash to new topology event | 0.485 / 0.485 s | 0.486 / 0.486 s |
| Packets missing during crash and restart | 1,785 / 1,799 | 1,813 / 1,827 |

All six healthy measurements forwarded all 79,901 packets byte-for-byte in
order, with zero observed socket drops and zero continuity events. The default
mostly emitted seven-packet datagrams. The burst-16 arm also mostly emitted
seven-packet datagrams because the source supplied seven-packet bursts; it
occasionally emitted 14 or 16. The crash trials deliberately lost packets
while no receiver was bound and reported four or five continuity events each;
neither result implies lossless failover. All spawned workers were reaped.
The comparison did not show a material supported end-to-end benefit, so no
batching default or configuration surface changed.

The initial crash test exposed a real shutdown deadlock:
`multiprocessing.Event.set()` could wait indefinitely for a worker killed
while waiting on the event. The stop notification now closes a one-way pipe,
which remains nonblocking when the child has died, and the existing bounded
join/terminate/kill sequence reaps it. A regression reproduces the old hang
after a live topology event and passes with the pipe. An independent isolated
manager test killed the real transcode relay worker:

```bash
PYTHONPATH=src python3 scripts/manager_recovery_test.py \
  --scenario transcode-relay --work-dir /tmp/avpipeline-manager-relay-crash
```

In that single trial the manager reattached a new relay in 4.015 s and
published newly decoded audio/video in 10.811 s after the fault. FFmpeg and
Shaka remained running; both media playlists showed a discontinuity, stable
manifest names remained, and all observed children were reaped. This is not a
production, player-continuity, multicast, or multi-channel measurement.

Evidence:

```text
/tmp/avpipeline-core-relay-fixed/media-benchmark-631abed2f589472b998dc75c3d8977a5/results.json
/tmp/avpipeline-manager-relay-crash/media-benchmark-f824941f4f004cce9b2a555322383764/results.json
```

### Earlier standalone measurements

At the time of the earlier standalone experiment, the requested runner command
`PYTHONPATH=src python3 scripts/media_benchmark.py --case relay --trials 3
--work-dir /tmp/avpipeline-core-relay` exited 2: the runner then accepted
only `--case baseline`. A bounded standalone experiment was therefore used.
The first binding check, `python3 -c 'import tsduck'`, also fails with
`ModuleNotFoundError`; this is not evidence that the actual project path is
unavailable. `src/ts_topology.py` has a loader that searches TSDuck's installed
Python directory. Calling `ts_topology._load_tsduck()` with `PYTHONPATH=src`
successfully loaded `/usr/share/tsduck/python/tsduck.py`, instantiated
`TSProcessor`, and reported TSDuck `3.45-4798`. No dependency was installed.

Environment: Python `3.12.14`, TSDuck CLI and Python binding `3.45-4798`,
Shaka Packager `3.9.3-0a8ba4f-release`, Linux
`6.12.0-211.55.1.el10_2.x86_64`. The fixture was the existing
`/tmp/avpipeline-core-baseline/media-benchmark-958bd2cd9dfe4720b356eadb582e60ad/synthetic-1280x720-h264-aac.ts`:
12.021333 s, 15,021,388 bytes / 79,901 TS packets, measured 9,996,487 b/s.
All trial ports were ephemeral loopback ports; no configured port, deployed
service, or external network endpoint was used.

For three forwarding trials, a file-driven `tsp` sender regulated this fixture
to 10 Mb/s and sent it to one `UnicastTopologyMonitor` process using
`("ip", [input_port, "--no-reuse-port"])`. The process was started through
Python's `multiprocessing` spawn path, and its TSDuck processor forwarded to
one pre-bound loopback UDP collector. Input-port ownership was checked against
the spawned process's socket descriptor before starting the sender. The
collector preserved every datagram for byte/order comparison. CPU and peak RSS
are sampled from the spawned worker's `/proc` entries; UDP drops are sampled
from `/proc/net/udp`. This is the actual Python receiver/spawn/forwarding path,
not a CLI proxy.

The exact sender argv was
`tsp -I file "$FIXTURE" -P regulate --bitrate 10000000 -O ip
127.0.0.1:<ephemeral-input-port>`; the Python receiver used
`UnicastTopologyMonitor("ip", [str(input_port), "--no-reuse-port"],
forward_port=output_port)`. The consumer-startup trials launched the existing
`build_shaka_command` passthrough command against
`udp://127.0.0.1:<ephemeral-output-port>` before starting that same sender.
The native-only comparison used
`tsp -I file "$FIXTURE" -P continuity --json-line=BENCH_ -P regulate
--bitrate 10000000 -O ip --packet-burst <7-or-16>
127.0.0.1:<ephemeral-output-port>`.

The three-trial table reports median / nearest-rank p95 (p95 is the largest of
three samples):

| Phase / result | Median / p95 |
| --- | ---: |
| Python spawn call returns | 1.603 / 7.938 ms |
| Spawned worker owns/binds input UDP socket | 162.582 / 163.644 ms |
| PAT/PMT topology event after source-process launch | 184.848 / 185.105 ms |
| First forwarded datagram after source-process launch | 64.851 / 64.903 ms |
| First-to-last local forwarding span | 12.0091 / 12.0096 s |
| Spawned Python/TSDuck worker CPU | 0.480 / 0.510 s |
| Spawned worker sampled peak RSS | 59.67 / 59.77 MiB |
| `close()` through worker reaping | 22.2 / 22.9 ms |

All three trials delivered 79,901/79,901 packets and 15,021,388 bytes,
byte-for-byte in original order. Receiver drops were zero. Continuity checking
reported zero errors (the check excludes null PID `0x1FFF`, whose counters are
not continuity-significant); the standalone TSDuck continuity plugin also
produced no diagnostics for the source fixture. The Python output used the
native IP output default, observed as at most seven TS packets per datagram:
10,816 full seven-packet datagrams and 12,017–12,018 datagrams total per run.
This is the observed native batching, not a separate per-packet batching-delay
measurement.

The first-forwarded-datagram time is measured from the sender process launch;
it includes `tsp` startup and is not the time from the sender's first input
packet. Python spawn-call and input-socket readiness are reported separately
above. A separate three-trial Shaka consumer run used the same actual Python
relay path and an isolated local consumer port. Launch-to-first completed
video segment was 5.4611 / 5.4676 s median / p95; sender-process launch to
that segment was 5.0445 / 5.0512 s. Two video segments were written in each
trial. Sampled Shaka CPU was 0.49 s per run and sampled peak RSS was
91.70 / 91.83 MiB median / p95. The Shaka process was explicitly interrupted
after the finite source and reaped (exit status `-SIGINT`); this is a startup
measurement, not a natural Packager-exit or restart measurement.

**Observed limitation:** each 12-second Python-relay trial emitted a
`PAT/PMT updates stopped` monitor event after approximately five seconds, even
though the worker stayed alive and continued forwarding the entire fixture
without packet loss. Closing the TSDuck processor also logged
`* Error: ip: socket not open`; the worker was reaped in 22–26 ms. These
diagnostics are retained as limitations, not treated as successful liveness
or clean-log evidence. The captured trial did not measure supervisor recovery
from that monitor event or a receiver restart.

As a named native subcomponent check only, six additional loopback CLI trials
compared `tsp -O ip --packet-burst 7` and `--packet-burst 16`, three each,
using the same fixture, regulator rate, and collector. For burst 7 versus 16,
first datagram was 65.692 / 67.097 versus 64.058 / 64.312 ms median / p95;
forwarding span was 12.0133 / 12.0134 versus 12.0115 / 12.0120 s; and
TSDuck process CPU was 0.2276 / 0.2281 versus 0.2038 / 0.2045 s. RSS medians
were 42.73 and 42.74 MiB. Every CLI trial delivered identical bytes in order,
with zero drops and no continuity diagnostics. The CLI result measures native
IP output packetization/forwarding only: its launch-to-first-datagram timing
does **not** represent the Python multiprocessing receiver or spawn path.
Burst 16 was not applied to the Python processor or production configuration.

**Decision:** no code, configuration, or default change is justified by this
capture. The CLI burst-16 CPU difference is not a measurement of a change to
the Python `TSProcessor` output path, and first-datagram/forwarding spans were
effectively unchanged. Do not claim it as an end-to-end relay optimization.
The stale-table event and shutdown diagnostic need explicit follow-up before
using this capture to claim stable relay liveness or restart behavior. No
second receiver or relay service was added.

## TASK-CORE-009 follow-up: PSI activity and shutdown diagnostic

The stale event was reproduced and traced to using XML file metadata as an
input-activity clock. TSDuck `tables` help says its default is to collect a
complete table version only once; `--rewrite-xml` rewrites the file when a
table is collected, not on every transmission of an unchanged version. With
valid repeated PAT/PMT sections, the table XML `mtime_ns`/`ctime_ns` stayed
unchanged while packets continued arriving. The previous monitor therefore
reported stale tables after its timeout despite a live transport.

The fix in `src/ts_topology.py` adds one filtered TSDuck `tables` plugin using
`--tid 0 --tid 2 --all-sections --event-code 77`. Its Python event handler
tracks the most recent PAT and PMT section independently. Staleness now means
that either PSI table has stopped arriving; XML metadata remains the signal
for reparsing topology changes, not for packet liveness. After a stale event,
resumed same-version PSI causes the current XML tables to be reparsed and the
monitor to recover. The processor remains the sole input receiver; no second
socket or relay service was introduced.

The regression `test_live_ip_monitor_ignores_unchanged_tables_and_sees_version_change`
uses valid incrementing TS continuity counters and unchanged PAT/PMT versions.
It confirms both XML mtimes remain unchanged while repeated PSI stays live
beyond the configured stale deadline, full input silence produces
`PAT/PMT updates stopped`, resuming the same versions restores the topology
event without XML rewrites, and a later PMT version change still updates the
topology. This test failed against the former XML-mtime liveness logic and
passes with the event-based activity signal.

Three additional end-to-end relay trials used the same `UnicastTopologyMonitor`
spawn path and one isolated input receiver. The source command was
`tsp -I file --infinite "$FIXTURE" -P regulate --bitrate 10000000 -O ip
127.0.0.1:<ephemeral-input-port>`; it was paused and resumed in place with
SIGSTOP/SIGCONT to preserve its source socket. Each run delivered the initial
topology in 202 ms, then forwarded for 5.5 seconds with no monitor errors
while the XML mtimes remained unchanged. The collector received 7,074,628
bytes during each live phase and zero bytes during the sender pause. Silence
was detected in 5.062–5.086 s; after resume, the same-version topology
recovered (video PID 256) while both XML mtimes still matched their
pre-pause values. The worker exited with status 0 and was reaped in 22–23 ms
in all three runs. This verifies stable repeated-PSI liveness, silence
detection, and monitor recovery; it does not exercise a supervisor-driven
worker restart.

The shutdown log was isolated to TSDuck's IP **input** abort path. It also
appeared in a direct TSDuck `TSProcessor` reproduction with IP input and
`drop` output, so it is not an output/forwarding socket failure. The code
calls `TSProcessor.abort()` to interrupt the blocking IP receive; TSDuck then
prints `* Error: ip: socket not open`, but `waitForTermination()` completes,
the spawned worker exits 0, and it is reaped. The diagnostic remains visible
rather than hiding TSDuck errors; no safe API for a graceful end-of-stream
signal on this live UDP input was identified.

The exact import route is also confirmed: plain
`python3 -c 'import tsduck'` raises `ModuleNotFoundError`, while
`PYTHONPATH=src python3 -c 'import ts_topology; m=ts_topology._load_tsduck();
print(m.__file__, m.version())'` prints
`/usr/share/tsduck/python/tsduck.py 3.45-4798`. The project loader adds the
installed binding directory and successfully loads the matching native
library; no dependency was installed. This is the loader used by the
TASK-CORE-006 monitor measurements above.

After the fix, `test_ts_topology.py` passed all 36 tests and
`test_channel_supervisor.py` passed all 72 tests. The earlier stale-event
limitation is superseded by this follow-up. The abort-time TSDuck log remains
an observed shutdown diagnostic; the later relay and manager crash tests above
supersede the earlier lack of receiver-restart evidence.

An additional regression found that an unchanged invalid topology was reparsed
on every poll after its error had been published. The monitor now retries an
unchanged table after a stale-PSI recovery, but not after a persistent invalid
topology error. It also avoids repeatedly alternating invalid and stale events
while PSI is absent. The deterministic regression failed before the fix and
passed afterward; the isolated topology suite passed 38 tests.

## TASK-CORE-010 UDP receive and FIFO sizing

### Reproducible direct and single-receiver comparison

The component runner now uses the real single-receiver Python relay as well
as direct FFmpeg input:

```bash
PYTHONPATH=src python3 scripts/media_benchmark.py --case udp --trials 3 \
  --work-dir /tmp/avpipeline-core-udp
```

Each direct/relay, seven-/16-packet source-burst and FIFO-size combination
used one warm-up and three 12-second measurements. Each 16-packet group is
emitted as 7+7+2 TS packets in three back-to-back UDP datagrams, then paced
to the same 10 Mb/s average as the seven-packet arm. The relay uses the
production input settings and native output batching; benchmark-only TSDuck
count and continuity plugins add measurement overhead.

The generated multiplex contained 79,919 TS packets in 12.032 seconds, or
9,989,875 bit/s by size and duration: video PID 256 was 9,141,500 bit/s,
selected AAC PID 257 was 139,750 bit/s, unselected AAC PID 258 was 162,625
bit/s, and remaining PSI/SI and stuffing were 546,000 bit/s. All packets,
including the unselected audio, passed through the relay's single input; its
per-PID counts matched the fixture in every relay trial. FFmpeg remuxed only
the selected video and audio. Direct FFmpeg input bytes and its internal FIFO
occupancy are not independently exposed by this test.

The existing default was 65,536 units; an experimental URL override used
66,423 units, the 10-second calculation from the measured total source
bitrate. These are counts of 188-byte TS packets, not socket-buffer bytes.
They correspond to 12,320,768 and 12,487,524 bytes respectively; the default
holds approximately 9.867 seconds at this average rate. This calculation does
not establish a safe production burst budget. The measured FFmpeg kernel
receive-buffer limit was 786,432 bytes, the relay input limit was
2,147,483,647 bytes, and the separate output collector limit was 8,388,608
bytes. Kernel `rmem_default` and `rmem_max` were both 2,147,483,647 bytes.

| Input path / source burst | FIFO units | Input-to-remux video median / p95 | FFmpeg CPU median | FFmpeg input queue sampled peak | UDP drops |
| --- | ---: | ---: | ---: | ---: | ---: |
| Direct / 7 | 65,536 | 159.77 / 3,683.93 ms | 0.544 s | 2,304 B | 0 |
| Direct / 7 | 66,423 | 159.76 / 3,683.45 ms | 0.540 s | 2,304 B | 0 |
| Direct / 16 | 65,536 | 159.61 / 3,684.20 ms | 0.390 s | 5,888 B | 0 |
| Direct / 16 | 66,423 | 159.62 / 3,683.58 ms | 0.397 s | 5,888 B | 0 |
| Relay / 7 | 65,536 | 159.92 / 3,685.47 ms | 0.452 s | 2,304 B | 0 |
| Relay / 7 | 66,423 | 159.91 / 3,684.76 ms | 0.456 s | 2,304 B | 0 |
| Relay / 16 | 65,536 | 160.02 / 3,684.79 ms | 0.361 s | 5,888 B | 0 |
| Relay / 16 | 66,423 | 160.12 / 3,684.77 ms | 0.361 s | 5,888 B | 0 |

The measured latency correlates the first source TS packet of each video
frame with its first remuxed video PES packet, pooling 900 frames per arm.
The p95 includes initial FFmpeg probing and is not a steady-state FIFO delay.
The output collector's sampled queue reached 4,636,416 bytes while FFmpeg
released probed data; that is a different socket from the FFmpeg input queue
shown in the table. Queue samples were taken every 10 ms and can miss shorter
peaks. FFmpeg RSS and per-socket measurements are retained in the raw results.
All selected outputs contained 300 video frames and one audio stream, and
remuxed-output continuity was clean. All source/relay continuity checks and
socket drop counters were zero. To finish a finite source, both FIFO arms used
the same benchmark-only two-second UDP input timeout; the production command
does not add that timeout.

A later smoke trial encountered two sockets with the same local port and the
old sampler correctly failed rather than attributing either counter. It now
tracks each receiver's original socket inode, so unrelated sockets cannot be
mistaken for that receiver. A focused regression and new direct/actual-relay
smoke runs passed; both recorded all receiver roles and zero drops. The earlier
full comparison completed under its strict uniqueness check.

The small source-derived increase produced no material latency improvement in
this workload, and neither internal FIFO occupancy nor a worst-case source
burst is known. The default and URL override behavior therefore remain
unchanged; no new configuration surface was introduced. A safe production
policy still requires an approved total-source rate/burst envelope and memory
budget. Evidence:

```text
/tmp/avpipeline-core-udp/media-benchmark-4ab6556185f9479d8505330e52b8eee1/results.json
```

### Earlier standalone measurements

At the time of the earlier experiment, the requested runner invocation,
`PYTHONPATH=src python3 scripts/media_benchmark.py --case udp --trials 3
--work-dir /tmp/avpipeline-core010-runner`, exited 2 because the runner accepted
only `--case baseline`. A bounded standalone loopback experiment was used
instead; no service, configured source port, multicast group, or external
network was used. The fixture and captures are under
`/tmp/avpipeline-core010-20261203`.

The 12.032-second synthetic fixture was generated with FFmpeg 8.1.2 from
1280x720/25 fps H.264 plus two AAC sine streams (PIDs 256, 257, and 258), with
a 10 Mb/s MPEG-TS mux rate. TSDuck 3.45-4798 `analyze` measured the entire
transport at 10 Mb/s from PCR. The file contained 15,028,720 bytes / 79,940
188-byte TS packets, or 9,992,500 b/s by file size and duration. Its TS
contents included:

| Traffic | PID / packets | Measured bitrate |
| --- | ---: | ---: |
| H.264 video | 256 / 72,801 | 9,106,955 b/s |
| Selected AAC audio | 257 / 1,119 | 139,980 b/s |
| Unselected AAC audio | 258 / 1,301 | 162,747 b/s |
| PAT, SDT, PMT and null stuffing | 4,719 packets total | 590,318 b/s |

The latter row combines global PSI/SI and stuffing (574,931 b/s) with the PMT
(15,387 b/s). These components sum to the measured 10 Mb/s transport rate;
the FIFO estimate's configured 8.5 Mb/s video target is not the total incoming
rate. TSDuck's source continuity check reported no errors.

Each of three trials per arm sent the complete fixture at a scheduled 10 Mb/s
using 188-byte packet boundaries and loopback UDP. The 7-packet profile sent
one 1,316-byte TS datagram per 7-packet interval. The bounded 16-packet profile
sent 7+7+2 TS packets back-to-back, then paced the next group at the same
average rate. Runs covered a direct FFmpeg UDP input and a single TSDuck IP
input/output relay followed by an FFmpeg UDP input. FFmpeg mapped video PID
256 and selected audio PID 257; the unselected PID 258 and all TS overhead
still traversed both receivers. The relay output used TSDuck's
`--packet-burst 7`, matching the maximum seven-packet batching measured for the
TASK-CORE-009 path; this CLI check did not change or reimplement that path.
TSDuck `count` and `continuity` plugins were in the relay chain. Every relay
trial counted all 79,940 packets across the PIDs above and reported no
continuity diagnostics.

Fixture generation and receiver argv:

```bash
ffmpeg -hide_banner -loglevel error -y \
  -f lavfi -i 'testsrc2=size=1280x720:rate=25' \
  -f lavfi -i 'sine=frequency=440:sample_rate=48000' \
  -f lavfi -i 'sine=frequency=880:sample_rate=48000' \
  -t 12 -map 0:v:0 -map 1:a:0 -map 2:a:0 \
  -c:v libx264 -preset ultrafast -b:v 8500k -maxrate 8500k \
  -bufsize 17000k -g 60 -c:a aac -b:a 128k -b:a:1 192k \
  -muxrate 10000000 -f mpegts "$FIXTURE"

# Direct FFmpeg receiver; substitute the trial's isolated loopback port.
ffmpeg -hide_banner -loglevel warning -nostdin \
  -i "udp://127.0.0.1:<port>?fifo_size=65536&overrun_nonfatal=1" \
  -map 0:i:256 -map 0:i:257 -c copy -f null -

# Standalone TSDuck relay receiver and forwarding path.
tsp -I ip <input-port> --no-reuse-port \
  -P count --tag RX_ -P continuity --json-line=CC_ \
  -O ip --packet-burst 7 127.0.0.1:<ffmpeg-port>
```

The bounded sender reads the fixture as 188-byte packets, groups 7 or 16
packets per pacing interval, emits UDP datagrams of at most seven TS packets,
and sleeps until `start + packets_sent * 188 * 8 / 10000000` using
`time.monotonic()`. The input and output receivers are started before sending;
the sender uses unique loopback ports and sends every fixture packet once.

The TS-payload rates below exclude UDP/IP headers. The 7-packet profile's
11,420 datagrams add 319,760 IPv4/UDP header bytes per fixture; the 16-packet
profile's 14,989 datagrams add 419,692 bytes. That is approximately 10.213
and 10.279 Mb/s at layer 3 over the measured sender duration, respectively.
These headers are not part of the 188-byte FFmpeg FIFO units; Ethernet framing
is not included on loopback.

| Path / source burst | Source datagrams | Measured TS payload rate, range | Peak sampled socket queue | FFmpeg RSS range | TSDuck RSS range | UDP socket drops |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Direct FFmpeg, 7 packets | 11,420 | 9,999,907–9,999,951 b/s | 2,304 B | 40.07–41.05 MiB | — | 0 |
| Direct FFmpeg, 16 packets | 14,989 | 9,999,942–9,999,951 b/s | 5,888 B | 39.99–41.00 MiB | — | 0 |
| TSDuck relay → FFmpeg, 7 packets | 11,420 | 9,999,944–9,999,950 b/s | 4,608 B | 40.02–40.07 MiB | 42.65–42.72 MiB | 0 |
| TSDuck relay → FFmpeg, 16 packets | 14,989 | 9,999,946–9,999,983 b/s | 5,888 B | 39.99–41.05 MiB | 42.60–42.73 MiB | 0 |

The source sender wrote all 15,028,720 TS bytes in every trial. Relay input
counts matched the complete per-PID fixture counts in all six relay trials.
Direct FFmpeg sockets and both relay-path sockets had zero `/proc/net/udp`
drop-counter deltas and no FFmpeg overrun warnings. FFmpeg itself does not
expose a per-socket received-byte or internal FIFO occupancy counter here, so
the direct and downstream FFmpeg consumed-byte totals are not independently
observable; they are supported by the exact source count, zero socket drops,
and zero overrun warnings, not by a claim of an FFmpeg byte counter. Kernel
receive-queue occupancy was sampled every 10 ms and can miss shorter peaks.
No source-to-receiver latency or FFmpeg FIFO occupancy measurement is claimed.
The maximum observed socket backlog, 5,888 bytes, is only a sampled kernel
queue value and is not FIFO latency.

Kernel limits in this environment were `rmem_default = rmem_max =
2,147,483,647` bytes. `ss -u -m` showed an effective receive-buffer limit of
786,432 bytes for each FFmpeg UDP socket and 2,147,483,647 bytes for the
TSDuck relay input socket. These are socket-buffer bytes, distinct from the
FFmpeg `fifo_size` option. FFmpeg's UDP protocol help confirms that
`fifo_size` is measured in 188-byte TS-packet units, while `buffer_size` is
measured in bytes. At the default 8.5 Mb/s video target, the current 10-second
formula calculates 56,516 units but the 65,536-unit minimum applies:
65,536 × 188 = 12,320,768 bytes (11.75 MiB). At this fixture's measured total
rate that holds about 9.864 seconds; 66,440 units would be needed for 10
seconds. It is a buffering capacity, not a steady-state delay. The 7- and
16-packet source groups were at most 1,316 and 3,008 TS bytes respectively,
and neither produced observed socket drops or a large sampled backlog.

An initial loopback packet-capture pass was excluded from the results: its
captured TS packet counts did not reconcile with the exact source count and
showed apparent continuity gaps despite zero socket-drop counters. Final byte
totals use fixture accounting and TSDuck's receiver-side PID counts instead;
the discrepancy is retained as a capture-tool limitation, not reported as
network loss. FFmpeg UDP inputs remained running until their bounded trial
ended and were then reaped; the TSDuck CLI receiver exited 0 on interruption
and printed its already-observed `ip: socket not open` shutdown diagnostic.

**Decision: measured no change.** The current video-only estimate does not
describe all input traffic, but the only measured profile is a single
synthetic 10 Mb/s multiplex. At that rate the existing minimum is 904 FIFO
units (169,952 bytes) short of a full 10 seconds, yet all tested bounded
bursts had zero observed socket drops, clean relay continuity, and no
significant sampled socket backlog. Internal FIFO occupancy and stall
recovery were not observable, so this is not evidence that a smaller buffer
would be safe or that the current FIFO is universally sufficient.

No source/config default or relay behavior changed. The 65,536-unit minimum,
upper bound, fail-fast rejection of `ffmpeg_udp_fifo_size`, and explicit
source-URL `fifo_size`/`buffer_size` overrides remain intact; URL options are
not duplicated or rewritten. A production sizing policy needs an approved
per-source maximum *total* TS bitrate and burst envelope (including all audio,
unselected streams, PSI and stuffing), plus a per-channel socket/FIFO memory
budget. Do not infer those values from the video target or this synthetic
fixture. Until they are approved and measured, retain the compatible default
and use only verified source-URL overrides; `fifo_size` remains TS packet
units, while `buffer_size` is socket bytes. No `ffmpeg_udp_fifo_size` setting
was restored.

## TASK-CORE-011 Shaka cadence and publication evaluation

The existing command builder and production defaults are unchanged. The
`scripts/media_benchmark.py --case shaka` invocation listed in the task was
checked and exits 2 because this runner currently accepts only `--case
baseline`. A bounded direct harness reused its fixture generator, topology,
`build_shaka_command`, and `run_recovery` helpers; it ran standalone TSDuck,
FFmpeg, and the installed patched Packager only. It used loopback UDP ports
reserved per trial and unique private output directories under `/tmp`; it did
not invoke the manager or contact a deployed service.

### Versions, commands, and raw evidence

Captured tool versions:

| Tool | Version |
| --- | --- |
| Python | `3.12.14` |
| FFmpeg / ffprobe | `n8.1.2` |
| TSDuck `tsp` | `3.45-4798` |
| Shaka Packager | `v3.9.3-0a8ba4f-release` (`/usr/local/bin/packager`) |

The Packager feature check found `--hls_pdt_use_ingest_time`. The fixture
generator was the existing `source_command` in `scripts/media_benchmark.py`:
1280x720 H.264 at 25 fps, 60-frame GOP, AAC, and 10 Mb/s MPEG-TS mux rate.
The 115-second fixture was 143,772,624 bytes / 9,999,718 bit/s (ffprobe
duration 115.021333 s). Its first video keyframes were PTS 1.421333,
3.821333, 6.221333, 8.621333, and 11.021333 seconds (2.4-second source GOP).

The exact FFmpeg fixture command, per-trial TSDuck and Packager argv, reserved
ports, logs, manifests, segment event samples, CPU/RSS and output sizes are in
the raw JSON below. The generated Packager command retained the builder's
stable HLS/DASH manifest names and these options:

```text
tsp -I file <unique-fixture.ts> -P continuity --json-line=BENCH_ \
  -P regulate --bitrate 10000000 -O ip 127.0.0.1:<reserved-port>

# Default segment duration; the candidate changed only segment_duration.
packager in=udp://127.0.0.1:<reserved-port>?reuse=1,stream=0,... \
  --hls_pdt_use_ingest_time --segment_duration 4 \
  --minimum_update_period 4 --time_shift_buffer_depth 60 \
  --preserved_segments_outside_live_window 10 --add_program_date_time \
  --hls_playlist_type LIVE \
  --hls_master_playlist_output <unique-output>/synthetic.m3u8 \
  --mpd_output <unique-output>/synthetic.mpd

# Candidate: same source/mode/window/preservation settings; duration alone
# changed, with builder-derived update period and buffer depth.
packager in=udp://127.0.0.1:<reserved-port>?reuse=1,stream=0,... \
  --hls_pdt_use_ingest_time --segment_duration 2 \
  --minimum_update_period 2 --time_shift_buffer_depth 30 \
  --preserved_segments_outside_live_window 10 --add_program_date_time \
  --hls_playlist_type LIVE \
  --hls_master_playlist_output <unique-output>/synthetic.m3u8 \
  --mpd_output <unique-output>/synthetic.mpd
```

The direct 4-vs-2-second passthrough comparison ran three 115-second trials
per setting, alternating settings. The 4-second setting was the baseline;
only `segment_duration` changed in the candidate. The builder necessarily
derives `minimum_update_period` and `time_shift_buffer_depth` from that
duration; `live_window_size=15` and preservation at 10 segments were fixed.
Separate 3-trial tests held `segment_duration=4` and every other option fixed
while changing only `minimum_update_period` from 4 to 1 second.

| Passthrough setting (three trials) | First complete video segment, median (range), s | Video segments completed per trial | HLS playlist writes per trial | Steady HLS update interval, median (range), s | MPD writes per trial | Pipeline CPU median (range), s / 115 s |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 4 s segment / 4 s DASH minimum update | 5.166 (5.165–5.184) | 28 | 29 | 4.791 (2.394–4.814) | 57 | 7.021 (6.960–7.088) |
| 2 s segment / 2 s DASH minimum update | 2.765 (2.762–2.767) | 47 | 48 | 2.403 (2.375–2.430) | 105 | 10.011 (9.924–10.023) |

“First complete” is the first non-empty video segment that remained
size-stable for at least 120 ms and was referenced by the video playlist;
polling was every 20 ms. Manifest write counts are filesystem mtime/size
changes, including initial publication. MPD is written for both audio and
video segment publication, so its update count is not an HLS poll interval.
On the first segment, measured from first file appearance to the next manifest
mtime change, MPD publication was 21 ms median (0–21 ms at 4 seconds,
21 ms at 2 seconds) and HLS publication was 42 ms median (21–43 ms at
4 seconds, 21–42 ms at 2 seconds). These are local filesystem phase timings
with 20 ms polling, not network delivery or client-visible latency.
The measured 2-second passthrough request did not produce 2-second media:
the source GOP constrained video segments to 2.4 seconds. At 4 seconds,
observed passthrough segment durations alternated among 4.8 and 2.4 seconds;
the default's average was 4 seconds. The configured duration is a target,
not a promise to cut a passthrough GOP.

The independent DASH update-period comparison measured, in every 18-second
trial, 5 HLS video-playlist writes and 8 MPD writes for both `PT4S` and
`PT1S`; steady HLS intervals were about 4.8 seconds in both arms. The MPD
advertised the respective `minimumUpdatePeriod` value, but actual MPD writes
did not become more frequent. CPU medians were 1.102 and 1.116 seconds with
overlapping ranges. This flag does not control HLS publication cadence and
does not itself make Packager publish MPDs more often.

### Resource, I/O, segment, request, and quality costs

Three additional 18-second passthrough trials per duration sampled
`/proc/<pid>/io` through child shutdown. The table shows medians:

| Setting | Aggregate TSDuck + Packager CPU, s | Packager CPU, s | `.m4s` files (audio + video) | Packager `write_bytes` | `wchar` | `syscw` |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 4 s | 1.113 | 0.752 | 8 | 18,980,864 | 18,880,306 | 609 |
| 2 s | 1.494 | 1.142 | 16 | 19,140,608 | 18,937,623 | 647 |

The candidate increased aggregate CPU by 34% in these short trials and
Packager write syscalls by 6%; `write_bytes` increased 0.84% and bytes passed
to write calls (`wchar`) 0.30%. On the longer comparisons, Packager + TSDuck
CPU increased 43% and completed video segments increased 68%. The 18-second
trials produced twice the media-segment files (8 to 16). For one hypothetical
client fetching both audio and video, that means 8 versus 16 segment GETs;
this is a request-count model from files, not observed HTTP traffic. There was
no HTTP origin/client in this harness, so manifest GET/poll frequency and
network request overhead were not measured. `write_bytes` is the Packager
process's kernel I/O counter; output-file sizes are also retained in the raw
results.

One transcode trial per setting validated FFmpeg's existing forced-keyframe
coupling: HLS video durations were 4.000 seconds at default and 2.000 seconds
for the candidate. ffprobe over the CMAF init plus segments showed keyframe
PTS at 1.421, 5.421, 9.421 seconds for the forced 4-second boundaries (with
natural GOP keyframes also at 3.821 and 7.821); the 2-second output had forced
keyframes at 1.421, 3.421, 5.421 seconds and every 2 seconds thereafter.
Quality/bitrate were compared on the same first 300 decoded frames from that
single pair: video rate 8.177 vs 8.172 Mb/s, mean PSNR 23.02698 vs 23.026995
dB, and mean SSIM 0.93417409 vs 0.93417468. These near-identical single-run
values are diagnostic, not repeatability or quality certification.

The segment-boundary check used ffprobe on each private CMAF init segment
concatenated with its referenced media segments:

```text
ffprobe -v error -select_streams v:0 -show_frames \
  -show_entries frame=key_frame,best_effort_timestamp_time -of csv=p=0 \
  <private-concatenated-cmaf.mp4>
```

Quality used the same first 300 frames of the source fixture and concatenated
video output:

```text
ffmpeg -hide_banner -nostdin -v error -i <source.ts> -i <video-output.mp4> \
  -filter_complex "[0:v]setpts=PTS-STARTPTS,trim=end_frame=300,split=2[r1][r2];[1:v]setpts=PTS-STARTPTS,trim=end_frame=300,split=2[d1][d2];[r1][d1]psnr=stats_file=<psnr.log>:shortest=1;[r2][d2]ssim=stats_file=<ssim.log>:shortest=1" \
  -f null -
```

### Live window, discontinuity, stable URLs, and generation retention

After each 115-second run, the default's video HLS playlist referenced 17
segments spanning 69.6 seconds and 9 older video segments remained on disk
(26 total). The 2-second candidate referenced 14 segments spanning 33.6
seconds and 10 older video segments remained (24 total). The corresponding
configured time-shift depths were 60 and 30 seconds; actual playlist duration
is segment-boundary/GOP dependent, not a strict count of 15 entries. The
configured preservation value stayed at 10. Raw per-trial manifests and all
observed segment files/sizes are retained below.

The maintained discontinuity signal patch was exercised once with the
synthetic 18-second UDP source. Replacing the token at 6 seconds produced the
Packager “applying signal at a shared video keyframe” log. Both the video and
audio media playlists contained one `#EXT-X-DISCONTINUITY` at the matching
next video-keyframe boundary; this checks the signal behavior, not an
independently generated timestamp-jump source. Manifest paths remained
`synthetic.m3u8`, `synthetic_video.m3u8`, `synthetic_audio-1.m3u8`, and
`synthetic.mpd` during normal packaging and the controlled restart. Restart
media/init files were generation-namespaced while these manifest URLs stayed
stable.

The existing supervisor retention formula was verified from the actual
builder command at both durations:

```text
time_shift_buffer_depth + segment_duration * preserved_segments + segment_duration
4 s: 60 + (4 * 10) + 4 = 104 s
2 s: 30 + (2 * 10) + 2 = 52 s
```

The isolated cleanup check retained a retired generation while its segment
was newer than the corresponding retention age, then deleted its aged segment
and init while leaving the active generation untouched, for both 104- and
52-second formulas. A separate bounded 4-second recovery trial killed only
its Packager child at 2.5 seconds, restarted with a new generation, and
published a new-generation segment after 4.849 seconds. The stable manifest
URLs survived. In that run the retired generation had only init files (the
controlled kill preceded its first complete segment); its old init files were
aged in the private temp output before invoking the existing cleanup helper.
This tests the helper and rotation in isolation, not a 104-second manager
wait or deployed cleanup.

### Decision: measured no change

Shortening the configured segment target did reduce first complete
passthrough-segment time and increased segment/manifest publication
frequency, but it required materially more CPU in the repeatable 115-second
trials and created more segment/request work. The passthrough source GOP
still bounded actual segments at 2.4 seconds, so the 2-second request did not
give uniformly 2-second segments. The separate `minimum_update_period`
experiment changed only DASH metadata and did not improve actual HLS or MPD
publication. The transcode quality evidence is only one matched synthetic
sample and no CPU/latency/quality budgets were approved. Therefore retain
the existing 4-second defaults and add no configuration surface or opt-in.
These experiments make no LL-HLS or subsecond playback claim; no player or
display delay was measured.

### Reproducible cadence runner

The previously missing `--case shaka` runner is now implemented. One warm-up
and three 12-second trials per arm used the same fixture (SHA-256
`4b2aa36680d81b7c9cffa58afbe236be555a3c1bf43645336e82b32b7a8aa6c1`)
in a private loopback network namespace. The source-to-both-tracks timing
starts at the sender's first datagram and ends when both HLS playlists reference
media files; this is not player latency. CPU covers Packager and, in transcode
mode, FFmpeg; the Python sender is excluded.

| Mode / segment / DASH update | Both tracks median / p95, s | Video segments | HLS / MPD writes | CPU median, s |
| --- | ---: | ---: | ---: | ---: |
| Passthrough / 4 s / 4 s | 5.003 / 5.017 | 2 | 3 / 5 | 0.816 |
| Passthrough / 2 s / 2 s | 2.617 / 2.621 | 4 | 5 / 10 | 1.074 |
| Passthrough / 4 s / 1 s | 5.012 / 5.024 | 2 | 3 / 5 | 0.792 |
| Transcode / 4 s / 4 s | 6.164 / 6.171 | 2 | 4 / 4 | 8.882 |
| Transcode / 2 s / 2 s | 4.837 / 4.858 | 4 | 6 / 9 | 9.187 |

Every listed segment began with a keyframe; 2-second transcode segments were
2.000 seconds, while 2-second passthrough segments were 2.400 seconds. All
sampled UDP drop counters were zero. One matched-frame quality measurement
per duration produced passthrough PSNR `inf`/SSIM 1.0 and transcode PSNR
22.747 dB/SSIM 0.934036. These single synthetic quality samples do not certify
quality. Median video bitrate and per-process I/O/RSS are in the raw results.
The approximately 20 ms polling cannot resolve a zero-ms file-to-DASH result;
those phase measurements start at first **nonempty file appearance**, not an
independently observed close. The longer, size-stability-checked segment
completion and retention experiments above remain complementary evidence.
After this run the publication sampler was tightened to reject empty files;
the additional regression covers that distinction.

```bash
PYTHONPATH=src python3 scripts/media_benchmark.py --case shaka --trials 3 \
  --work-dir /tmp/avpipeline-core-shaka
```

Raw results: `/tmp/avpipeline-core-shaka/media-benchmark-7f937e080d6a415f883c36499f1b134e/`.
The original runner was unavailable during the independent experiments; their
raw evidence is retained separately:

```text
/tmp/avpipeline-core-011-dsnudx2l/summary.json
/tmp/avpipeline-core-011-dsnudx2l/<trial>/result.json
/tmp/avpipeline-core-011-dsnudx2l/<trial>/manifest-update-events.json
/tmp/avpipeline-core-011-dsnudx2l/quality-and-keyframe-evidence.json
/tmp/avpipeline-core-011-io-vfr7aa3d/summary.json
/tmp/avpipeline-core-011-generation-4tmgfoz4/generation-evidence.json
/tmp/core011-quality-common300-jccntec_/{psnr.log,ssim.log}
/tmp/core011-quality-common300-7f_po0fv/{psnr.log,ssim.log}
```

The `summary.json` files retain exact child argv/log paths, measured per-trial
samples, unique output paths, and tool versions. The quality logs record the
per-frame matched 300-frame PSNR/SSIM samples. No production default or
configuration option was changed by the cadence comparison.

Focused validation commands were run after the documentation update:

```text
PYTHONPATH=src python3 -m unittest discover -s pytest -p 'test_shaka_command.py' -v
  14 tests passed
PYTHONPATH=src python3 -m unittest discover -s pytest -p 'test_channel_config.py' -v
  20 tests passed
PYTHONPATH=src python3 -m unittest discover -s pytest -p 'test_ffmpeg_command.py' -v
  25 tests passed
PYTHONPATH=src python3 -m unittest discover -s pytest -p 'test_channel_supervisor.py' -v
  72 tests passed
git diff --check
  passed
```

The later isolated combined command covering those suites plus the benchmark
regressions passed 156 tests.
