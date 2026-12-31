# AutoLive Telegram-to-YouTube & Twitch

A 100% serverless, zero-VPS automated live streaming system powered by **GitHub Actions + Telegram Bot API (with MTProto 2 GB fallback) + FFmpeg**.

Send a video (up to **2 GB** directly in Telegram when `API_ID`/`API_HASH` are added, or via Google Drive link) with optional caption metadata to your Telegram Group. Every day at **6:00 PM IST** (`30 12 * * *` UTC), GitHub Actions wakes up, extracts a clean thumbnail frame (or uses a custom Telegram photo/banner), calculates the exact loop count, streams smoothly to **YouTube** and **Twitch** (6:00 PM – 10:00 PM IST, 4h default / 5h safety cap), and sends live links, thumbnails, heartbeats, and completion summaries to Telegram.

---

## Active GitHub Secrets

| Secret Name | Purpose | Required? |
|---|---|---|
| `TG_BOT_TOKEN` | Telegram Bot Token from `@BotFather` | **Yes** |
| `TG_CHAT_ID` | Telegram Group/Channel Chat ID (e.g. `-100...`) | **Yes** |
| `YT_STREAM_KEY` | YouTube Stream Key (`@Handle=key` for auto Live Link, or multiple `@Ch1=k1,@Ch2=k2`) | At least YT or Twitch |
| `TWITCH_STREAM_KEY` | Twitch Stream Key (`username=key` for auto Live Link, or multiple) | At least YT or Twitch |
| `API_ID` & `API_HASH` | From `my.telegram.org` — unlocks **2 GB** direct Telegram video uploads via Bot MTProto (no OTP needed!) | Optional (>20 MB Telegram files) |
| `YOUTUBE_CLIENT_ID`, `YOUTUBE_CLIENT_SECRET`, `YOUTUBE_REFRESH_TOKEN` | Optional OAuth credentials to auto-update YouTube Live broadcast Title, Description, Hashtags & Thumbnail via YouTube Data API v3 | Optional |

---

## Telegram Caption Metadata & Commands

### Video Caption Format
When uploading a video to your Telegram group, you can attach a caption like:
```text
Title: Relaxing Lofi Beats Live 24/7
Description: Study & chill music stream.
#lofi #study #livestream
repeat=2 duration=04:00
```
- **Title, Description, Hashtags** are parsed automatically.
- **`repeat=N`** overrides how many times the video loops (e.g. `repeat=2`). Leave omitted to auto-calculate loops (`math.ceil(target_seconds / video_duration)`) to fill the scheduled 4-hour window.
- **`duration=HH:MM`** (or `4h`, `90m`, `120s`) overrides stream duration (capped at 5h / `18000s`).
- **Custom Banner/Thumbnail:** Send any photo in the group (or reply `/thumb` to a photo) to use it as the thumbnail instead of auto-extracting a frame from the video (`/thumb auto` resets).

### Telegram Control Commands
- Reply `/live` or `/select` to an older video → switches active video
- `/video #2` or `/video <name>` or `/video latest` → picks among recent videos
- `/set duration=04:00` (or `4h`, `120s`) → sets stream duration
- `/set repeat=2` (or `repeat=infinite`) → sets loop repeat count
- `/set channels=youtube` / `twitch` / `all` → selects active platforms/channels
- `/set title=My Title` | `/tags #lofi #live` → updates title/hashtags
- `/set bitrate=3000k` | `/set copy=true` → tunes FFmpeg encoding (`2500k`–`4500k` supported)
- `/pause` / `/resume` → pauses or resumes daily 6:00 PM IST runs
- `/help` → posts the command cheat-sheet in the Telegram group

---

## Schedule (IST → UTC)
- Default in [auto_live.yml](file:///home/antigravity/hemrajfamda/autolive-telegram-stream/.github/workflows/auto_live.yml): **`30 12 * * *` UTC = 6:00 PM IST daily** (auto-stops after 4 hours at **10:00 PM IST**, max safety cap 5 hours).
- Manual testing via **Actions → AutoLive Telegram Stream → Run workflow** supports `channels`, `duration_seconds`, `loop_count`, `test_notice`, and `dry_run`.

---

## Bhakti Channel (Second Independent 6:00 PM IST · 5-Hour Stream)
The workflow [bhakti_live.yml](file:///home/antigravity/hemrajfamda/autolive-telegram-stream/.github/workflows/bhakti_live.yml) runs completely independently at **6:00 PM IST** for **5 hours** (`18000s`) using its own Telegram group, bot, and cache (`state_bhakti.json`).

Add these GitHub Secrets under **Settings → Secrets and variables → Actions**:

| Secret Name | Purpose | Required? |
|---|---|---|
| `BHAKTI_TG_BOT_TOKEN` | Telegram Bot Token for Bhakti group | **Yes** |
| `BHAKTI_TG_CHAT_ID` | Bhakti Telegram Group Chat ID (`-100...`) | **Yes** |
| `BHAKTI_YT_STREAM_KEY` | Bhakti YouTube Stream Key (`@Handle=key` or `key`) | At least YT or Twitch |
| `BHAKTI_TWITCH_STREAM_KEY` | Bhakti Twitch Stream Key *(leave blank if YouTube-only)* | Optional |
| `BHAKTI_API_ID` & `BHAKTI_API_HASH` | From `my.telegram.org` on second phone (falls back to `API_ID`/`API_HASH` if omitted) | Optional (>20 MB files) |

