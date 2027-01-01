"""Lightweight Telegram watcher & 24/7 watchdog for AutoLive Main and Bhakti channels."""

from __future__ import annotations

import html
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import requests
from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from scripts.common import parse_telegram_commands  # noqa: E402
from scripts.fetch_video import _fetch_updates_and_pinned, load_state  # noqa: E402
from scripts.notify import send_telegram_message  # noqa: E402
from scripts.relay_next import dispatch_workflow  # noqa: E402

load_dotenv()

WATCHER_STATE_PATH = Path("watcher_state.json")
ACTIVE_STATUSES = {"queued", "in_progress", "waiting", "pending"}
RESTART_COMMANDS = {"/restart", "/switch", "/now"}
PAUSE_COMMANDS = {"/pause", "/stop"}
DISPATCH_COOLDOWN_SECONDS = 120


def _extract_latest_cmd_ids(messages: list[dict[str, Any]]) -> tuple[int | None, int | None]:
    latest_restart: int | None = None
    latest_pause: int | None = None
    for msg in messages:
        if msg.get("is_bot"):
            continue
        text = (msg.get("text") or "").strip()
        if not text.startswith("/"):
            continue
        cmd = text.split(None, 1)[0].split("@", 1)[0].lower()
        msg_id = int(msg["id"])
        if cmd in RESTART_COMMANDS:
            latest_restart = msg_id
        elif cmd in PAUSE_COMMANDS:
            latest_pause = msg_id
    return latest_restart, latest_pause


def evaluate_channel_action(
    *,
    channel_key: str,
    resolved: dict[str, Any],
    channel_state: dict[str, Any],
    watcher_channel_state: dict[str, Any],
    active_run_ids: list[int],
    latest_restart_cmd_id: int | None = None,
    latest_pause_cmd_id: int | None = None,
    now_ts: float | None = None,
) -> dict[str, Any]:
    """Pure decision engine for whether to start, restart, cancel, or leave a channel alone."""
    now = now_ts if now_ts is not None else time.time()
    settings = resolved.get("settings") or {}
    paused = bool(settings.get("paused", False))
    continuous = bool(settings.get("continuous_24x7", True))
    selected_video = resolved.get("selected_video")
    latest_video_id = int(selected_video["message_id"]) if selected_video and selected_video.get("message_id") else None

    prev_cmd_id = int(watcher_channel_state.get("last_cmd_id") or 0)
    prev_video_id = int(watcher_channel_state.get("last_dispatched_video_id") or 0)
    state_video_id = int(channel_state.get("selected_msg_id") or 0)
    known_video_id = max(prev_video_id, state_video_id)
    last_dispatch_ts = float(watcher_channel_state.get("last_dispatch_ts") or 0.0)

    if paused:
        if active_run_ids and latest_pause_cmd_id and latest_pause_cmd_id > prev_cmd_id:
            return {
                "action": "cancel_paused",
                "reason": "Paused via Telegram command while run active.",
                "video_id": latest_video_id,
                "cmd_id": latest_pause_cmd_id,
            }
        return {
            "action": "noop",
            "reason": f"{channel_key}: paused via Telegram (/pause).",
            "video_id": latest_video_id,
            "cmd_id": latest_pause_cmd_id or prev_cmd_id,
        }

    new_video_uploaded = latest_video_id is not None and latest_video_id > known_video_id
    restart_requested = latest_restart_cmd_id is not None and latest_restart_cmd_id > prev_cmd_id

    if active_run_ids:
        # Cancel active older loop and immediately switch when a genuinely new video or /restart arrives
        if restart_requested:
            return {
                "action": "restart",
                "reason": "Telegram /restart command received.",
                "video_id": latest_video_id,
                "cmd_id": latest_restart_cmd_id,
                "continuous": continuous,
            }
        if new_video_uploaded and (known_video_id > 0 or bool(watcher_channel_state.get("initialized"))):
            return {
                "action": "restart_new_video",
                "reason": f"New video msg #{latest_video_id} uploaded (previous #{known_video_id}).",
                "video_id": latest_video_id,
                "cmd_id": prev_cmd_id,
                "continuous": continuous,
            }
        return {
            "action": "noop",
            "reason": f"{channel_key}: active run(s) {active_run_ids} healthy; recording current video #{latest_video_id}.",
            "video_id": latest_video_id,
            "cmd_id": prev_cmd_id,
        }

    # No active runs right now
    if (now - last_dispatch_ts) < DISPATCH_COOLDOWN_SECONDS:
        return {
            "action": "noop",
            "reason": f"{channel_key}: within {DISPATCH_COOLDOWN_SECONDS}s dispatch cooldown.",
            "video_id": latest_video_id,
            "cmd_id": prev_cmd_id,
        }

    if latest_video_id is None:
        return {
            "action": "noop",
            "reason": f"{channel_key}: no video found in Telegram yet.",
            "video_id": None,
            "cmd_id": prev_cmd_id,
        }

    if new_video_uploaded or restart_requested or continuous:
        action = "start_new_video" if new_video_uploaded else "start_relay"
        return {
            "action": action,
            "reason": (
                f"New Telegram video msg #{latest_video_id} ready."
                if new_video_uploaded
                else ("Manual /restart requested." if restart_requested else "24/7 guard keeping 5h live active.")
            ),
            "video_id": latest_video_id,
            "cmd_id": max(prev_cmd_id, latest_restart_cmd_id or 0),
            "continuous": continuous,
        }

    return {
        "action": "noop",
        "reason": f"{channel_key}: idle with 24/7 off and no new video.",
        "video_id": latest_video_id,
        "cmd_id": prev_cmd_id,
    }


def _list_active_runs(repo: str, workflow: str, gh_token: str) -> list[int]:
    url = f"https://api.github.com/repos/{repo}/actions/workflows/{workflow}/runs?per_page=8"
    headers = {
        "Authorization": f"Bearer {gh_token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    resp = requests.get(url, headers=headers, timeout=20)
    resp.raise_for_status()
    runs = resp.json().get("workflow_runs") or []
    return [int(r["id"]) for r in runs if r.get("status") in ACTIVE_STATUSES]


def _cancel_run(repo: str, run_id: int, gh_token: str) -> bool:
    url = f"https://api.github.com/repos/{repo}/actions/runs/{run_id}/cancel"
    headers = {
        "Authorization": f"Bearer {gh_token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    resp = requests.post(url, headers=headers, timeout=20)
    return resp.status_code in {202, 204}


def process_channel(
    *,
    channel_key: str,
    channel_tag: str,
    workflow: str,
    bot_token: str,
    chat_id: str,
    state_path: Path,
    watcher_state: dict[str, Any],
    repo: str,
    gh_token: str,
    ref: str,
) -> None:
    if not bot_token or not chat_id:
        print(f"[watch:{channel_key}] Skipping: bot token or chat ID not configured.")
        return

    channel_state = load_state(state_path)
    w_ch = watcher_state.setdefault(channel_key, {})

    # Peek at Telegram WITHOUT consuming offset so fetch_video.py keeps all updates
    msgs, _ = _fetch_updates_and_pinned(bot_token, chat_id, offset=None)
    resolved = parse_telegram_commands(msgs, initial_state=channel_state)
    latest_restart_cmd_id, latest_pause_cmd_id = _extract_latest_cmd_ids(msgs)
    active_run_ids = _list_active_runs(repo, workflow, gh_token)

    decision = evaluate_channel_action(
        channel_key=channel_key,
        resolved=resolved,
        channel_state=channel_state,
        watcher_channel_state=w_ch,
        active_run_ids=active_run_ids,
        latest_restart_cmd_id=latest_restart_cmd_id,
        latest_pause_cmd_id=latest_pause_cmd_id,
    )
    action = decision["action"]
    print(f"[watch:{channel_key}] decision={action} | {decision['reason']}")

    w_ch["initialized"] = True
    if decision.get("cmd_id"):
        w_ch["last_cmd_id"] = max(int(w_ch.get("last_cmd_id") or 0), int(decision["cmd_id"]))

    if action == "noop":
        if active_run_ids and decision.get("video_id"):
            w_ch["last_dispatched_video_id"] = max(
                int(w_ch.get("last_dispatched_video_id") or 0),
                int(decision["video_id"]),
            )
        return

    tag_prefix = f"<b>[{channel_tag}]</b>\n" if channel_tag else ""

    if action == "cancel_paused":
        for rid in active_run_ids:
            _cancel_run(repo, rid, gh_token)
        send_telegram_message(
            f"{tag_prefix}⏸️ <b>24/7 Live Stream Stopped</b>\nPaused via Telegram command.",
            bot_token=bot_token,
            chat_id=chat_id,
        )
        return

    if action in {"restart", "restart_new_video"}:
        for rid in active_run_ids:
            _cancel_run(repo, rid, gh_token)
        time.sleep(3)

    continuous_flag = "true" if decision.get("continuous", True) else "false"
    ok, dispatch_msg = dispatch_workflow(
        repo=repo,
        workflow=workflow,
        gh_token=gh_token,
        ref=ref,
        inputs={"continuous_24x7": continuous_flag},
    )
    print(f"[watch:{channel_key}] {dispatch_msg}")

    if ok:
        if decision.get("video_id"):
            w_ch["last_dispatched_video_id"] = int(decision["video_id"])
        w_ch["last_dispatch_ts"] = time.time()

        if action in {"start_new_video", "restart_new_video"}:
            vid_name = (resolved.get("selected_video") or {}).get("filename") or "New Video"
            send_telegram_message(
                f"{tag_prefix}🚀 <b>New Video Detected on Telegram!</b>\n"
                f"🎬 <b>Video:</b> <code>{html.escape(str(vid_name))}</code>\n"
                "⏳ Starting 5-hour live stream now (24/7 Auto-Relay ON)...",
                bot_token=bot_token,
                chat_id=chat_id,
            )


def main() -> int:
    repo = (os.getenv("GITHUB_REPOSITORY") or "").strip()
    gh_token = (os.getenv("GH_TOKEN") or os.getenv("GITHUB_TOKEN") or "").strip()
    ref = (os.getenv("GITHUB_REF_NAME") or "main").strip()

    if not repo or not gh_token:
        raise RuntimeError("GITHUB_REPOSITORY and GH_TOKEN are required.")

    watcher_state = load_state(WATCHER_STATE_PATH)

    channels = [
        {
            "key": "main",
            "tag": "",
            "workflow": "auto_live.yml",
            "bot_token": (os.getenv("TG_BOT_TOKEN") or "").strip(),
            "chat_id": (os.getenv("TG_CHAT_ID") or "").strip(),
            "state_path": Path("state.json"),
        },
        {
            "key": "bhakti",
            "tag": "🙏 Bhakti Channel",
            "workflow": "bhakti_live.yml",
            "bot_token": (os.getenv("BHAKTI_TG_BOT_TOKEN") or "").strip(),
            "chat_id": (os.getenv("BHAKTI_TG_CHAT_ID") or "").strip(),
            "state_path": Path("state_bhakti.json"),
        },
    ]

    for ch in channels:
        try:
            process_channel(
                channel_key=ch["key"],
                channel_tag=ch["tag"],
                workflow=ch["workflow"],
                bot_token=ch["bot_token"],
                chat_id=ch["chat_id"],
                state_path=ch["state_path"],
                watcher_state=watcher_state,
                repo=repo,
                gh_token=gh_token,
                ref=ref,
            )
        except Exception as exc:
            print(f"[watch:{ch['key']}] Error checking channel: {exc}", file=sys.stderr)

    WATCHER_STATE_PATH.write_text(json.dumps(watcher_state, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
