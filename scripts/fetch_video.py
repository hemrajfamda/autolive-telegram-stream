"""Fetch the latest (or Telegram-selected) MP4 video & stream settings via Telethon MTProto."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.tl.types import DocumentAttributeFilename

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from scripts.common import parse_chat_id, parse_telegram_commands  # noqa: E402
from scripts.notify import notify_error  # noqa: E402

load_dotenv()

DEFAULT_SCAN_LIMIT = 200
MAX_FILE_SIZE_BYTES = 2 * 1024 * 1024 * 1024  # 2 GiB Telethon user limit


def _extract_mp4_info(msg: Any) -> tuple[bool, str, int]:
    """Return (is_mp4_video, filename, size_bytes) for a Telethon Message."""
    if not msg or not msg.file:
        return False, "", 0

    mime = (msg.file.mime_type or "").lower()
    filename = ""
    if msg.document and getattr(msg.document, "attributes", None):
        for attr in msg.document.attributes:
            if isinstance(attr, DocumentAttributeFilename) and attr.file_name:
                filename = attr.file_name
                break

    if not filename and getattr(msg.file, "name", None):
        filename = msg.file.name

    ext = (msg.file.ext or "").lower()
    is_mp4 = (
        filename.lower().endswith(".mp4")
        or ext == ".mp4"
        or mime == "video/mp4"
        or bool(getattr(msg, "video", None))
    )

    if not is_mp4:
        return False, "", 0

    if not filename:
        filename = f"video_{msg.id}.mp4"
    elif not filename.lower().endswith(".mp4"):
        filename = f"{filename}.mp4"

    size = int(msg.file.size or 0)
    return True, filename, size


async def _resolve_chat_entity(client: TelegramClient, chat_ref: int | str) -> Any:
    """Resolve chat entity reliably even on a fresh StringSession."""
    try:
        return await client.get_entity(chat_ref)
    except ValueError:
        # Fresh StringSession often needs dialogs populated to cache peer access_hash
        async for dialog in client.iter_dialogs(limit=150):
            if isinstance(chat_ref, int) and dialog.id == chat_ref:
                return dialog.entity
            if isinstance(chat_ref, str) and dialog.entity:
                username = getattr(dialog.entity, "username", None)
                if username and username.lower() == chat_ref.lstrip("@").lower():
                    return dialog.entity
        return await client.get_entity(chat_ref)


async def fetch_video_and_settings(
    output_path: Path,
    meta_path: Path,
    scan_limit: int = DEFAULT_SCAN_LIMIT,
) -> dict[str, Any]:
    raw_api_id = (os.getenv("TG_API_ID") or "").strip()
    api_hash = (os.getenv("TG_API_HASH") or "").strip()
    session_string = (os.getenv("TG_SESSION_STRING") or "").strip()
    raw_chat_id = (os.getenv("TG_SOURCE_CHAT_ID") or "").strip()

    missing = [
        name
        for name, val in [
            ("TG_API_ID", raw_api_id),
            ("TG_API_HASH", api_hash),
            ("TG_SESSION_STRING", session_string),
            ("TG_SOURCE_CHAT_ID", raw_chat_id),
        ]
        if not val
    ]
    if missing:
        raise RuntimeError(f"Missing required environment variable(s): {', '.join(missing)}")

    if not raw_api_id.isdigit():
        raise RuntimeError("TG_API_ID must be a numeric integer.")

    api_id = int(raw_api_id)
    chat_ref = parse_chat_id(raw_chat_id)

    async with TelegramClient(StringSession(session_string), api_id, api_hash) as client:
        entity = await _resolve_chat_entity(client, chat_ref)

        raw_messages: list[Any] = []
        async for msg in client.iter_messages(entity, limit=scan_limit):
            raw_messages.append(msg)

        # Reverse so messages are chronological (oldest -> newest)
        raw_messages.reverse()

        parsed_records: list[dict[str, Any]] = []
        telethon_msgs_by_id: dict[int, Any] = {}

        for msg in raw_messages:
            telethon_msgs_by_id[int(msg.id)] = msg
            is_video, filename, size = _extract_mp4_info(msg)
            reply_to = getattr(msg, "reply_to", None)
            reply_id = getattr(reply_to, "reply_to_msg_id", None) if reply_to else None

            sender = getattr(msg, "sender", None)
            is_bot = bool(getattr(sender, "bot", False) or getattr(msg, "via_bot_id", None))

            parsed_records.append(
                {
                    "id": int(msg.id),
                    "text": msg.message or "",
                    "is_video": is_video,
                    "filename": filename,
                    "size": size,
                    "reply_to_msg_id": int(reply_id) if reply_id else None,
                    "is_bot": is_bot,
                }
            )

        resolved = parse_telegram_commands(parsed_records)
        settings = resolved["settings"]
        selected_record = resolved["selected_video"]

        if settings.get("paused"):
            meta = {
                "paused": True,
                "video_filename": selected_record["filename"] if selected_record else "",
                "video_message_id": selected_record["id"] if selected_record else None,
                "video_size_bytes": selected_record["size"] if selected_record else 0,
                "selection_reason": resolved["selection_reason"],
                "total_videos_found": resolved["total_videos_found"],
                "settings": settings,
            }
            meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
            print("[fetch] Stream is paused via Telegram (/pause). Skipping video download.")
            return meta

        if not selected_record:
            raise RuntimeError(
                f"No MP4 video found in the last {scan_limit} messages of Telegram chat {raw_chat_id}. "
                "Please upload an MP4 video to your Telegram group first."
            )

        target_msg = telethon_msgs_by_id[int(selected_record["id"])]
        expected_size = int(selected_record["size"])
        filename = str(selected_record["filename"])

        if expected_size <= 0:
            raise RuntimeError(f"Selected video '{filename}' has invalid size ({expected_size} bytes).")
        if expected_size > MAX_FILE_SIZE_BYTES:
            raise RuntimeError(
                f"Selected video '{filename}' is {expected_size / (1024**3):.2f} GB, "
                "which exceeds the 2 GB limit."
            )

        output_path.parent.mkdir(parents=True, exist_ok=True)
        disk_usage = shutil.disk_usage(output_path.parent)
        if disk_usage.free < int(expected_size * 1.05):
            raise RuntimeError(
                f"Insufficient disk space: need {expected_size / (1024**2):.1f} MB, "
                f"available {disk_usage.free / (1024**2):.1f} MB."
            )

        print(
            f"[fetch] Selected '{filename}' (msg #{selected_record['id']}, "
            f"{expected_size / (1024**2):.1f} MB) — {resolved['selection_reason']}"
        )

        part_path = output_path.with_suffix(output_path.suffix + ".part")
        if part_path.exists():
            part_path.unlink()

        last_reported_pct = -10

        def progress_callback(received: int, total: int) -> None:
            nonlocal last_reported_pct
            if total <= 0:
                return
            pct = int((received * 100) / total)
            if pct >= last_reported_pct + 10 or pct == 100:
                last_reported_pct = pct
                print(
                    f"[fetch] Downloading {filename}: {pct}% "
                    f"({received / (1024**2):.1f} / {total / (1024**2):.1f} MB)",
                    flush=True,
                )

        downloaded_file = await client.download_media(
            target_msg,
            file=str(part_path),
            progress_callback=progress_callback,
        )

        if not downloaded_file or not Path(downloaded_file).exists():
            raise RuntimeError(f"Telethon download failed for '{filename}'.")

        downloaded_path = Path(downloaded_file)
        actual_size = downloaded_path.stat().st_size
        if actual_size <= 0:
            raise RuntimeError(f"Downloaded file '{filename}' is empty (0 bytes).")

        if expected_size > 0 and actual_size != expected_size:
            raise RuntimeError(
                f"Integrity check failed for '{filename}': expected {expected_size} bytes, got {actual_size} bytes."
            )

        if output_path.exists():
            output_path.unlink()
        downloaded_path.replace(output_path)

        meta = {
            "paused": False,
            "video_filename": filename,
            "video_message_id": int(selected_record["id"]),
            "video_size_bytes": actual_size,
            "selection_reason": resolved["selection_reason"],
            "total_videos_found": resolved["total_videos_found"],
            "settings": settings,
        }
        meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
        print(f"[fetch] Saved verified video to {output_path} ({actual_size / (1024**2):.1f} MB)")
        return meta


def main() -> int:
    parser = argparse.ArgumentParser(description="Download latest/selected MP4 from Telegram.")
    parser.add_argument("--output", default="input_video.mp4", help="Local output MP4 path")
    parser.add_argument("--meta", default="stream_meta.json", help="Metadata JSON output path")
    parser.add_argument("--limit", type=int, default=DEFAULT_SCAN_LIMIT, help="Messages to scan")
    args = parser.parse_args()

    try:
        asyncio.run(
            fetch_video_and_settings(
                output_path=Path(args.output),
                meta_path=Path(args.meta),
                scan_limit=args.limit,
            )
        )
        return 0
    except Exception as exc:
        err_msg = str(exc)
        print(f"[fetch] ERROR: {err_msg}", file=sys.stderr)
        notify_error(f"Video fetch failed: {err_msg}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
