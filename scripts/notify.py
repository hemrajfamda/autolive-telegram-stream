"""Telegram Bot API notifier for AutoLive stream lifecycle updates."""

from __future__ import annotations

import argparse
import html
import os
import sys
from pathlib import Path

import requests
from dotenv import load_dotenv

# Ensure repo root is importable when running `python scripts/notify.py`
ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from scripts.common import format_duration, format_ist  # noqa: E402

load_dotenv()


def send_telegram_message(
    text: str,
    bot_token: str | None = None,
    chat_id: str | None = None,
    parse_mode: str = "HTML",
) -> bool:
    """Send a message to Telegram via Bot API. Returns True on success."""
    token = (bot_token or os.getenv("TG_BOT_TOKEN") or "").strip()
    target_chat = (
        chat_id
        or os.getenv("TG_NOTIFY_CHAT_ID")
        or os.getenv("TG_SOURCE_CHAT_ID")
        or ""
    ).strip()

    if not token or not target_chat:
        print(
            "[notify] Skipping Telegram notification: TG_BOT_TOKEN or TG_NOTIFY_CHAT_ID/TG_SOURCE_CHAT_ID not set."
        )
        return False

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = {
        "chat_id": target_chat,
        "text": text,
        "parse_mode": parse_mode,
        "disable_web_page_preview": True,
    }

    try:
        resp = requests.post(url, json=payload, timeout=15)
        if not resp.ok:
            print(f"[notify] Telegram API returned {resp.status_code}: {resp.text}")
            return False
        return True
    except requests.RequestException as exc:
        print(f"[notify] Failed to send Telegram notification: {exc}")
        return False


def notify_downloading() -> bool:
    msg = (
        "📥 <b>AutoLive: Fetching Video</b>\n"
        "Checking Telegram group for the latest video & settings...\n"
        f"🕒 <b>Time:</b> {html.escape(format_ist())}"
    )
    return send_telegram_message(msg)


def notify_paused() -> bool:
    msg = (
        "⏸️ <b>LIVE STREAM PAUSED / SKIPPED</b>\n"
        "Scheduled stream was skipped because <code>/pause</code> is active in Telegram.\n"
        "Send <code>/resume</code> in the group to re-enable daily streams.\n"
        f"🕒 <b>Time:</b> {html.escape(format_ist())}"
    )
    return send_telegram_message(msg)


def notify_started(
    video_name: str,
    size_mb: float,
    channels: list[str],
    duration_seconds: int,
    mode_label: str,
    selection_reason: str,
    dry_run: bool = False,
) -> bool:
    prefix = "🧪 <b>DRY RUN — STREAM READY</b>" if dry_run else "🔴 <b>LIVE STREAM STARTED</b>"
    channels_text = ", ".join(channels) if channels else "None"
    msg = (
        f"{prefix}\n"
        f"🎬 <b>Video:</b> <code>{html.escape(video_name)}</code> ({size_mb:.1f} MB)\n"
        f"📡 <b>Channels:</b> {html.escape(channels_text)}\n"
        f"⏱️ <b>Scheduled Duration:</b> {html.escape(format_duration(duration_seconds))} ({duration_seconds}s)\n"
        f"⚙️ <b>Mode:</b> {html.escape(mode_label)}\n"
        f"🎯 <b>Selection:</b> {html.escape(selection_reason)}\n"
        f"🕒 <b>Started:</b> {html.escape(format_ist())}"
    )
    return send_telegram_message(msg)


def notify_ended(video_name: str, runtime_seconds: int, dry_run: bool = False) -> bool:
    header = "🧪 <b>DRY RUN COMPLETED</b>" if dry_run else "✅ <b>LIVE STREAM ENDED CLEANLY</b>"
    msg = (
        f"{header}\n"
        f"🎬 <b>Video:</b> <code>{html.escape(video_name)}</code>\n"
        f"⏱️ <b>Total Runtime:</b> {html.escape(format_duration(runtime_seconds))}\n"
        f"🕒 <b>Ended:</b> {html.escape(format_ist())}"
    )
    return send_telegram_message(msg)


def notify_warning(message: str) -> bool:
    msg = (
        "⚠️ <b>LIVE STREAM RECONNECTING</b>\n"
        f"<b>Details:</b> {html.escape(message[:1500])}\n"
        f"🕒 <b>Time:</b> {html.escape(format_ist())}"
    )
    return send_telegram_message(msg)


def notify_error(reason: str) -> bool:
    try:
        Path(".autolive_error_sent").write_text("1", encoding="utf-8")
    except OSError:
        pass
    msg = (
        "❌ <b>LIVE STREAM ERROR</b>\n"
        f"<b>Reason:</b> <code>{html.escape(reason[:1800])}</code>\n"
        f"🕒 <b>Time:</b> {html.escape(format_ist())}"
    )
    return send_telegram_message(msg)


def main() -> int:
    parser = argparse.ArgumentParser(description="Send AutoLive status notifications to Telegram.")
    parser.add_argument(
        "--event",
        required=True,
        choices=["downloading", "paused", "started", "ended", "error", "warning", "custom"],
        help="Notification event type",
    )
    parser.add_argument("--message", default="", help="Reason or custom message text")
    parser.add_argument("--video", default="input_video.mp4", help="Video filename")
    parser.add_argument("--runtime", type=int, default=0, help="Runtime in seconds")
    args = parser.parse_args()

    if args.event == "downloading":
        notify_downloading()
    elif args.event == "paused":
        notify_paused()
    elif args.event == "ended":
        notify_ended(args.video, args.runtime)
    elif args.event == "error":
        notify_error(args.message or "Unknown workflow failure. Check GitHub Actions logs.")
    elif args.event == "warning":
        notify_warning(args.message or "Stream experienced a transient warning.")
    elif args.event == "custom":
        if args.message:
            send_telegram_message(args.message)
    elif args.event == "started":
        notify_started(
            video_name=args.video,
            size_mb=0.0,
            channels=["Configured targets"],
            duration_seconds=args.runtime or 14400,
            mode_label="Standard",
            selection_reason="CLI trigger",
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
