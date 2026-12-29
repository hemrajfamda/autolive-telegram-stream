"""Shared configuration, Telegram command parsing, and RTMP target utilities."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

IST = timezone(timedelta(hours=5, minutes=30))

DEFAULT_YT_RTMP_URL = "rtmp://a.rtmp.youtube.com/live2"
DEFAULT_TWITCH_RTMP_URL = "rtmp://live.twitch.tv/app"

DEFAULT_DURATION_SECONDS = 14400  # 4 hours
MIN_DURATION_SECONDS = 60         # 1 minute
MAX_DURATION_SECONDS = 19800      # 5.5 hours (safely under GitHub Actions 6h limit)

VALID_X264_PRESETS = {
    "ultrafast",
    "superfast",
    "veryfast",
    "faster",
    "fast",
    "medium",
}

BOT_STATUS_PREFIXES = ("📥", "🔴", "✅", "❌", "⏸️", "🧪")


@dataclass(frozen=True)
class StreamTarget:
    """Represents a single RTMP destination (YouTube, Twitch, or custom)."""

    platform: str  # "youtube" | "twitch" | "multistream"
    label: str
    url: str
    secret_token: str
    masked_url: str


def now_ist() -> datetime:
    """Return current datetime in Asia/Kolkata (IST)."""
    return datetime.now(IST)


def format_ist(dt: datetime | None = None) -> str:
    """Format a datetime as a readable IST string."""
    target = dt.astimezone(IST) if dt else now_ist()
    return target.strftime("%d %b %Y, %I:%M:%S %p IST")


def format_duration(seconds: int) -> str:
    """Format seconds into a human-readable string like '4h 0m 0s'."""
    seconds = max(0, int(seconds))
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    parts: list[str] = []
    if hours:
        parts.append(f"{hours}h")
    if minutes or hours:
        parts.append(f"{minutes}m")
    parts.append(f"{secs}s")
    return " ".join(parts)


def parse_bool(value: Any, default: bool = False) -> bool:
    """Parse common boolean strings cleanly."""
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    norm = str(value).strip().lower()
    if norm in {"1", "true", "yes", "on", "y"}:
        return True
    if norm in {"0", "false", "no", "off", "n"}:
        return False
    return default


def parse_duration(
    raw: str | int | float | None,
    default: int = DEFAULT_DURATION_SECONDS,
    clamp: bool = True,
) -> int:
    """Parse duration from seconds ('14400') or shorthand ('4h', '3.5h', '90m', '4h30m')."""
    if raw is None or str(raw).strip() == "":
        seconds = default
    elif isinstance(raw, (int, float)):
        seconds = int(raw)
    else:
        text = str(raw).strip().lower()
        if text.isdigit():
            seconds = int(text)
        else:
            matches = re.findall(r"(\d+(?:\.\d+)?)\s*([hms])", text)
            if not matches:
                raise ValueError(
                    f"Invalid duration '{raw}'. Use seconds (e.g. 14400) or '4h', '90m', '4h30m'."
                )
            total = 0.0
            for num_str, unit in matches:
                num = float(num_str)
                if unit == "h":
                    total += num * 3600
                elif unit == "m":
                    total += num * 60
                else:
                    total += num
            seconds = int(round(total))

    if clamp:
        seconds = max(MIN_DURATION_SECONDS, min(MAX_DURATION_SECONDS, seconds))
    return seconds


def parse_chat_id(raw: str) -> int | str:
    """Convert numeric Telegram chat IDs to int; keep @usernames as strings."""
    cleaned = str(raw).strip()
    if not cleaned:
        raise ValueError("Telegram chat ID cannot be empty.")
    if re.fullmatch(r"-?\d+", cleaned):
        return int(cleaned)
    return cleaned


def mask_token(token: str) -> str:
    """Mask a stream key or secret token while keeping last 4 chars for identification."""
    if not token:
        return "****"
    if len(token) <= 4:
        return "****"
    return f"****{token[-4:]}"


def _build_masked_url(url: str, secret_token: str) -> str:
    if secret_token and secret_token in url:
        return url.replace(secret_token, mask_token(secret_token))
    if "/" in url:
        base, tail = url.rsplit("/", 1)
        return f"{base}/{mask_token(tail)}"
    return mask_token(url)


def _split_entries(raw: str | None) -> list[str]:
    if not raw:
        return []
    entries: list[str] = []
    for chunk in re.split(r"[,;\n]+", raw):
        item = chunk.strip()
        if item:
            entries.append(item)
    return entries


def parse_stream_targets(
    yt_stream_key: str | None = None,
    twitch_stream_key: str | None = None,
    multistream_rtmp_url: str | None = None,
    channel_filter: str | None = None,
    yt_rtmp_base: str | None = None,
    twitch_rtmp_base: str | None = None,
) -> list[StreamTarget]:
    """Parse single or multi-channel stream keys into StreamTarget objects.

    Supports:
    - Single key: "xxxx-xxxx-xxxx"
    - Multiple labeled keys: "MainYT=xxxx,GamingYT=yyyy"
    - Multiple unlabeled keys: "xxxx,yyyy"
    - Optional channel_filter (e.g. "youtube", "twitch", "MainYT,MainTwitch")
    """
    yt_base = (yt_rtmp_base or os.getenv("YT_RTMP_URL") or DEFAULT_YT_RTMP_URL).strip().rstrip("/")
    twitch_base = (
        (twitch_rtmp_base or os.getenv("TWITCH_RTMP_URL") or DEFAULT_TWITCH_RTMP_URL)
        .strip()
        .rstrip("/")
    )

    targets: list[StreamTarget] = []

    def add_platform_entries(raw_val: str | None, platform: str, default_label: str, base_url: str) -> None:
        entries = _split_entries(raw_val)
        unnamed_idx = 0
        for entry in entries:
            if "=" in entry and not entry.lower().startswith(("rtmp://", "rtmps://")):
                label_part, key_part = entry.split("=", 1)
                label = label_part.strip() or default_label
                key = key_part.strip()
            else:
                unnamed_idx += 1
                label = default_label if len(entries) == 1 else f"{default_label}-{unnamed_idx}"
                key = entry

            if not key:
                continue

            if key.lower().startswith(("rtmp://", "rtmps://")):
                full_url = key
                secret_token = key.rsplit("/", 1)[-1]
            else:
                full_url = f"{base_url}/{key}"
                secret_token = key

            targets.append(
                StreamTarget(
                    platform=platform,
                    label=label,
                    url=full_url,
                    secret_token=secret_token,
                    masked_url=_build_masked_url(full_url, secret_token),
                )
            )

    add_platform_entries(yt_stream_key, "youtube", "YouTube", yt_base)
    add_platform_entries(twitch_stream_key, "twitch", "Twitch", twitch_base)

    # Custom / Multistream RTMP URLs
    ms_entries = _split_entries(multistream_rtmp_url)
    ms_unnamed = 0
    for entry in ms_entries:
        if "=" in entry:
            maybe_label, maybe_url = entry.split("=", 1)
            if "://" not in maybe_label and maybe_url.strip().lower().startswith(("rtmp://", "rtmps://")):
                label = maybe_label.strip() or "Multistream"
                full_url = maybe_url.strip()
            else:
                ms_unnamed += 1
                label = "Multistream" if len(ms_entries) == 1 else f"Multistream-{ms_unnamed}"
                full_url = entry
        else:
            ms_unnamed += 1
            label = "Multistream" if len(ms_entries) == 1 else f"Multistream-{ms_unnamed}"
            full_url = entry

        if not full_url.lower().startswith(("rtmp://", "rtmps://")):
            raise ValueError(
                f"Invalid MULTISTREAM_RTMP_URL entry '{label}': must start with rtmp:// or rtmps://"
            )

        secret_token = full_url.rsplit("/", 1)[-1]
        targets.append(
            StreamTarget(
                platform="multistream",
                label=label,
                url=full_url,
                secret_token=secret_token,
                masked_url=_build_masked_url(full_url, secret_token),
            )
        )

    if channel_filter and channel_filter.strip().lower() not in {"", "all", "*"}:
        wanted = {token.strip().lower() for token in channel_filter.split(",") if token.strip()}
        filtered = [
            t
            for t in targets
            if t.platform.lower() in wanted or t.label.lower() in wanted
        ]
        if not filtered:
            available = ", ".join(f"{t.label} ({t.platform})" for t in targets) or "none"
            raise ValueError(
                f"Telegram channel filter '{channel_filter}' matched no configured targets. "
                f"Available targets: {available}"
            )
        return filtered

    return targets


def sanitize_text(text: str, targets: list[StreamTarget]) -> str:
    """Remove any full RTMP URLs or stream keys from logs and error alerts."""
    sanitized = text
    for target in targets:
        if target.url:
            sanitized = sanitized.replace(target.url, target.masked_url)
        if target.secret_token and len(target.secret_token) > 3:
            sanitized = sanitized.replace(target.secret_token, mask_token(target.secret_token))
    return sanitized


def parse_telegram_commands(messages_oldest_first: list[dict[str, Any]]) -> dict[str, Any]:
    """Resolve active video selection and stream settings from Telegram chat history.

    Each item in `messages_oldest_first` should have:
      - id: int
      - text: str
      - is_video: bool
      - filename: str
      - size: int
      - reply_to_msg_id: int | None
      - is_bot: bool
    """
    videos: list[dict[str, Any]] = []
    videos_by_id: dict[int, dict[str, Any]] = {}
    selected_msg_id: int | None = None
    selection_reason = "Latest video in group"

    settings: dict[str, Any] = {
        "paused": False,
        "duration_seconds": None,
        "channels": None,
        "copy_codec": None,
        "video_bitrate": None,
        "preset": None,
    }

    for msg in messages_oldest_first:
        msg_id = int(msg["id"])
        text = (msg.get("text") or "").strip()
        is_bot = bool(msg.get("is_bot", False))

        # Ignore bot status notifications so they never interfere with commands
        if is_bot or text.startswith(BOT_STATUS_PREFIXES):
            continue

        if msg.get("is_video"):
            videos.append(msg)
            videos_by_id[msg_id] = msg
            selected_msg_id = msg_id
            selection_reason = "Latest uploaded video in group"
            continue

        if not text.startswith("/"):
            continue

        # Normalize "/cmd@MyBot ..." -> "/cmd ..."
        parts = text.split(None, 1)
        cmd = parts[0].split("@", 1)[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""
        reply_id = msg.get("reply_to_msg_id")

        if cmd in {"/live", "/use", "/select"}:
            if reply_id and int(reply_id) in videos_by_id:
                selected_msg_id = int(reply_id)
                selection_reason = f"Selected via reply ({cmd})"
            elif arg:
                matched = _match_video_arg(videos, arg)
                if matched:
                    selected_msg_id = int(matched["id"])
                    selection_reason = f"Selected via '{cmd} {arg}'"

        elif cmd == "/video" and arg:
            matched = _match_video_arg(videos, arg)
            if matched:
                selected_msg_id = int(matched["id"])
                selection_reason = f"Selected via '/video {arg}'"

        elif cmd == "/pause":
            settings["paused"] = True

        elif cmd == "/resume":
            settings["paused"] = False

        elif cmd == "/set" and arg:
            _apply_set_pairs(arg, settings)

    # Fallback if selected video was deleted or nothing was selected
    selected_video = videos_by_id.get(selected_msg_id) if selected_msg_id else None
    if selected_video is None and videos:
        selected_video = videos[-1]
        selection_reason = "Latest available video in group"

    return {
        "selected_video": selected_video,
        "selection_reason": selection_reason,
        "total_videos_found": len(videos),
        "settings": settings,
    }


def _match_video_arg(videos: list[dict[str, Any]], arg: str) -> dict[str, Any] | None:
    if not videos:
        return None
    cleaned = arg.strip()
    lowered = cleaned.lower()

    if lowered == "latest":
        return videos[-1]

    # Support #1 (latest), #2 (2nd latest), etc.
    idx_match = re.fullmatch(r"#?(\d+)", lowered)
    if idx_match:
        index_from_end = int(idx_match.group(1))
        if 1 <= index_from_end <= len(videos):
            return videos[-index_from_end]
        return None

    # Substring match on filename (newest match wins)
    for video in reversed(videos):
        fname = (video.get("filename") or "").lower()
        if lowered in fname:
            return video

    return None


def _apply_set_pairs(arg: str, settings: dict[str, Any]) -> None:
    # Support space or newline separated key=value tokens
    for token in re.split(r"[\s,]+", arg.strip()):
        if "=" not in token:
            continue
        key, val = token.split("=", 1)
        k = key.strip().lower()
        v = val.strip()

        if k in {"duration", "duration_seconds"}:
            try:
                settings["duration_seconds"] = parse_duration(v)
            except ValueError:
                pass
        elif k in {"channels", "channel", "platform", "platforms"}:
            settings["channels"] = v
        elif k in {"copy", "copy_codec"}:
            settings["copy_codec"] = parse_bool(v)
        elif k in {"bitrate", "video_bitrate"}:
            if re.fullmatch(r"\d+[kKmM]", v):
                settings["video_bitrate"] = v.lower()
        elif k == "preset":
            if v.lower() in VALID_X264_PRESETS:
                settings["preset"] = v.lower()
        elif k in {"pause", "paused"}:
            settings["paused"] = parse_bool(v)
