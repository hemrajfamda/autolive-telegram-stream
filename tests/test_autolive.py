"""Unit tests for AutoLive Telegram-to-YouTube & Twitch."""

from __future__ import annotations

import os
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.common import (
    MAX_DURATION_SECONDS,
    parse_duration,
    parse_stream_targets,
    parse_telegram_commands,
    sanitize_text,
)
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

    def test_parse_stream_targets_single_and_multichannel(self) -> None:
        targets = parse_stream_targets(
            yt_stream_key="MainYT=yt-key-1111,GamingYT=yt-key-2222",
            twitch_stream_key="live_twitch_9999",
            multistream_rtmp_url="Kick=rtmps://kick.example/app/sk_abc123",
        )
        self.assertEqual(len(targets), 4)
        self.assertEqual([t.label for t in targets], ["MainYT", "GamingYT", "Twitch", "Kick"])
        self.assertEqual(targets[0].url, "rtmp://a.rtmp.youtube.com/live2/yt-key-1111")
        self.assertEqual(targets[2].url, "rtmp://live.twitch.tv/app/live_twitch_9999")
        self.assertEqual(targets[3].url, "rtmps://kick.example/app/sk_abc123")

        # Skipping blank keys cleanly
        only_yt = parse_stream_targets(yt_stream_key="single-yt-key", twitch_stream_key="  ")
        self.assertEqual(len(only_yt), 1)
        self.assertEqual(only_yt[0].platform, "youtube")

        # Filtering by platform or channel label
        filtered = parse_stream_targets(
            yt_stream_key="MainYT=k1,GamingYT=k2",
            twitch_stream_key="MainTwitch=t1",
            channel_filter="GamingYT,twitch",
        )
        self.assertEqual([t.label for t in filtered], ["GamingYT", "MainTwitch"])

    def test_sanitize_text_masks_keys(self) -> None:
        targets = parse_stream_targets(
            yt_stream_key="yt-secret-key-9876",
            twitch_stream_key="live_secret_5432",
        )
        raw = "Failed writing to rtmp://a.rtmp.youtube.com/live2/yt-secret-key-9876 and live_secret_5432"
        clean = sanitize_text(raw, targets)
        self.assertNotIn("yt-secret-key-9876", clean)
        self.assertNotIn("live_secret_5432", clean)
        self.assertIn("****9876", clean)
        self.assertIn("****5432", clean)

    def test_parse_telegram_commands_video_selection_and_settings(self) -> None:
        msgs = [
            {"id": 1, "text": "", "is_video": True, "filename": "lofi_rain.mp4", "size": 1000, "reply_to_msg_id": None, "is_bot": False},
            {"id": 2, "text": "", "is_video": True, "filename": "gaming_mix.mp4", "size": 2000, "reply_to_msg_id": None, "is_bot": False},
            {"id": 3, "text": "🔴 LIVE STREAM STARTED", "is_video": False, "filename": "", "size": 0, "reply_to_msg_id": None, "is_bot": True},
            {"id": 4, "text": "/live", "is_video": False, "filename": "", "size": 0, "reply_to_msg_id": 1, "is_bot": False},
            {"id": 5, "text": "/set duration=5h channels=MainYT copy=true bitrate=3500k", "is_video": False, "filename": "", "size": 0, "reply_to_msg_id": None, "is_bot": False},
        ]
        res = parse_telegram_commands(msgs)
        self.assertEqual(res["selected_video"]["id"], 1)
        self.assertEqual(res["settings"]["duration_seconds"], 18000)
        self.assertEqual(res["settings"]["channels"], "MainYT")
        self.assertTrue(res["settings"]["copy_codec"])
        self.assertEqual(res["settings"]["video_bitrate"], "3500k")
        self.assertFalse(res["settings"]["paused"])

        # Uploading a new video later overrides older /live selection automatically
        msgs.append({"id": 6, "text": "", "is_video": True, "filename": "new_today.mp4", "size": 3000, "reply_to_msg_id": None, "is_bot": False})
        msgs.append({"id": 7, "text": "/pause", "is_video": False, "filename": "", "size": 0, "reply_to_msg_id": None, "is_bot": False})
        res2 = parse_telegram_commands(msgs)
        self.assertEqual(res2["selected_video"]["id"], 6)
        self.assertTrue(res2["settings"]["paused"])

        # /video #2 picks 2nd newest video
        msgs.append({"id": 8, "text": "/resume", "is_video": False, "filename": "", "size": 0, "reply_to_msg_id": None, "is_bot": False})
        msgs.append({"id": 9, "text": "/video #2", "is_video": False, "filename": "", "size": 0, "reply_to_msg_id": None, "is_bot": False})
        res3 = parse_telegram_commands(msgs)
        self.assertEqual(res3["selected_video"]["id"], 2)
        self.assertFalse(res3["settings"]["paused"])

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

    def test_resolve_runtime_config_precedence(self) -> None:
        meta = {"settings": {"duration_seconds": 10800, "copy_codec": True}}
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
            self.assertTrue(cfg["copy_codec"])


if __name__ == "__main__":
    unittest.main()
