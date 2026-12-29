"""FFmpeg looping & multi-channel RTMP streaming engine for AutoLive."""

from __future__ import annotations

import argparse
import json
import os
import re
import signal
import subprocess
import sys
import time
from collections import deque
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
    parse_bool,
    parse_duration,
    parse_stream_targets,
    sanitize_text,
)
from scripts.notify import (  # noqa: E402
    notify_ended,
    notify_error,
    notify_paused,
    notify_started,
    notify_warning,
)

load_dotenv()

DEFAULT_VIDEO_BITRATE = "2500k"
DEFAULT_PRESET = "veryfast"
MAX_CONSECUTIVE_FAILURES = 8


def _double_bitrate(bitrate: str) -> str:
    """Compute 2x bufsize from bitrate string like '2500k' -> '5000k'."""
    match = re.fullmatch(r"(\d+)([kKmM])", bitrate.strip())
    if not match:
        return "5000k"
    return f"{int(match.group(1)) * 2}{match.group(2).lower()}"


def probe_media(input_path: Path) -> dict[str, Any]:
    """Inspect input MP4 streams using ffprobe."""
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "stream=codec_type,codec_name,width,height",
        "-of",
        "json",
        str(input_path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"ffprobe failed for '{input_path.name}': {proc.stderr.strip()}")

    data = json.loads(proc.stdout or "{}")
    streams = data.get("streams", [])
    has_video = any(s.get("codec_type") == "video" for s in streams)
    has_audio = any(s.get("codec_type") == "audio" for s in streams)

    if not has_video:
        raise RuntimeError(f"Input file '{input_path.name}' does not contain a video stream.")

    return {
        "has_video": has_video,
        "has_audio": has_audio,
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
) -> list[str]:
    """Construct the FFmpeg command for single or multi-channel RTMP streaming."""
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

    # Stream mapping
    cmd.extend(["-map", "0:v:0"])
    if need_silent_audio:
        cmd.extend(["-map", "1:a:0", "-shortest"])
    elif has_audio:
        cmd.extend(["-map", "0:a:0"])

    # Codec settings
    if copy_codec:
        cmd.extend(["-c:v", "copy", "-c:a", "copy"])
    else:
        bufsize = _double_bitrate(video_bitrate)
        cmd.extend(
            [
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

    if not targets:
        raise ValueError("No RTMP stream targets configured.")

    if len(targets) == 1:
        cmd.extend(["-f", "flv", targets[0].url])
    else:
        if not copy_codec:
            cmd.extend(["-flags", "+global_header"])
        tee_slaves = "|".join(f"[f=flv:onfail=ignore]{t.url}" for t in targets)
        cmd.extend(["-f", "tee", tee_slaves])

    return cmd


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

    # Priority for loop count: CLI/workflow_dispatch > Telegram /set loops=N > Env > None (infinite)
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

    # Priority for duration cap: CLI/workflow_dispatch > Telegram /set > Secret/Env > Default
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
        # When finite loops (e.g. 2x) are requested without explicit duration, allow up to 5.5h safety cap
        duration_seconds = MAX_DURATION_SECONDS
    else:
        duration_seconds = DEFAULT_DURATION_SECONDS

    dry_run = cli_dry_run or parse_bool(os.getenv("DRY_RUN"), default=False)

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

    channel_filter = tg_settings.get("channels") or os.getenv("STREAM_CHANNELS")

    targets = parse_stream_targets(
        yt_stream_key=os.getenv("YT_STREAM_KEY"),
        twitch_stream_key=os.getenv("TWITCH_STREAM_KEY"),
        multistream_rtmp_url=os.getenv("MULTISTREAM_RTMP_URL"),
        channel_filter=channel_filter,
        yt_watch_override=tg_settings.get("yt_link"),
        twitch_watch_override=tg_settings.get("twitch_link"),
    )

    return {
        "duration_seconds": duration_seconds,
        "loops": loops,
        "dry_run": dry_run,
        "copy_codec": copy_codec,
        "video_bitrate": video_bitrate,
        "preset": preset,
        "channel_filter": channel_filter,
        "targets": targets,
    }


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
    duration_seconds: int = cfg["duration_seconds"]
    loops: int | None = cfg["loops"]
    copy_codec: bool = cfg["copy_codec"]
    video_bitrate: str = cfg["video_bitrate"]
    preset: str = cfg["preset"]

    if not targets and not dry_run:
        raise RuntimeError(
            "No streaming targets configured. Set YT_STREAM_KEY and/or TWITCH_STREAM_KEY in GitHub Secrets."
        )

    probe_info = probe_media(input_path)
    has_audio = bool(probe_info["has_audio"])
    if not has_audio:
        print("[stream] Input video has no audio track; injecting silent stereo AAC track.")

    video_name = meta.get("video_filename") or input_path.name
    size_mb = input_path.stat().st_size / (1024 * 1024)
    selection_reason = meta.get("selection_reason") or "Local video file"

    channel_labels = [t.label for t in targets] if targets else ["Dry-Run (no RTMP keys set)"]
    mode_label = (
        "Stream Copy (-c copy)"
        if copy_codec
        else f"x264 ({preset}, {video_bitrate})"
    )
    loop_desc = f"{loops}x" if loops else f"continuous ({format_duration(duration_seconds)})"

    print(
        f"[stream] Video: {video_name} ({size_mb:.1f} MB) | "
        f"Targets: {', '.join(channel_labels)} | "
        f"Loop: {loop_desc} | Mode: {mode_label} | Dry-run: {dry_run}"
    )

    notify_started(
        video_name=video_name,
        size_mb=size_mb,
        targets=targets,
        duration_seconds=duration_seconds,
        mode_label=mode_label,
        selection_reason=selection_reason,
        loops=loops,
        dry_run=dry_run,
    )

    stop_requested = False
    active_proc: subprocess.Popen[str] | None = None

    def handle_signal(signum: int, _frame: Any) -> None:
        nonlocal stop_requested
        stop_requested = True
        print(f"\n[stream] Received signal {signum}. Stopping FFmpeg gracefully...")
        if active_proc and active_proc.poll() is None:
            active_proc.terminate()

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
        )
        print("[stream] Running 3-second FFmpeg dry-run verification...")
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            err_tail = sanitize_text(proc.stderr.strip()[-1000:], targets)
            raise RuntimeError(f"Dry-run FFmpeg verification failed: {err_tail}")
        runtime = int(time.monotonic() - stream_started_at)
        notify_ended(video_name=video_name, runtime_seconds=runtime, targets=targets, dry_run=True)
        print("[stream] Dry-run verification succeeded!")
        return 0

    deadline = stream_started_at + duration_seconds
    consecutive_failures = 0

    while not stop_requested:
        remaining = int(deadline - time.monotonic())
        if remaining <= 10:
            print("[stream] Target stream duration reached. Stopping cleanly.")
            break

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
        )

        # Print sanitized command (never log raw stream keys)
        sanitized_cmd = sanitize_text(" ".join(cmd), targets)
        print(f"[stream] Launching FFmpeg ({format_duration(remaining)} cap): {sanitized_cmd}")

        attempt_started = time.monotonic()
        recent_lines: deque[str] = deque(maxlen=25)

        active_proc = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )

        assert active_proc.stderr is not None
        for raw_line in active_proc.stderr:
            clean_line = sanitize_text(raw_line.rstrip(), targets)
            if clean_line:
                recent_lines.append(clean_line)
                print(f"[ffmpeg] {clean_line}", flush=True)

        return_code = active_proc.wait()
        active_proc = None
        attempt_elapsed = time.monotonic() - attempt_started
        remaining_after = deadline - time.monotonic()

        if stop_requested:
            break

        if return_code == 0 and (loops is not None or remaining_after <= 20):
            print("[stream] FFmpeg finished scheduled stream cleanly.")
            break

        # FFmpeg stopped unexpectedly or before target duration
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
    notify_ended(video_name=video_name, runtime_seconds=total_runtime, targets=targets, dry_run=False)
    print(f"[stream] Stream finished. Total runtime: {format_duration(total_runtime)}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Run FFmpeg looped multistream.")
    parser.add_argument("--input", default="input_video.mp4", help="Input MP4 file path")
    parser.add_argument("--meta", default="stream_meta.json", help="Metadata JSON path")
    parser.add_argument("--duration", default=None, help="Override stream duration (e.g. 14400 or 4h)")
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
