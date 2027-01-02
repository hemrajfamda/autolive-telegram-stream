"""Shared configuration, Telegram caption/command parsing, and RTMP target utilities."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

IST = timezone(timedelta(hours=5, minutes=30))

DEFAULT_YT_RTMP_URL = "rtmp://a.rtmp.youtube.com/live2"
DEFAULT_TWITCH_RTMP_URL = "rtmp://live.twitch.tv/app"

DEFAULT_DURATION_SECONDS = 18000  # 5 hours default per stream cycle (24/7 auto-relay)
MIN_DURATION_SECONDS = 60         # 1 minute
MAX_DURATION_SECONDS = 18000      # 5 hours hard safety cap (1h buffer inside GitHub's 6h limit)

VALID_X264_PRESETS = {
    "ultrafast",
    "superfast",
    "veryfast",
    "faster",
    "fast",
    "medium",
}

BOT_STATUS_PREFIXES = ("📥", "⏳", "🔴", "✅", "❌", "⏸️", "🧪", "⚠️", "💓", "📋", "🔁", "🚀", "⏰", "📺")

TELEGRAM_COMMANDS_HELP = (
    "📋 <b>AutoLive Telegram Commands</b>\n"
    "• <b>Upload Video</b> (or paste Google Drive link) → auto-starts 5h live stream\n"
    "• <b>Send Photo/Banner</b> (or reply <code>/thumb</code> to photo) → sets custom thumbnail\n"
    "• <b>Caption format:</b>\n"
    "  <code>Title: My Live Stream</code>\n"
    "  <code>Description: Smooth music stream</code>\n"
    "  <code>#lofi #bhakti repeat=2 duration=05:00</code>\n"
    "• Reply <code>/live</code> or <code>/select</code> to an older video → switches active video\n"
    "• <code>/video #2</code> or <code>/video &lt;name&gt;</code> or <code>/video latest</code>\n"
    "• <code>/24x7 on</code> / <code>/24x7 off</code> → enable/disable 24/7 auto-relay every 5 hours\n"
    "• <code>/restart</code> → restart live immediately with active video\n"
    "• <code>/set duration=05:00</code> (or <code>5h</code>, <code>4h</code>, <code>90m</code>)\n"
    "• <code>/set repeat=2</code> (or <code>repeat=infinite</code>)\n"
    "• <code>/set channels=youtube</code> / <code>twitch</code> / <code>all</code>\n"
    "• <code>/set title=My Title</code> | <code>/set tags=#live,#yt</code>\n"
    "• <code>/set bitrate=3000k</code> | <code>/set copy=true</code>\n"
    "• <code>/thumb auto</code> → reset to auto video frame thumbnail\n"
    "• <code>/pause</code> (or <code>/stop</code>) / <code>/resume</code> (or <code>/start</code>) → stop or resume 24/7 stream"
)


@dataclass(frozen=True)
class StreamTarget:
    """Represents a single RTMP destination with an optional public live watch URL."""

    platform: str  # "youtube" | "twitch" | "multistream"
    label: str
    url: str
    secret_token: str
    masked_url: str
    watch_url: str | None = None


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
    """Parse duration from seconds ('14400'), 'HH:MM' ('04:00'), or shorthand ('4h', '90m')."""
    if raw is None or str(raw).strip() == "":
        seconds = default
    elif isinstance(raw, (int, float)):
        seconds = int(raw)
    else:
        text = str(raw).strip().lower()
        hhmm = re.fullmatch(r"(\d+):(\d{1,2})", text)
        if text.isdigit():
            seconds = int(text)
        elif hhmm:
            seconds = int(hhmm.group(1)) * 3600 + int(hhmm.group(2)) * 60
        else:
            matches = re.findall(r"(\d+(?:\.\d+)?)\s*([hms])", text)
            if not matches:
                raise ValueError(
                    f"Invalid duration '{raw}'. Use seconds (14400), HH:MM (04:00), or '4h'/'90m'."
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


def get_telegram_bot_token() -> str:
    """Return configured Telegram bot token (supports TG_BOT_TOKEN or TELEGRAM_BOT_TOKEN)."""
    return (os.getenv("TG_BOT_TOKEN") or os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()


def get_telegram_chat_id() -> str:
    """Return configured Telegram chat ID (supports TG_CHAT_ID or TELEGRAM_CHAT_ID)."""
    return (
        os.getenv("TG_CHAT_ID")
        or os.getenv("TELEGRAM_CHAT_ID")
        or os.getenv("TG_SOURCE_CHAT_ID")
        or os.getenv("TG_NOTIFY_CHAT_ID")
        or ""
    ).strip()


def get_telegram_api_credentials() -> tuple[str, str]:
    """Return (api_id, api_hash) supporting both TG_API_* and API_* secret names."""
    api_id = (os.getenv("TG_API_ID") or os.getenv("API_ID") or "").strip()
    api_hash = (os.getenv("TG_API_HASH") or os.getenv("API_HASH") or "").strip()
    return api_id, api_hash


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


def _derive_youtube_watch_url(label: str) -> str | None:
    """Derive https://www.youtube.com/@handle/live from label if handle/ID/URL given."""
    cleaned = label.strip()
    if "|" in cleaned:
        cleaned = cleaned.split("|", 1)[1].strip()
    if cleaned.startswith(("http://", "https://")):
        base = cleaned.rstrip("/")
        return base if base.endswith("/live") else f"{base}/live"
    if cleaned.startswith("@") and len(cleaned) > 1:
        return f"https://www.youtube.com/{cleaned}/live"
    if re.fullmatch(r"UC[A-Za-z0-9_-]{18,30}", cleaned):
        return f"https://www.youtube.com/channel/{cleaned}/live"
    return None


def _derive_twitch_watch_url(label: str, is_explicit_label: bool) -> str | None:
    """Derive https://www.twitch.tv/<username> when username label is provided."""
    if not is_explicit_label:
        return None
    cleaned = label.strip()
    if "|" in cleaned:
        cleaned = cleaned.split("|", 1)[1].strip()
    if cleaned.startswith(("http://", "https://")):
        return cleaned.rstrip("/")
    cleaned = cleaned.lstrip("@")
    if re.fullmatch(r"[A-Za-z0-9_]{3,30}", cleaned):
        return f"https://www.twitch.tv/{cleaned.lower()}"
    return None


def parse_stream_targets(
    yt_stream_key: str | None = None,
    twitch_stream_key: str | None = None,
    multistream_rtmp_url: str | None = None,
    channel_filter: str | None = None,
    yt_watch_override: str | None = None,
    twitch_watch_override: str | None = None,
    yt_rtmp_base: str | None = None,
    twitch_rtmp_base: str | None = None,
) -> list[StreamTarget]:
    """Parse single or multi-channel stream keys into StreamTarget objects."""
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
            is_explicit = False
            if "=" in entry and not entry.lower().startswith(("rtmp://", "rtmps://")):
                label_part, key_part = entry.split("=", 1)
                raw_label = label_part.strip()
                label = raw_label.split("|", 1)[0].strip() if "|" in raw_label else (raw_label or default_label)
                key = key_part.strip()
                is_explicit = bool(raw_label)
            else:
                unnamed_idx += 1
                raw_label = ""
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

            watch_url: str | None = None
            if platform == "youtube":
                watch_url = _derive_youtube_watch_url(raw_label) if is_explicit else None
                if not watch_url and yt_watch_override:
                    watch_url = yt_watch_override.strip()
            elif platform == "twitch":
                watch_url = _derive_twitch_watch_url(raw_label, is_explicit)
                if not watch_url and twitch_watch_override:
                    watch_url = twitch_watch_override.strip()

            targets.append(
                StreamTarget(
                    platform=platform,
                    label=label,
                    url=full_url,
                    secret_token=secret_token,
                    masked_url=_build_masked_url(full_url, secret_token),
                    watch_url=watch_url,
                )
            )

    add_platform_entries(yt_stream_key, "youtube", "YouTube", yt_base)
    add_platform_entries(twitch_stream_key, "twitch", "Twitch", twitch_base)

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
                watch_url=None,
            )
        )

    if channel_filter and channel_filter.strip().lower() not in {"", "all", "*"}:
        wanted = {token.strip().lstrip("@").lower() for token in channel_filter.split(",") if token.strip()}
        filtered = [
            t
            for t in targets
            if t.platform.lower() in wanted or t.label.lstrip("@").lower() in wanted
        ]
        if not filtered:
            available = ", ".join(f"{t.label} ({t.platform})" for t in targets) or "none"
            raise ValueError(
                f"Channel filter '{channel_filter}' matched no configured targets. "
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


def extract_video_url_from_text(text: str) -> str | None:
    """Extract a direct .mp4 or Google Drive link from a Telegram text message."""
    if not text or text.strip().startswith("/"):
        return None
    urls = re.findall(r"https?://[^\s<>\"']+", text)
    for url in urls:
        lower = url.lower()
        if (
            "drive.google.com" in lower
            or "drive.usercontent.google.com" in lower
            or ".mp4" in lower
            or "dropbox.com" in lower
        ):
            return url.rstrip(".,);")
    return None


def parse_caption_metadata(caption: str) -> dict[str, Any]:
    """Extract Title, Description, Hashtags, repeat=N, and duration=HH:MM from video caption."""
    if not caption or not caption.strip():
        return {
            "title": None,
            "description": None,
            "hashtags": [],
            "repeat": None,
            "duration_seconds": None,
        }

    hashtags = re.findall(r"#[A-Za-z0-9_]+", caption)
    repeat_val: int | None = None
    duration_val: int | None = None

    # Extract inline key=value overrides (repeat=N / loops=N / duration=HH:MM)
    kv_pattern = re.compile(r"\b(repeat|loops|loop|duration)\s*=\s*([^\s,;]+)", re.IGNORECASE)
    for match in kv_pattern.finditer(caption):
        key = match.group(1).lower()
        val = match.group(2).strip()
        if key in {"repeat", "loops", "loop"}:
            if val.lower() in {"0", "inf", "infinite", "unlimited", "none"}:
                repeat_val = None
            elif val.isdigit() and int(val) >= 1:
                repeat_val = int(val)
        elif key == "duration":
            try:
                duration_val = parse_duration(val)
            except ValueError:
                pass

    # Strip key=value tokens and URLs when building readable title/description
    cleaned_caption = kv_pattern.sub("", caption)
    cleaned_caption = re.sub(r"https?://[^\s]+", "", cleaned_caption)

    title: str | None = None
    desc_lines: list[str] = []

    for raw_line in cleaned_caption.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        low = line.lower()
        if low.startswith("title:"):
            title = line.split(":", 1)[1].strip() or title
        elif low.startswith(("description:", "desc:")):
            d = line.split(":", 1)[1].strip()
            if d:
                desc_lines.append(d)
        elif low.startswith(("tags:", "hashtags:")):
            # Already captured via #hashtags
            extra = line.split(":", 1)[1].strip()
            for tok in re.split(r"[\s,]+", extra):
                if tok and not tok.startswith("#"):
                    hashtags.append(f"#{tok}")
        elif title is None and not line.startswith("#"):
            title = line
        elif all(tok.startswith("#") for tok in line.split()):
            continue
        else:
            desc_lines.append(line)

    # Deduplicate hashtags preserving order
    seen_tags: set[str] = set()
    unique_tags: list[str] = []
    for tag in hashtags:
        if tag.lower() not in seen_tags:
            seen_tags.add(tag.lower())
            unique_tags.append(tag)

    description = "\n".join(desc_lines).strip() or None
    return {
        "title": title,
        "description": description,
        "hashtags": unique_tags,
        "repeat": repeat_val,
        "duration_seconds": duration_val,
    }


def parse_telegram_commands(
    messages_oldest_first: list[dict[str, Any]],
    initial_state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Resolve active video selection, custom banner image, caption metadata, and stream settings."""
    state = initial_state or {}
    videos: list[dict[str, Any]] = list(state.get("videos") or [])
    images_by_msg_id: dict[int, dict[str, Any]] = {}
    videos_by_msg_id: dict[int, dict[str, Any]] = {
        int(v["message_id"]): v for v in videos if v.get("message_id") is not None
    }
    known_keys = {
        (v.get("message_id"), v.get("file_id"), v.get("url")) for v in videos
    }

    selected_msg_id: int | None = state.get("selected_msg_id")
    selection_reason: str = state.get("selection_reason") or "Latest video in group"
    selected_thumbnail: dict[str, Any] | None = state.get("selected_thumbnail")
    help_requested = False

    default_settings: dict[str, Any] = {
        "paused": False,
        "continuous_24x7": True,
        "duration_seconds": None,
        "loops": None,
        "channels": None,
        "copy_codec": None,
        "video_bitrate": None,
        "preset": None,
        "aspect": None,
        "yt_link": None,
        "twitch_link": None,
        "title": None,
        "description": None,
        "hashtags": [],
    }
    settings = {**default_settings, **(state.get("settings") or {})}

    for msg in messages_oldest_first:
        msg_id = int(msg["id"])
        text = (msg.get("text") or "").strip()
        is_bot = bool(msg.get("is_bot", False))

        if is_bot or text.startswith(BOT_STATUS_PREFIXES):
            continue

        if msg.get("is_image") and msg.get("file_id"):
            img_entry = {
                "message_id": msg_id,
                "file_id": msg["file_id"],
                "filename": msg.get("filename") or f"banner_{msg_id}.jpg",
                "size": int(msg.get("size") or 0),
            }
            images_by_msg_id[msg_id] = img_entry
            selected_thumbnail = img_entry
            continue

        if msg.get("is_video"):
            cap_meta = parse_caption_metadata(text)
            entry = {
                "message_id": msg_id,
                "source_type": msg.get("source_type", "telegram_file"),
                "file_id": msg.get("file_id"),
                "url": msg.get("url"),
                "filename": msg.get("filename") or f"video_{msg_id}.mp4",
                "size": int(msg.get("size") or 0),
                "caption_meta": cap_meta,
            }
            dedup_key = (entry["message_id"], entry["file_id"], entry["url"])
            if dedup_key not in known_keys:
                videos.append(entry)
                known_keys.add(dedup_key)
            videos_by_msg_id[msg_id] = entry
            selected_msg_id = msg_id
            selection_reason = "Latest uploaded video in group"
            _apply_caption_to_settings(cap_meta, settings)
            continue

        pasted_url = extract_video_url_from_text(text)
        if pasted_url:
            cap_meta = parse_caption_metadata(text)
            entry = {
                "message_id": msg_id,
                "source_type": "url",
                "file_id": None,
                "url": pasted_url,
                "filename": f"link_video_{msg_id}.mp4",
                "size": 0,
                "caption_meta": cap_meta,
            }
            dedup_key = (entry["message_id"], entry["file_id"], entry["url"])
            if dedup_key not in known_keys:
                videos.append(entry)
                known_keys.add(dedup_key)
            videos_by_msg_id[msg_id] = entry
            selected_msg_id = msg_id
            selection_reason = "Latest video link in group"
            _apply_caption_to_settings(cap_meta, settings)
            continue

        reply_id = msg.get("reply_to_msg_id")
        if not text.startswith("/"):
            if reply_id and int(reply_id) in videos_by_msg_id and text:
                selected_msg_id = int(reply_id)
                selection_reason = "Selected via reply with metadata"
                cap_meta = parse_caption_metadata(text)
                videos_by_msg_id[selected_msg_id]["caption_meta"] = cap_meta
                _apply_caption_to_settings(cap_meta, settings)
            elif text.lower().startswith("title:"):
                _apply_caption_to_settings(parse_caption_metadata(text), settings)
            continue

        parts = text.split(None, 1)
        cmd = parts[0].split("@", 1)[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""

        if cmd == "/help":
            help_requested = True

        elif cmd in {"/live", "/use", "/select"}:
            if reply_id and int(reply_id) in videos_by_msg_id:
                selected_msg_id = int(reply_id)
                selection_reason = f"Selected via reply ({cmd})"
                _apply_caption_to_settings(videos_by_msg_id[selected_msg_id].get("caption_meta"), settings)
            elif arg:
                matched = _match_video_arg(videos, arg)
                if matched:
                    selected_msg_id = int(matched["message_id"])
                    selection_reason = f"Selected via '{cmd} {arg}'"
                    _apply_caption_to_settings(matched.get("caption_meta"), settings)

        elif cmd == "/video" and arg:
            matched = _match_video_arg(videos, arg)
            if matched:
                selected_msg_id = int(matched["message_id"])
                selection_reason = f"Selected via '/video {arg}'"
                _apply_caption_to_settings(matched.get("caption_meta"), settings)

        elif cmd in {"/thumb", "/banner"}:
            if arg.lower() in {"auto", "clear", "reset", "none"}:
                selected_thumbnail = None
            elif reply_id and int(reply_id) in images_by_msg_id:
                selected_thumbnail = images_by_msg_id[int(reply_id)]

        elif cmd == "/title" and arg:
            if reply_id and int(reply_id) in videos_by_msg_id:
                selected_msg_id = int(reply_id)
                selection_reason = "Selected via reply (/title)"
            settings["title"] = arg

        elif cmd in {"/desc", "/description"} and arg:
            settings["description"] = arg

        elif cmd in {"/tags", "/hashtags"} and arg:
            tags = [t if t.startswith("#") else f"#{t}" for t in re.split(r"[\s,]+", arg) if t]
            settings["hashtags"] = tags

        elif cmd in {"/pause", "/stop"}:
            settings["paused"] = True

        elif cmd in {"/resume", "/start"}:
            settings["paused"] = False

        elif cmd in {"/24x7", "/relay"}:
            if not arg:
                settings["continuous_24x7"] = True
            else:
                settings["continuous_24x7"] = parse_bool(arg, default=True)

        elif cmd == "/set" and arg:
            _apply_set_pairs(arg, settings)
            if arg.strip().lower().startswith("thumb=auto"):
                selected_thumbnail = None

    if len(videos) > 30:
        videos = videos[-30:]
        videos_by_msg_id = {
            int(v["message_id"]): v for v in videos if v.get("message_id") is not None
        }

    selected_video = videos_by_msg_id.get(selected_msg_id) if selected_msg_id else None
    if selected_video is None and videos:
        selected_video = videos[-1]
        selection_reason = "Latest available video in group"

    return {
        "videos": videos,
        "selected_msg_id": selected_video["message_id"] if selected_video else None,
        "selected_video": selected_video,
        "selected_thumbnail": selected_thumbnail,
        "selection_reason": selection_reason,
        "total_videos_found": len(videos),
        "help_requested": help_requested,
        "settings": settings,
    }


def _apply_caption_to_settings(cap_meta: dict[str, Any] | None, settings: dict[str, Any]) -> None:
    if not cap_meta:
        return
    if cap_meta.get("title"):
        settings["title"] = cap_meta["title"]
    if cap_meta.get("description"):
        settings["description"] = cap_meta["description"]
    if cap_meta.get("hashtags"):
        settings["hashtags"] = cap_meta["hashtags"]
    if cap_meta.get("repeat") is not None:
        settings["loops"] = cap_meta["repeat"]
    if cap_meta.get("duration_seconds") is not None:
        settings["duration_seconds"] = cap_meta["duration_seconds"]


def _match_video_arg(videos: list[dict[str, Any]], arg: str) -> dict[str, Any] | None:
    if not videos:
        return None
    cleaned = arg.strip()
    lowered = cleaned.lower()

    if lowered == "latest":
        return videos[-1]

    idx_match = re.fullmatch(r"#?(\d+)", lowered)
    if idx_match:
        index_from_end = int(idx_match.group(1))
        if 1 <= index_from_end <= len(videos):
            return videos[-index_from_end]
        return None

    for video in reversed(videos):
        fname = (video.get("filename") or "").lower()
        if lowered in fname:
            return video

    return None


def _apply_set_pairs(arg: str, settings: dict[str, Any]) -> None:
    # Support title="My Title" or title=My_Title as well as key=value tokens
    title_match = re.search(r'\btitle\s*=\s*"([^"]+)"', arg, re.IGNORECASE)
    if title_match:
        settings["title"] = title_match.group(1).strip()
        arg = arg[:title_match.start()] + arg[title_match.end():]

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
        elif k in {"loops", "loop", "loop_count", "repeat"}:
            lowered = v.lower()
            if lowered in {"0", "inf", "infinite", "unlimited", "none"}:
                settings["loops"] = None
            elif v.isdigit() and int(v) >= 1:
                settings["loops"] = int(v)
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
        elif k in {"24x7", "continuous", "continuous_24x7", "relay"}:
            settings["continuous_24x7"] = parse_bool(v, default=True)
        elif k in {"aspect", "ratio"}:
            if v.lower() in {"16:9", "landscape", "original", "auto"}:
                settings["aspect"] = v.lower()
        elif k in {"yt_link", "youtube_link"}:
            settings["yt_link"] = v
        elif k in {"twitch_link"}:
            settings["twitch_link"] = v
        elif k == "title":
            settings["title"] = v.replace("_", " ")
        elif k in {"tags", "hashtags"}:
            settings["hashtags"] = [t if t.startswith("#") else f"#{t}" for t in v.split("|") if t]
