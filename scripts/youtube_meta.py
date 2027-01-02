"""Thumbnail frame extraction (FFmpeg) & YouTube Data API v3 broadcast sync, diagnostics, & auto-live."""

from __future__ import annotations

import argparse
import html
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests
from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from scripts.common import mask_token, parse_stream_targets  # noqa: E402
from scripts.notify import send_telegram_message  # noqa: E402

load_dotenv()

YT_API_BASE = "https://www.googleapis.com/youtube/v3"

DEFAULT_YT_TITLE = "24/7 Non-Stop Live Stream 🔴"
DEFAULT_YT_DESCRIPTION = (
    "Welcome to our 24/7 Non-Stop Live Stream!\n"
    "Enjoy continuous live streaming — like, share, and subscribe!"
)
DEFAULT_YT_HASHTAGS = ["#live", "#livestream", "#24x7live", "#streaming", "#youtube"]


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


def _find_matching_stream(headers: dict[str, str]) -> dict[str, Any] | None:
    """Find the liveStream matching YT_STREAM_KEY (or any currently active liveStream)."""
    yt_targets = parse_stream_targets(yt_stream_key=os.getenv("YT_STREAM_KEY") or os.getenv("STREAM_KEY"))
    configured_tokens = {t.secret_token for t in yt_targets if t.secret_token}

    resp = requests.get(
        f"{YT_API_BASE}/liveStreams",
        headers=headers,
        params={"part": "id,snippet,cdn,status", "mine": "true", "maxResults": 10},
        timeout=20,
    )
    if not resp.ok:
        return None
    streams = resp.json().get("items") or []
    for s in streams:
        ing_name = str(((s.get("cdn") or {}).get("ingestionInfo") or {}).get("streamName") or "")
        if ing_name and ing_name in configured_tokens:
            return dict(s)
    for s in streams:
        if (s.get("status") or {}).get("streamStatus") == "active":
            return dict(s)
    return None


def _create_and_bind_broadcast(
    headers: dict[str, str],
    stream_id: str,
    title: str,
    description: str,
) -> dict[str, Any] | None:
    """Create a public YouTube Live broadcast with auto-start/stop and bind it to stream_id."""
    start_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    create_payload = {
        "snippet": {
            "title": title[:100],
            "description": description[:5000],
            "scheduledStartTime": start_iso,
        },
        "status": {
            "privacyStatus": "public",
            "selfDeclaredMadeForKids": False,
        },
        "contentDetails": {
            "enableAutoStart": True,
            "enableAutoStop": True,
            "monitorStream": {"enableMonitorStream": False},
        },
    }
    create_resp = requests.post(
        f"{YT_API_BASE}/liveBroadcasts",
        headers={**headers, "Content-Type": "application/json"},
        params={"part": "snippet,status,contentDetails"},
        json=create_payload,
        timeout=20,
    )
    if not create_resp.ok:
        print(f"[youtube-api] Failed to create broadcast: {create_resp.text[:400]}")
        return None

    created = dict(create_resp.json())
    broadcast_id = created["id"]
    bind_resp = requests.post(
        f"{YT_API_BASE}/liveBroadcasts/bind",
        headers=headers,
        params={"id": broadcast_id, "streamId": stream_id, "part": "id,snippet,status,contentDetails"},
        timeout=20,
    )
    if not bind_resp.ok:
        print(f"[youtube-api] Failed to bind broadcast {broadcast_id} to {stream_id}: {bind_resp.text[:400]}")
        return created
    print(f"[youtube-api] Created & bound public broadcast {broadcast_id} -> stream {stream_id}")
    return dict(bind_resp.json())


def _find_target_broadcast(
    headers: dict[str, str],
    eff_title: str = DEFAULT_YT_TITLE,
    eff_description: str = DEFAULT_YT_DESCRIPTION,
) -> dict[str, Any] | None:
    """Return active/upcoming broadcast bound to our active stream, or create & bind one if missing."""
    all_broadcasts: list[dict[str, Any]] = []
    mine_resp = requests.get(
        f"{YT_API_BASE}/liveBroadcasts",
        headers=headers,
        params={
            "part": "id,snippet,status,contentDetails",
            "mine": "true",
            "maxResults": 15,
        },
        timeout=20,
    )
    if mine_resp.ok:
        for item in mine_resp.json().get("items") or []:
            lc = (item.get("status") or {}).get("lifeCycleStatus")
            if lc in {"live", "liveStarting", "testing", "testStarting", "ready", "created"}:
                all_broadcasts.append(dict(item))
    else:
        for status in ("active", "upcoming"):
            resp = requests.get(
                f"{YT_API_BASE}/liveBroadcasts",
                headers=headers,
                params={
                    "part": "id,snippet,status,contentDetails",
                    "broadcastStatus": status,
                    "maxResults": 10,
                },
                timeout=20,
            )
            if resp.ok:
                for item in resp.json().get("items") or []:
                    all_broadcasts.append(dict(item))

    matching_stream = _find_matching_stream(headers)
    if matching_stream:
        target_stream_id = matching_stream["id"]
        for bc in all_broadcasts:
            if (bc.get("contentDetails") or {}).get("boundStreamId") == target_stream_id:
                return bc
        created = _create_and_bind_broadcast(headers, target_stream_id, eff_title, eff_description)
        if created:
            return created

    return all_broadcasts[0] if all_broadcasts else None


def _fetch_stream_health(headers: dict[str, str], bound_stream_id: str | None) -> dict[str, Any]:
    if not bound_stream_id:
        return {"stream_status": "unknown", "health_status": "unknown", "issues": []}
    resp = requests.get(
        f"{YT_API_BASE}/liveStreams",
        headers=headers,
        params={"part": "id,status,cdn", "id": bound_stream_id},
        timeout=20,
    )
    if not resp.ok:
        return {"stream_status": "unknown", "health_status": "unknown", "issues": []}
    items = resp.json().get("items") or []
    if not items:
        return {"stream_status": "not_found", "health_status": "unknown", "issues": []}
    st = items[0].get("status") or {}
    health_obj = st.get("healthStatus") or {}
    ing = (items[0].get("cdn") or {}).get("ingestionInfo") or {}
    return {
        "stream_status": str(st.get("streamStatus") or "unknown"),
        "health_status": str(health_obj.get("status") or "unknown"),
        "issues": health_obj.get("configurationIssues") or [],
        "masked_stream_name": mask_token(str(ing.get("streamName") or "")),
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
    print(f"[youtube-api] Transition to '{target_status}' failed/note: {resp.text[:400]}")
    return None


def _enable_auto_start_if_needed(
    headers: dict[str, str],
    broadcast: dict[str, Any],
) -> bool:
    """Turn on enableAutoStart + enableAutoStop on upcoming broadcast if disabled."""
    cd = dict(broadcast.get("contentDetails") or {})
    if cd.get("enableAutoStart") is True:
        return True
    payload = {
        "id": broadcast["id"],
        "contentDetails": {
            "enableAutoStart": True,
            "enableAutoStop": True,
            "monitorStream": cd.get("monitorStream") or {"enableMonitorStream": False},
        },
    }
    resp = requests.put(
        f"{YT_API_BASE}/liveBroadcasts",
        headers={**headers, "Content-Type": "application/json"},
        params={"part": "contentDetails"},
        json=payload,
        timeout=20,
    )
    if resp.ok:
        print(f"[youtube-api] Enabled auto-start on broadcast {broadcast['id']}")
        return True
    print(f"[youtube-api] Could not enable auto-start on {broadcast['id']}: {resp.text[:300]}")
    return False


def diagnose_youtube_live() -> dict[str, Any]:
    """Inspect full YouTube channel, broadcasts, and liveStreams state (keys masked)."""
    client_id = (os.getenv("YOUTUBE_CLIENT_ID") or "").strip()
    client_secret = (os.getenv("YOUTUBE_CLIENT_SECRET") or "").strip()
    refresh_token = (os.getenv("YOUTUBE_REFRESH_TOKEN") or "").strip()

    if not (client_id and client_secret and refresh_token):
        return {"ok": False, "error": "Missing YOUTUBE_CLIENT_ID / YOUTUBE_CLIENT_SECRET / YOUTUBE_REFRESH_TOKEN"}

    access_token = _get_youtube_access_token(client_id, client_secret, refresh_token)
    headers = {"Authorization": f"Bearer {access_token}"}

    granted_scopes: list[str] = []
    try:
        ti_resp = requests.get(
            "https://oauth2.googleapis.com/tokeninfo",
            params={"access_token": access_token},
            timeout=15,
        )
        if ti_resp.ok:
            granted_scopes = str(ti_resp.json().get("scope") or "").split()
    except requests.RequestException:
        pass

    ch_resp = requests.get(
        f"{YT_API_BASE}/channels",
        headers=headers,
        params={"part": "id,snippet", "mine": "true"},
        timeout=20,
    )
    channels = []
    channels_error = None
    if ch_resp.ok:
        for ch in ch_resp.json().get("items") or []:
            sn = ch.get("snippet") or {}
            channels.append({
                "id": ch.get("id"),
                "title": sn.get("title"),
                "customUrl": sn.get("customUrl"),
            })
    else:
        channels_error = f"HTTP {ch_resp.status_code}: {ch_resp.text[:300]}"

    broadcasts: dict[str, list[dict[str, Any]]] = {}
    for b_status in ("active", "upcoming", "completed"):
        r = requests.get(
            f"{YT_API_BASE}/liveBroadcasts",
            headers=headers,
            params={"part": "id,snippet,status,contentDetails", "broadcastStatus": b_status, "maxResults": 5},
            timeout=20,
        )
        if not r.ok:
            broadcasts[b_status] = [{"error": f"HTTP {r.status_code}: {r.text[:300]}"}]
            continue
        rows = []
        for item in r.json().get("items") or []:
            sn = item.get("snippet") or {}
            st = item.get("status") or {}
            cd = item.get("contentDetails") or {}
            rows.append({
                "id": item.get("id"),
                "title": sn.get("title"),
                "lifeCycleStatus": st.get("lifeCycleStatus"),
                "privacyStatus": st.get("privacyStatus"),
                "boundStreamId": cd.get("boundStreamId"),
                "enableAutoStart": cd.get("enableAutoStart"),
                "enableAutoStop": cd.get("enableAutoStop"),
                "watch_url": f"https://www.youtube.com/watch?v={item.get('id')}",
            })
        broadcasts[b_status] = rows

    mine_r = requests.get(
        f"{YT_API_BASE}/liveBroadcasts",
        headers=headers,
        params={"part": "id,snippet,status,contentDetails", "mine": "true", "maxResults": 6},
        timeout=20,
    )
    if mine_r.ok:
        broadcasts["recent_mine"] = [
            {
                "id": item.get("id"),
                "title": (item.get("snippet") or {}).get("title"),
                "lifeCycleStatus": (item.get("status") or {}).get("lifeCycleStatus"),
                "privacyStatus": (item.get("status") or {}).get("privacyStatus"),
                "boundStreamId": (item.get("contentDetails") or {}).get("boundStreamId"),
                "enableAutoStart": (item.get("contentDetails") or {}).get("enableAutoStart"),
                "watch_url": f"https://www.youtube.com/watch?v={item.get('id')}",
            }
            for item in (mine_r.json().get("items") or [])
        ]

    streams_resp = requests.get(
        f"{YT_API_BASE}/liveStreams",
        headers=headers,
        params={"part": "id,snippet,cdn,status", "mine": "true", "maxResults": 10},
        timeout=20,
    )
    streams = []
    if streams_resp.ok:
        for s in streams_resp.json().get("items") or []:
            sn = s.get("snippet") or {}
            st = s.get("status") or {}
            ing = (s.get("cdn") or {}).get("ingestionInfo") or {}
            streams.append({
                "id": s.get("id"),
                "title": sn.get("title"),
                "masked_key": mask_token(str(ing.get("streamName") or "")),
                "streamStatus": st.get("streamStatus"),
                "healthStatus": (st.get("healthStatus") or {}).get("status"),
                "issues": (st.get("healthStatus") or {}).get("configurationIssues") or [],
            })
    else:
        streams = [{"error": f"HTTP {streams_resp.status_code}: {streams_resp.text[:300]}"}]

    yt_targets = parse_stream_targets(yt_stream_key=os.getenv("YT_STREAM_KEY") or os.getenv("STREAM_KEY"))
    configured_keys = [t.masked_url for t in yt_targets]

    return {
        "ok": True,
        "granted_scopes": granted_scopes,
        "has_full_youtube_scope": "https://www.googleapis.com/auth/youtube" in granted_scopes,
        "channels": channels,
        "channels_error": channels_error,
        "configured_yt_targets": configured_keys,
        "broadcasts": broadcasts,
        "streams": streams,
    }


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

    import re
    clean_title = re.sub(r"^(?:/set\s+)?title\s*=\s*", "", (title or "").strip(), flags=re.IGNORECASE).strip()
    eff_title = clean_title or DEFAULT_YT_TITLE
    eff_desc = (description or "").strip() or DEFAULT_YT_DESCRIPTION
    eff_tags = hashtags if hashtags else list(DEFAULT_YT_HASHTAGS)
    tags_line = " ".join(eff_tags)
    full_desc = f"{eff_desc}\n\n{tags_line}" if tags_line and tags_line not in eff_desc else eff_desc

    try:
        access_token = _get_youtube_access_token(client_id, client_secret, refresh_token)
        headers = {"Authorization": f"Bearer {access_token}"}

        broadcast = _find_target_broadcast(headers, eff_title=eff_title, eff_description=full_desc)
        if not broadcast:
            return {
                "applied": False,
                "reason": "No active or upcoming YouTube Live broadcast found yet",
            }

        broadcast_id = broadcast["id"]
        snippet = dict(broadcast.get("snippet") or {})
        status_obj = dict(broadcast.get("status") or {})
        life_cycle = str(status_obj.get("lifeCycleStatus") or "unknown")
        cd_obj = dict(broadcast.get("contentDetails") or {})
        bound_stream_id = cd_obj.get("boundStreamId")
        monitor_enabled = bool((cd_obj.get("monitorStream") or {}).get("enableMonitorStream", True))
        health = _fetch_stream_health(headers, bound_stream_id)
        stream_status = health["stream_status"]

        if life_cycle in {"ready", "created"}:
            _enable_auto_start_if_needed(headers, broadcast)

        # If ingest is active in YouTube Studio, transition directly to live when monitorStream is off
        if auto_transition and stream_status == "active" and life_cycle in {"ready", "testing"}:
            if life_cycle == "ready" and monitor_enabled:
                new_lc = _transition_broadcast(headers, broadcast_id, "testing")
                if new_lc:
                    life_cycle = new_lc
                    time.sleep(5)
            if life_cycle in {"testing", "ready"}:
                new_lc = _transition_broadcast(headers, broadcast_id, "live")
                if new_lc:
                    life_cycle = new_lc

        snippet["title"] = eff_title[:100]
        snippet["description"] = full_desc[:5000]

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
            "issues": health.get("issues") or [],
            "title": snippet.get("title") or "",
            "thumbnail_uploaded": thumb_uploaded,
        }
        print(
            f"[youtube-api] Verified broadcast {broadcast_id}: lifecycle={life_cycle}, "
            f"stream={stream_status}, health={health['health_status']}, url={watch_url}"
        )

        if notify_telegram:
            issues = health.get("issues") or []
            issues_line = f"\n⚠️ <b>YouTube Warning:</b> <code>{html.escape(str(issues[0]))}</code>" if issues else ""
            send_telegram_message(
                "📺 <b>YOUTUBE LIVE VERIFIED</b>\n"
                f"🔗 <b>Watch Link:</b> {html.escape(watch_url)}\n"
                f"📡 <b>Broadcast Status:</b> <code>{html.escape(life_cycle)}</code> "
                f"(Ingest: <code>{html.escape(stream_status)}</code> / {html.escape(str(health['health_status']))})\n"
                f"🏷️ <b>Title:</b> {html.escape(str(snippet.get('title') or '(Default)')[:90])}\n"
                f"🖼️ <b>Thumbnail Updated:</b> {'Yes' if thumb_uploaded else 'No'}"
                f"{issues_line}"
            )
        return result
    except Exception as exc:
        print(f"[youtube-api] Warning: metadata/status check skipped ({exc})")
        return {"applied": False, "reason": str(exc)}


def main() -> int:
    parser = argparse.ArgumentParser(description="Check/update YouTube Live broadcast via YouTube Data API v3.")
    parser.add_argument("--diagnose", action="store_true", help="Print full YouTube live diagnostics (keys masked)")
    parser.add_argument("--check", action="store_true", help="Verify & auto-transition live broadcast")
    parser.add_argument("--notify", action="store_true", help="Send verified link/status to Telegram")
    parser.add_argument("--title", default=None, help="Optional broadcast title")
    parser.add_argument("--desc", default=None, help="Optional broadcast description")
    parser.add_argument("--thumb", default=None, help="Optional thumbnail path")
    args = parser.parse_args()

    if args.diagnose:
        diag = diagnose_youtube_live()
        print(json.dumps(diag, indent=2, ensure_ascii=False))
        return 0 if diag.get("ok") else 1

    res = apply_youtube_metadata(
        title=args.title,
        description=args.desc,
        thumbnail_path=Path(args.thumb) if args.thumb else None,
        auto_transition=True,
        notify_telegram=args.notify,
    )
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0 if res.get("applied") else 1


if __name__ == "__main__":
    raise SystemExit(main())
