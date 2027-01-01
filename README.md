# AutoLive Telegram-to-YouTube & Twitch (24/7 Serverless System)

A 100% serverless, zero-VPS automated live streaming system powered by **GitHub Actions + Telegram Bot API (with MTProto 2 GB fallback) + FFmpeg**.

Upload any video (up to **2 GB** directly in Telegram when `API_ID`/`API_HASH` are set, or via Google Drive link) to either the **Main** or **Bhakti** Telegram group:
- **Auto-Start on Upload:** `24/7 Telegram Upload Watcher` checks both Telegram groups every 5 minutes (`*/5 * * * *`). As soon as a new video finishes uploading, it automatically starts streaming live for **5 hours** (`18000s`).
- **24/7 Continuous 5-Hour Auto-Relay:** When a 5-hour stream finishes cleanly, the workflow immediately triggers the next 5-hour stream via `continuous_24x7` (with a built-in Trigger toggle in GitHub Actions `Run workflow`), keeping both channels streaming 24/7 unless paused with `/pause` or `/24x7 off`.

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
repeat=2 duration=05:00
```
- **Title, Description, Hashtags** are parsed automatically.
- **`repeat=N`** overrides how many times the video loops (e.g. `repeat=2`). Leave omitted to auto-calculate loops (`math.ceil(target_seconds / video_duration)`) to fill the 5-hour window.
- **`duration=HH:MM`** (or `5h`, `4h`, `90m`) overrides stream duration (default `5h` / `18000s`).
- **Custom Banner/Thumbnail:** Send any photo in the group (or reply `/thumb` to a photo) to use it as the thumbnail instead of auto-extracting a frame from the video (`/thumb auto` resets).

### Telegram Control Commands
- Reply `/live` or `/select` to an older video → switches active video
- `/video #2` or `/video <name>` or `/video latest` → picks among recent videos
- `/24x7 on` or `/24x7 off` → enable or disable continuous 5-hour auto-relay
- `/restart` → cancel active loop and restart immediately
- `/set duration=05:00` (or `5h`, `4h`, `120s`) → sets stream duration
- `/set repeat=2` (or `repeat=infinite`) → sets loop repeat count
- `/set channels=youtube` / `twitch` / `all` → selects active platforms/channels
- `/set title=My Title` | `/tags #lofi #live` → updates title/hashtags
- `/set bitrate=3000k` | `/set copy=true` → tunes FFmpeg encoding (`2500k`–`4500k` supported)
- `/pause` (or `/stop`) / `/resume` (or `/start`) → pauses or resumes 24/7 live streams
- `/help` → posts the command cheat-sheet in the Telegram group

---

## Workflows & Manual Trigger Buttons
- **Main Channel ([`.github/workflows/auto_live.yml`](.github/workflows/auto_live.yml)):** Streams 5 hours (`18000s`) per cycle with `continuous_24x7` trigger button (default `true`) + daily `30 12 * * *` backup cron.
- **Bhakti Channel ([`.github/workflows/bhakti_live.yml`](.github/workflows/bhakti_live.yml)):** Streams 5 hours (`18000s`) per cycle independently using its own Telegram group, bot, and `state_bhakti.json` cache.
- **24/7 Upload Watcher ([`.github/workflows/telegram_watcher.yml`](.github/workflows/telegram_watcher.yml)):** Polls both Telegram groups every 5 minutes (`*/5 * * * *`) to auto-start on new video uploads and guard 24/7 continuity.

### Bhakti Channel GitHub Secrets
Add these GitHub Secrets under **Settings → Secrets and variables → Actions**:

| Secret Name | Purpose | Required? |
|---|---|---|
| `BHAKTI_TG_BOT_TOKEN` | Telegram Bot Token for Bhakti group | **Yes** |
| `BHAKTI_TG_CHAT_ID` | Bhakti Telegram Group Chat ID (`-100...`) | **Yes** |
| `BHAKTI_YT_STREAM_KEY` | Bhakti YouTube Stream Key (`@Handle=key` or `key`) | At least YT or Twitch |
| `BHAKTI_TWITCH_STREAM_KEY` | Bhakti Twitch Stream Key *(leave blank if YouTube-only)* | Optional |
| `BHAKTI_API_ID` & `BHAKTI_API_HASH` | From `my.telegram.org` on second phone (falls back to `API_ID`/`API_HASH` if omitted) | Optional (>20 MB files) |

