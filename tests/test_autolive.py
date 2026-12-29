"""Unit tests for AutoLive Telegram-to-YouTube & Twitch."""

from __future__ import annotations

import os
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.common import (
    MAX_DURATION_SECONDS,
    extract_video_url_from_text,
    parse_duration,
    parse_stream_targets,
    parse_telegram_commands,
    sanitize_text,
)
from scripts.notify import format_target_links_html
from scripts.start_stream import build_ffmpeg_command, resolve_runtime_config


class TestAutoLive(unittest.TestCase):
    def test_parse_duration_formats_and_clamping(self) -> None:
        self.assertEqual(parse_duration("14400"), 14400)
        self.assertEqual(parse_duration("4h"), 14400)
        self.assertEqual(parse_duration("3.5h"), 12600)
        self.assertEqual(parse_duration("90m"), 5400)
        self.assertEqual(parse_duration("1h30m"), 5400)
        self.assertEqual(parse_duration("999999"), MAX_DURATION_SECONDS)
        self.assertEqual(parse_duration("10"), 60)

    def test_parse_stream_targets_and_auto_live_links(self) -> None:
        targets = parse_stream_targets(
            yt_stream_key="@MainYT=yt-key-1111,@GamingYT=yt-key-2222",
            twitch_stream_key="hemraj_live=live_twitch_9999",
        )
        self.assertEqual(len(targets), 3)
        self.assertEqual([t.label for t in targets], ["@MainYT", "@GamingYT", "hemraj_live"])
        self.assertEqual(targets[0].watch_url, "https://www.youtube.com/@MainYT/live")
        self.assertEqual(targets[1].watch_url, "https://www.youtube.com/@GamingYT/live")
        self.assertEqual(targets[2].watch_url, "https://www.twitch.tv/hemraj_live")

        links_html = format_target_links_html(targets)
        self.assertIn("https://www.youtube.com/@MainYT/live", links_html)
        self.assertIn("https://www.twitch.tv/hemraj_live", links_html)

        # Skipping blank keys cleanly
        only_yt = parse_stream_targets(yt_stream_key="single-yt-key", twitch_stream_key="  ")
        self.assertEqual(len(only_yt), 1)
        self.assertIsNone(only_yt[0].watch_url)

        # Filtering by platform or channel label
        filtered = parse_stream_targets(
            yt_stream_key="@MainYT=k1,@GamingYT=k2",
            twitch_stream_key="hemraj_live=t1",
            channel_filter="@GamingYT,twitch",
        )
        self.assertEqual([t.label for t in filtered], ["@GamingYT", "hemraj_live"])

    def test_sanitize_text_masks_keys(self) -> None:
        targets = parse_stream_targets(
            yt_stream_key="@MainYT=yt-secret-key-9876",
            twitch_stream_key="myuser=live_secret_5432",
        )
        raw = "Failed writing to rtmp://a.rtmp.youtube.com/live2/yt-secret-key-9876 and live_secret_5432"
        clean = sanitize_text(raw, targets)
        self.assertNotIn("yt-secret-key-9876", clean)
        self.assertNotIn("live_secret_5432", clean)
        self.assertIn("****9876", clean)
        self.assertIn("****5432", clean)

    def test_parse_telegram_commands_state_persistence_and_urls(self) -> None:
        day1_msgs = [
            {"id": 1, "text": "", "is_video": True, "source_type": "telegram_file", "file_id": "fid1", "filename": "lofi_rain.mp4", "size": 1000, "reply_to_msg_id": None, "is_bot": False},
            {"id": 2, "text": "", "is_video": True, "source_type": "telegram_file", "file_id": "fid2", "filename": "gaming_mix.mp4", "size": 2000, "reply_to_msg_id": None, "is_bot": False},
            {"id": 3, "text": "🔴 LIVE STREAM STARTED", "is_video": False, "filename": "", "size": 0, "reply_to_msg_id": None, "is_bot": True},
            {"id": 4, "text": "/live", "is_video": False, "filename": "", "size": 0, "reply_to_msg_id": 1, "is_bot": False},
            {"id": 5, "text": "/set duration=5h channels=@MainYT copy=true bitrate=3500k", "is_video": False, "filename": "", "size": 0, "reply_to_msg_id": None, "is_bot": False},
        ]
        day1_state = parse_telegram_commands(day1_msgs)
        self.assertEqual(day1_state["selected_video"]["message_id"], 1)
        self.assertEqual(day1_state["settings"]["duration_seconds"], 18000)

        # Day 2: No new messages uploaded -> yesterday's video & settings persist from state!
        day2_state = parse_telegram_commands([], initial_state=day1_state)
        self.assertEqual(day2_state["selected_video"]["file_id"], "fid1")
        self.assertEqual(day2_state["settings"]["duration_seconds"], 18000)

        # Day 3: Google Drive link pasted -> automatically becomes active video
        gdrive_url = "https://drive.google.com/file/d/1AbCdEfGhIjKlMnOpQr/view?usp=sharing"
        self.assertEqual(extract_video_url_from_text(f"Stream this today: {gdrive_url}"), gdrive_url)
        day3_state = parse_telegram_commands(
            [{"id": 6, "text": gdrive_url, "is_video": False, "filename": "", "size": 0, "reply_to_msg_id": None, "is_bot": False}],
            initial_state=day2_state,
        )
        self.assertEqual(day3_state["selected_video"]["source_type"], "url")
        self.assertEqual(day3_state["selected_video"]["url"], gdrive_url)

    def test_build_ffmpeg_command_single_tee_and_silent_audio(self) -> None:
        targets_single = parse_stream_targets(yt_stream_key="key1")
        cmd_single = build_ffmpeg_command(Path("input_video.mp4"), targets_single, 14400)
        self.assertIn("-stream_loop", cmd_single)
        self.assertIn("flv", cmd_single)
        self.assertNotIn("tee", cmd_single)

        targets_multi = parse_stream_targets(yt_stream_key="key1", twitch_stream_key="key2")
        cmd_multi = build_ffmpeg_command(
            Path("input_video.mp4"),
            targets_multi,
            14400,
            has_audio=False,
        )
        self.assertIn("anullsrc=channel_layout=stereo:sample_rate=44100", cmd_multi)
        self.assertIn("+global_header", cmd_multi)
        self.assertIn("tee", cmd_multi)
        tee_arg = cmd_multi[-1]
        self.assertIn("[f=flv:onfail=ignore]rtmp://a.rtmp.youtube.com/live2/key1", tee_arg)
        self.assertIn("[f=flv:onfail=ignore]rtmp://live.twitch.tv/app/key2", tee_arg)

        cmd_dry = build_ffmpeg_command(Path("input_video.mp4"), [], 14400, dry_run=True)
        self.assertEqual(cmd_dry[-2:], ["null", "-"])

        cmd_two_loops = build_ffmpeg_command(Path("input_video.mp4"), targets_single, 19800, loops=2)
        loop_flag_idx = cmd_two_loops.index("-stream_loop")
        self.assertEqual(cmd_two_loops[loop_flag_idx + 1], "1")

    def test_resolve_runtime_config_precedence(self) -> None:
        meta = {
            "settings": {
                "duration_seconds": 10800,
                "loops": 2,
                "copy_codec": True,
                "yt_link": "https://youtube.com/@Custom/live",
            }
        }
        with patch.dict(
            os.environ,
            {
                "STREAM_DURATION_SECONDS": "14400",
                "INPUT_DURATION_SECONDS": "7200",
                "YT_STREAM_KEY": "yt-test",
            },
            clear=False,
        ):
            cfg = resolve_runtime_config(meta)
            self.assertEqual(cfg["duration_seconds"], 7200)
            self.assertEqual(cfg["loops"], 2)
            self.assertTrue(cfg["copy_codec"])
            self.assertEqual(cfg["targets"][0].watch_url, "https://youtube.com/@Custom/live")

        # Parse /set loops=2 from Telegram
        parsed = parse_telegram_commands(
            [{"id": 10, "text": "/set loops=2", "is_video": False, "filename": "", "size": 0, "reply_to_msg_id": None, "is_bot": False}]
        )
        self.assertEqual(parsed["settings"]["loops"], 2)


if __name__ == "__main__":
    unittest.main()
