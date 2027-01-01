"""Telegram Bot API notifier for AutoLive stream lifecycle updates, thumbnails, & live links."""

from __future__ import annotations

import argparse
import html
import os
import sys
from datetime import timedelta
from pathlib import Path

import requests
from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from scripts.common import (  # noqa: E402
    StreamTarget,
    format_duration,
    format_ist,
    get_telegram_bot_token,
    get_telegram_chat_id,
    now_ist,
    parse_bool,
    parse_stream_targets,
)

load_dotenv()


def _with_channel_tag(text: str) -> str:
    tag = (os.getenv("CHANNEL_TAG") or "").strip()
    if not tag:
        return text
    return f"<b>[{html.escape(tag)}]</b>\n{text}"


def send_telegram_message(
    text: str,
    bot_token: str | None = None,
    chat_id: str | None = None,
    parse_mode: str = "HTML",
) -> bool:
    """Send a message to Telegram via Bot API. Returns True on success."""
    token = (bot_token or get_telegram_bot_token()).strip()
    target_chat = (chat_id or get_telegram_chat_id()).strip()

    if not token or not target_chat:
        print("[notify] Skipping Telegram notification: TG_BOT_TOKEN or TG_CHAT_ID not set.")
        return False

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = {
        "chat_id": target_chat,
        "text": _with_channel_tag(text),
        "parse_mode": parse_mode,
        "disable_web_page_preview": True,
    }

    try:
        resp = requests.post(url, json=payload, timeout=15)
        if not resp.ok:
            print(f"[notify] Telegram API returned {resp.status_code}: {resp.text}")
            return False
        data = resp.json()
        msg_id = (data.get("result") or {}).get("message_id")
        print(f"[notify] Telegram message delivered (message_id={msg_id}).")
        return True
    except requests.RequestException as exc:
        print(f"[notify] Failed to send Telegram notification: {exc}")
        return False


def send_telegram_photo(
    photo_path: Path,
    caption: str,
    bot_token: str | None = None,
    chat_id: str | None = None,
    parse_mode: str = "HTML",
) -> bool:
    """Send a thumbnail/banner photo with caption to Telegram; falls back to text message."""
    token = (bot_token or get_telegram_bot_token()).strip()
    target_chat = (chat_id or get_telegram_chat_id()).strip()

    if not token or not target_chat or not photo_path.exists():
        return send_telegram_message(caption, bot_token=bot_token, chat_id=chat_id, parse_mode=parse_mode)

    url = f"https://api.telegram.org/bot{token}/sendPhoto"
    try:
        with photo_path.open("rb") as fh:
            resp = requests.post(
                url,
                data={
                    "chat_id": target_chat,
                    "caption": _with_channel_tag(caption)[:1024],
                    "parse_mode": parse_mode,
                },
                files={"photo": (photo_path.name, fh, "image/jpeg")},
                timeout=30,
            )
        if not resp.ok:
            print(f"[notify] sendPhoto returned {resp.status_code}, falling back to text.")
            return send_telegram_message(caption, bot_token=bot_token, chat_id=chat_id, parse_mode=parse_mode)
        data = resp.json()
        msg_id = (data.get("result") or {}).get("message_id")
        print(f"[notify] Telegram photo+caption delivered (message_id={msg_id}).")
        return True
    except requests.RequestException as exc:
        print(f"[notify] sendPhoto failed ({exc}), falling back to text.")
        return send_telegram_message(caption, bot_token=bot_token, chat_id=chat_id, parse_mode=parse_mode)


def format_target_links_html(targets: list[StreamTarget]) -> str:
    """Render channel names and clickable live watch URLs."""
    if not targets:
        return "• <i>No stream targets configured</i>"
    lines: list[str] = []
    for target in targets:
        safe_label = html.escape(target.label)
        if target.watch_url:
            safe_url = html.escape(target.watch_url)
            lines.append(f"• <b>{safe_label}:</b> {safe_url}")
        else:
            lines.append(f"• <b>{safe_label}:</b> <i>(Live link not set — use @handle=key in Secret)</i>")
    return "\n".join(lines)


def notify_preparing(targets: list[StreamTarget] | None = None, test_notice: bool = False) -> bool:
    """Send pre-stream notification with live watch links before downloading/streaming starts."""
    if targets is None:
        channel_filter = (os.getenv("INPUT_CHANNELS") or os.getenv("STREAM_CHANNELS") or "").strip() or None
        targets = parse_stream_targets(
            yt_stream_key=os.getenv("YT_STREAM_KEY") or os.getenv("STREAM_KEY"),
            twitch_stream_key=os.getenv("TWITCH_STREAM_KEY"),
            multistream_rtmp_url=os.getenv("MULTISTREAM_RTMP_URL"),
            channel_filter=channel_filter,
        )
    links_block = format_target_links_html(targets)
    if test_notice:
        header = "🧪 <b>YOUTUBE LIVE STREAM TEST STARTING</b>"
        sub = "YouTube पे 2 मिनट की test live stream शुरू की जा रही है (test पूरा होते ही अपने आप बंद हो जाएगी)।"
    else:
        header = "⏳ <b>LIVE STREAM PREPARING (Going Live Soon)</b>"
        sub = "📥 Fetching video &amp; settings from Telegram..."

    msg = (
        f"{header}\n"
        f"{sub}\n"
        f"🔗 <b>Live Links:</b>\n{links_block}\n"
        f"🕒 <b>Time:</b> {html.escape(format_ist())}"
    )
    return send_telegram_message(msg)


def notify_paused() -> bool:
    msg = (
        "⏸️ <b>LIVE STREAM PAUSED / SKIPPED</b>\n"
        "Scheduled stream was skipped because <code>/pause</code> is active in Telegram.\n"
        "Send <code>/resume</code> in the group to re-enable daily 6:00 PM IST streams.\n"
        f"🕒 <b>Time:</b> {html.escape(format_ist())}"
    )
    return send_telegram_message(msg)


def notify_started(
    video_name: str,
    size_mb: float,
    targets: list[StreamTarget],
    duration_seconds: int,
    mode_label: str,
    selection_reason: str,
    loops: int | None = None,
    calculated_loops: int | None = None,
    video_duration: float = 0.0,
    resolution: str = "",
    title: str | None = None,
    thumbnail_path: Path | None = None,
    test_notice: bool = False,
    dry_run: bool = False,
    continuous_24x7: bool = False,
) -> bool:
    if dry_run:
        prefix = "🧪 <b>DRY RUN — STREAM READY</b>"
    elif test_notice:
        prefix = "🧪🔴 <b>YOUTUBE TEST LIVE STARTED (2 MIN)</b>"
    else:
        prefix = "🔴 <b>LIVE STREAM STARTED</b>"

    links_block = format_target_links_html(targets) if targets else "• <i>Dry-Run (no RTMP keys set)</i>"
    if loops:
        loop_text = f"{loops}x repeat (auto-stop after {loops} plays)"
    elif calculated_loops:
        loop_text = f"~{calculated_loops}x loops to fill {format_duration(duration_seconds)}"
    else:
        loop_text = f"Continuous ({format_duration(duration_seconds)})"

    start_dt = now_ist()
    est_end_dt = start_dt + timedelta(seconds=duration_seconds)

    details: list[str] = [prefix]
    if title:
        details.append(f"🏷️ <b>Title:</b> {html.escape(title[:90])}")
    vid_extra = f"{size_mb:.1f} MB"
    if video_duration > 0:
        vid_extra += f", {format_duration(int(round(video_duration)))}"
    if resolution:
        vid_extra += f", {resolution}"
    details.append(f"🎬 <b>Video:</b> <code>{html.escape(video_name)}</code> ({html.escape(vid_extra)})")
    details.append(f"🔗 <b>Live Links:</b>\n{links_block}")
    details.append(f"🔁 <b>Loop Plan:</b> {html.escape(loop_text)}")
    details.append(f"⚙️ <b>Mode:</b> {html.escape(mode_label)}")
    details.append(f"🎯 <b>Selection:</b> {html.escape(selection_reason)}")
    details.append(f"🕒 <b>Started:</b> {html.escape(format_ist(start_dt))}")
    if not loops:
        end_label = "Next 5h Relay At" if continuous_24x7 and not dry_run and not test_notice else "Scheduled End"
        details.append(f"🏁 <b>{end_label}:</b> {html.escape(format_ist(est_end_dt))}")
    if continuous_24x7 and not dry_run and not test_notice:
        details.append("⏰ <b>24/7 Auto-Relay:</b> ON (auto-restarts next 5h stream when finished)")

    msg = "\n".join(details)
    if thumbnail_path and thumbnail_path.exists():
        return send_telegram_photo(thumbnail_path, msg)
    return send_telegram_message(msg)


def notify_heartbeat(video_name: str, elapsed_seconds: int, remaining_seconds: int) -> bool:
    msg = (
        "💓 <b>LIVE STREAM HEARTBEAT</b>\n"
        f"🎬 <b>Video:</b> <code>{html.escape(video_name)}</code>\n"
        f"⏱️ <b>Running For:</b> {html.escape(format_duration(elapsed_seconds))}\n"
        f"⏳ <b>Remaining:</b> {html.escape(format_duration(remaining_seconds))}\n"
        f"🕒 <b>Time:</b> {html.escape(format_ist())}"
    )
    return send_telegram_message(msg)


def notify_ended(
    video_name: str,
    runtime_seconds: int,
    targets: list[StreamTarget] | None = None,
    test_notice: bool = False,
    dry_run: bool = False,
    continuous_24x7: bool = False,
) -> bool:
    if dry_run:
        header = "🧪 <b>DRY RUN COMPLETED</b>"
    elif test_notice:
        header = "✅ <b>YOUTUBE LIVE TEST ENDED CLEANLY</b>"
    else:
        header = "✅ <b>LIVE STREAM ENDED CLEANLY</b>"

    links_line = ""
    if targets:
        links_line = f"\n🔗 <b>Streamed To:</b>\n{format_target_links_html(targets)}"
    relay_line = ""
    if continuous_24x7 and not dry_run and not test_notice:
        relay_line = "\n🔁 <b>24/7 Auto-Relay:</b> Starting next 5h live stream automatically..."
    msg = (
        f"{header}\n"
        f"🎬 <b>Video:</b> <code>{html.escape(video_name)}</code>"
        f"{links_line}\n"
        f"⏱️ <b>Total Runtime:</b> {html.escape(format_duration(runtime_seconds))}\n"
        f"🕒 <b>Ended:</b> {html.escape(format_ist())}"
        f"{relay_line}"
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
        choices=["preparing", "downloading", "paused", "started", "ended", "error", "warning", "custom"],
        help="Notification event type",
    )
    parser.add_argument("--message", default="", help="Reason or custom message text")
    parser.add_argument("--video", default="input_video.mp4", help="Video filename")
    parser.add_argument("--runtime", type=int, default=0, help="Runtime in seconds")
    args = parser.parse_args()

    test_notice = parse_bool(os.getenv("INPUT_TEST_NOTICE"), default=False)

    if args.event in {"preparing", "downloading"}:
        notify_preparing(test_notice=test_notice)
    elif args.event == "paused":
        notify_paused()
    elif args.event == "ended":
        notify_ended(args.video, args.runtime, test_notice=test_notice)
    elif args.event == "error":
        notify_error(args.message or "Unknown workflow failure. Check GitHub Actions logs.")
    elif args.event == "warning":
        notify_warning(args.message or "Stream experienced a transient warning.")
    elif args.event == "custom":
        if args.message:
            send_telegram_message(args.message)
    elif args.event == "started":
        targets = parse_stream_targets(
            yt_stream_key=os.getenv("YT_STREAM_KEY") or os.getenv("STREAM_KEY"),
            twitch_stream_key=os.getenv("TWITCH_STREAM_KEY"),
            multistream_rtmp_url=os.getenv("MULTISTREAM_RTMP_URL"),
        )
        notify_started(
            video_name=args.video,
            size_mb=0.0,
            targets=targets,
            duration_seconds=args.runtime or 14400,
            mode_label="Standard",
            selection_reason="CLI trigger",
            test_notice=test_notice,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
