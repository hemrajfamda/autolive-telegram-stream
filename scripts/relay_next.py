"""Self-relay script to immediately queue the next 5-hour live stream cycle (24/7 mode)."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

import requests
from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from scripts.common import (  # noqa: E402
    get_telegram_bot_token,
    get_telegram_chat_id,
    parse_bool,
    parse_telegram_commands,
)
from scripts.fetch_video import _fetch_updates_and_pinned, load_state  # noqa: E402
from scripts.notify import send_telegram_message  # noqa: E402

load_dotenv()


def should_relay_next(
    meta: dict[str, Any],
    state: dict[str, Any],
    input_continuous: str | None = None,
    latest_tg_settings: dict[str, Any] | None = None,
) -> tuple[bool, str]:
    """Determine whether the workflow should immediately queue the next 5h cycle."""
    if parse_bool(os.getenv("DRY_RUN"), default=False):
        return False, "Dry-run mode does not auto-relay."
    if parse_bool(os.getenv("INPUT_TEST_NOTICE"), default=False):
        return False, "2-minute test live stream does not auto-relay."

    if meta.get("paused"):
        return False, "Stream is paused via Telegram (/pause)."

    state_settings = state.get("settings") or {}
    meta_settings = meta.get("settings") or {}

    if latest_tg_settings:
        if latest_tg_settings.get("paused"):
            return False, "Telegram /pause or /stop command received during stream."
        if latest_tg_settings.get("continuous_24x7") is False:
            return False, "Telegram /24x7 off received during stream."

    if state_settings.get("paused") or meta_settings.get("paused"):
        return False, "Paused in Telegram settings."

    if input_continuous is not None and str(input_continuous).strip() != "":
        if not parse_bool(input_continuous, default=True):
            return False, "Workflow dispatched with continuous_24x7=false."

    if meta_settings.get("continuous_24x7") is False or state_settings.get("continuous_24x7") is False:
        return False, "24/7 auto-relay is disabled (/24x7 off)."

    return True, "24/7 auto-relay is enabled."


def dispatch_workflow(
    repo: str,
    workflow: str,
    gh_token: str,
    ref: str = "main",
    inputs: dict[str, str] | None = None,
) -> tuple[bool, str]:
    """Trigger workflow_dispatch via GitHub Actions REST API."""
    url = f"https://api.github.com/repos/{repo}/actions/workflows/{workflow}/dispatches"
    headers = {
        "Authorization": f"Bearer {gh_token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    payload: dict[str, Any] = {"ref": ref}
    if inputs:
        payload["inputs"] = inputs

    resp = requests.post(url, headers=headers, json=payload, timeout=20)
    if resp.status_code in {201, 204}:
        return True, f"Dispatched {workflow} cleanly (HTTP {resp.status_code})."
    return False, f"GitHub dispatch failed (HTTP {resp.status_code}): {resp.text[:400]}"


def main() -> int:
    parser = argparse.ArgumentParser(description="Trigger the next 5h 24/7 live stream cycle.")
    parser.add_argument("--workflow", required=True, help="Workflow filename (e.g. auto_live.yml)")
    parser.add_argument("--meta", default="stream_meta.json", help="Stream metadata JSON path")
    parser.add_argument("--state", default="state.json", help="Persistent state JSON path")
    args = parser.parse_args()

    meta_path = Path(args.meta)
    state_path = Path(args.state)
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
    state = load_state(state_path)

    # Peek at Telegram for any /pause or /24x7 off sent while the 5h stream was running
    latest_tg_settings: dict[str, Any] | None = None
    bot_token = get_telegram_bot_token()
    chat_id = get_telegram_chat_id()
    if bot_token and chat_id:
        try:
            msgs, _ = _fetch_updates_and_pinned(bot_token, chat_id, offset=None)
            resolved = parse_telegram_commands(msgs, initial_state=state)
            latest_tg_settings = resolved.get("settings")
        except Exception as exc:
            print(f"[relay] Warning: could not peek Telegram updates ({exc}); continuing with saved state.")

    ok, reason = should_relay_next(
        meta=meta,
        state=state,
        input_continuous=os.getenv("INPUT_CONTINUOUS_24X7"),
        latest_tg_settings=latest_tg_settings,
    )
    if not ok:
        print(f"[relay] Skipping next 5h relay: {reason}")
        return 0

    repo = (os.getenv("GITHUB_REPOSITORY") or "").strip()
    gh_token = (os.getenv("GH_TOKEN") or os.getenv("GITHUB_TOKEN") or "").strip()
    ref = (os.getenv("GITHUB_REF_NAME") or "main").strip()

    if not repo or not gh_token:
        print("[relay] Warning: GITHUB_REPOSITORY or GH_TOKEN missing; watcher will handle relay.")
        return 0

    dispatched, msg = dispatch_workflow(
        repo=repo,
        workflow=args.workflow,
        gh_token=gh_token,
        ref=ref,
        inputs={"continuous_24x7": "true"},
    )
    print(f"[relay] {msg}")
    if not dispatched:
        send_telegram_message(
            f"⚠️ <b>24/7 Relay Notice:</b> Direct handoff returned <code>{msg}</code>. "
            "Watchdog will auto-start within 5 minutes."
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
