"""FFmpeg looping, auto-duration math, thumbnail extraction, YouTube metadata, & RTMP streaming."""

from __future__ import annotations

import argparse
import io
import json
import math
import os
import queue
import re
import signal
import subprocess
import sys
import threading
import time
from collections import deque
from datetime import timedelta
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from scripts.common import (  # noqa: E402
    DEFAULT_DURATION_SECONDS,
    MAX_DURATION_SECONDS,
    VALID_X264_PRESETS,
    StreamTarget,
    format_duration,
    format_ist,
    now_ist,
    parse_bool,
    parse_duration,
    parse_stream_targets,
    sanitize_text,
)
from scripts.notify import (  # noqa: E402
    notify_ended,
    notify_error,
    notify_heartbeat,
    notify_paused,
    notify_started,
    notify_warning,
    send_telegram_message,
)
from scripts.youtube_meta import apply_youtube_metadata, extract_thumbnail  # noqa: E402

load_dotenv()

DEFAULT_VIDEO_BITRATE = "2500k"
DEFAULT_PRESET = "ultrafast"
MAX_CONSECUTIVE_FAILURES = 8
HEARTBEAT_INTERVAL_SECONDS = 3600  # 1 hour


def _double_bitrate(bitrate: str) -> str:
    """Compute 2x bufsize from bitrate string like '3000k' -> '6000k'."""
    match = re.fullmatch(r"(\d+)([kKmM])", bitrate.strip())
    if not match:
        return "6000k"
    return f"{int(match.group(1)) * 2}{match.group(2).lower()}"


def probe_media(input_path: Path) -> dict[str, Any]:
    """Inspect input MP4 streams, duration, and resolution using ffprobe."""
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "format=duration:stream=codec_type,codec_name,width,height",
        "-of",
        "json",
        str(input_path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"ffprobe failed for '{input_path.name}': {proc.stderr.strip()}")

    data = json.loads(proc.stdout or "{}")
    streams = data.get("streams", [])
    fmt = data.get("format", {})

    video_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    has_audio = any(s.get("codec_type") == "audio" for s in streams)

    if not video_stream:
        raise RuntimeError(f"Input file '{input_path.name}' does not contain a video stream.")

    try:
        duration_seconds = float(fmt.get("duration") or 0.0)
    except (TypeError, ValueError):
        duration_seconds = 0.0

    width = int(video_stream.get("width") or 0)
    height = int(video_stream.get("height") or 0)
    resolution = f"{width}x{height}" if width and height else ""
    orientation = "Vertical 9:16" if height > width else ("Horizontal 16:9" if width > height else "")

    return {
        "has_video": True,
        "has_audio": has_audio,
        "duration_seconds": duration_seconds,
        "width": width,
        "height": height,
        "resolution": f"{resolution} ({orientation})".strip() if resolution and orientation else resolution,
        "streams": streams,
    }


def build_ffmpeg_command(
    input_path: Path,
    targets: list[StreamTarget],
    duration_seconds: int,
    copy_codec: bool = False,
    video_bitrate: str = DEFAULT_VIDEO_BITRATE,
    preset: str = DEFAULT_PRESET,
    has_audio: bool = True,
    loops: int | None = None,
    dry_run: bool = False,
    pipe_stdout: bool = False,
    pad_to_16_9: bool = False,
    source_width: int = 0,
    source_height: int = 0,
) -> list[str]:
    """Construct the FFmpeg encoder command.

    Preserves source aspect ratio (16:9 horizontal or 9:16 vertical) without distortion,
    and caps >720p inputs at standard 720p (720x1280 or 1280x720) to prevent CPU starvation.
    """
    stream_loop_val = str(max(0, int(loops) - 1)) if (loops is not None and loops >= 1) else "-1"
    cmd: list[str] = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "warning",
        "-stats",
        "-stats_period",
        "30",
        "-re",
        "-stream_loop",
        stream_loop_val,
        "-i",
        str(input_path),
    ]

    need_silent_audio = (not has_audio) and (not copy_codec)
    if need_silent_audio:
        cmd.extend(
            [
                "-f",
                "lavfi",
                "-i",
                "anullsrc=channel_layout=stereo:sample_rate=44100",
            ]
        )

    effective_duration = 3 if dry_run else int(duration_seconds)
    cmd.extend(["-t", str(effective_duration)])

    if pad_to_16_9 and not copy_codec:
        cmd.extend(
            [
                "-filter_complex",
                "[0:v]split=2[bg][fg];"
                "[bg]scale=1280:720:force_original_aspect_ratio=increase,crop=1280:720,boxblur=20:5[b];"
                "[fg]scale=-2:720[f];"
                "[b][f]overlay=(W-w)/2:(H-h)/2[vout]",
                "-map",
                "[vout]",
            ]
        )
    else:
        if not copy_codec and source_width > 0 and source_height > 0:
            if source_height > source_width and (source_width > 720 or source_height > 1280):
                cmd.extend(
                    [
                        "-vf",
                        "scale=720:1280:force_original_aspect_ratio=decrease,"
                        "pad=720:1280:(ow-iw)/2:(oh-ih)/2:black",
                    ]
                )
            elif source_width >= source_height and (source_width > 1280 or source_height > 720):
                cmd.extend(
                    [
                        "-vf",
                        "scale=1280:720:force_original_aspect_ratio=decrease,"
                        "pad=1280:720:(ow-iw)/2:(oh-ih)/2:black",
                    ]
                )
        cmd.extend(["-map", "0:v:0"])

    if need_silent_audio:
        cmd.extend(["-map", "1:a:0", "-shortest"])
    elif has_audio:
        cmd.extend(["-map", "0:a:0"])

    if copy_codec:
        cmd.extend(["-c:v", "copy", "-c:a", "copy"])
    else:
        bufsize = _double_bitrate(video_bitrate)
        cmd.extend(
            [
                "-r",
                "30",
                "-c:v",
                "libx264",
                "-preset",
                preset,
                "-b:v",
                video_bitrate,
                "-maxrate",
                video_bitrate,
                "-bufsize",
                bufsize,
                "-pix_fmt",
                "yuv420p",
                "-g",
                "60",
                "-keyint_min",
                "60",
                "-sc_threshold",
                "0",
                "-force_key_frames",
                "expr:gte(t,n_forced*2)",
                "-x264-params",
                "nal-hrd=cbr",
                "-c:a",
                "aac",
                "-b:a",
                "128k",
                "-ar",
                "44100",
            ]
        )

    if dry_run:
        cmd.extend(["-f", "null", "-"])
        return cmd

    if pipe_stdout:
        cmd.extend(["-flvflags", "no_duration_filesize", "-f", "flv", "pipe:1"])
        return cmd

    if not targets:
        raise ValueError("No RTMP stream targets configured.")

    if len(targets) == 1:
        cmd.extend(["-flvflags", "no_duration_filesize", "-f", "flv", targets[0].url])
    else:
        if not copy_codec:
            cmd.extend(["-flags", "+global_header"])
        tee_slaves = "|".join(f"[f=flv:flvflags=no_duration_filesize:onfail=ignore]{t.url}" for t in targets)
        cmd.extend(["-f", "tee", tee_slaves])

    return cmd


def build_flv_sender_command(target: StreamTarget) -> list[str]:
    """Build native FLV pass-through sender command for an individual RTMP target."""
    return [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "warning",
        "-probesize",
        "500000",
        "-analyzeduration",
        "1000000",
        "-f",
        "flv",
        "-i",
        "pipe:0",
        "-map",
        "0",
        "-c",
        "copy",
        "-flvflags",
        "no_duration_filesize",
        "-f",
        "flv",
        target.url,
    ]


class FlvStreamParser:
    """Incremental FLV byte-stream parser preserving header & sequence tags for zero-disruption sender reconnect."""

    def __init__(self) -> None:
        self._buf = bytearray()
        self.flv_header: bytes = b""
        self.meta_tag: bytes = b""
        self.audio_seq_tag: bytes = b""
        self.video_seq_tag: bytes = b""

    @property
    def init_bytes(self) -> bytes:
        if not self.flv_header:
            return b""
        return self.flv_header + self.meta_tag + self.audio_seq_tag + self.video_seq_tag

    @property
    def has_sequence_headers(self) -> bool:
        return bool(self.flv_header and self.video_seq_tag)

    def feed(self, data: bytes) -> list[tuple[bytes, bool]]:
        """Consume raw bytes and return [(flv_tag_bytes, is_video_keyframe), ...]."""
        self._buf.extend(data)
        tags: list[tuple[bytes, bool]] = []

        if not self.flv_header:
            if len(self._buf) < 13:
                return tags
            self.flv_header = bytes(self._buf[:13])
            del self._buf[:13]

        while len(self._buf) >= 11:
            tag_type = self._buf[0]
            data_size = int.from_bytes(self._buf[1:4], "big")
            total_len = 11 + data_size + 4
            if len(self._buf) < total_len:
                break

            tag_bytes = bytes(self._buf[:total_len])
            del self._buf[:total_len]

            payload = tag_bytes[11 : 11 + data_size]
            is_keyframe = False

            if tag_type == 18 and not self.meta_tag:
                self.meta_tag = tag_bytes
            elif tag_type == 8 and data_size >= 2 and (payload[0] >> 4) == 10 and payload[1] == 0:
                self.audio_seq_tag = tag_bytes
            elif tag_type == 9 and data_size >= 2 and (payload[0] & 0x0F) == 7:
                if payload[1] == 0:
                    self.video_seq_tag = tag_bytes
                elif (payload[0] >> 4) == 1 and payload[1] == 1:
                    is_keyframe = True

            tags.append((tag_bytes, is_keyframe))

        return tags


def load_meta(meta_path: Path) -> dict[str, Any]:
    if meta_path.exists():
        try:
            return json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            print(f"[stream] Warning: could not read {meta_path}: {exc}")
    return {}


def resolve_runtime_config(
    meta: dict[str, Any],
    cli_duration: str | None = None,
    cli_loops: str | None = None,
    cli_dry_run: bool = False,
) -> dict[str, Any]:
    tg_settings = meta.get("settings") or {}

    raw_loops = (
        cli_loops
        or (os.getenv("INPUT_LOOP_COUNT") or "").strip()
        or tg_settings.get("loops")
        or (os.getenv("STREAM_LOOPS") or "").strip()
    )
    loops: int | None = None
    if raw_loops is not None and str(raw_loops).strip() != "":
        norm_loops = str(raw_loops).strip().lower()
        if norm_loops not in {"0", "inf", "infinite", "unlimited", "none"}:
            if not norm_loops.isdigit() or int(norm_loops) < 1:
                raise ValueError(f"Invalid loop count '{raw_loops}'. Use a positive integer like 2.")
            loops = int(norm_loops)

    env_dispatch_duration = (os.getenv("INPUT_DURATION_SECONDS") or "").strip()
    env_secret_duration = (os.getenv("STREAM_DURATION_SECONDS") or "").strip()
    tg_duration = tg_settings.get("duration_seconds")

    if cli_duration and str(cli_duration).strip():
        duration_seconds = parse_duration(cli_duration)
    elif env_dispatch_duration:
        duration_seconds = parse_duration(env_dispatch_duration)
    elif tg_duration is not None:
        duration_seconds = parse_duration(tg_duration)
    elif env_secret_duration:
        duration_seconds = parse_duration(env_secret_duration)
    elif loops is not None:
        duration_seconds = MAX_DURATION_SECONDS
    else:
        duration_seconds = DEFAULT_DURATION_SECONDS

    dry_run = cli_dry_run or parse_bool(os.getenv("DRY_RUN"), default=False)
    test_notice = parse_bool(os.getenv("INPUT_TEST_NOTICE"), default=False)

    env_continuous = (os.getenv("INPUT_CONTINUOUS_24X7") or "").strip()
    if env_continuous:
        continuous_24x7 = parse_bool(env_continuous, default=True)
    elif tg_settings.get("continuous_24x7") is not None:
        continuous_24x7 = bool(tg_settings.get("continuous_24x7"))
    else:
        continuous_24x7 = parse_bool(os.getenv("CONTINUOUS_24X7"), default=True)

    # Ensure stream + setup/download never exceeds 330m (19800s), leaving 30m buffer for clean relay before GitHub's 6h kill
    job_start_raw = (os.getenv("JOB_START_EPOCH") or "").strip()
    if job_start_raw.isdigit() and not dry_run:
        elapsed_job = max(0, int(time.time()) - int(job_start_raw))
        max_safe_stream = max(60, 19800 - elapsed_job)
        if duration_seconds > max_safe_stream:
            print(
                f"[stream] Adjusting duration from {format_duration(duration_seconds)} to "
                f"{format_duration(max_safe_stream)} (job elapsed={format_duration(elapsed_job)}) "
                "so 24/7 relay triggers safely before GitHub's 6h limit."
            )
            duration_seconds = max_safe_stream

    copy_codec = (
        bool(tg_settings["copy_codec"])
        if tg_settings.get("copy_codec") is not None
        else parse_bool(os.getenv("COPY_CODEC"), default=False)
    )

    video_bitrate = (
        str(tg_settings["video_bitrate"])
        if tg_settings.get("video_bitrate")
        else (os.getenv("VIDEO_BITRATE") or DEFAULT_VIDEO_BITRATE).strip()
    )

    preset = (
        str(tg_settings["preset"])
        if tg_settings.get("preset")
        else (os.getenv("FFMPEG_PRESET") or DEFAULT_PRESET).strip().lower()
    )
    if preset not in VALID_X264_PRESETS:
        preset = DEFAULT_PRESET

    channel_filter = (
        (os.getenv("INPUT_CHANNELS") or "").strip()
        or tg_settings.get("channels")
        or os.getenv("STREAM_CHANNELS")
    )

    targets = parse_stream_targets(
        yt_stream_key=os.getenv("YT_STREAM_KEY") or os.getenv("STREAM_KEY"),
        twitch_stream_key=os.getenv("TWITCH_STREAM_KEY"),
        multistream_rtmp_url=os.getenv("MULTISTREAM_RTMP_URL"),
        channel_filter=channel_filter,
        yt_watch_override=tg_settings.get("yt_link"),
        twitch_watch_override=tg_settings.get("twitch_link"),
    )

    aspect = (
        (os.getenv("STREAM_ASPECT") or "").strip().lower()
        or str(tg_settings.get("aspect") or "").strip().lower()
        or "original"
    )

    return {
        "duration_seconds": duration_seconds,
        "loops": loops,
        "dry_run": dry_run,
        "test_notice": test_notice,
        "continuous_24x7": continuous_24x7,
        "copy_codec": copy_codec,
        "video_bitrate": video_bitrate,
        "preset": preset,
        "aspect": aspect,
        "channel_filter": channel_filter,
        "title": tg_settings.get("title"),
        "description": tg_settings.get("description"),
        "hashtags": tg_settings.get("hashtags") or [],
        "targets": targets,
    }


def _write_github_step_summary(
    video_name: str,
    size_mb: float,
    video_duration: float,
    resolution: str,
    targets: list[StreamTarget],
    duration_seconds: int,
    loops: int | None,
    calculated_loops: int | None,
    title: str | None,
    yt_meta_status: str,
) -> None:
    summary_file = os.getenv("GITHUB_STEP_SUMMARY")
    if not summary_file:
        return
    start_dt = now_ist()
    end_dt = start_dt + timedelta(seconds=duration_seconds)
    loop_str = f"{loops}x (explicit)" if loops else (f"~{calculated_loops}x (auto)" if calculated_loops else "Continuous")
    channels_str = ", ".join(f"{t.label} ({t.watch_url or t.platform})" for t in targets) or "Dry-Run"

    md = (
        "## AutoLive Stream Summary\n\n"
        "| Field | Value |\n"
        "|---|---|\n"
        f"| **Video** | `{video_name}` ({size_mb:.1f} MB) |\n"
        f"| **Clip Duration / Resolution** | {format_duration(int(round(video_duration)))} · {resolution or 'N/A'} |\n"
        f"| **Loop Plan** | {loop_str} |\n"
        f"| **Scheduled Cap** | {format_duration(duration_seconds)} |\n"
        f"| **Start (IST)** | {format_ist(start_dt)} |\n"
        f"| **Scheduled End (IST)** | {format_ist(end_dt)} |\n"
        f"| **Channels** | {channels_str} |\n"
        f"| **Title** | {title or '(Default)'} |\n"
        f"| **YouTube API Metadata** | {yt_meta_status} |\n"
    )
    try:
        with Path(summary_file).open("a", encoding="utf-8") as fh:
            fh.write(md + "\n")
    except OSError as exc:
        print(f"[stream] Warning: could not write GITHUB_STEP_SUMMARY: {exc}")


def run_stream(
    input_path: Path,
    meta_path: Path,
    cli_duration: str | None = None,
    cli_loops: str | None = None,
    cli_dry_run: bool = False,
) -> int:
    meta = load_meta(meta_path)

    if meta.get("paused"):
        print("[stream] Stream paused via Telegram (/pause). Exiting cleanly.")
        notify_paused()
        return 0

    if not input_path.exists() or input_path.stat().st_size <= 0:
        raise RuntimeError(f"Input video '{input_path}' is missing or empty.")

    cfg = resolve_runtime_config(
        meta,
        cli_duration=cli_duration,
        cli_loops=cli_loops,
        cli_dry_run=cli_dry_run,
    )
    targets: list[StreamTarget] = cfg["targets"]
    dry_run: bool = cfg["dry_run"]
    test_notice: bool = cfg["test_notice"]
    continuous_24x7: bool = cfg["continuous_24x7"]
    duration_seconds: int = cfg["duration_seconds"]
    loops: int | None = cfg["loops"]
    copy_codec: bool = cfg["copy_codec"]
    video_bitrate: str = cfg["video_bitrate"]
    preset: str = cfg["preset"]
    title: str | None = cfg["title"]
    description: str | None = cfg["description"]
    hashtags: list[str] = cfg["hashtags"]

    if not targets and not dry_run:
        raise RuntimeError(
            "No streaming targets configured. Set YT_STREAM_KEY and/or TWITCH_STREAM_KEY in GitHub Secrets."
        )

    probe_info = probe_media(input_path)
    source_width = int(probe_info.get("width") or 0)
    source_height = int(probe_info.get("height") or 0)
    has_audio = bool(probe_info["has_audio"])
    video_duration = float(probe_info.get("duration_seconds") or 0.0)
    resolution = str(probe_info.get("resolution") or "")
    is_vertical = source_height > source_width
    pad_to_16_9 = is_vertical and cfg["aspect"] in {"16:9", "landscape"} and not copy_codec

    if not has_audio:
        print("[stream] Input video has no audio track; injecting silent stereo AAC track.")

    calculated_loops: int | None = None
    if loops is None and video_duration > 0:
        calculated_loops = max(1, math.ceil(duration_seconds / video_duration))

    # Thumbnail: use Telegram custom banner if sent, else extract sharp frame at 15%
    thumb_path_str = meta.get("thumbnail_path")
    thumb_path = Path(thumb_path_str) if thumb_path_str and Path(thumb_path_str).exists() else None
    if thumb_path is None:
        thumb_path = extract_thumbnail(input_path, input_path.parent / "thumbnail.jpg", video_duration)

    video_name = meta.get("video_filename") or input_path.name
    size_mb = input_path.stat().st_size / (1024 * 1024)
    selection_reason = meta.get("selection_reason") or "Local video file"

    channel_labels = [t.label for t in targets] if targets else ["Dry-Run (no RTMP keys set)"]
    mode_label = (
        "Stream Copy (-c copy)"
        if copy_codec
        else f"x264 ({preset}, {video_bitrate})"
    )
    loop_desc = (
        f"{loops}x"
        if loops
        else (f"~{calculated_loops}x ({format_duration(duration_seconds)})" if calculated_loops else format_duration(duration_seconds))
    )

    print(
        f"[stream] Video: {video_name} ({size_mb:.1f} MB, {video_duration:.1f}s, {resolution}) | "
        f"Targets: {', '.join(channel_labels)} | Loop: {loop_desc} | Mode: {mode_label} | Dry-run: {dry_run}"
    )

    notify_started(
        video_name=video_name,
        size_mb=size_mb,
        targets=targets,
        duration_seconds=duration_seconds,
        mode_label=mode_label,
        selection_reason=selection_reason,
        loops=loops,
        calculated_loops=calculated_loops,
        video_duration=video_duration,
        resolution=resolution,
        title=title,
        thumbnail_path=thumb_path,
        test_notice=test_notice,
        dry_run=dry_run,
        continuous_24x7=continuous_24x7,
    )

    stop_requested = False
    active_procs: list[subprocess.Popen[Any]] = []

    def handle_signal(signum: int, _frame: Any) -> None:
        nonlocal stop_requested
        stop_requested = True
        print(f"\n[stream] Received signal {signum}. Stopping FFmpeg gracefully...")
        for p in list(active_procs):
            if p and p.poll() is None:
                p.terminate()

    signal.signal(signal.SIGTERM, handle_signal)
    signal.signal(signal.SIGINT, handle_signal)

    stream_started_at = time.monotonic()

    if dry_run:
        cmd = build_ffmpeg_command(
            input_path=input_path,
            targets=targets,
            duration_seconds=duration_seconds,
            copy_codec=copy_codec,
            video_bitrate=video_bitrate,
            preset=preset,
            has_audio=has_audio,
            loops=loops,
            dry_run=True,
            pad_to_16_9=pad_to_16_9,
            source_width=source_width,
            source_height=source_height,
        )
        print("[stream] Running 3-second FFmpeg dry-run verification...")
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            err_tail = sanitize_text(proc.stderr.strip()[-1000:], targets)
            raise RuntimeError(f"Dry-run FFmpeg verification failed: {err_tail}")
        runtime = int(time.monotonic() - stream_started_at)
        _write_github_step_summary(
            video_name, size_mb, video_duration, resolution, targets,
            duration_seconds, loops, calculated_loops, title, "Dry-run skipped",
        )
        notify_ended(video_name=video_name, runtime_seconds=runtime, targets=targets, test_notice=test_notice, dry_run=True)
        print("[stream] Dry-run verification succeeded!")
        return 0

    # Background YouTube Data API v3 broadcast bind, auto-live transition, metadata, & Telegram verify
    has_youtube = any(t.platform == "youtube" for t in targets)
    yt_meta_status = "Not a YouTube run"
    if has_youtube:
        def _sync_yt() -> None:
            nonlocal yt_meta_status
            for idx, delay in enumerate((15, 25, 35, 45)):
                time.sleep(delay)
                if stop_requested:
                    return
                is_last = idx == 3
                res = apply_youtube_metadata(
                    title=title,
                    description=description,
                    hashtags=hashtags,
                    thumbnail_path=thumb_path,
                    auto_transition=True,
                    notify_telegram=False,
                )
                if res.get("applied"):
                    lc = res.get("life_cycle_status", "unknown")
                    st = res.get("stream_status", "unknown")
                    yt_meta_status = f"Applied ({res.get('watch_url')} · {lc}/{st})"
                    if lc == "live" or is_last:
                        issues = res.get("issues") or []
                        issue_note = f"\n⚠️ <b>YouTube Note:</b> <code>{issues[0].get('reason', issues[0])}</code>" if issues else ""
                        send_telegram_message(
                            "📺 <b>YOUTUBE LIVE VERIFIED</b>\n"
                            f"🔗 <b>Watch Link:</b> {res.get('watch_url')}\n"
                            f"📡 <b>Status:</b> <code>{lc}</code> (Ingest: <code>{st}</code> / {res.get('health_status', 'unknown')})\n"
                            f"🏷️ <b>Title:</b> {res.get('title') or '(Default)'}\n"
                            f"🖼️ <b>Thumbnail Updated:</b> {'Yes' if res.get('thumbnail_uploaded') else 'No'}"
                            f"{issue_note}"
                        )
                        return
                else:
                    yt_meta_status = str(res.get("reason") or "Skipped")
                    if "OAuth secrets not set" in yt_meta_status:
                        return

        threading.Thread(target=_sync_yt, daemon=True).start()

    deadline = stream_started_at + duration_seconds
    next_heartbeat = stream_started_at + HEARTBEAT_INTERVAL_SECONDS
    consecutive_failures = 0

    def _run_fanout_attempt(encoder_cmd: list[str], recent_lines: deque[str]) -> int:
        """Encode once to native FLV stdout and fan out to independent per-target FLV senders."""
        encoder_proc = subprocess.Popen(
            encoder_cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
        )
        active_procs.append(encoder_proc)

        flv_parser = FlvStreamParser()
        header_dispatched = False
        max_sender_drops = 10

        def _spawn_sender(worker: dict[str, Any], is_retry: bool = False) -> None:
            target: StreamTarget = worker["target"]
            scmd = build_flv_sender_command(target)
            action_word = "Reconnecting" if is_retry else "Starting"
            print(f"[stream] {action_word} native FLV sender -> {target.label}: {sanitize_text(' '.join(scmd), targets)}")
            sproc = subprocess.Popen(
                scmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                bufsize=0,
            )
            active_procs.append(sproc)
            worker["proc"] = sproc
            worker["queue"] = queue.Queue(maxsize=256)
            worker["alive"] = True

            def _read_sender_err(proc_ref: subprocess.Popen[Any] = sproc, w_ref: dict[str, Any] = worker) -> None:
                lbl = w_ref["target"].label
                assert proc_ref.stderr is not None
                reader = io.TextIOWrapper(proc_ref.stderr, encoding="utf-8", errors="replace", newline=None)
                for raw in reader:
                    line = sanitize_text(raw.rstrip(), targets)
                    if line:
                        w_ref["errors"].append(line)
                        print(f"[ffmpeg:{lbl}] {line}", flush=True)

            def _write_sender_in(
                proc_ref: subprocess.Popen[Any] = sproc,
                q_ref: queue.Queue[bytes | None] = worker["queue"],
                w_ref: dict[str, Any] = worker,
            ) -> None:
                assert proc_ref.stdin is not None
                try:
                    while True:
                        item = q_ref.get()
                        if item is None:
                            break
                        proc_ref.stdin.write(item)
                        proc_ref.stdin.flush()
                except (BrokenPipeError, OSError):
                    if w_ref["alive"]:
                        w_ref["alive"] = False
                        w_ref["drops"] += 1
                        w_ref["next_retry"] = time.monotonic() + min(60, 10 * w_ref["drops"])
                finally:
                    try:
                        proc_ref.stdin.close()
                    except OSError:
                        pass

            threading.Thread(target=_read_sender_err, daemon=True).start()
            threading.Thread(target=_write_sender_in, daemon=True).start()

        workers: list[dict[str, Any]] = []
        for target in targets:
            w: dict[str, Any] = {
                "target": target,
                "proc": None,
                "queue": queue.Queue(maxsize=256),
                "alive": True,
                "errors": deque(maxlen=15),
                "drops": 0,
                "next_retry": 0.0,
                "notified_drop": False,
            }
            _spawn_sender(w, is_retry=False)
            workers.append(w)

        def _read_encoder_err() -> None:
            nonlocal next_heartbeat
            assert encoder_proc.stderr is not None
            reader = io.TextIOWrapper(encoder_proc.stderr, encoding="utf-8", errors="replace", newline=None)
            for raw in reader:
                line = sanitize_text(raw.rstrip(), targets)
                if line:
                    recent_lines.append(line)
                    print(f"[ffmpeg] {line}", flush=True)
                now_m = time.monotonic()
                if now_m >= next_heartbeat and (deadline - now_m) > 300:
                    next_heartbeat = now_m + HEARTBEAT_INTERVAL_SECONDS
                    notify_heartbeat(
                        video_name=video_name,
                        elapsed_seconds=int(now_m - stream_started_at),
                        remaining_seconds=int(deadline - now_m),
                    )

        enc_err_thread = threading.Thread(target=_read_encoder_err, daemon=True)
        enc_err_thread.start()

        assert encoder_proc.stdout is not None
        while not stop_requested:
            chunk = encoder_proc.stdout.read(65536)
            if not chunk:
                break

            parsed_tags = flv_parser.feed(chunk)
            batch_chunks: list[bytes] = []
            if not header_dispatched and flv_parser.flv_header:
                batch_chunks.append(flv_parser.flv_header)
                header_dispatched = True
            for t_bytes, _is_kf in parsed_tags:
                batch_chunks.append(t_bytes)
            live_payload = b"".join(batch_chunks)

            now_m = time.monotonic()
            kf_idx = next((idx for idx, (_tb, is_kf) in enumerate(parsed_tags) if is_kf), None)

            alive_count = 0
            retrying_count = 0
            for w in workers:
                if not w["alive"]:
                    can_retry = (
                        w["drops"] <= max_sender_drops
                        and flv_parser.has_sequence_headers
                        and (deadline - now_m) > 30
                    )
                    if can_retry:
                        retrying_count += 1
                        if now_m >= w["next_retry"] and kf_idx is not None:
                            try:
                                if w["proc"] and w["proc"].poll() is None:
                                    w["proc"].terminate()
                            except OSError:
                                pass
                            _spawn_sender(w, is_retry=True)
                            resume_payload = flv_parser.init_bytes + b"".join(
                                tb for tb, _ in parsed_tags[kf_idx:]
                            )
                            try:
                                w["queue"].put(resume_payload, timeout=5)
                                w["notified_drop"] = False
                                alive_count += 1
                                retrying_count -= 1
                            except queue.Full:
                                w["alive"] = False
                                w["drops"] += 1
                                w["next_retry"] = now_m + min(60, 10 * w["drops"])
                    continue

                if w["proc"].poll() is not None:
                    w["alive"] = False
                    w["drops"] += 1
                    w["next_retry"] = now_m + min(60, 10 * w["drops"])
                    if w["drops"] <= max_sender_drops:
                        retrying_count += 1
                    if not w["notified_drop"] and not stop_requested:
                        w["notified_drop"] = True
                        err_msg = " | ".join(list(w["errors"])[-3:]) or f"exit code {w['proc'].returncode}"
                        print(f"[stream] WARNING: '{w['target'].label}' stopped early (drop #{w['drops']}): {err_msg}")
                        if w["drops"] in {1, 3, 6}:
                            notify_warning(f"Target '{w['target'].label}' disconnected (auto-reconnecting): {err_msg}")
                    continue

                if live_payload:
                    try:
                        w["queue"].put(live_payload, timeout=5)
                        alive_count += 1
                    except queue.Full:
                        w["alive"] = False
                        w["drops"] += 1
                        w["next_retry"] = now_m + min(60, 10 * w["drops"])
                        if w["drops"] <= max_sender_drops:
                            retrying_count += 1
                        err_msg = " | ".join(list(w["errors"])[-3:]) or "RTMP buffer stalled"
                        print(f"[stream] WARNING: '{w['target'].label}' stalled; closing stalled sender.")
                        if not w["notified_drop"] and not stop_requested:
                            w["notified_drop"] = True
                            notify_warning(f"Target '{w['target'].label}' stalled (auto-reconnecting): {err_msg}")
                        w["proc"].terminate()
                else:
                    alive_count += 1

            if alive_count == 0 and retrying_count == 0:
                print("[stream] All RTMP senders stopped; terminating encoder to reconnect...")
                encoder_proc.terminate()
                break

        for w in workers:
            try:
                w["queue"].put_nowait(None)
            except queue.Full:
                pass

        enc_rc = encoder_proc.wait()
        enc_err_thread.join(timeout=5)

        sender_rcs: list[int] = []
        for w in workers:
            if w["proc"] is not None:
                rc = w["proc"].wait()
                sender_rcs.append(rc)
                if rc != 0:
                    err_tail = " | ".join(list(w["errors"])[-3:])
                    if err_tail:
                        recent_lines.append(f"{w['target'].label}: {err_tail}")

        active_procs.clear()
        if sender_rcs and all(rc != 0 for rc in sender_rcs):
            return sender_rcs[0] or 1
        return enc_rc

    while not stop_requested:
        remaining = int(deadline - time.monotonic())
        if remaining <= 10:
            print("[stream] Target stream duration reached. Stopping cleanly.")
            break

        use_fanout = len(targets) >= 2
        cmd = build_ffmpeg_command(
            input_path=input_path,
            targets=targets,
            duration_seconds=remaining,
            copy_codec=copy_codec,
            video_bitrate=video_bitrate,
            preset=preset,
            has_audio=has_audio,
            loops=loops,
            dry_run=False,
            pipe_stdout=use_fanout,
            pad_to_16_9=pad_to_16_9,
            source_width=source_width,
            source_height=source_height,
        )

        sanitized_cmd = sanitize_text(" ".join(cmd), targets)
        print(f"[stream] Launching FFmpeg ({format_duration(remaining)} cap): {sanitized_cmd}")

        attempt_started = time.monotonic()
        recent_lines: deque[str] = deque(maxlen=25)

        if use_fanout:
            return_code = _run_fanout_attempt(cmd, recent_lines)
        else:
            single_proc = subprocess.Popen(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
            )
            active_procs.append(single_proc)

            assert single_proc.stderr is not None
            for raw_line in single_proc.stderr:
                clean_line = sanitize_text(raw_line.rstrip(), targets)
                if clean_line:
                    recent_lines.append(clean_line)
                    print(f"[ffmpeg] {clean_line}", flush=True)
                now_m = time.monotonic()
                if now_m >= next_heartbeat and (deadline - now_m) > 300:
                    next_heartbeat = now_m + HEARTBEAT_INTERVAL_SECONDS
                    notify_heartbeat(
                        video_name=video_name,
                        elapsed_seconds=int(now_m - stream_started_at),
                        remaining_seconds=int(deadline - now_m),
                    )

            return_code = single_proc.wait()
            active_procs.clear()

        attempt_elapsed = time.monotonic() - attempt_started
        remaining_after = deadline - time.monotonic()

        if stop_requested:
            break

        if return_code == 0 and (loops is not None or remaining_after <= 20):
            print("[stream] FFmpeg finished scheduled stream cleanly.")
            break

        if attempt_elapsed >= 60:
            consecutive_failures = 0
        else:
            consecutive_failures += 1

        tail_summary = " | ".join(list(recent_lines)[-5:]) or f"exit code {return_code}"
        print(
            f"[stream] FFmpeg exited early (code={return_code}, lived={attempt_elapsed:.1f}s, "
            f"failures={consecutive_failures}/{MAX_CONSECUTIVE_FAILURES}): {tail_summary}"
        )

        if consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
            raise RuntimeError(
                f"FFmpeg failed {MAX_CONSECUTIVE_FAILURES} consecutive times. Last output: {tail_summary}"
            )

        if remaining_after <= 15:
            break

        backoff = min(60, 5 * (2 ** min(consecutive_failures, 3)))
        sleep_secs = min(backoff, max(1, int(remaining_after - 5)))

        if consecutive_failures == 3:
            notify_warning(
                f"FFmpeg reconnecting after drop (attempt {consecutive_failures}). "
                f"Details: {tail_summary}"
            )

        print(f"[stream] Reconnecting in {sleep_secs}s...")
        time.sleep(sleep_secs)

    total_runtime = int(time.monotonic() - stream_started_at)
    _write_github_step_summary(
        video_name, size_mb, video_duration, resolution, targets,
        duration_seconds, loops, calculated_loops, title, yt_meta_status,
    )
    notify_ended(
        video_name=video_name,
        runtime_seconds=total_runtime,
        targets=targets,
        test_notice=test_notice,
        dry_run=False,
        continuous_24x7=continuous_24x7,
    )
    print(f"[stream] Stream finished. Total runtime: {format_duration(total_runtime)}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Run FFmpeg looped multistream.")
    parser.add_argument("--input", default="input_video.mp4", help="Input MP4 file path")
    parser.add_argument("--meta", default="stream_meta.json", help="Metadata JSON path")
    parser.add_argument("--duration", default=None, help="Override stream duration (e.g. 14400 or 04:00)")
    parser.add_argument("--loops", default=None, help="Number of times to loop video (e.g. 2)")
    parser.add_argument("--dry-run", action="store_true", help="Verify FFmpeg without streaming live")
    args = parser.parse_args()

    try:
        return run_stream(
            input_path=Path(args.input),
            meta_path=Path(args.meta),
            cli_duration=args.duration,
            cli_loops=args.loops,
            cli_dry_run=args.dry_run,
        )
    except Exception as exc:
        err_msg = str(exc)
        print(f"[stream] ERROR: {err_msg}", file=sys.stderr)
        notify_error(err_msg)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
