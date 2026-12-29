# AutoLive Telegram-to-YouTube & Twitch

A 100% serverless, free-tier automated live streaming system powered by **GitHub Actions + Telethon (MTProto) + FFmpeg**.

Upload an MP4 video once to your Telegram Group/Channel. Every day at your scheduled IST time, GitHub Actions wakes up, downloads the video (up to **2 GB**), loops it seamlessly to **YouTube**, **Twitch**, and/or **multiple channels simultaneously**, enforces a safe duration cap under GitHub's 6-hour limit, and sends live status alerts to Telegram.

If you don't upload a new video today, **yesterday's video automatically loops again**. You can also switch videos, change duration, pause, or pick which channels go live **directly from Telegram** without touching code!

---

## Important Note on GitHub Actions Free Tier
- **Public repository (Recommended):** **Unlimited** free GitHub Actions minutes! Your stream keys and Telegram credentials remain 100% encrypted inside **GitHub Repository Secrets** and are automatically masked in logs.
- **Private repository:** Limited to 2,000 free minutes/month (~33 hours/month). Daily 4-hour streams require ~120 hours/month, so keep this repository **Public** for zero-cost daily streaming.

---

## Features
- **Zero VPS / Zero Server Cost:** Runs entirely on GitHub Actions (`ubuntu-latest`).
- **Up to 2 GB Video Support:** Uses Telethon MTProto instead of the 20 MB Bot API limit.
- **Simultaneous Multi-Platform & Multi-Channel Streaming:** Stream to YouTube, Twitch, multiple YouTube/Twitch channels, and custom RTMP endpoints at the same time via FFmpeg `tee` muxer.
- **Automatic Fallback Video:** Didn't upload a new video today? Automatically re-streams the latest video in the group.
- **Control From Telegram:** Change which video plays, pause/resume streams, switch channels, or change duration directly by sending commands in your Telegram group.
- **Auto-Reconnect & Silent-Audio Guard:** Automatically recovers from transient RTMP network drops and injects silent AAC audio if an uploaded MP4 has no audio track.
- **IST Status Alerts:** Telegram Bot sends notifications for Fetching, Started, Paused, Reconnecting, Ended, and Error with IST timestamps.

---

## Telegram Remote Control Commands
Send any of these messages inside your `TG_SOURCE_CHAT_ID` group **before** the scheduled stream starts:

| Command | What it does |
|---|---|
| *(Upload any `.mp4`)* | Automatically becomes today's active loop video |
| Reply `/live` or `/select` to an older video | Switches today's stream to that specific video |
| `/video #2` | Picks the 2nd most recent video in the group (`#1` = latest) |
| `/video lofi` | Picks the latest video whose filename contains `lofi` |
| `/video latest` | Resets selection back to the newest video |
| `/set duration=5h` | Overrides stream duration (`4h`, `3.5h`, `90m`, or seconds like `14400`) |
| `/set channels=youtube` | Streams only to YouTube channel(s) (`all`, `youtube`, `twitch`, or channel names like `MainYT,MainTwitch`) |
| `/set copy=true` | Enables zero-CPU `-c copy` mode if your MP4 is already stream-ready (`copy=false` to re-encode) |
| `/set bitrate=3000k` | Changes video bitrate (default `2500k`) |
| `/pause` / `/resume` | Skips scheduled streams cleanly until `/resume` is sent |

---

## Multi-Channel Setup
You do **not** need extra environment variables to add multiple channels!

- **Single channel:**
  - `YT_STREAM_KEY` = `abcd-1234-efgh-5678`
  - `TWITCH_STREAM_KEY` = `live_123456_abcdef`
- **Multiple YouTube / Twitch channels (comma-separated `Name=Key`):**
  - `YT_STREAM_KEY` = `MainYT=abcd-1234-efgh-5678,GamingYT=wxyz-9876-ijkl-5432`
  - `TWITCH_STREAM_KEY` = `MainTwitch=live_111111_aaa,AltTwitch=live_222222_bbb`
- **Custom RTMP targets (Kick, Facebook, Restream, etc.):**
  - `MULTISTREAM_RTMP_URL` = `Kick=rtmps://fa723fc1b171.global-contribute.live-video.net/app/sk_...,Custom=rtmp://host/live/key`

Leave any unused platform blank—AutoLive automatically skips unconfigured platforms.

---

## Step-by-Step Setup Guide

### Step 1: Get Telegram API Credentials & Generate `TG_SESSION_STRING`
1. Go to [https://my.telegram.org](https://my.telegram.org) and log in with your phone number.
2. Open **API development tools**, create an app, and note your **`TG_API_ID`** and **`TG_API_HASH`**.
3. Run the session generator once on your PC, Mac, Linux, or Android (Termux):
   ```bash
   git clone https://github.com/hemrajfamda/autolive-telegram-stream.git
   cd autolive-telegram-stream
   pip install telethon python-dotenv
   python scripts/generate_session.py
   ```
4. Log in with your phone number + OTP. The script prints:
   - Your **`TG_SESSION_STRING`**
   - A list of your Telegram Groups/Channels and their exact Chat IDs (e.g. `-1001234567890`) for **`TG_SOURCE_CHAT_ID`**.

### Step 2: Create a Telegram Notification Bot (`TG_BOT_TOKEN`)
1. Message [@BotFather](https://t.me/BotFather) on Telegram and send `/newbot`.
2. Copy the **`TG_BOT_TOKEN`**.
3. Add your new bot to your Telegram Group (`TG_SOURCE_CHAT_ID`) as a member/admin so it can post live status messages.

### Step 3: Add GitHub Repository Secrets
Open your repository on GitHub: **Settings → Secrets and variables → Actions → New repository secret**.

#### Required Secrets
| Secret Name | Value |
|---|---|
| `TG_API_ID` | Numeric API ID from my.telegram.org |
| `TG_API_HASH` | API Hash string from my.telegram.org |
| `TG_SESSION_STRING` | Output from `scripts/generate_session.py` |
| `TG_SOURCE_CHAT_ID` | Group/Channel ID (e.g. `-1001234567890`) where you upload MP4s |
| `TG_BOT_TOKEN` | Bot token from `@BotFather` |

#### Optional / Stream Target Secrets (Add at least one stream target)
| Secret Name | Value |
|---|---|
| `YT_STREAM_KEY` | YouTube stream key (or `Name1=key1,Name2=key2` for multiple channels) |
| `TWITCH_STREAM_KEY` | Twitch stream key (or `Name1=key1,Name2=key2` for multiple channels) |
| `MULTISTREAM_RTMP_URL` | Optional extra RTMP URL(s) (Kick, Facebook, etc.) |
| `TG_NOTIFY_CHAT_ID` | Optional separate chat ID for status alerts (defaults to `TG_SOURCE_CHAT_ID` if omitted) |
| `STREAM_DURATION_SECONDS` | Optional default duration in seconds (default: `14400` = 4 hours, max `19800` = 5.5 hours) |

### Step 4: Configure Your Daily IST Schedule
GitHub Actions cron schedules run in **UTC**. **IST = UTC + 5 hours 30 minutes**.
Edit `.github/workflows/auto_live.yml` to pick your preferred daily start time:

| Desired IST Time | UTC Cron Expression |
|---|---|
| 06:00 AM IST | `'30 0 * * *'` |
| 09:00 AM IST | `'30 3 * * *'` |
| 12:00 PM IST | `'30 6 * * *'` |
| 06:00 PM IST | `'30 12 * * *'` |
| **07:00 PM IST (Default)** | `'30 13 * * *'` |
| 09:00 PM IST | `'30 15 * * *'` |
| 10:30 PM IST | `'0 17 * * *'` |

### Step 5: Test With Manual `workflow_dispatch`
1. Upload a test `.mp4` video to your Telegram Group.
2. Go to GitHub → **Actions** tab → **AutoLive Telegram Stream** → **Run workflow**.
3. First run with **`dry_run: true`** to verify Telegram download + FFmpeg decoding without going live.
4. Once `dry_run` succeeds and sends Telegram alerts, run again with **`dry_run: false`** and **`duration_seconds: 120`** (2-minute live test) to verify YouTube & Twitch live playback!
