"""Unit tests for AutoLive Telegram-to-YouTube & Twitch."""

from __future__ import annotations

import os
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.common import (
    MAX_DURATION_SECONDS,
    extract_video_url_from_text,
    get_telegram_api_credentials,
    parse_caption_metadata,
    parse_duration,
    parse_stream_targets,
    parse_telegram_commands,
    sanitize_text,
)
from scripts.notify import _with_channel_tag, format_target_links_html
from scripts.relay_next import should_relay_next
from scripts.start_stream import (
    FlvStreamParser,
    build_ffmpeg_command,
    build_flv_sender_command,
    resolve_runtime_config,
)
from scripts.watch_telegram import evaluate_channel_action


class TestAutoLive(unittest.TestCase):
    def test_parse_duration_formats_and_clamping(self) -> None:
        self.assertEqual(parse_duration("14400"), 14400)
        self.assertEqual(parse_duration("04:00"), 14400)
        self.assertEqual(parse_duration("00:02"), 120)
        self.assertEqual(parse_duration("4h"), 14400)
        self.assertEqual(parse_duration("3.5h"), 12600)
        self.assertEqual(parse_duration("90m"), 5400)
        self.assertEqual(parse_duration("1h30m"), 5400)
        self.assertEqual(parse_duration("999999"), MAX_DURATION_SECONDS)
        self.assertEqual(parse_duration("10"), 60)

    def test_parse_stream_targets_and_auto_live_links(self) -> None:
        targets = parse_stream_targets(
            yt_stream_key="@MainYT=yt-key-1111,@GamingYT=yt-key-2222",
            twitch_stream_key="@hemraj_live=live_twitch_9999",
        )
        self.assertEqual(len(targets), 3)
        self.assertEqual([t.label for t in targets], ["@MainYT", "@GamingYT", "@hemraj_live"])
        self.assertEqual(targets[0].watch_url, "https://www.youtube.com/@MainYT/live")
        self.assertEqual(targets[1].watch_url, "https://www.youtube.com/@GamingYT/live")
        self.assertEqual(targets[2].watch_url, "https://www.twitch.tv/hemraj_live")

        links_html = format_target_links_html(targets)
        self.assertIn("https://www.youtube.com/@MainYT/live", links_html)
        self.assertIn("https://www.twitch.tv/hemraj_live", links_html)

        filtered = parse_stream_targets(
            yt_stream_key="@MainYT=k1,@GamingYT=k2",
            twitch_stream_key="@hemraj_live=t1",
            channel_filter="youtube",
        )
        self.assertEqual([t.label for t in filtered], ["@MainYT", "@GamingYT"])

    def test_caption_metadata_and_banner_commands(self) -> None:
        caption = (
            "Title: Deep Focus Study Stream\n"
            "Description: Smooth beats all evening.\n"
            "#lofi #study repeat=3 duration=02:30"
        )
        cap = parse_caption_metadata(caption)
        self.assertEqual(cap["title"], "Deep Focus Study Stream")
        self.assertEqual(cap["description"], "Smooth beats all evening.")
        self.assertEqual(cap["hashtags"], ["#lofi", "#study"])
        self.assertEqual(cap["repeat"], 3)
        self.assertEqual(cap["duration_seconds"], 9000)

        msgs = [
            {"id": 1, "text": caption, "is_video": True, "is_image": False, "source_type": "telegram_file", "file_id": "v1", "filename": "study.mp4", "size": 5000, "reply_to_msg_id": None, "is_bot": False},
            {"id": 2, "text": "", "is_video": False, "is_image": True, "source_type": "telegram_file", "file_id": "img1", "filename": "banner.jpg", "size": 1200, "reply_to_msg_id": None, "is_bot": False},
            {"id": 3, "text": "/help", "is_video": False, "is_image": False, "filename": "", "size": 0, "reply_to_msg_id": None, "is_bot": False},
        ]
        res = parse_telegram_commands(msgs)
        self.assertEqual(res["settings"]["title"], "Deep Focus Study Stream")
        self.assertEqual(res["settings"]["loops"], 3)
        self.assertEqual(res["settings"]["duration_seconds"], 9000)
        self.assertEqual(res["selected_thumbnail"]["file_id"], "img1")
        self.assertTrue(res["help_requested"])

        # Reset custom banner back to auto frame extraction
        res2 = parse_telegram_commands(
            [{"id": 4, "text": "/thumb auto", "is_video": False, "is_image": False, "filename": "", "size": 0, "reply_to_msg_id": None, "is_bot": False}],
            initial_state=res,
        )
        self.assertIsNone(res2["selected_thumbnail"])

        # Plain-text reply to video sets title and selects video
        res3 = parse_telegram_commands(
            [{"id": 5, "text": "My Gaming Live Night #gaming", "is_video": False, "is_image": False, "filename": "", "size": 0, "reply_to_msg_id": 1, "is_bot": False}],
            initial_state=res2,
        )
        self.assertEqual(res3["selected_video"]["message_id"], 1)
        self.assertEqual(res3["settings"]["title"], "My Gaming Live Night #gaming")
        self.assertEqual(res3["settings"]["hashtags"], ["#gaming"])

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

    def test_api_id_hash_aliases(self) -> None:
        with patch.dict(os.environ, {"API_ID": "99999", "API_HASH": "abc123hash"}, clear=True):
            api_id, api_hash = get_telegram_api_credentials()
            self.assertEqual(api_id, "99999")
            self.assertEqual(api_hash, "abc123hash")

    def test_build_ffmpeg_command_and_runtime_config(self) -> None:
        targets_single = parse_stream_targets(yt_stream_key="key1")
        cmd_single = build_ffmpeg_command(Path("input_video.mp4"), targets_single, 14400)
        self.assertIn("-stream_loop", cmd_single)
        self.assertIn("flv", cmd_single)

        cmd_two_loops = build_ffmpeg_command(Path("input_video.mp4"), targets_single, 18000, loops=2)
        loop_flag_idx = cmd_two_loops.index("-stream_loop")
        self.assertEqual(cmd_two_loops[loop_flag_idx + 1], "1")

        cmd_pipe = build_ffmpeg_command(Path("input_video.mp4"), targets_single, 18000, pipe_stdout=True)
        self.assertEqual(cmd_pipe[-2:], ["flv", "pipe:1"])
        sender_cmd = build_flv_sender_command(targets_single[0])
        self.assertIn("pipe:0", sender_cmd)
        self.assertEqual(sender_cmd[-2:], ["flv", targets_single[0].url])

        meta = {"settings": {"duration_seconds": 10800, "loops": 2, "copy_codec": True}}
        with patch.dict(
            os.environ,
            {
                "INPUT_DURATION_SECONDS": "120",
                "INPUT_CHANNELS": "youtube",
                "YT_STREAM_KEY": "@YT=yt-test",
                "TWITCH_STREAM_KEY": "tw=tw-test",
            },
            clear=False,
        ):
            cfg = resolve_runtime_config(meta)
            self.assertEqual(cfg["duration_seconds"], 120)
            self.assertEqual([t.platform for t in cfg["targets"]], ["youtube"])

    def test_channel_tag_prefix(self) -> None:
        with patch.dict(os.environ, {"CHANNEL_TAG": "Bhakti Channel"}, clear=True):
            self.assertTrue(_with_channel_tag("Live started").startswith("<b>[Bhakti Channel]</b>\n"))
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(_with_channel_tag("Live started"), "Live started")

    def test_24x7_commands_and_job_epoch_cap(self) -> None:
        res = parse_telegram_commands(
            [
                {"id": 10, "text": "/24x7 off", "is_video": False, "is_image": False, "filename": "", "size": 0, "reply_to_msg_id": None, "is_bot": False},
            ]
        )
        self.assertFalse(res["settings"]["continuous_24x7"])

        res2 = parse_telegram_commands(
            [
                {"id": 11, "text": "/24x7 on", "is_video": False, "is_image": False, "filename": "", "size": 0, "reply_to_msg_id": None, "is_bot": False},
            ],
            initial_state=res,
        )
        self.assertTrue(res2["settings"]["continuous_24x7"])

        now_epoch = int(time.time())
        with patch.dict(
            os.environ,
            {
                "JOB_START_EPOCH": str(now_epoch - 3600),
                "STREAM_DURATION_SECONDS": "18000",
                "YT_STREAM_KEY": "yt-key",
            },
            clear=True,
        ):
            cfg = resolve_runtime_config({})
            self.assertLessEqual(cfg["duration_seconds"], 16205)
            self.assertGreaterEqual(cfg["duration_seconds"], 16190)
            self.assertTrue(cfg["continuous_24x7"])

    def test_relay_next_and_watcher_decisions(self) -> None:
        ok, _ = should_relay_next(meta={"paused": False, "settings": {"continuous_24x7": True}}, state={})
        self.assertTrue(ok)

        ok_off, _ = should_relay_next(meta={"paused": False}, state={}, input_continuous="false")
        self.assertFalse(ok_off)

        ok_paused, _ = should_relay_next(
            meta={"paused": False},
            state={},
            latest_tg_settings={"paused": True, "continuous_24x7": True},
        )
        self.assertFalse(ok_paused)

        # Idle channel with video starts 24/7 relay
        d_idle = evaluate_channel_action(
            channel_key="main",
            resolved={"selected_video": {"message_id": 50}, "settings": {"paused": False, "continuous_24x7": True}},
            channel_state={"selected_msg_id": 50},
            watcher_channel_state={"last_dispatched_video_id": 50, "last_dispatch_ts": 0},
            active_run_ids=[],
            now_ts=10000.0,
        )
        self.assertEqual(d_idle["action"], "start_relay")

        # Active run with brand-new video uploaded triggers restart_new_video
        d_new = evaluate_channel_action(
            channel_key="main",
            resolved={"selected_video": {"message_id": 55}, "settings": {"paused": False, "continuous_24x7": True}},
            channel_state={"selected_msg_id": 50},
            watcher_channel_state={"initialized": True, "last_dispatched_video_id": 50, "last_dispatch_ts": 1000.0},
            active_run_ids=[999],
            now_ts=5000.0,
        )
        self.assertEqual(d_new["action"], "restart_new_video")

        # Paused channel stays noop when idle
        d_paused = evaluate_channel_action(
            channel_key="bhakti",
            resolved={"selected_video": {"message_id": 55}, "settings": {"paused": True, "continuous_24x7": True}},
            channel_state={"selected_msg_id": 50},
            watcher_channel_state={},
            active_run_ids=[],
            now_ts=5000.0,
        )
        self.assertEqual(d_paused["action"], "noop")

    def test_flv_parser_and_youtube_flags(self) -> None:
        targets = parse_stream_targets(yt_stream_key="@MyCh=yt1", twitch_stream_key="tw=tw1")
        cmd = build_ffmpeg_command(Path("input_video.mp4"), targets, 18000, pipe_stdout=True)
        self.assertIn("-r", cmd)
        self.assertIn("expr:gte(t,n_forced*2)", cmd)
        self.assertIn("-flvflags", cmd)
        self.assertIn("no_duration_filesize", cmd)

        def make_tag(tag_type: int, payload: bytes) -> bytes:
            header = bytes([tag_type]) + len(payload).to_bytes(3, "big") + b"\x00\x00\x00\x00\x00\x00\x00"
            prev_sz = (11 + len(payload)).to_bytes(4, "big")
            return header + payload + prev_sz

        flv_hdr = b"FLV\x01\x05\x00\x00\x00\x09\x00\x00\x00\x00"
        meta = make_tag(18, b"\x02\x00\x0aonMetaData")
        aud_seq = make_tag(8, b"\xaf\x00\x12\x10")
        vid_seq = make_tag(9, b"\x17\x00\x00\x00\x00")
        inter_frame = make_tag(9, b"\x27\x01\x00\x00\x00")
        key_frame = make_tag(9, b"\x17\x01\x00\x00\x00")

        parser = FlvStreamParser()
        out1 = parser.feed(flv_hdr + meta + aud_seq + vid_seq[:5])
        self.assertEqual(len(out1), 2)
        self.assertFalse(parser.has_sequence_headers)

        out2 = parser.feed(vid_seq[5:] + inter_frame + key_frame)
        self.assertTrue(parser.has_sequence_headers)
        self.assertEqual([kf for _, kf in out2], [False, False, True])
        self.assertEqual(parser.init_bytes, flv_hdr + meta + aud_seq + vid_seq)

    def test_google_drive_url_variants(self) -> None:
        from scripts.fetch_video import _resolve_direct_url

        u1 = "https://drive.google.com/file/u/0/d/1AbCdEfGhIjK_123/view?usp=drivesdk"
        u2 = "https://drive.google.com/uc?export=download&id=1AbCdEfGhIjK_123"
        self.assertEqual(extract_video_url_from_text(f"Check this {u1}"), u1)
        self.assertEqual(_resolve_direct_url(u1), u2)
        self.assertEqual(_resolve_direct_url(u2), u2)

    def test_youtube_meta_auto_transition_and_autobind(self) -> None:
        from unittest.mock import MagicMock
        from scripts.youtube_meta import apply_youtube_metadata

        token_resp = MagicMock(ok=True)
        token_resp.json.return_value = {"access_token": "tok"}
        bc_active = MagicMock(ok=True)
        bc_active.json.return_value = {
            "items": [
                {
                    "id": "vid123",
                    "snippet": {"title": "Old", "description": ""},
                    "status": {"lifeCycleStatus": "testing"},
                    "contentDetails": {"boundStreamId": "st1"},
                }
            ]
        }
        bc_empty = MagicMock(ok=True)
        bc_empty.json.return_value = {"items": []}
        streams_list = MagicMock(ok=True)
        streams_list.json.return_value = {
            "items": [
                {
                    "id": "st1",
                    "cdn": {"ingestionInfo": {"streamName": "key1"}},
                    "status": {"streamStatus": "active", "healthStatus": {"status": "good"}},
                }
            ]
        }
        trans_resp = MagicMock(ok=True)
        trans_resp.json.return_value = {"status": {"lifeCycleStatus": "live"}}
        put_resp = MagicMock(ok=True)

        with patch.dict(
            os.environ,
            {
                "YOUTUBE_CLIENT_ID": "cid",
                "YOUTUBE_CLIENT_SECRET": "csec",
                "YOUTUBE_REFRESH_TOKEN": "rtok",
                "YT_STREAM_KEY": "key1",
            },
            clear=True,
        ), patch("scripts.youtube_meta.requests.post", side_effect=[token_resp, trans_resp]), patch(
            "scripts.youtube_meta.requests.get", side_effect=[bc_active, bc_empty, streams_list, streams_list]
        ), patch("scripts.youtube_meta.requests.put", return_value=put_resp):
            res = apply_youtube_metadata(title="New Live Title", auto_transition=True)
            self.assertTrue(res["applied"])
            self.assertEqual(res["life_cycle_status"], "live")
            self.assertEqual(res["watch_url"], "https://www.youtube.com/watch?v=vid123")

        # Test unbound active stream auto-creates and binds a public broadcast
        created_bc = MagicMock(ok=True)
        created_bc.json.return_value = {"id": "new_bc_99"}
        bound_bc = MagicMock(ok=True)
        bound_bc.json.return_value = {
            "id": "new_bc_99",
            "snippet": {"title": "24/7 Live", "description": ""},
            "status": {"lifeCycleStatus": "ready"},
            "contentDetails": {"boundStreamId": "st1", "enableAutoStart": True},
        }
        testing_resp = MagicMock(ok=True)
        testing_resp.json.return_value = {"status": {"lifeCycleStatus": "testing"}}
        live_resp = MagicMock(ok=True)
        live_resp.json.return_value = {"status": {"lifeCycleStatus": "live"}}

        with patch.dict(
            os.environ,
            {
                "YOUTUBE_CLIENT_ID": "cid",
                "YOUTUBE_CLIENT_SECRET": "csec",
                "YOUTUBE_REFRESH_TOKEN": "rtok",
                "YT_STREAM_KEY": "key1",
            },
            clear=True,
        ), patch(
            "scripts.youtube_meta.requests.post",
            side_effect=[token_resp, created_bc, bound_bc, testing_resp, live_resp],
        ), patch(
            "scripts.youtube_meta.requests.get",
            side_effect=[bc_empty, bc_empty, streams_list, streams_list],
        ), patch("scripts.youtube_meta.requests.put", return_value=put_resp), patch(
            "scripts.youtube_meta.time.sleep", return_value=None
        ):
            res2 = apply_youtube_metadata(auto_transition=True)
            self.assertTrue(res2["applied"])
            self.assertEqual(res2["broadcast_id"], "new_bc_99")
            self.assertEqual(res2["life_cycle_status"], "live")

    def test_vertical_1080x2340_scales_to_720x1280(self) -> None:
        targets = parse_stream_targets(yt_stream_key="key1")
        cmd = build_ffmpeg_command(
            Path("input_video.mp4"),
            targets,
            18000,
            source_width=1080,
            source_height=2340,
        )
        self.assertIn("-vf", cmd)
        vf_idx = cmd.index("-vf")
        self.assertIn("720:1280", cmd[vf_idx + 1])


if __name__ == "__main__":
    unittest.main()
