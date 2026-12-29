# AutoLive Telegram-to-YouTube & Twitch

A 100% serverless, zero-VPS automated live streaming system powered by **GitHub Actions + Telegram Bot API + FFmpeg** using only **4 essential GitHub Secrets**.

Send a video (or Google Drive / direct `.mp4` link) to your Telegram Group. Every day at your scheduled IST time, GitHub Actions wakes up, sends your **YouTube & Twitch Live Links** to Telegram *before* streaming starts, loops your video live to **YouTube**, **Twitch**, and/or **multiple channels simultaneously**, sends the **Live Started** confirmation with watch links, and stops cleanly under GitHub's 6-hour limit.

If you don't send a new video today, **yesterday's video automatically loops again**.

---

## Only 4 GitHub Secrets Needed (Minimum APIs!)
Go to your GitHub repo: **Settings → Secrets and variables → Actions → New repository secret**.

| Secret Name | What to Put | Required? |
|---|---|---|
| `TG_BOT_TOKEN` | Your Telegram Bot Token from `@BotFather` | **Yes** |
| `TG_CHAT_ID` | Your Telegram Group/Channel Chat ID (e.g. `-1001234567890`) | **Yes** |
| `YT_STREAM_KEY` | YouTube Stream Key — use `@YourHandle=your-stream-key` so Telegram auto-receives your clickable YouTube Live link! | At least YT or Twitch |
| `TWITCH_STREAM_KEY` | Twitch Stream Key — use `your_twitch_username=your-stream-key` so Telegram auto-receives your clickable `twitch.tv/username` link! | At least YT or Twitch |

> **Multi-Channel Format (No extra secrets needed!):**
> - **Multiple YouTube channels:** `@Channel1=key1,@Channel2=key2`
> - **Multiple Twitch channels:** `twitchuser1=live_key1,twitchuser2=live_key2`
> - Leave either secret blank if you don't want to stream to that platform.

---

## Telegram Live Links & Status Flow
On every scheduled run, your Telegram group automatically receives:
1. **⏳ Before stream starts (`Preparing`):** Sends your clickable YouTube & Twitch live watch URLs immediately while fetching the video.
2. **🔴 When live begins (`Started`):** Sends confirmation with video filename, mode, duration, IST time, and clickable YouTube & Twitch live URLs.
3. **✅ When finished (`Ended`):** Sends total runtime and channel links.
4. **❌ On any error (`Error`):** Sends the exact sanitized error reason (stream keys are always masked).

---

## Step-by-Step Setup

### 1. Create Your Telegram Bot (`TG_BOT_TOKEN`)
1. Message [@BotFather](https://t.me/BotFather) on Telegram and run `/newbot`.
2. Copy the **`TG_BOT_TOKEN`**.
3. Add the bot to your Telegram Group and **make the bot an Admin** in that group (required so the bot can read videos you upload).

### 2. Get Your Group Chat ID (`TG_CHAT_ID`)
1. Send any message (like `hello`) in your Telegram group.
2. Open in your browser (replace `<YOUR_BOT_TOKEN>`):
   `https://api.telegram.org/bot<YOUR_BOT_TOKEN>/getUpdates`
3. Look for `"chat":{"id":-100...}` — copy that number (including the `-` sign) as **`TG_CHAT_ID`**.

### 3. Add Your YouTube & Twitch Stream Keys (`YT_STREAM_KEY`, `TWITCH_STREAM_KEY`)
- **YouTube:** Copy your stream key from YouTube Studio → Go Live. Save Secret `YT_STREAM_KEY` as:
  `@YourChannelHandle=xxxx-xxxx-xxxx-xxxx`
  *(Your live link becomes `https://www.youtube.com/@YourChannelHandle/live` automatically!)*
- **Twitch:** Copy your Primary Stream Key from Twitch Creator Dashboard → Settings → Stream. Save Secret `TWITCH_STREAM_KEY` as:
  `your_twitch_username=live_123456_abcdef`
  *(Your live link becomes `https://www.twitch.tv/your_twitch_username` automatically!)*

### 4. Upload Your Video to Telegram
- **Option A (Direct Telegram Upload — up to 20 MB):** Send an `.mp4` clip (e.g., 2–10 min loop clip <= 20 MB). FFmpeg loops it seamlessly! *(Tip: Pin your main video in the group as a permanent backup.)*
- **Option B (Large Videos > 20 MB, e.g. 300 MB–2 GB, 0 extra secrets):** Upload the video to **Google Drive** (set sharing to *"Anyone with the link"*) and paste that link in the Telegram group.
- **Option C (Direct 300 MB+ upload inside Telegram):** Telegram Bot API caps direct downloads at 20 MB; if you want to upload 300 MB–2 GB files directly in Telegram chat without Google Drive, add optional `TG_API_ID` and `TG_API_HASH` (from `https://my.telegram.org`) to GitHub Secrets (no phone OTP or session string needed!).

### 5. Control Everything From Telegram
Send commands in your Telegram group anytime before a scheduled run:
- Reply `/live` or `/select` to an older video → switches today's stream to that video.
- `/video #2` or `/video <name>` or `/video latest` → picks among recent videos.
- `/set loops=2` → plays the video **2 times** in a loop and stops automatically (`loops=infinite` to switch back to time-based loop).
- `/set duration=5h` → sets max duration (`4h`, `90m`, or seconds up to `19800`).
- `/set channels=youtube` or `/set channels=twitch` or `/set channels=all` → picks active platforms/channels.
- `/set copy=true` / `/set bitrate=3000k` → toggles stream copy or video bitrate.
- `/pause` / `/resume` → pauses or resumes daily streams.

### 6. Schedule & First Test
- Default schedule in [auto_live.yml](file:///home/antigravity/hemrajfamda/autolive-telegram-stream/.github/workflows/auto_live.yml): **`30 13 * * *` (7:00 PM IST daily)**.
- Keep this repository **Public** so GitHub Actions gives you **unlimited free minutes** (Secrets are always encrypted and never exposed).
- Test manually via **Actions → AutoLive Telegram Stream → Run workflow** (`dry_run: true` first, then `dry_run: false` with `duration_seconds: 120`).
