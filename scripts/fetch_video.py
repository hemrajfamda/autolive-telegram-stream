"""Fetch the latest (or Telegram-selected) MP4 video & settings using Telegram Bot API only."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
from pathlib import Path
from typing import Any

import requests
from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from scripts.common import (  # noqa: E402
    TELEGRAM_COMMANDS_HELP,
    get_telegram_api_credentials,
    get_telegram_bot_token,
    get_telegram_chat_id,
    parse_telegram_commands,
)
from scripts.notify import notify_error, send_telegram_message  # noqa: E402

load_dotenv()

BOT_API_MAX_BYTES = 20 * 1024 * 1024  # Telegram Bot API getFile limit (20 MB)
DEFAULT_STATE_PATH = Path("state.json")


def _bot_api(token: str, method: str, params: dict[str, Any] | None = None) -> Any:
    url = f"https://api.telegram.org/bot{token}/{method}"
    resp = requests.get(url, params=params or {}, timeout=30)
    data = resp.json()
    if not data.get("ok"):
        code = data.get("error_code")
        desc = data.get("description", "Unknown Telegram Bot API error")
        raise RuntimeError(f"Telegram API {method} failed ({code}): {desc}")
    return data["result"]


def _extract_bot_mp4_info(msg: dict[str, Any]) -> tuple[bool, str | None, str, int]:
    """Return (is_mp4, file_id, filename, size_bytes) from a Bot API message dict."""
    msg_id = msg.get("message_id", 0)

    video = msg.get("video")
    if isinstance(video, dict) and video.get("file_id"):
        fname = video.get("file_name") or f"video_{msg_id}.mp4"
        if not fname.lower().endswith(".mp4"):
            fname = f"{fname}.mp4"
        return True, video["file_id"], fname, int(video.get("file_size") or 0)

    video_exts = (".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi", ".flv")

    doc = msg.get("document")
    if isinstance(doc, dict) and doc.get("file_id"):
        fname = doc.get("file_name") or ""
        mime = (doc.get("mime_type") or "").lower()
        if fname.lower().endswith(video_exts) or mime.startswith("video/"):
            if not fname:
                fname = f"video_{msg_id}.mp4"
            return True, doc["file_id"], fname, int(doc.get("file_size") or 0)

    anim = msg.get("animation")
    if isinstance(anim, dict) and anim.get("file_id"):
        mime = (anim.get("mime_type") or "").lower()
        fname = anim.get("file_name") or f"animation_{msg_id}.mp4"
        if mime.startswith("video/") or fname.lower().endswith(video_exts):
            return True, anim["file_id"], fname, int(anim.get("file_size") or 0)

    return False, None, "", 0


def _extract_bot_image_info(msg: dict[str, Any]) -> tuple[bool, str | None, str, int]:
    """Return (is_image, file_id, filename, size_bytes) for custom thumbnail/banner uploads."""
    msg_id = msg.get("message_id", 0)

    photos = msg.get("photo")
    if isinstance(photos, list) and photos:
        best = photos[-1]
        if isinstance(best, dict) and best.get("file_id"):
            return True, best["file_id"], f"banner_{msg_id}.jpg", int(best.get("file_size") or 0)

    doc = msg.get("document")
    if isinstance(doc, dict) and doc.get("file_id"):
        mime = (doc.get("mime_type") or "").lower()
        fname = doc.get("file_name") or ""
        if mime in {"image/jpeg", "image/png", "image/webp"} or fname.lower().endswith((".jpg", ".jpeg", ".png", ".webp")):
            return True, doc["file_id"], fname or f"banner_{msg_id}.jpg", int(doc.get("file_size") or 0)

    return False, None, "", 0


def _chat_matches(msg_chat: dict[str, Any] | None, target_chat_id: str) -> bool:
    if not msg_chat:
        return False
    msg_id_str = str(msg_chat.get("id", ""))
    if msg_id_str == target_chat_id:
        return True
    username = (msg_chat.get("username") or "").lstrip("@").lower()
    if username and target_chat_id.lstrip("@").lower() == username:
        return True
    return False


def _normalize_bot_message(msg: dict[str, Any]) -> dict[str, Any]:
    is_video, file_id, filename, size = _extract_bot_mp4_info(msg)
    is_image = False
    if not is_video:
        is_image, img_fid, img_name, img_size = _extract_bot_image_info(msg)
        if is_image:
            file_id, filename, size = img_fid, img_name, img_size

    reply_msg = msg.get("reply_to_message") or {}
    from_user = msg.get("from") or {}
    text = msg.get("text") or msg.get("caption") or ""
    return {
        "id": int(msg["message_id"]),
        "text": text,
        "is_video": is_video,
        "is_image": is_image,
        "source_type": "telegram_file",
        "file_id": file_id,
        "url": None,
        "filename": filename,
        "size": size,
        "reply_to_msg_id": int(reply_msg["message_id"]) if reply_msg.get("message_id") else None,
        "is_bot": bool(from_user.get("is_bot", False)),
    }


def _fetch_updates_and_pinned(token: str, chat_id: str, offset: int | None) -> tuple[list[dict[str, Any]], int | None]:
    params: dict[str, Any] = {"limit": 100, "timeout": 0}
    if offset is not None:
        params["offset"] = offset

    try:
        updates = _bot_api(token, "getUpdates", params)
    except RuntimeError as exc:
        if "409" in str(exc) or "webhook" in str(exc).lower():
            _bot_api(token, "deleteWebhook", {"drop_pending_updates": "false"})
            updates = _bot_api(token, "getUpdates", params)
        else:
            raise

    max_update_id: int | None = None
    messages: list[dict[str, Any]] = []
    other_chats_count = 0

    for upd in updates:
        uid = int(upd["update_id"])
        if max_update_id is None or uid > max_update_id:
            max_update_id = uid

        msg = (
            upd.get("message")
            or upd.get("edited_message")
            or upd.get("channel_post")
            or upd.get("edited_channel_post")
        )
        if not msg:
            continue
        if not _chat_matches(msg.get("chat"), chat_id):
            other_chats_count += 1
            continue
        messages.append(_normalize_bot_message(msg))
        pinned_in_upd = msg.get("pinned_message")
        if isinstance(pinned_in_upd, dict) and pinned_in_upd.get("message_id"):
            pinned_upd_norm = _normalize_bot_message(pinned_in_upd)
            if all(m["id"] != pinned_upd_norm["id"] for m in messages):
                messages.append(pinned_upd_norm)

    # Also inspect pinned message via getChat so a pinned video or link survives >7-day cache gaps
    pinned_found = False
    pinned_id: int | None = None
    try:
        chat_info = _bot_api(token, "getChat", {"chat_id": chat_id})
        pinned = chat_info.get("pinned_message")
        if isinstance(pinned, dict) and pinned.get("message_id"):
            pinned_id = int(pinned["message_id"])
            pinned_norm = _normalize_bot_message(pinned)
            if all(m["id"] != pinned_norm["id"] for m in messages):
                messages.insert(0, pinned_norm)
                pinned_found = True
    except Exception as exc:
        print(f"[fetch] Note: could not check pinned message: {exc}")

    print(
        f"[fetch] Telegram scan: {len(updates)} total updates, {len(messages)} in target chat "
        f"({other_chats_count} in other chats), pinned_id={pinned_id}, pinned_added={pinned_found}."
    )
    messages.sort(key=lambda m: m["id"])
    return messages, max_update_id


def _download_stream(resp: requests.Response, dest_part: Path, label: str, expected_size: int = 0) -> int:
    total = int(resp.headers.get("Content-Length") or expected_size or 0)
    downloaded = 0
    last_pct = -10

    with dest_part.open("wb") as fh:
        for chunk in resp.iter_content(chunk_size=1024 * 512):
            if not chunk:
                continue
            fh.write(chunk)
            downloaded += len(chunk)
            if total > 0:
                pct = int((downloaded * 100) / total)
                if pct >= last_pct + 10 or pct == 100:
                    last_pct = pct
                    print(
                        f"[fetch] Downloading {label}: {pct}% "
                        f"({downloaded / (1024**2):.1f} / {total / (1024**2):.1f} MB)",
                        flush=True,
                    )
    return downloaded


def _download_via_bot_mtproto(
    bot_token: str,
    chat_id: str,
    message_id: int,
    filename: str,
    expected_size: int,
    output_path: Path,
) -> int:
    """Download >20 MB Telegram files using Bot MTProto (requires TG_API_ID & TG_API_HASH, no phone OTP)."""
    import asyncio
    from telethon import TelegramClient
    from telethon.sessions import MemorySession

    raw_api_id, api_hash = get_telegram_api_credentials()
    if not raw_api_id.isdigit() or not api_hash:
        raise RuntimeError(
            f"Video '{filename}' is {expected_size / (1024**2):.1f} MB (Telegram Bot API limit is 20 MB). "
            "Either:\n"
            "1) Upload the video to Google Drive ('Anyone with the link') and paste that link in Telegram, OR\n"
            "2) Add API_ID and API_HASH (or TG_API_ID / TG_API_HASH) to GitHub Secrets."
        )

    api_id = int(raw_api_id)
    chat_ref: int | str = int(chat_id) if re.fullmatch(r"-?\d+", chat_id) else chat_id

    async def _run() -> int:
        part_path = output_path.with_suffix(output_path.suffix + ".part")
        if part_path.exists():
            part_path.unlink()

        last_pct = -10

        def progress(received: int, total: int) -> None:
            nonlocal last_pct
            if total <= 0:
                return
            pct = int((received * 100) / total)
            if pct >= last_pct + 10 or pct == 100:
                last_pct = pct
                print(
                    f"[fetch] MTProto downloading {filename}: {pct}% "
                    f"({received / (1024**2):.1f} / {total / (1024**2):.1f} MB)",
                    flush=True,
                )

        print(f"[fetch] Connecting Bot MTProto client for '{filename}'...", flush=True)
        client = TelegramClient(MemorySession(), api_id, api_hash)
        await asyncio.wait_for(client.start(bot_token=bot_token), timeout=45)
        try:
            print(f"[fetch] Resolving chat & message #{message_id}...", flush=True)
            entity = await asyncio.wait_for(client.get_entity(chat_ref), timeout=30)
            msg = await asyncio.wait_for(client.get_messages(entity, ids=message_id), timeout=30)
            if not msg or not msg.media:
                raise RuntimeError(f"Bot MTProto could not find message #{message_id} in {chat_id}.")
            print(f"[fetch] Starting MTProto download of '{filename}'...", flush=True)
            downloaded = await client.download_media(msg, file=str(part_path), progress_callback=progress)
            if not downloaded or not Path(downloaded).exists():
                raise RuntimeError(f"Bot MTProto download failed for '{filename}'.")
            actual_size = Path(downloaded).stat().st_size
            if actual_size <= 0:
                raise RuntimeError(f"Downloaded file '{filename}' is empty.")
            if output_path.exists():
                output_path.unlink()
            Path(downloaded).replace(output_path)
            return actual_size
        finally:
            await client.disconnect()

    return asyncio.run(_run())


def _download_telegram_file(
    token: str,
    chat_id: str,
    message_id: int,
    file_id: str,
    filename: str,
    expected_size: int,
    output_path: Path,
) -> int:
    if expected_size > BOT_API_MAX_BYTES:
        print(
            f"[fetch] '{filename}' is {expected_size / (1024**2):.1f} MB (>20 MB Bot API limit). "
            "Attempting Bot MTProto fallback..."
        )
        return _download_via_bot_mtproto(token, chat_id, message_id, filename, expected_size, output_path)

    try:
        file_info = _bot_api(token, "getFile", {"file_id": file_id})
    except RuntimeError as exc:
        if "too big" in str(exc).lower():
            return _download_via_bot_mtproto(token, chat_id, message_id, filename, expected_size, output_path)
        raise

    file_path = file_info.get("file_path")
    if not file_path:
        raise RuntimeError(f"Telegram getFile returned no file_path for '{filename}'.")

    download_url = f"https://api.telegram.org/file/bot{token}/{file_path}"
    part_path = output_path.with_suffix(output_path.suffix + ".part")
    if part_path.exists():
        part_path.unlink()

    with requests.get(download_url, stream=True, timeout=120) as resp:
        resp.raise_for_status()
        actual_size = _download_stream(resp, part_path, filename, expected_size)

    if actual_size <= 0:
        raise RuntimeError(f"Downloaded file '{filename}' is empty (0 bytes).")

    if output_path.exists():
        output_path.unlink()
    part_path.replace(output_path)
    return actual_size


def _resolve_direct_url(raw_url: str) -> str:
    # Convert Google Drive share URLs into direct download URLs
    gdrive_match = re.search(
        r"drive\.(?:usercontent\.)?google\.com/(?:file/(?:u/\d+/)?d/|open\?[^#]*\bid=|uc\?[^#]*\bid=|download\?[^#]*\bid=)([A-Za-z0-9_-]+)",
        raw_url,
    )
    if gdrive_match:
        return f"https://drive.google.com/uc?export=download&id={gdrive_match.group(1)}"
    if "dropbox.com" in raw_url:
        return re.sub(r"[?&]dl=0", "", raw_url) + ("&dl=1" if "?" in raw_url else "?dl=1")
    return raw_url


def _download_from_url(raw_url: str, filename: str, output_path: Path) -> int:
    url = _resolve_direct_url(raw_url)
    part_path = output_path.with_suffix(output_path.suffix + ".part")
    if part_path.exists():
        part_path.unlink()

    session = requests.Session()
    resp = session.get(url, stream=True, timeout=120, allow_redirects=True)
    resp.raise_for_status()

    # Handle Google Drive virus-scan confirmation page for large files
    content_type = (resp.headers.get("Content-Type") or "").lower()
    if "text/html" in content_type and "drive.google.com" in url:
        body = resp.text
        resp.close()
        confirm_match = re.search(r'confirm=([0-9A-Za-z_-]+)', body)
        uuid_match = re.search(r'name="uuid"\s+value="([^"]+)"', body)
        id_match = re.search(r'id=([A-Za-z0-9_-]+)', url)
        if id_match:
            params: dict[str, str] = {"export": "download", "id": id_match.group(1), "confirm": confirm_match.group(1) if confirm_match else "t"}
            if uuid_match:
                params["uuid"] = uuid_match.group(1)
            resp = session.get("https://drive.usercontent.google.com/download", params=params, stream=True, timeout=120)
            resp.raise_for_status()

    final_ct = (resp.headers.get("Content-Type") or "").lower()
    if "text/html" in final_ct:
        resp.close()
        raise RuntimeError(
            "URL returned an HTML webpage instead of a video file. "
            "If using Google Drive, set file sharing to 'Anyone with the link'."
        )

    try:
        actual_size = _download_stream(resp, part_path, filename)
    finally:
        resp.close()

    if actual_size <= 0:
        raise RuntimeError(f"Downloaded URL file '{filename}' is empty (0 bytes).")

    disk = shutil.disk_usage(output_path.parent)
    if disk.free < 100 * 1024 * 1024:
        print(f"[fetch] Warning: low disk space remaining ({disk.free / (1024**2):.1f} MB).")

    if output_path.exists():
        output_path.unlink()
    part_path.replace(output_path)
    return actual_size


def load_state(state_path: Path) -> dict[str, Any]:
    if state_path.exists():
        try:
            return json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            print(f"[fetch] Warning: starting with fresh state ({exc}).")
    return {}


def _diagnose_bot_visibility(token: str, chat_id: str) -> str:
    """Check chat type and whether the bot is an admin in the group."""
    try:
        chat = _bot_api(token, "getChat", {"chat_id": chat_id})
        chat_type = chat.get("type", "unknown")
        if chat_type in {"group", "supergroup"}:
            me = _bot_api(token, "getMe")
            bot_id = me.get("id")
            if bot_id:
                member = _bot_api(token, "getChatMember", {"chat_id": chat_id, "user_id": bot_id})
                status = member.get("status", "unknown")
                if status not in {"administrator", "creator"}:
                    return (
                        f"Bot status in this {chat_type} is '{status}' (NOT Admin). "
                        "Telegram hides uploaded videos from non-admin bots! "
                        "Promote the Bot to Group Admin, then re-send or Pin the video."
                    )
        return f"Chat type='{chat_type}'."
    except Exception as exc:
        return f"Permission check note: {exc}"


def fetch_video_and_settings(
    output_path: Path,
    meta_path: Path,
    state_path: Path = DEFAULT_STATE_PATH,
) -> dict[str, Any]:
    token = get_telegram_bot_token()
    chat_id = get_telegram_chat_id()

    missing = [
        name for name, val in [("TG_BOT_TOKEN", token), ("TG_CHAT_ID", chat_id)] if not val
    ]
    if missing:
        raise RuntimeError(f"Missing required environment variable(s): {', '.join(missing)}")

    state = load_state(state_path)
    last_uid = state.get("last_update_id")
    offset = int(last_uid) + 1 if last_uid is not None else None

    messages, max_uid = _fetch_updates_and_pinned(token, chat_id, offset)
    resolved = parse_telegram_commands(messages, initial_state=state)

    if resolved.get("help_requested"):
        send_telegram_message(TELEGRAM_COMMANDS_HELP, bot_token=token, chat_id=chat_id)

    settings = resolved["settings"]
    selected = resolved["selected_video"]
    selected_thumb = resolved.get("selected_thumbnail")

    if not selected and not settings.get("paused"):
        diag = _diagnose_bot_visibility(token, chat_id)
        raise RuntimeError(
            f"No MP4 video or video link found in Telegram chat. {diag} "
            "After making the Bot Admin, re-send an MP4 video or Google Drive link (or Pin it)."
        )

    new_state = {
        "last_update_id": max_uid if max_uid is not None else last_uid,
        "videos": resolved["videos"],
        "selected_msg_id": resolved["selected_msg_id"],
        "selected_thumbnail": selected_thumb,
        "selection_reason": resolved["selection_reason"],
        "settings": resolved["settings"],
    }
    state_path.write_text(json.dumps(new_state, indent=2), encoding="utf-8")

    if settings.get("paused"):
        meta = {
            "paused": True,
            "video_filename": selected["filename"] if selected else "",
            "video_message_id": selected["message_id"] if selected else None,
            "video_size_bytes": selected["size"] if selected else 0,
            "selection_reason": resolved["selection_reason"],
            "total_videos_found": resolved["total_videos_found"],
            "settings": settings,
        }
        meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
        print("[fetch] Stream is paused via Telegram (/pause). Skipping download.")
        return meta

    output_path.parent.mkdir(parents=True, exist_ok=True)
    filename = str(selected["filename"])
    source_type = selected.get("source_type", "telegram_file")

    print(
        f"[fetch] Selected '{filename}' (source={source_type}, msg #{selected.get('message_id')}) "
        f"— {resolved['selection_reason']}"
    )

    if source_type == "url" and selected.get("url"):
        actual_size = _download_from_url(str(selected["url"]), filename, output_path)
    elif selected.get("file_id"):
        actual_size = _download_telegram_file(
            token=token,
            chat_id=chat_id,
            message_id=int(selected.get("message_id") or 0),
            file_id=str(selected["file_id"]),
            filename=filename,
            expected_size=int(selected.get("size") or 0),
            output_path=output_path,
        )
    else:
        raise RuntimeError(f"Selected video '{filename}' has neither file_id nor url.")

    # Optional custom banner/thumbnail sent in Telegram
    custom_thumb_path: str | None = None
    if isinstance(selected_thumb, dict) and selected_thumb.get("file_id"):
        thumb_dest = output_path.parent / "thumbnail.jpg"
        try:
            _download_telegram_file(
                token=token,
                chat_id=chat_id,
                message_id=int(selected_thumb.get("message_id") or 0),
                file_id=str(selected_thumb["file_id"]),
                filename=str(selected_thumb.get("filename") or "thumbnail.jpg"),
                expected_size=int(selected_thumb.get("size") or 0),
                output_path=thumb_dest,
            )
            custom_thumb_path = str(thumb_dest)
            print(f"[fetch] Downloaded custom Telegram banner to {thumb_dest}")
        except Exception as exc:
            print(f"[fetch] Warning: could not download custom banner ({exc}); will extract frame from video.")

    meta = {
        "paused": False,
        "video_filename": filename,
        "video_message_id": selected.get("message_id"),
        "video_size_bytes": actual_size,
        "selection_reason": resolved["selection_reason"],
        "total_videos_found": resolved["total_videos_found"],
        "thumbnail_path": custom_thumb_path,
        "settings": settings,
    }
    meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    print(f"[fetch] Saved verified video to {output_path} ({actual_size / (1024**2):.1f} MB)")
    return meta


def main() -> int:
    parser = argparse.ArgumentParser(description="Download latest/selected MP4 via Telegram Bot API.")
    parser.add_argument("--output", default="input_video.mp4", help="Local output MP4 path")
    parser.add_argument("--meta", default="stream_meta.json", help="Metadata JSON output path")
    parser.add_argument("--state", default="state.json", help="Persistent state JSON path")
    args = parser.parse_args()

    try:
        fetch_video_and_settings(
            output_path=Path(args.output),
            meta_path=Path(args.meta),
            state_path=Path(args.state),
        )
        return 0
    except Exception as exc:
        err_msg = str(exc)
        print(f"[fetch] ERROR: {err_msg}", file=sys.stderr)
        notify_error(f"Video fetch failed: {err_msg}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
