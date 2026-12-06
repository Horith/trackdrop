#!/usr/bin/env python3
"""
ListenBrainz listening reports sent to Telegram.

Modes:
  python3 bot.py                  send to the group (TG_CHAT_ID), save state
  python3 bot.py --dry-run        print the message, don't send or save state
  python3 bot.py --test           send to TG_TEST_CHAT_ID, don't save state
  python3 bot.py --fake           use sample data without an API call
  python3 bot.py --daily          send today's most-listened track
  python3 bot.py --daemon         poll /trackstats and send scheduled reports
"""
import argparse
import html
import json
import os
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo

import requests

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR  # overridden in main() by DATA_DIR (Docker volume)
LISTENBRAINZ_URL = "https://api.listenbrainz.org/1"
USER_AGENT = "Trackdrop/1.0 (https://github.com/Horith/trackdrop)"
RECENT_LISTEN_LIMIT = 10
DAILY_LISTEN_LIMIT = 1000
SPOTIFY_LINK = "https://bit.ly/4B8fTJy"


def load_env(path: Path) -> None:
    """Load a straightforward .env file (KEY=VALUE) without external reliances."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def need(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        sys.exit(f"Missing environment variable: {name}")
    return value


def listenbrainz_recordings(user: str, limit: int) -> list[dict]:
    r = requests.get(
        f"{LISTENBRAINZ_URL}/stats/user/{quote(user, safe='')}/recordings",
        params={"range": "week", "count": limit},
        headers={"User-Agent": USER_AGENT},
        timeout=15,
    )
    if r.status_code == 204:
        return []
    r.raise_for_status()
    data = r.json()
    payload = data.get("payload") if isinstance(data, dict) else None
    recordings = payload.get("recordings") if isinstance(payload, dict) else None
    if not isinstance(recordings, list):
        raise RuntimeError("ListenBrainz returned an unexpected top-recordings response")

    tracks = []
    for recording in recordings:
        try:
            title = recording["track_name"]
            artist = recording["artist_name"]
            plays = int(recording["listen_count"])
        except (KeyError, TypeError, ValueError) as exc:
            raise RuntimeError("ListenBrainz returned an invalid recording") from exc
        if not isinstance(title, str) or not title or not isinstance(artist, str) or not artist:
            raise RuntimeError("ListenBrainz returned a recording without a title or artist")

        recording_mbid = recording.get("recording_mbid")
        release_mbid = recording.get("caa_release_mbid") or recording.get("release_mbid")
        cover_art_url = cover_art_url_for_release(release_mbid)
        if recording_mbid:
            url = f"https://musicbrainz.org/recording/{quote(recording_mbid, safe='')}"
        else:
            query = quote(f"{artist} {title}", safe="")
            url = f"https://musicbrainz.org/search?query={query}&type=recording"
        tracks.append({
            "name": title,
            "playcount": str(plays),
            "artist": {"name": artist},
            "url": url,
            "cover_art_url": cover_art_url,
        })
    return tracks


def cover_art_url_for_release(release_mbid: str | None) -> str | None:
    if not isinstance(release_mbid, str) or not release_mbid:
        return None
    return (
        f"https://coverartarchive.org/release/"
        f"{quote(release_mbid, safe='')}/front-250"
    )


def listenbrainz_recent_listens(
    user: str,
    count: int = RECENT_LISTEN_LIMIT,
    *,
    max_ts: int | None = None,
) -> list[dict]:
    params = {"count": count}
    if max_ts is not None:
        params["max_ts"] = max_ts
    r = requests.get(
        f"{LISTENBRAINZ_URL}/user/{quote(user, safe='')}/listens",
        params=params,
        headers={"User-Agent": USER_AGENT},
        timeout=15,
    )
    if r.status_code == 204:
        return []
    r.raise_for_status()
    data = r.json()
    payload = data.get("payload") if isinstance(data, dict) else None
    listens = payload.get("listens") if isinstance(payload, dict) else None
    if not isinstance(listens, list):
        raise RuntimeError("ListenBrainz returned an unexpected recent-listens response")

    result = []
    for listen in listens:
        metadata = listen.get("track_metadata") if isinstance(listen, dict) else None
        if not isinstance(metadata, dict):
            raise RuntimeError("ListenBrainz returned a listen without track metadata")
        title = metadata.get("track_name")
        artist = metadata.get("artist_name")
        if not isinstance(title, str) or not title or not isinstance(artist, str) or not artist:
            raise RuntimeError("ListenBrainz returned a listen without a title or artist")

        additional = metadata.get("additional_info")
        additional = additional if isinstance(additional, dict) else {}
        mapping = metadata.get("mbid_mapping")
        mapping = mapping if isinstance(mapping, dict) else {}
        artist_mbids = mapping.get("artist_mbids") or additional.get("artist_mbids") or []
        artist_mbid = next(
            (mbid for mbid in artist_mbids if isinstance(mbid, str) and mbid),
            None,
        ) if isinstance(artist_mbids, list) else None
        recording_msid = additional.get("recording_msid") or listen.get("recording_msid")
        if not isinstance(recording_msid, str):
            recording_msid = None
        recording_mbid = mapping.get("recording_mbid") or additional.get("recording_mbid")
        if not isinstance(recording_mbid, str):
            recording_mbid = None
        release_mbid = (
            mapping.get("caa_release_mbid")
            or mapping.get("release_mbid")
            or additional.get("caa_release_mbid")
            or additional.get("release_mbid")
        )
        if not isinstance(release_mbid, str):
            release_mbid = None
        try:
            listened_at = int(listen["listened_at"])
        except (KeyError, TypeError, ValueError) as exc:
            raise RuntimeError("ListenBrainz returned an invalid listen timestamp") from exc
        try:
            duration_ms = int(additional["duration_ms"]) if additional.get("duration_ms") else None
        except (TypeError, ValueError) as exc:
            raise RuntimeError("ListenBrainz returned an invalid track duration") from exc

        result.append({
            "title": title,
            "artist": artist,
            "listened_at": listened_at,
            "duration_ms": duration_ms,
            "recording_msid": recording_msid,
            "recording_mbid": recording_mbid,
            "artist_mbid": artist_mbid,
            "release_mbid": release_mbid,
            "cover_art_url": cover_art_url_for_release(release_mbid),
        })
    return result


def daily_top_track(listens: list[dict], start_ts: int, end_ts: int) -> dict | None:
    grouped: dict[str, dict] = {}
    for listen in listens:
        listened_at = listen["listened_at"]
        if not start_ts <= listened_at <= end_ts:
            continue
        recording_id = listen.get("recording_mbid") or listen.get("recording_msid")
        fallback_id = f"{listen['artist'].casefold()}|{listen['title'].casefold()}"
        key = f"recording:{recording_id}" if recording_id else f"name:{fallback_id}"
        if key not in grouped:
            grouped[key] = {**listen, "play_count": 0}
        else:
            metadata_fields = (
                "recording_msid", "recording_mbid", "artist_mbid", "release_mbid", "cover_art_url",
            )
            for field in metadata_fields:
                if not grouped[key].get(field) and listen.get(field):
                    grouped[key][field] = listen[field]
        grouped[key]["play_count"] += 1
    if not grouped:
        return None
    return max(grouped.values(), key=lambda track: (track["play_count"], track["listened_at"]))


def fake_daily_listens(end: datetime) -> list[dict]:
    samples = [
        ("AC/DC", "Back In Black", 5),
        ("Guns N' Roses", "Sweet Child O' Mine", 3),
        ("Daft Punk", "Around the World & Back", 2),
    ]
    listens = []
    for sample_index, (artist, title, count) in enumerate(samples, start=1):
        for index in range(count):
            listens.append({
                "title": title,
                "artist": artist,
                "listened_at": int(end.timestamp()) - index * 600,
                "recording_msid": f"fake-track-{sample_index}",
                "recording_mbid": None,
                "artist_mbid": None,
                "release_mbid": None,
                "cover_art_url": None,
            })
    return listens


def fake_tracks(limit: int) -> list[dict]:
    """Test data, intentionally including awkward characters to test HTML escaping."""
    sample = [
        ("AC/DC", "Back In Black", 23),
        ("Guns N' Roses", "Sweet Child O' Mine", 17),
        ("Sigur Ros", "Hoppipolla <live>", 12),
        ("Daft Punk", "Around the World & Back", 9),
        ("Nina Simone", "Feeling Good [Remastered]", 4),
        ("Massive Attack", "Teardrop", 3),
        ("Radiohead", "Weird Fishes/Arpeggi", 3),
        ("Bjork", "Hyperballad", 2),
        ("Portishead", "Roads", 2),
        ("Burial", "Archangel", 1),
    ]
    return [
        {"name": t, "playcount": str(p), "artist": {"name": a},
         "url": f"https://musicbrainz.org/search?query={quote(a + ' ' + t, safe='')}&type=recording"}
        for a, t, p in sample[:limit]
    ]


def heart_bar(value: int, max_value: int, width: int = 5) -> str:
    filled = round(width * value / max_value) if max_value else 0
    if value > 0:
        filled = max(1, filled)
    return "❤️" * filled + "🤍" * (width - filled)


def movement(key: str, rank: int, prev: dict) -> str:
    if key not in prev:
        return "NEW"
    diff = prev[key] - rank
    if diff > 0:
        return f"▲{diff}"
    if diff < 0:
        return f"▼{abs(diff)}"
    return "="


def build_message(tracks: list[dict], prev: dict) -> tuple[str, dict]:
    max_plays = int(tracks[0]["playcount"])
    current: dict[str, int] = {}
    lines = [
        "🎧 <b>TRACKDROP</b>",
        "<i>Your weekly listening recap</i>",
        "━━━━━━━━━━━━━━━━━━",
        "",
    ]

    for i, t in enumerate(tracks, start=1):
        artist = t["artist"]["name"]
        title = t["name"]
        plays = int(t["playcount"])
        key = f"{artist} - {title}"
        current[key] = i

        q = quote(f"{artist} {title}", safe="")
        links = (
            f'<a href="{html.escape(t["url"], quote=True)}">MusicBrainz</a> · '
            f'<a href="https://open.spotify.com/search/{q}">Spotify</a> · '
            f'<a href="https://music.youtube.com/search?q={q}">YouTube Music</a>'
        )
        lines.append(
            f"<b>{i:02d} · {html.escape(title)}</b>  <code>{movement(key, i, prev)}</code>\n"
            f"🎤 {html.escape(artist)}\n"
            f"💗 {heart_bar(plays, max_plays)}  <b>{plays}</b> plays\n"
            f"🔗 {links}\n"
        )

    top_artist = tracks[0]["artist"]["name"]
    lines.append(
        "━━━━━━━━━━━━━━━━━━\n"
        f"🏆 Most-played artist: <b>{html.escape(top_artist)}</b> "
        f"· <b>{max_plays}</b> plays"
    )
    return "\n".join(lines), current


def format_duration(duration_ms: int) -> str:
    total_seconds = duration_ms // 1000
    return f"{total_seconds // 60}:{total_seconds % 60:02d}"


def time_ago(timestamp: int, now: float | None = None) -> str:
    elapsed_minutes = max(0, int(((now if now is not None else datetime.now().timestamp()) - timestamp) // 60))
    if elapsed_minutes < 1:
        return "just now"
    if elapsed_minutes < 60:
        unit = "minute" if elapsed_minutes == 1 else "minutes"
        return f"{elapsed_minutes} {unit} ago"
    elapsed_hours = elapsed_minutes // 60
    if elapsed_hours < 24:
        unit = "hour" if elapsed_hours == 1 else "hours"
        return f"{elapsed_hours} {unit} ago"
    elapsed_days = elapsed_hours // 24
    unit = "day" if elapsed_days == 1 else "days"
    return f"{elapsed_days} {unit} ago"


def format_listen_time(timestamp: int) -> str:
    timezone = ZoneInfo(os.environ.get("TZ", "Europe/Rome"))
    return datetime.fromtimestamp(timestamp, timezone).strftime("%H:%M")


def build_recent_listens_message(listens: list[dict]) -> str:
    lines = [
        "🎧 <b>YOUR LATEST LISTENS</b>",
        "<i>ListenBrainz · newest first</i>",
        "━━━━━━━━━━━━━━━━━━",
        "",
    ]
    for index, listen in enumerate(listens, start=1):
        title = html.escape(listen["title"])
        artist = html.escape(listen["artist"])
        recording_msid = listen.get("recording_msid")
        if recording_msid:
            title = (
                f'<a href="https://listenbrainz.org/track/'
                f'{quote(recording_msid, safe="")}">{title}</a>'
            )
        artist_mbid = listen.get("artist_mbid")
        if artist_mbid:
            artist = (
                f'<a href="https://listenbrainz.org/artist/'
                f'{quote(artist_mbid, safe="")}/">{artist}</a>'
            )
        youtube_query = quote(f'{listen["artist"]} {listen["title"]}', safe="")

        details = []
        if listen.get("duration_ms"):
            details.append(format_duration(listen["duration_ms"]))
        if listen.get("listened_at") is not None:
            details.insert(0, format_listen_time(listen["listened_at"]))
            details.append(time_ago(listen["listened_at"]))
        detail_line = f" · {' · '.join(details)}" if details else ""
        lines.append(
            f"<b>{index:02d} · {title}</b>  "
            f'<a href="https://music.youtube.com/search?q={youtube_query}">▶ YouTube Music</a>\n'
            f"🎤 {artist}\n"
            f"🕒 {detail_line.lstrip(' ·')}\n"
        )
    return "\n".join(lines)


def build_daily_message(track: dict, start: datetime, end: datetime) -> str:
    title = html.escape(track["title"])
    artist = html.escape(track["artist"])
    recording_msid = track.get("recording_msid")
    recording_mbid = track.get("recording_mbid")
    artist_mbid = track.get("artist_mbid")

    if recording_msid:
        title = (
            f'<a href="https://listenbrainz.org/track/'
            f'{quote(recording_msid, safe="")}">{title}</a>'
        )
    elif recording_mbid:
        title = (
            f'<a href="https://musicbrainz.org/recording/'
            f'{quote(recording_mbid, safe="")}">{title}</a>'
        )
    if artist_mbid:
        artist = (
            f'<a href="https://listenbrainz.org/artist/'
            f'{quote(artist_mbid, safe="")}/">{artist}</a>'
        )

    query = quote(f'{track["artist"]} {track["title"]}', safe="")
    links = (
        f'<a href="{SPOTIFY_LINK}">Spotify</a> · '
        f'<a href="https://music.youtube.com/search?q={query}">YouTube Music</a>'
    )
    if recording_mbid:
        links += (
            f' · <a href="https://musicbrainz.org/recording/'
            f'{quote(recording_mbid, safe="")}">MusicBrainz</a>'
        )

    timezone = start.tzinfo.key if isinstance(start.tzinfo, ZoneInfo) else "local time"
    return (
        "🎧 <b>TRACKDROP · BRANO PIÙ ASCOLTATO OGGI</b>\n"
        f"<i>{start.strftime('%H:%M')}–{end.strftime('%H:%M')} · {html.escape(timezone)}</i>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        f"🎵 <b>{title}</b>\n"
        f"🎤 {artist}\n"
        f"❤️ <b>{track['play_count']}</b> ascolti\n\n"
        f"🔗 {links}"
    )


def send(token: str, chat_id: str, text: str) -> None:
    r = requests.post(
        f"https://api.telegram.org/bot{token}/sendMessage",
        json={"chat_id": chat_id, "text": text, "parse_mode": "HTML",
              "disable_web_page_preview": True},
        timeout=15,
    )
    if not r.ok:
        raise RuntimeError(f"Telegram responded with {r.status_code}: {r.text}")


def send_photo(token: str, chat_id: str, photo: bytes, content_type: str, caption: str) -> None:
    r = requests.post(
        f"https://api.telegram.org/bot{token}/sendPhoto",
        data={"chat_id": chat_id, "caption": caption, "parse_mode": "HTML"},
        files={"photo": ("cover.jpg", photo, content_type)},
        timeout=30,
    )
    if not r.ok:
        raise RuntimeError(f"Telegram responded with {r.status_code}: {r.text}")


def send_weekly_report(token: str, chat_id: str, text: str, tracks: list[dict]) -> None:
    top_track = tracks[0]
    cover_url = top_track.get("cover_art_url")
    if cover_url:
        try:
            response = requests.get(cover_url, timeout=15)
            response.raise_for_status()
            content_type = response.headers.get("Content-Type", "").split(";", 1)[0]
            if not content_type.startswith("image/"):
                raise RuntimeError("cover art URL did not return an image")
            if len(response.content) > 10 * 1024 * 1024:
                raise RuntimeError("cover art exceeds Telegram's 10 MB photo limit")
            title = html.escape(top_track["name"])
            artist = html.escape(top_track["artist"]["name"])
            plays = int(top_track["playcount"])
            caption = (
                f"🏆 <b>Most-played song this week</b>\n"
                f"<b>{title}</b> — {artist}\n"
                f"❤️ {plays} plays"
            )
            send_photo(token, chat_id, response.content, content_type, caption)
        except (requests.RequestException, RuntimeError) as exc:
            log(f"Cover image unavailable; sending text report only: {exc}")
    else:
        log("No album release ID for the top track; sending text report only.")
    send(token, chat_id, text)


def send_daily_report(token: str, chat_id: str, text: str, track: dict) -> None:
    cover_url = track.get("cover_art_url")
    if cover_url:
        try:
            response = requests.get(cover_url, timeout=15)
            response.raise_for_status()
            content_type = response.headers.get("Content-Type", "").split(";", 1)[0]
            if not content_type.startswith("image/"):
                raise RuntimeError("cover art URL did not return an image")
            if len(response.content) > 10 * 1024 * 1024:
                raise RuntimeError("cover art exceeds Telegram's 10 MB photo limit")
            caption = (
                "🏆 <b>Brano più ascoltato oggi</b>\n"
                f"<b>{html.escape(track['title'])}</b> — {html.escape(track['artist'])}\n"
                f"❤️ {track['play_count']} ascolti"
            )
            send_photo(token, chat_id, response.content, content_type, caption)
        except (requests.RequestException, RuntimeError) as exc:
            log(f"Daily cover image unavailable; sending text report only: {exc}")
    else:
        log("No album release ID for today's top track; sending text report only.")
    send(token, chat_id, text)


def send_startup_notification(token: str) -> None:
    send(
        token,
        need("TG_CHAT_ID"),
        "✅ <b>Trackdrop is online</b>\n"
        "<i>Daily and weekly ListenBrainz stats are running. Send /trackstats for the latest recap. "
        "In groups, use /trackstats@TrackDR0Pbot or mention the bot before the command.</i>",
    )


def log(msg: str) -> None:
    print(f"[{datetime.now().isoformat(timespec='seconds')}] {msg}", flush=True)


def fetch_tracks(limit: int, fake: bool) -> list[dict]:
    if fake:
        return fake_tracks(limit)
    return listenbrainz_recordings(need("LISTENBRAINZ_USER"), limit)


def handle_telegram_update(update: dict, limit: int, token: str) -> None:
    message = update.get("message") or update.get("channel_post")
    if not isinstance(message, dict):
        return
    text = message.get("text")
    if not isinstance(text, str) or not text.strip():
        return

    words = text.strip().split()
    command_word = words[0]
    if command_word.startswith("@") and len(words) > 1:
        command_word = words[1]
    command = command_word.split("@", 1)[0].casefold()
    if command not in {"/start", "/trackstats"}:
        return

    chat = message.get("chat")
    if not isinstance(chat, dict) or chat.get("id") is None:
        raise RuntimeError(f"Telegram {command} update has no chat ID")
    chat_id = str(chat["id"])
    if command == "/start":
        send(
            token,
            chat_id,
            "🎧 <b>Trackdrop</b>\n"
            "Use /trackstats to see your latest 10 ListenBrainz listens.\n"
            "In groups, send /trackstats@TrackDR0Pbot or mention the bot before the command.",
        )
        log("Replied to /start.")
        return

    log("Received /trackstats command.")

    try:
        listens = listenbrainz_recent_listens(
            need("LISTENBRAINZ_USER"),
            count=RECENT_LISTEN_LIMIT,
        )
    except (requests.RequestException, RuntimeError) as exc:
        log(f"Could not fetch ListenBrainz stats for /trackstats: {exc}")
        send(token, chat_id, "Couldn't load ListenBrainz stats right now. Please try again later.")
        return

    if not listens:
        response = (
            "🎧 <b>TRACKDROP</b>\n"
            "━━━━━━━━━━━━━━━━━━\n"
            "<i>No recent ListenBrainz listens found.</i>"
        )
    else:
        response = build_recent_listens_message(listens)
    send(token, chat_id, response)
    log("Replied to /trackstats.")


def poll_telegram_updates(token: str, limit: int, offset_file: Path) -> None:
    offset = int(offset_file.read_text(encoding="utf-8")) if offset_file.exists() else None
    params = {
        "timeout": 20,
        "allowed_updates": json.dumps(["message", "channel_post"]),
    }
    if offset is not None:
        params["offset"] = offset

    response = requests.get(
        f"https://api.telegram.org/bot{token}/getUpdates",
        params=params,
        timeout=30,
    )
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, dict) or data.get("ok") is not True:
        description = data.get("description") if isinstance(data, dict) else "invalid response"
        raise RuntimeError(f"Telegram getUpdates failed: {description}")
    updates = data.get("result")
    if not isinstance(updates, list):
        raise RuntimeError("Telegram getUpdates returned an invalid update list")

    if updates:
        update_types = sorted({
            key
            for update in updates
            if isinstance(update, dict)
            for key in ("message", "channel_post")
            if key in update
        })
        log(f"Telegram delivered {len(updates)} update(s): {', '.join(update_types) or 'other update'}.")

    for update in updates:
        update_id = update.get("update_id") if isinstance(update, dict) else None
        if not isinstance(update_id, int):
            log("Skipping Telegram update without a valid update_id.")
            continue
        try:
            handle_telegram_update(update, limit, token)
        except (requests.RequestException, RuntimeError, ValueError, KeyError, TypeError) as exc:
            log(f"Could not process Telegram update {update_id}: {exc}")
        offset_file.write_text(str(update_id + 1), encoding="utf-8")


def run_job(limit: int, fake: bool, mode: str) -> bool:
    """mode: Returns True if the message was sent (or printed). dry | test | real."""
    state_file = DATA_DIR / "last_week.json"
    tracks = fetch_tracks(limit, fake)
    if not tracks:
        log("No listening activity this week. No message sent.")
        return False

    prev = json.loads(state_file.read_text()) if state_file.exists() else {}
    text, current = build_message(tracks, prev)

    if mode == "dry":
        print(text)
        print(f"\n[dry-run] length: {len(text)} characters (Telegram limit: 4096)")
    elif mode == "test":
        send_weekly_report(need("TG_BOT_TOKEN"), need("TG_TEST_CHAT_ID"), text, tracks)
        log("Sent to the test chat. State not saved.")
    else:
        send_weekly_report(need("TG_BOT_TOKEN"), need("TG_CHAT_ID"), text, tracks)
        state_file.write_text(json.dumps(current, ensure_ascii=False))
        log("Sent to the group. State saved.")
    return True


def run_daily_job(
    mode: str,
    fake: bool = False,
    period_end: datetime | None = None,
) -> bool:
    timezone = ZoneInfo(os.environ.get("TZ", "Europe/Rome"))
    end = period_end or datetime.now(timezone)
    if end.tzinfo is None:
        end = end.replace(tzinfo=timezone)
    start = end.replace(hour=0, minute=0, second=0, microsecond=0)

    if fake:
        listens = fake_daily_listens(end)
    else:
        listens = listenbrainz_recent_listens(
            need("LISTENBRAINZ_USER"),
            count=DAILY_LISTEN_LIMIT,
            max_ts=int(end.timestamp()) + 1,
        )
    track = daily_top_track(listens, int(start.timestamp()), int(end.timestamp()))
    if track is None:
        log("No listens in today's 00:00–20:30 window. No daily post sent.")
        return False

    message = build_daily_message(track, start, end)
    if mode == "dry":
        print(message)
        print(f"\n[dry-run] daily plays: {track['play_count']}")
    elif mode == "test":
        send_daily_report(need("TG_BOT_TOKEN"), need("TG_TEST_CHAT_ID"), message, track)
        log("Daily post sent to the test chat. State not saved.")
    else:
        send_daily_report(need("TG_BOT_TOKEN"), need("TG_CHAT_ID"), message, track)
        log("Daily post sent to the group.")
    return True


def previous_slot(now: datetime, weekday: int, hour: int, minute: int) -> datetime:
    """Returns the most recent scheduled sending time that has already passed."""
    slot = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    slot -= timedelta(days=(now.weekday() - weekday) % 7)
    if slot > now:
        slot -= timedelta(days=7)
    return slot


def daemon(limit: int) -> None:
    tz = ZoneInfo(os.environ.get("TZ", "Europe/Rome"))
    weekday = int(os.environ.get("SCHEDULE_WEEKDAY", "6"))  # 0=Mon ... 6=Sun
    hour = int(os.environ.get("SCHEDULE_HOUR", "10"))
    minute = int(os.environ.get("SCHEDULE_MINUTE", "0"))
    last_run_file = DATA_DIR / "last_run.txt"
    daily_hour = int(os.environ.get("DAILY_SCHEDULE_HOUR", "20"))
    daily_minute = int(os.environ.get("DAILY_SCHEDULE_MINUTE", "30"))
    last_daily_run_file = DATA_DIR / "last_daily_run.txt"
    last_daily_attempt_file = DATA_DIR / "last_daily_attempt.txt"
    update_offset_file = DATA_DIR / "telegram_update_offset.txt"
    token = need("TG_BOT_TOKEN")
    log(
        f"Daemon active: daily at {daily_hour:02d}:{daily_minute:02d}; "
        f"weekly day {weekday} at {hour:02d}:{minute:02d} ({tz.key})."
    )
    log("Telegram /trackstats polling enabled.")
    try:
        send_startup_notification(token)
        log("Startup notification sent.")
    except (requests.RequestException, RuntimeError) as exc:
        log(f"Startup notification failed: {exc}")

    while True:
        try:
            poll_telegram_updates(token, limit, update_offset_file)
        except (requests.RequestException, RuntimeError, ValueError, OSError) as exc:
            log(f"Telegram update polling failed: {exc}")
            time.sleep(10)

        now = datetime.now(tz)
        daily_slot = now.replace(
            hour=daily_hour, minute=daily_minute, second=0, microsecond=0,
        )
        last_daily_run = (
            datetime.fromisoformat(last_daily_run_file.read_text().strip())
            if last_daily_run_file.exists() else None
        )
        last_daily_attempt = (
            datetime.fromisoformat(last_daily_attempt_file.read_text().strip())
            if last_daily_attempt_file.exists() else None
        )
        if (
            now >= daily_slot
            and (last_daily_run is None or last_daily_run < daily_slot)
            and (
                last_daily_attempt is None
                or now - last_daily_attempt >= timedelta(minutes=5)
            )
        ):
            try:
                last_daily_attempt_file.write_text(now.isoformat())
                run_daily_job("real", fake=False, period_end=daily_slot)
                last_daily_run_file.write_text(daily_slot.isoformat())
            except Exception as exc:  # noqa: BLE001
                log(f"Daily post failed; will retry in five minutes: {exc}")

        slot = previous_slot(now, weekday, hour, minute)
        last_run = (datetime.fromisoformat(last_run_file.read_text().strip())
                    if last_run_file.exists() else None)

        # Sending is, more accurately, due: the scheduled time has passed, hasn't yet been handled, and isn't too old (recovers a missed send after a restart, but doesn't send messages that are a few days old).
        if (last_run is None or last_run < slot) and now - slot < timedelta(hours=24):
            for attempt in range(1, 4):
                try:
                    run_job(limit, fake=False, mode="real")
                    last_run_file.write_text(datetime.now(tz).isoformat())
                    break
                except Exception as exc:  # noqa: BLE001
                    log(f"Attempt {attempt}/3 failed: {exc}")
                    if attempt < 3:
                        time.sleep(1800)
            else:
                last_run_file.write_text(datetime.now(tz).isoformat())
                log("Sending abandoned for this week.")


def main() -> None:
    global DATA_DIR
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="print only, do not send")
    ap.add_argument("--test", action="store_true", help="send to TG_TEST_CHAT_ID, do not save state")
    ap.add_argument("--fake", action="store_true", help="use fake data, no ListenBrainz API call")
    ap.add_argument("--daemon", action="store_true", help="integrated scheduler, for Docker")
    ap.add_argument("--daily", action="store_true", help="run today's most-listened track report")
    ap.add_argument("--limit", type=int, default=int(os.environ.get("LIMIT", "5")),
                    help="number of tracks (default: 5)")
    args = ap.parse_args()

    load_env(BASE_DIR / ".env")
    DATA_DIR = Path(os.environ.get("DATA_DIR", BASE_DIR))
    DATA_DIR.mkdir(parents=True, exist_ok=True)

    if args.daemon:
        daemon(args.limit)
        return

    mode = "dry" if args.dry_run else "test" if args.test else "real"
    try:
        if args.daily:
            run_daily_job(mode, fake=args.fake)
        else:
            run_job(args.limit, args.fake, mode)
    except Exception as exc:  # noqa: BLE001
        sys.exit(f"Error: {exc}")


if __name__ == "__main__":
    main()
