# Simple AV Pipeline

This project is a lightweight, channel-oriented AV pipeline managed by
[`src/avpipeline.py`](./src/avpipeline.py). It is intended for straightforward live MPEG-TS ingest and
HLS/DASH packaging, not as a general-purpose media server. This guide covers the Python manager and
its helper modules.

The manager reads a single-program MPEG-TS source per enabled channel, discovers its topology with
TSDuck, then runs one of two paths:

- **Transcode**: FFmpeg reads the source and writes one interleaved MPEG-TS stream over local UDP;
  Shaka Packager creates HLS and DASH output.
- **Passthrough**: Shaka Packager reads the original stream; no FFmpeg worker is launched.

For unicast input, TSDuck receives and forwards the original stream to the downstream worker over
loopback UDP.

## Supported Features and Scope

- **Inputs:** One UDP multicast/unicast MPEG-TS source or local MPEG-TS file per channel.
- **Stream layout:** One program with exactly one video stream and zero or more supported audio
  streams. TSDuck reads the transport-stream tables to identify the streams.
- **Transcoding:** Optional FFmpeg video encoding with H.264/AVC (`libx264`) or H.265/HEVC
  (`libx265`), and audio encoding with AAC, `libfdk_aac`, or Opus.
- **Packaging:** Live HLS and DASH using CMAF media segments. Passthrough packages the selected
  source streams without launching FFmpeg; transcode mode encodes them first.
- **Audio selection and labels:** Optionally discard the first audio stream. Audio labels and
  language metadata are taken from supported MPEG-TS descriptors, with documented defaults.
- **Channel operations:** Start, stop, restart, and check channel managers; generate a JSON index
  of the HLS/DASH manifest paths. Managers supervise their media workers and log their activity.

The pipeline handles one configured source and one video stream per channel. It does not provide
multi-program selection, multi-bitrate encoding ladders, a user interface, or a general media
workflow engine.

## Project Layout and Package Build

The Python application modules are under `src/`, tests are under `pytest/`, and helper scripts and
the Shaka Packager patch are under `scripts/` and `patches/`. Packaging metadata and build settings
are defined in [`pyproject.toml`](./pyproject.toml). The project requires Python 3.12 or newer.

Build a source distribution and wheel from the project root with:

```bash
python3 -m pip install --upgrade build
python3 -m build
```

The archives are written to `dist/`. The GitHub Actions workflow builds and attaches these archives
to a GitHub Release when a tag beginning with `v` is pushed; it uses the tag (without the `v`) as
the package version.

## Runtime Dependencies

| Requirement | Details |
| --- | --- |
| Operating system | Linux. Runtime paths use `/run` and `/var/log`, and process supervision uses Linux/POSIX facilities. |
| Python | Python 3.12 or newer. |
| TSDuck | System TSDuck Python binding (`tsduck.py`) and `libtsduck`; use the binding and native library from the same package/version as `tsp`. There is no PyPI `tsduck` package. |
| FFmpeg | `ffmpeg` and `ffprobe` CLI programs available in `PATH`; the project README documents FFmpeg 4.0 or newer. |
| Shaka Packager | A `packager` CLI, version 3.9.3, built with the current [patch](./patches/shaka-v3.9.3-hls-discontinuity.patch) for receive-time HLS program-date-time and available on `PATH`. UDP channels require its new `--hls_pdt_use_ingest_time` flag. The manager checks the version but does not check for the patch or use its signal-file option. |
| Network | Access to the configured UDP multicast/unicast input and an IPv4 interface address for multicast. |
| Writable paths | The service account needs access to `/run/avpipeline`, `/var/log/avpipeline`, and `baseDir`. |

The manager does not use the patch's external discontinuity signal file. For UDP channels,
ingest-time PDT recovery is detected inside Packager as described below.

Install the system packages using the package manager for your distribution. For example:

```bash
# ffmpeg-8.1.2, tsduck-3.45 and above.
# RHEL / Oracle Linux / Rocky Linux
sudo dnf install -y ffmpeg tsduck

# Debian / Ubuntu
sudo apt install -y ffmpeg tsduck
```

TSDuck's Python module directory is distribution-specific. If it is not already on Python's import
path, add the directory containing the module. A common RPM location is:

```bash
export PYTHONPATH="/usr/share/tsduck/python${PYTHONPATH:+:$PYTHONPATH}"
python3 -c 'import tsduck; print(tsduck.version())'
```

The project can clone Shaka Packager from the maintainer's GitHub repository, apply the
patch, and build the standalone executable:

```bash
scripts/build-shaka-packager.sh --parallel "$(nproc)"
```

By default the script clones `v3.9.3` from
`https://github.com/shaka-packager/shaka-packager`, stores the source and build under `build/`, and
prints the resulting executable path. It also accepts `v3.9.3` with `--version v3.9.3` when the
selected repository provides that tag. Use `--help` to see options for the repository, version,
source directory, build directory, and parallel job count. It applies the patch idempotently and
does not install the executable.

To patch an existing checkout without building:

```bash
scripts/apply-shaka-packager-patch.sh /path/to/shaka-packager
```

Use a clean v3.9.3 checkout when upgrading from an earlier revision of this patch;
the helper recognizes an identical patch, but does not upgrade a partially patched tree.
Build and install the updated executable **before restarting the manager**: a binary built
with the older patch does not recognize `--hls_pdt_use_ingest_time`.

Put the resulting `packager` executable on `PATH`. Check the runtime tools before starting:

```bash
command -v ffmpeg ffprobe packager
packager --version
```

The Python manager also imports TSDuck through its system binding. Do not mix `tsduck.py` and
`libtsduck` from different TSDuck installations.

## Configuration

The default configuration file is `mvc.json` in the current working directory. Select another
file with `--config PATH`; the option may appear before or after the command.

Top-level settings:

| Key | Meaning |
| --- | --- |
| `baseDir` | Output root. Defaults to `/home/www/html/hls_stream`. |
| `localMulticastAddr` | IPv4 address assigned to the host's multicast-receiving interface; required for multicast input. |
| `multiviewChannels` | Array of channel objects. |

Channel settings:

| Key | Meaning |
| --- | --- |
| `id` | Channel identifier; used for the manager name and output directory. |
| `enabled` | Whether `start` launches the channel. Defaults to `true`. |
| `transcode_mode` | Required for every enabled channel: `transcode` or `passthrough`. Missing or invalid values stop startup before channel workers launch. |
| `input.mode` | Optional `multicast` or `unicast`. Existing configurations without a mode continue to use `input.source`. |
| `input.source` | Required for `multicast`: an IPv4 multicast URL such as `udp://@239.10.0.1:5000`. Without `input.mode`, a local file path/`file://` URL is also supported. The topology is one program with one video and zero or more audio streams. |
| `input.udp_port` | Required for `unicast`: integer UDP receive port from 1 to 65535. Mutually exclusive with `input.source`. |
| `audio.discard_first_audio` | Optional boolean, default `false`. When `true`, excludes only the first audio stream in source order in either mode. Remaining audio labels retain their original one-based source ordinals; valid private descriptor `0xFD` labels override the defaults. |
| `video.encoder`, `audio.encoder` | In transcode mode, omitted keys default to `avc` (`libx264`) and `aac`. Video accepts `avc`, `h264`, `h.264`, `libx264`, or `libx265`; audio accepts `aac`, `libfdk_aac`, or `opus`. Names are matched case-insensitively after trimming whitespace. Explicit `null`, empty/whitespace, `none`, `copy`, or any other name is invalid. Passthrough ignores both fields. |
| `packager.segment_duration`, `packager.live_window_size` | Positive integers controlling Shaka segment duration and live-window depth. Defaults are 4 seconds and 15 segments. Transcode forces keyframes at the configured segment interval. |
| `packager.preserved_segments_outside_live_window` | Positive segment-retention count; defaults to 10. |
| `video.average_bitrate`, `video.gop_size`, `video.keyint_min` | Video rate-control and maximum GOP settings in transcode mode. Defaults are 8,500,000 bits/s, 60, and the GOP size. Keyframes are also forced at each segment boundary. |
| `video.debug_ffmpeg_timestamps` | Optional boolean, default `false`. In transcode mode, emits one FFmpeg progress summary every 10 seconds, including encoded video frame count and output time. Repeated non-monotonic DTS warnings are summarized while the first warning and FFmpeg errors remain visible. |
| `packager.udp_port` | Optional local UDP port for the transcode FFmpeg-to-Shaka connection. Defaults to `12000` plus the channel's array index. |

`segment_duration` is a target, not a low-latency playback guarantee. Passthrough
segments follow source keyframes; shorter targets can increase CPU and request
counts. Validate any tuning against representative traffic and clients; see the
[synthetic measurements and limitations](./docs/media-performance.md).

Example `mvc.json`:

```json
{
  "baseDir": "/home/www/html/streams",
  "localMulticastAddr": "192.168.100.47",
  "multiviewChannels": [
    {
      "id": "mv-101",
      "enabled": true,
      "transcode_mode": "transcode",
      "input": {
        "mode": "multicast",
        "source": "udp://@239.10.0.1:5000"
      },
      "video": {
        "encoder": "H.264",
        "average_bitrate": 8500000,
        "gop_size": 60,
        "keyint_min": 60
      },
      "audio": {
        "encoder": "AAC",
        "discard_first_audio": false
      },
      "packager": {
        "segment_duration": 4,
        "live_window_size": 15
      }
    }
  ]
}
```

Each enabled channel requires `transcode_mode` and an input. For UDP unicast, configure only the
receive port:

```json
"input": {
  "mode": "unicast",
  "udp_port": 5000
}
```

TSDuck exclusively receives the unicast stream, monitors its topology, and forwards the original
MPEG-TS over an automatically selected loopback UDP port. In transcode mode FFmpeg receives this
relay; in passthrough mode Shaka receives it directly, without FFmpeg. The port must not be used by
another channel or application. Unicast passthrough requires stream types supported by Shaka's
MPEG-TS demuxer.

The `video`, `audio`, and
`packager` objects may be omitted to use their defaults. Legacy flat channel fields are not
supported; migrate them to the grouped format before starting the manager. Unknown group options
and malformed groups are configuration errors.

In passthrough mode, encoder fields are ignored, the original MPEG-TS goes to Shaka without
transcoding, and FFmpeg is not launched. In transcode mode, only absent encoder keys receive the
`avc` (`libx264`) and `aac` defaults shown above. Explicit `null`, empty or whitespace-only values,
`none`, `copy`, and any unsupported encoder name fail before managers launch; they do not select
stream copy.

For UDP transcode inputs, the FFmpeg FIFO size is estimated automatically in 188-byte units as
`ceil(video.average_bitrate * 10 / (188 * 8))`, bounded to `65536`–`1048576` units (about
11.75–188 MiB). A warning is logged when the upper limit is applied. The default 8,500,000 bps
video bitrate uses `65536` units; 20,000,000 bps uses `132979`.

This is only a heuristic: `video.average_bitrate` is the output video target, not the incoming
TS bitrate, which also includes audio, null packets, and other transport overhead. The formula
does not guarantee ten seconds of input buffering; monitor actual input rates and overruns.
A larger FIFO absorbs temporary processing backlogs, not missing upstream data, and consumes
capacity per FFmpeg process. With
`overrun_nonfatal=1`, FFmpeg continues after an overrun but may lose packets; monitor both
FFmpeg warnings and operating-system UDP drops.

Shaka crash restarts use new segment URL generations. Retired segments are retained for at least
the configured DASH time-shift depth plus the preserved-segment duration before cleanup, so clients
already using the previous manifest can finish fetching those segments. The manager checks for
expired retired files once per minute while Shaka is running.

Passthrough selects tracks in Shaka's PID-sorted MPEG-TS stream order and fails fast if a selected
video or audio stream type is unsupported by Shaka 3.9.3.

For selected MPEG-1 audio (`0x03`), passthrough performs a bounded `ffprobe` payload check for
each selected PID before constructing the Shaka worker command. The probe reads at most 1 MiB or
one second of input and has an eight-second process timeout; only Layer III (`mp3`) is accepted.
Missing, ambiguous, malformed, timed-out, or non-MP3 probe results fail closed. Discarded and
unselected MPEG audio is not probed. For unicast, the check reads only the existing loopback
TSDuck relay, not the configured external receive port. The maintained Shaka Packager 3.9.3 patch
also rejects selected MPEG audio that is not Layer III at runtime, covering stream configuration
changes after preflight while leaving discarded tracks unaffected. This does not change the
separate unresolved behavior for selected packetless AAC streams.

The FFmpeg input URL defaults to `pkt_size=1316` and `overrun_nonfatal=1` unless the UDP source
URL already supplies those options. A source URL's explicit `fifo_size` is retained instead of the
estimate. Repeated or empty `fifo_size` values and UDP URL fragments are rejected. File inputs
are passed to FFmpeg without UDP options. The previous `ffmpeg_udp_fifo_size` channel setting is
no longer supported; remove it from any transcode channel configuration.

In both HLS and DASH, audio labels default to `audio-N`: HLS uses this as the audio `name`, and DASH
uses it as the `label`. `N` is the original one-based audio source ordinal and is not renumbered when
`audio.discard_first_audio` filters an earlier stream. A valid ASCII value in private ES descriptor tag
`0xFD` overrides both labels.

## Usage

From the Python project root:

```bash
python3 src/avpipeline.py --help
python3 src/avpipeline.py --config mvc.json start
python3 src/avpipeline.py --config mvc.json status
python3 src/avpipeline.py --config mvc.json urls
python3 src/avpipeline.py --config mvc.json stop
```

The same configuration option may follow the command, for example:

```bash
python3 src/avpipeline.py start --config mvc.json
```

| Command | Behavior |
| --- | --- |
| `start` | Checks required tools and starts a manager for each enabled channel. |
| `status` | Reports whether configured channel managers are running. |
| `urls` | Writes and prints `main_urls.json` with the HLS and DASH manifest paths. |
| `stop` | Stops all managers for the selected configuration and removes their generated media and manifests. |
| `restart` | Stops managers, waits two seconds, and starts them again. Generated outputs are cleaned during stop. |

## Output and Logs

For channel ID `mv-101`, output is written under `<baseDir>/mv-101/`. Shaka Packager owns the
HLS/DASH manifests and CMAF media. `main_urls.json` is written at the `baseDir` level.

The manager stores PID files and worker PID files under `/run/avpipeline`, and logs under
`/var/log/avpipeline`. The manager log is `avpipeline.log`; channel and worker logs are written
under the same log directory. Ensure the account running the manager can create and update these
paths and the configured output directory.

FFmpeg timestamp-discontinuity messages and the first non-monotonic DTS warning are logged at
warning level; repeated DTS warnings are summarized. These messages do not restart workers.
Input timestamp correction uses FFmpeg's default 10-second discontinuity threshold. A tighter
1-second threshold can repeatedly shift the shared input offset back and forth when one audio
track jumps by slightly more than a second. This tolerance does not repair corrupt source frames
or guarantee audio/video synchronization for a source with inconsistent track timestamps.

### HLS Program Date Time

For UDP input, the command builder enables the patch's opt-in receive-time PDT mode.
It requires LIVE HLS with PDT enabled, SAP-aligned segmented MP4 output, one shared UDP
input, and exactly one selected video stream with optional audio. Low-latency DASH,
trick-play, and I-frame-only playlists are not supported in this mode. Non-UDP
passthrough retains the legacy clock behavior.

The initial video keyframe anchors a shared audio/video mapping to Packager's sample
reception time, not source capture time or segment-file completion time. A receive
pause exceeding `max(1 second, packager.segment_duration)` triggers recovery when the pause
minus media timestamp progress also exceeds that threshold. Detection uses a monotonic
clock, so a UTC clock adjustment alone does not trigger recovery. Accumulated video
receive-time versus media-time drift is checked against the same threshold, so repeated
short interruptions also trigger recovery instead of accumulating unbounded PDT lag.

Recovery waits for a video keyframe and discards preceding samples, including audio
older than that common boundary. It closes the old partial segments and starts a new
PDT mapping with HLS discontinuity tags. Each segment retains its original PDT internally;
the playlist emits PDT for the first retained segment and after discontinuities, not
before every segment. Sliding the window does not re-date old segments.

Recovery epochs have shared sequence numbers. A temporarily missing audio track retains
the correct discontinuity number even if it skips an entire epoch or starts late.
Audio ahead of video is held until video establishes the boundary; this queue is bounded
to 10,000 samples and exceeding it is an explicit error, not unbounded buffering.

This corrects outage-related HLS clock drift; ordinary ingest/encoding/segment latency
remains. Backward DTS on any selected track now fails explicitly instead of silently
discarding samples until timestamps catch up. Restart Packager with a new output
generation after such a reset; this patch does not rewrite media timestamps, reuse
old segment URLs, or rebase DASH's `availabilityStartTime`. Normal B-frame PTS
reordering and parser-unwrapped MPEG-TS timestamp rollover are not treated as DTS resets.

The optional `--hls_discontinuity_signal_file` now uses the same coordinated live UDP/MP4
mode, rather than tagging whichever segment finishes next in each playlist. It enables
the shared ingest clock even without `--hls_pdt_use_ingest_time`; PDT tags still require
`--add_program_date_time`. Unlike the earlier patch, non-UDP, non-LIVE, and other unsupported
output combinations are rejected explicitly.
Create the signal file before starting Packager and update its first-line non-empty
token by atomic replacement. A changed token is consumed at the next video keyframe,
so both audio and video enter the same epoch. Empty tokens do not request recovery;
an unreadable configured signal file is an explicit error.

### Log Rotation

The manager and its FFmpeg/Shaka workers write to the same channel log file. To bound log growth,
install a logrotate rule such as `/etc/logrotate.d/avpipeline`:

```conf
/var/log/avpipeline/*.log {
    daily
    maxsize 128M
    rotate 14
    compress
    missingok
    notifempty
    copytruncate
}
```

Run logrotate at least hourly so `maxsize` is checked promptly; it only takes effect when logrotate
runs. `copytruncate` keeps the shared file inode in place because child workers retain the open log
file descriptor. A rename-and-create rule would leave them writing to the renamed file. `copytruncate`
can lose a small number of lines during the copy/truncate interval; use a centralized log writer or
systemd journal if lossless rotation is required. Adjust `maxsize` and `rotate` to fit available
storage and retention requirements.

## Related Python Modules

| File | Responsibility |
| --- | --- |
| [`src/avpipeline.py`](./src/avpipeline.py) | CLI entry point, configuration, per-channel supervision, and recovery. |
| [`src/ts_topology.py`](./src/ts_topology.py) | TSDuck PSI/topology discovery and topology-change monitoring. |
| [`src/ffmpeg_command.py`](./src/ffmpeg_command.py) | FFmpeg argument construction for transcode mode. |
| [`src/shaka_command.py`](./src/shaka_command.py) | Shaka Packager argument construction for both modes. |
| [`mvc.json`](./mvc.json) | Example channel configuration. |

The helper modules are imported by `avpipeline.py`; they are not standalone command-line programs.
