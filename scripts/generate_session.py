"""One-time helper to generate a Telethon TG_SESSION_STRING and discover Chat IDs.

Run locally on PC, Mac, Linux, or Termux:
    pip install telethon python-dotenv
    python scripts/generate_session.py
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from telethon import TelegramClient
from telethon.sessions import StringSession

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

load_dotenv()


async def main_async() -> int:
    print("=" * 64)
    print("AutoLive Telethon Session String Generator")
    print("=" * 64)
    print("Get TG_API_ID & TG_API_HASH from: https://my.telegram.org\n")

    raw_api_id = (os.getenv("TG_API_ID") or input("Enter TG_API_ID: ")).strip()
    api_hash = (os.getenv("TG_API_HASH") or input("Enter TG_API_HASH: ")).strip()

    if not raw_api_id.isdigit() or not api_hash:
        print("Error: TG_API_ID must be a number and TG_API_HASH cannot be empty.")
        return 1

    api_id = int(raw_api_id)

    async with TelegramClient(StringSession(), api_id, api_hash) as client:
        session_str = client.session.save()

        print("\n" + "=" * 64)
        print("SUCCESS! Copy the TG_SESSION_STRING below into GitHub Secrets:")
        print("=" * 64)
        print(f"\n{session_str}\n")
        print("=" * 64)
        print("⚠️  KEEP THIS SECRET! Anyone with this string can access your Telegram.")
        print("=" * 64)

        print("\nRecent Groups & Channels (copy the Chat ID for TG_SOURCE_CHAT_ID):")
        print("-" * 64)
        count = 0
        async for dialog in client.iter_dialogs(limit=30):
            if dialog.is_group or dialog.is_channel:
                kind = "Channel" if dialog.is_channel and not dialog.is_group else "Group"
                print(f"  [{kind}] {dialog.name:<32} -> {dialog.id}")
                count += 1
        if count == 0:
            print("  (No groups or channels found in your recent dialogs.)")
        print("-" * 64)

    return 0


def main() -> int:
    try:
        return asyncio.run(main_async())
    except KeyboardInterrupt:
        print("\nCancelled.")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
