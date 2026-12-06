import os
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime
from io import StringIO
from pathlib import Path
from zoneinfo import ZoneInfo
from unittest.mock import Mock, patch

import bot


class ListenBrainzTests(unittest.TestCase):
    @patch.dict(os.environ, {"LISTENBRAINZ_USER": "artist/fan"}, clear=False)
    @patch("bot.requests.get")
    def test_fetch_tracks_uses_weekly_recordings_and_normalizes_response(self, get):
        response = Mock()
        response.status_code = 200
        response.json.return_value = {
            "payload": {
                "recordings": [{
                    "track_name": "A <Song>",
                    "artist_name": "An Artist",
                    "listen_count": 12,
                    "recording_mbid": "1234-5678",
                    "release_mbid": "release-1234",
                }, {
                    "track_name": "No MBID",
                    "artist_name": "Another Artist",
                    "listen_count": 3,
                }]
            }
        }
        get.return_value = response

        tracks = bot.fetch_tracks(limit=5, fake=False)

        get.assert_called_once_with(
            "https://api.listenbrainz.org/1/stats/user/artist%2Ffan/recordings",
            params={"range": "week", "count": 5},
            headers={"User-Agent": bot.USER_AGENT},
            timeout=15,
        )
        self.assertEqual(tracks, [
            {
                "name": "A <Song>",
                "playcount": "12",
                "artist": {"name": "An Artist"},
                "url": "https://musicbrainz.org/recording/1234-5678",
                "cover_art_url": "https://coverartarchive.org/release/release-1234/front-250",
            },
            {
                "name": "No MBID",
                "playcount": "3",
                "artist": {"name": "Another Artist"},
                "url": "https://musicbrainz.org/search?query=Another%20Artist%20No%20MBID&type=recording",
                "cover_art_url": None,
            },
        ])

    @patch("bot.requests.get")
    def test_no_weekly_statistics_returns_no_tracks(self, get):
        response = Mock(status_code=204)
        get.return_value = response

        self.assertEqual(bot.listenbrainz_recordings("user", 5), [])
        response.json.assert_not_called()

    @patch.dict(os.environ, {"LISTENBRAINZ_USER": "user"}, clear=False)
    @patch("bot.requests.get")
    def test_invalid_recording_response_is_reported(self, get):
        response = Mock(status_code=200)
        response.json.return_value = {"payload": {"recordings": [{}]}}
        get.return_value = response

        with self.assertRaisesRegex(RuntimeError, "invalid recording"):
            bot.fetch_tracks(limit=5, fake=False)

    @patch("bot.requests.get")
    def test_fake_tracks_do_not_call_listenbrainz(self, get):
        tracks = bot.fetch_tracks(limit=2, fake=True)

        get.assert_not_called()
        self.assertEqual(len(tracks), 2)

    def test_dry_run_prints_message_without_sending_or_saving(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            output = StringIO()
            with patch.object(bot, "DATA_DIR", Path(temp_dir)), \
                    patch.object(bot, "send") as send, \
                    redirect_stdout(output):
                result = bot.run_job(limit=1, fake=True, mode="dry")

            self.assertTrue(result)
            self.assertIn("TRACKDROP", output.getvalue())
            send.assert_not_called()
            self.assertFalse((Path(temp_dir) / "last_week.json").exists())

    @patch.dict(os.environ, {"TG_BOT_TOKEN": "token", "TG_TEST_CHAT_ID": "test-chat"}, clear=False)
    def test_test_mode_sends_to_test_chat_without_saving(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            with patch.object(bot, "DATA_DIR", Path(temp_dir)), \
                    patch.object(bot, "send") as send:
                result = bot.run_job(limit=1, fake=True, mode="test")

            self.assertTrue(result)
            send.assert_called_once()
            self.assertEqual(send.call_args.args[:2], ("token", "test-chat"))
            self.assertFalse((Path(temp_dir) / "last_week.json").exists())

    def test_message_escapes_track_text_and_uses_musicbrainz_link(self):
        tracks = [{
            "name": "A <Song>",
            "playcount": "4",
            "artist": {"name": "Artist & Co"},
            "url": "https://musicbrainz.org/recording/1234",
        }]
        message, current = bot.build_message(tracks, {})

        self.assertIn("MusicBrainz", message)
        self.assertIn("A &lt;Song&gt;", message)
        self.assertIn("Artist &amp; Co", message)
        self.assertIn("❤️", message)
        self.assertNotIn("█", message)
        self.assertEqual(current, {"Artist & Co - A <Song>": 1})


class TelegramCommandTests(unittest.TestCase):
    @patch.dict(os.environ, {"LISTENBRAINZ_USER": "user"}, clear=False)
    @patch("bot.listenbrainz_recent_listens", return_value=[])
    @patch("bot.send")
    def test_trackstats_accepts_bot_mention_before_command(self, send, fetch_listens):
        update = {
            "message": {
                "text": "@TrackDR0Pbot /trackstats",
                "chat": {"id": -100123},
            }
        }

        bot.handle_telegram_update(update, limit=5, token="token")

        fetch_listens.assert_called_once_with("user", count=10)
        send.assert_called_once()
        self.assertEqual(send.call_args.args[:2], ("token", "-100123"))
        self.assertIn("No recent ListenBrainz listens", send.call_args.args[2])

    @patch("bot.send")
    def test_start_replies_with_command_help(self, send):
        update = {
            "message": {
                "text": "/start",
                "chat": {"id": 123},
            }
        }

        bot.handle_telegram_update(update, limit=5, token="token")

        send.assert_called_once()
        self.assertIn("/trackstats", send.call_args.args[2])

    @patch.dict(os.environ, {"LISTENBRAINZ_USER": "user"}, clear=False)
    @patch("bot.listenbrainz_recent_listens")
    @patch("bot.send")
    def test_trackstats_channel_command_replies_with_recent_listens(self, send, fetch_listens):
        fetch_listens.return_value = [{
            "title": "A Song",
            "artist": "An Artist",
            "listened_at": 1_700_000_000,
            "duration_ms": 184_000,
            "recording_msid": "recording-msid",
            "artist_mbid": "artist-mbid",
        }]
        update = {
            "channel_post": {
                "text": "/trackstats@TrackdropBot",
                "chat": {"id": -100123},
            }
        }

        with tempfile.TemporaryDirectory() as temp_dir:
            with patch.object(bot, "DATA_DIR", Path(temp_dir)):
                bot.handle_telegram_update(update, limit=5, token="token")

            self.assertFalse((Path(temp_dir) / "last_week.json").exists())

        fetch_listens.assert_called_once_with("user", count=10)
        send.assert_called_once()
        self.assertEqual(send.call_args.args[:2], ("token", "-100123"))
        self.assertIn("A Song", send.call_args.args[2])
        self.assertIn("YouTube Music", send.call_args.args[2])

    @patch("bot.send")
    def test_trackstats_without_weekly_listens_replies_with_empty_notice(self, send):
        update = {
            "message": {
                "text": "/trackstats",
                "chat": {"id": 123},
            }
        }

        with patch("bot.listenbrainz_recent_listens", return_value=[]):
            with patch.dict(os.environ, {"LISTENBRAINZ_USER": "user"}, clear=False):
                bot.handle_telegram_update(update, limit=5, token="token")

        send.assert_called_once_with(
            "token",
            "123",
            "🎧 <b>TRACKDROP</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "<i>No recent ListenBrainz listens found.</i>",
        )

    @patch("bot.requests.get")
    def test_poll_saves_offset_after_ignoring_non_command_updates(self, get):
        response = Mock()
        response.json.return_value = {
            "ok": True,
            "result": [{"update_id": 42, "message": {"text": "hello"}}],
        }
        get.return_value = response

        with tempfile.TemporaryDirectory() as temp_dir:
            offset_file = Path(temp_dir) / "telegram_update_offset.txt"
            bot.poll_telegram_updates("token", limit=5, offset_file=offset_file)

            self.assertEqual(offset_file.read_text(encoding="utf-8"), "43")

        get.assert_called_once_with(
            "https://api.telegram.org/bottoken/getUpdates",
            params={"timeout": 20, "allowed_updates": '["message", "channel_post"]'},
            timeout=30,
        )

    @patch.dict(os.environ, {"TG_CHAT_ID": "-100123"}, clear=False)
    @patch("bot.send")
    def test_startup_notification_goes_to_main_chat(self, send):
        bot.send_startup_notification("token")

        send.assert_called_once()
        self.assertEqual(send.call_args.args[:2], ("token", "-100123"))
        self.assertIn("Trackdrop is online", send.call_args.args[2])


class RecentListenTests(unittest.TestCase):
    @patch("bot.requests.get")
    def test_recent_listens_request_normalizes_track_and_artist_ids(self, get):
        response = Mock(status_code=200)
        response.json.return_value = {
            "payload": {
                "listens": [{
                    "listened_at": 1_700_000_000,
                    "track_metadata": {
                        "track_name": "Song <One>",
                        "artist_name": "Artist & Band",
                        "additional_info": {
                            "recording_msid": "track-msid",
                            "duration_ms": 191000,
                            "recording_mbid": "recording-mbid",
                            "release_mbid": "release-mbid",
                        },
                        "mbid_mapping": {
                            "artist_mbids": ["artist-mbid"],
                        },
                    },
                }]
            }
        }
        get.return_value = response

        listens = bot.listenbrainz_recent_listens("EddieOcane", count=10)

        get.assert_called_once_with(
            "https://api.listenbrainz.org/1/user/EddieOcane/listens",
            params={"count": 10},
            headers={"User-Agent": bot.USER_AGENT},
            timeout=15,
        )
        self.assertEqual(listens, [{
            "title": "Song <One>",
            "artist": "Artist & Band",
            "listened_at": 1_700_000_000,
            "duration_ms": 191000,
            "recording_msid": "track-msid",
            "recording_mbid": "recording-mbid",
            "artist_mbid": "artist-mbid",
            "release_mbid": "release-mbid",
            "cover_art_url": "https://coverartarchive.org/release/release-mbid/front-250",
        }])

    @patch("bot.requests.get")
    def test_recent_listens_supports_max_timestamp_for_daily_cutoff(self, get):
        response = Mock(status_code=200)
        response.json.return_value = {"payload": {"listens": []}}
        get.return_value = response

        self.assertEqual(
            bot.listenbrainz_recent_listens("user", count=1000, max_ts=1_800_000_001),
            [],
        )

        get.assert_called_once_with(
            "https://api.listenbrainz.org/1/user/user/listens",
            params={"count": 1000, "max_ts": 1_800_000_001},
            headers={"User-Agent": bot.USER_AGENT},
            timeout=15,
        )

    def test_recent_listens_message_links_track_artist_and_youtube_music(self):
        message = bot.build_recent_listens_message([{
            "title": "Song <One>",
            "artist": "Artist & Band",
            "listened_at": 1000,
            "duration_ms": 191000,
            "recording_msid": "track-msid",
            "artist_mbid": "artist-mbid",
        }])

        self.assertIn('href="https://listenbrainz.org/track/track-msid"', message)
        self.assertIn('href="https://listenbrainz.org/artist/artist-mbid/"', message)
        self.assertIn(
            "https://music.youtube.com/search?q=Artist%20%26%20Band%20Song%20%3COne%3E",
            message,
        )
        self.assertIn("3:11", message)
        self.assertIn("Song &lt;One&gt;", message)

    def test_relative_time_formats_minutes_hours_and_days(self):
        self.assertEqual(bot.time_ago(1000, now=2020), "17 minutes ago")
        self.assertEqual(bot.time_ago(1000, now=7300), "1 hour ago")
        self.assertEqual(bot.time_ago(1000, now=87400), "1 day ago")


class DailyReportTests(unittest.TestCase):
    def test_daily_top_track_counts_only_listens_inside_the_window(self):
        listens = [
            {"title": "Top", "artist": "Artist", "recording_mbid": "top-id",
             "recording_msid": "one", "listened_at": 500},
            {"title": "Top", "artist": "Artist", "recording_mbid": "top-id",
             "recording_msid": "two", "listened_at": 700},
            {"title": "Outside", "artist": "Artist", "recording_mbid": "out-id",
             "recording_msid": "three", "listened_at": 1000},
            {"title": "Too early", "artist": "Artist", "recording_mbid": "early-id",
             "recording_msid": "four", "listened_at": 99},
        ]

        top = bot.daily_top_track(listens, start_ts=100, end_ts=999)

        self.assertEqual(top["title"], "Top")
        self.assertEqual(top["play_count"], 2)

    def test_daily_message_uses_listenbrainz_and_fixed_spotify_link(self):
        timezone = ZoneInfo("Europe/Rome")
        start = datetime(2026, 12, 7, 0, 0, tzinfo=timezone)
        end = datetime(2026, 12, 7, 20, 30, tzinfo=timezone)
        message = bot.build_daily_message({
            "title": "Song <One>",
            "artist": "Artist & Band",
            "recording_msid": "track-msid",
            "recording_mbid": "recording-mbid",
            "artist_mbid": "artist-mbid",
            "play_count": 4,
        }, start, end)

        self.assertIn('href="https://listenbrainz.org/track/track-msid"', message)
        self.assertIn('href="https://listenbrainz.org/artist/artist-mbid/"', message)
        self.assertIn('<a href="https://bit.ly/4B8fTJy">Spotify</a>', message)
        self.assertIn("https://music.youtube.com/search?q=Artist%20%26%20Band%20Song%20%3COne%3E", message)
        self.assertIn("https://musicbrainz.org/recording/recording-mbid", message)
        self.assertIn("Song &lt;One&gt;", message)

    @patch.dict(os.environ, {"LISTENBRAINZ_USER": "user"}, clear=False)
    @patch("bot.listenbrainz_recent_listens")
    def test_daily_job_uses_timestamp_cutoff_and_previews_top_track(self, fetch_listens):
        timezone = ZoneInfo("Europe/Rome")
        end = datetime(2026, 12, 7, 20, 30, tzinfo=timezone)
        start_ts = int(end.replace(hour=0, minute=0).timestamp())
        fetch_listens.return_value = [{
            "title": "Most Played",
            "artist": "Artist",
            "listened_at": start_ts + 600,
            "recording_msid": "track-id",
            "recording_mbid": None,
            "artist_mbid": None,
            "release_mbid": None,
            "cover_art_url": None,
        }] * 3
        output = StringIO()

        with redirect_stdout(output):
            sent = bot.run_daily_job("dry", period_end=end)

        self.assertTrue(sent)
        fetch_listens.assert_called_once_with(
            "user",
            count=bot.DAILY_LISTEN_LIMIT,
            max_ts=int(end.timestamp()) + 1,
        )
        self.assertIn("Most Played", output.getvalue())
        self.assertIn("3</b> ascolti", output.getvalue())

    @patch.dict(os.environ, {"LISTENBRAINZ_USER": "user"}, clear=False)
    @patch("bot.send")
    @patch("bot.listenbrainz_recent_listens", return_value=[])
    def test_daily_job_skips_post_when_there_are_no_listens(self, fetch_listens, send):
        sent = bot.run_daily_job("real")

        self.assertFalse(sent)
        fetch_listens.assert_called_once()
        send.assert_not_called()

    @patch("bot.send")
    @patch("bot.send_photo")
    @patch("bot.requests.get")
    def test_daily_report_attaches_album_cover_then_sends_links(self, get, send_photo, send):
        get.return_value = Mock(
            status_code=200,
            content=b"cover",
            headers={"Content-Type": "image/jpeg"},
        )
        track = {
            "title": "Top Song",
            "artist": "Top Artist",
            "play_count": 3,
            "cover_art_url": "https://coverartarchive.org/release/release-id/front-250",
        }

        bot.send_daily_report("token", "chat", "daily links", track)

        get.assert_called_once_with(track["cover_art_url"], timeout=15)
        send_photo.assert_called_once()
        self.assertIn("Top Song", send_photo.call_args.args[4])
        send.assert_called_once_with("token", "chat", "daily links")


class WeeklyReportTests(unittest.TestCase):
    @patch("bot.send")
    @patch("bot.send_photo")
    @patch("bot.requests.get")
    def test_weekly_report_sends_cover_then_formatted_message(self, get, send_photo, send):
        image = Mock(status_code=200, content=b"cover", headers={"Content-Type": "image/jpeg"})
        get.return_value = image
        tracks = [{
            "name": "Top Song",
            "playcount": "12",
            "artist": {"name": "Top Artist"},
            "cover_art_url": "https://coverartarchive.org/release/release-1234/front-250",
        }]

        bot.send_weekly_report("token", "chat", "weekly text", tracks)

        get.assert_called_once_with(tracks[0]["cover_art_url"], timeout=15)
        send_photo.assert_called_once()
        self.assertEqual(send_photo.call_args.args[:2], ("token", "chat"))
        self.assertIn("Top Song", send_photo.call_args.args[4])
        send.assert_called_once_with("token", "chat", "weekly text")


if __name__ == "__main__":
    unittest.main()
