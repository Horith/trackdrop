import os
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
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
            },
            {
                "name": "No MBID",
                "playcount": "3",
                "artist": {"name": "Another Artist"},
                "url": "https://musicbrainz.org/search?query=Another%20Artist%20No%20MBID&type=recording",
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
            self.assertIn("My weekly listening stats", output.getvalue())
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
        self.assertEqual(current, {"Artist & Co - A <Song>": 1})


if __name__ == "__main__":
    unittest.main()
