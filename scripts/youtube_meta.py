"""Thumbnail frame extraction (FFmpeg) & YouTube Data API v3 broadcast sync, auto-live transition, & health check."""

from __future__ import annotations

import argparse
import html
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import requests
from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from scripts.notify import send_telegram_message  # noqa: E402

load_dotenv()

YT_API_BASE = "https://www.googleapis.com/youtube/v3"


def extract_thumbnail(
    video_path: Path,
    output_path: Path,
    video_duration_seconds: float,
) -> Path | None:
    """Extract a sharp frame at ~15% into the video without any text overlay."""
    if not video_path.exists():
        return None

    if video_duration_seconds > 4.0:
        seek_ts = min(video_duration_seconds * 0.15, max(1.0, video_duration_seconds - 1.0))
    else:
        seek_ts = 0.5

    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-ss",
        f"{seek_ts:.2f}",
        "-i",
        str(video_path),
        "-frames:v",
        "1",
        "-q:v",
        "2",
        str(output_path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode == 0 and output_path.exists() and output_path.stat().st_size > 0:
        print(f"[thumb] Extracted clean thumbnail at {seek_ts:.1f}s -> {output_path}")
        return output_path

    print(f"[thumb] Warning: thumbnail extraction failed: {proc.stderr.strip()}")
    return None


def _get_youtube_access_token(client_id: str, client_secret: str, refresh_token: str) -> str:
    resp = requests.post(
        "https://oauth2.googleapis.com/token",
        data={
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        },
        timeout=20,
    )
    data = resp.json()
    if not resp.ok or not data.get("access_token"):
        err = data.get("error_description") or data.get("error") or resp.text
        raise RuntimeError(f"YouTube OAuth refresh failed: {err}")
    return str(data["access_token"])


def _find_target_broadcast(headers: dict[str, str]) -> dict[str, Any] | None:
    """Return the active or most recent upcoming YouTube Live broadcast."""
    for status in ("active", "upcoming"):
        resp = requests.get(
            f"{YT_API_BASE}/liveBroadcasts",
            headers=headers,
            params={
                "part": "id,snippet,status,contentDetails",
                "broadcastStatus": status,
                "maxResults": 5,
            },
            timeout=20,
        )
        if resp.ok:
            items = resp.json().get("items") or []
            if items:
                return dict(items[0])
    return None


def _fetch_stream_health(headers: dict[str, str], bound_stream_id: str | None) -> dict[str, str]:
    if not bound_stream_id:
        return {"stream_status": "unknown", "health_status": "unknown"}
    resp = requests.get(
        f"{YT_API_BASE}/liveStreams",
        headers=headers,
        params={"part": "id,status", "id": bound_stream_id},
        timeout=20,
    )
    if not resp.ok:
        return {"stream_status": "unknown", "health_status": "unknown"}
    items = resp.json().get("items") or []
    if not items:
        return {"stream_status": "not_found", "health_status": "unknown"}
    st = items[0].get("status") or {}
    return {
        "stream_status": str(st.get("streamStatus") or "unknown"),
        "health_status": str((st.get("healthStatus") or {}).get("status") or "unknown"),
    }


def _transition_broadcast(headers: dict[str, str], broadcast_id: str, target_status: str) -> str | None:
    resp = requests.post(
        f"{YT_API_BASE}/liveBroadcasts/transition",
        headers=headers,
        params={"broadcastStatus": target_status, "id": broadcast_id, "part": "id,status"},
        timeout=20,
    )
    if resp.ok:
        return str((resp.json().get("status") or {}).get("lifeCycleStatus") or target_status)
    print(f"[youtube-api] Transition to '{target_status}' note: {resp.text[:300]}")
    return None


def apply_youtube_metadata(
    title: str | None = None,
    description: str | None = None,
    hashtags: list[str] | None = None,
    thumbnail_path: Path | None = None,
    auto_transition: bool = True,
    notify_telegram: bool = False,
) -> dict[str, Any]:
    """Check YouTube Live status, auto-transition to live if ready, update metadata/thumbnail, and report link."""
    client_id = (os.getenv("YOUTUBE_CLIENT_ID") or "").strip()
    client_secret = (os.getenv("YOUTUBE_CLIENT_SECRET") or "").strip()
    refresh_token = (os.getenv("YOUTUBE_REFRESH_TOKEN") or "").strip()

    if not (client_id and client_secret and refresh_token):
        return {
            "applied": False,
            "reason": "YouTube OAuth secrets not set (stream runs via RTMP key)",
        }

    try:
        access_token = _get_youtube_access_token(client_id, client_secret, refresh_token)
        headers = {"Authorization": f"Bearer {access_token}"}

        broadcast = _find_target_broadcast(headers)
        if not broadcast:
            return {
                "applied": False,
                "reason": "No active or upcoming YouTube Live broadcast found yet",
            }

        broadcast_id = broadcast["id"]
        snippet = dict(broadcast.get("snippet") or {})
        status_obj = dict(broadcast.get("status") or {})
        life_cycle = str(status_obj.get("lifeCycleStatus") or "unknown")
        bound_stream_id = (broadcast.get("contentDetails") or {}).get("boundStreamId")
        health = _fetch_stream_health(headers, bound_stream_id)
        stream_status = health["stream_status"]

        # If ingest is active in YouTube Studio but Auto-Start was OFF, transition testing/ready -> live
        if auto_transition and stream_status == "active" and life_cycle in {"ready", "testing"}:
            if life_cycle == "ready":
                new_lc = _transition_broadcast(headers, broadcast_id, "testing")
                if new_lc:
                    life_cycle = new_lc
                    time.sleep(5)
            if life_cycle in {"testing", "ready"}:
                new_lc = _transition_broadcast(headers, broadcast_id, "live")
                if new_lc:
                    life_cycle = new_lc

        updated_text = False
        if title:
            snippet["title"] = title[:100]
            updated_text = True

        if description or hashtags:
            desc_parts = [description or snippet.get("description") or ""]
            if hashtags:
                tags_line = " ".join(hashtags)
                if tags_line not in desc_parts[0]:
                    desc_parts.append(tags_line)
            snippet["description"] = "\n\n".join(p for p in desc_parts if p).strip()[:5000]
            updated_text = True

        if updated_text:
            put_resp = requests.put(
                f"{YT_API_BASE}/liveBroadcasts",
                headers={**headers, "Content-Type": "application/json"},
                params={"part": "snippet"},
                json={"id": broadcast_id, "snippet": snippet},
                timeout=20,
            )
            if not put_resp.ok:
                print(f"[youtube-api] Warning: broadcast metadata update failed: {put_resp.text}")

        thumb_uploaded = False
        if thumbnail_path and thumbnail_path.exists():
            mime = "image/png" if thumbnail_path.suffix.lower() == ".png" else "image/jpeg"
            with thumbnail_path.open("rb") as img_fh:
                thumb_resp = requests.post(
                    "https://www.googleapis.com/upload/youtube/v3/thumbnails/set",
                    headers={**headers, "Content-Type": mime},
                    params={"videoId": broadcast_id},
                    data=img_fh.read(),
                    timeout=30,
                )
            if thumb_resp.ok:
                thumb_uploaded = True
                print(f"[youtube-api] Uploaded thumbnail to broadcast {broadcast_id}")
            else:
                print(f"[youtube-api] Warning: thumbnail upload failed: {thumb_resp.text}")

        watch_url = f"https://www.youtube.com/watch?v={broadcast_id}"
        result = {
            "applied": True,
            "broadcast_id": broadcast_id,
            "watch_url": watch_url,
            "life_cycle_status": life_cycle,
            "stream_status": stream_status,
            "health_status": health["health_status"],
            "title": snippet.get("title") or "",
            "thumbnail_uploaded": thumb_uploaded,
        }
        print(
            f"[youtube-api] Verified broadcast {broadcast_id}: lifecycle={life_cycle}, "
            f"stream={stream_status}, health={health['health_status']}, url={watch_url}"
        )

        if notify_telegram:
            send_telegram_message(
                "📺 <b>YOUTUBE LIVE VERIFIED</b>\n"
                f"🔗 <b>Watch Link:</b> {html.escape(watch_url)}\n"
                f"📡 <b>Broadcast Status:</b> <code>{html.escape(life_cycle)}</code> "
                f"(Ingest: <code>{html.escape(stream_status)}</code> / {html.escape(health['health_status'])})\n"
                f"🏷️ <b>Title:</b> {html.escape(str(snippet.get('title') or '(Default)')[:90])}\n"
                f"🖼️ <b>Thumbnail Updated:</b> {'Yes' if thumb_uploaded else 'No'}"
            )
        return result
    except Exception as exc:
        print(f"[youtube-api] Warning: metadata/status check skipped ({exc})")
        return {"applied": False, "reason": str(exc)}


def main() -> int:
    parser = argparse.ArgumentParser(description="Check/update YouTube Live broadcast via YouTube Data API v3.")
    parser.add_argument("--check", action="store_true", help="Verify live broadcast & stream status")
    parser.add_argument("--notify", action="store_true", help="Send verified link/status to Telegram")
    parser.add_argument("--title", default=None, help="Optional broadcast title")
    parser.add_argument("--desc", default=None, help="Optional broadcast description")
    parser.add_argument("--thumb", default=None, help="Optional thumbnail path")
    args = parser.parse_args()

    res = apply_youtube_metadata(
        title=args.title,
        description=args.desc,
        thumbnail_path=Path(args.thumb) if args.thumb else None,
        auto_transition=True,
        notify_telegram=args.notify,
    )
    print(res)
    return 0 if res.get("applied") else 1


if __name__ == "__main__":
    raise SystemExit(main())
