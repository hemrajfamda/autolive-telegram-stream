"""Thumbnail frame extraction (FFmpeg) and optional YouTube Data API v3 broadcast metadata updater."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

import requests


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


def apply_youtube_metadata(
    title: str | None = None,
    description: str | None = None,
    hashtags: list[str] | None = None,
    thumbnail_path: Path | None = None,
) -> dict[str, Any]:
    """Update active/upcoming YouTube Live Broadcast title, description, tags, and thumbnail."""
    client_id = (os.getenv("YOUTUBE_CLIENT_ID") or "").strip()
    client_secret = (os.getenv("YOUTUBE_CLIENT_SECRET") or "").strip()
    refresh_token = (os.getenv("YOUTUBE_REFRESH_TOKEN") or "").strip()

    if not (client_id and client_secret and refresh_token):
        return {
            "applied": False,
            "reason": "YouTube OAuth secrets not set (stream runs via RTMP key)",
        }

    if not (title or description or hashtags or (thumbnail_path and thumbnail_path.exists())):
        return {
            "applied": False,
            "reason": "No custom title/description/thumbnail to update",
        }

    try:
        access_token = _get_youtube_access_token(client_id, client_secret, refresh_token)
        headers = {"Authorization": f"Bearer {access_token}"}

        broadcast = None
        for status in ("active", "upcoming"):
            resp = requests.get(
                "https://www.googleapis.com/youtube/v3/liveBroadcasts",
                headers=headers,
                params={"part": "id,snippet,status", "broadcastStatus": status, "maxResults": 1},
                timeout=20,
            )
            if resp.ok:
                items = resp.json().get("items") or []
                if items:
                    broadcast = items[0]
                    break

        if not broadcast:
            return {
                "applied": False,
                "reason": "No active or upcoming YouTube Live broadcast found yet",
            }

        broadcast_id = broadcast["id"]
        snippet = dict(broadcast.get("snippet") or {})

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
                "https://www.googleapis.com/youtube/v3/liveBroadcasts",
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

        return {
            "applied": True,
            "broadcast_id": broadcast_id,
            "watch_url": f"https://www.youtube.com/watch?v={broadcast_id}",
            "thumbnail_uploaded": thumb_uploaded,
        }
    except Exception as exc:
        print(f"[youtube-api] Warning: metadata update skipped ({exc})")
        return {"applied": False, "reason": str(exc)}
