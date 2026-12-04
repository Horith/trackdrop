#!/usr/bin/env python3
"""
Last.fm weekly top tracks sent to Telegram.

Modes:
  python3 bot.py                  send to the group (TG_CHAT_ID), save state python3 bot.py --dry-run        print the message in the terminal, don't send or save python3 bot.py --test           send to TG_TEST_CHAT_ID, don't save state python3 bot.py --fake           use fake data (no Last.fm API call), beneficial with --dry-run or --test python3 bot.py --daemon         keep running and send every week at the arranged time (for Docker)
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
LASTFM_URL = "https://ws.audioscrobbler.com/2.0/"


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


def lastfm(method: str, user: str, api_key: str, **params) -> dict:
    r = requests.get(
        LASTFM_URL,
        params={"method": method, "user": user, "api_key": api_key,
                "format": "json", **params},
        timeout=15,
    )
    r.raise_for_status()
    data = r.json()
    if "error" in data:
        raise RuntimeError(f"Last.fm: {data.get('message')}")
    return data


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
         "url": f"https://www.last.fm/music/{quote(a)}/_/{quote(t)}"}
        for a, t, p in sample[:limit]
    ]


def bar(value: int, max_value: int, width: int = 10) -> str:
    filled = round(width * value / max_value) if max_value else 0
    return "█" * filled + "░" * (width - filled)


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
    lines = ["<b>My weekly listening stats</b>", ""]

    for i, t in enumerate(tracks, start=1):
        artist = t["artist"]["name"]
        title = t["name"]
        plays = int(t["playcount"])
        key = f"{artist} - {title}"
        current[key] = i

        q = quote(f"{artist} {title}", safe="")
        links = (
            f'<a href="{html.escape(t["url"], quote=True)}">Last.fm</a> · '
            f'<a href="https://open.spotify.com/search/{q}">Spotify</a> · '
            f'<a href="https://www.youtube.com/results?search_query={q}">YouTube</a>'
        )
        lines.append(
            f"<b>{i}. {html.escape(title)}</b> ({movement(key, i, prev)})\n"
            f"{html.escape(artist)}\n"
            f"<code>{bar(plays, max_plays)}</code> {plays} plays\n"
            f"{links}\n"
        )

    top_artist = tracks[0]["artist"]["name"]
    lines.append(
        f"The most played track is by <i>{html.escape(top_artist)}</i>, "
        f"{max_plays} plays in seven days."
    )
    return "\n".join(lines), current


def send(token: str, chat_id: str, text: str) -> None:
    r = requests.post(
        f"https://api.telegram.org/bot{token}/sendMessage",
        json={"chat_id": chat_id, "text": text, "parse_mode": "HTML",
              "disable_web_page_preview": True},
        timeout=15,
    )
    if not r.ok:
        raise RuntimeError(f"Telegram responded with {r.status_code}: {r.text}")


def log(msg: str) -> None:
    print(f"[{datetime.now().isoformat(timespec='seconds')}] {msg}", flush=True)


def fetch_tracks(limit: int, fake: bool) -> list[dict]:
    if fake:
        return fake_tracks(limit)
    data = lastfm("user.getTopTracks", need("LASTFM_USER"), need("LASTFM_API_KEY"),
                  period="7day", limit=limit)
    return data["toptracks"]["track"]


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
        send(need("TG_BOT_TOKEN"), need("TG_TEST_CHAT_ID"), text)
        log("Sent to the test chat. State not saved.")
    else:
        send(need("TG_BOT_TOKEN"), need("TG_CHAT_ID"), text)
        state_file.write_text(json.dumps(current, ensure_ascii=False))
        log("Sent to the group. State saved.")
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
    log(f"Daemon active: day {weekday} at {hour:02d}:{minute:02d} ({tz.key}).")

    while True:
        now = datetime.now(tz)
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
        time.sleep(60)


def main() -> None:
    global DATA_DIR
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="print only, do not send")
    ap.add_argument("--test", action="store_true", help="send to TG_TEST_CHAT_ID, do not save state")
    ap.add_argument("--fake", action="store_true", help="use fake data, no Last.fm API call")
    ap.add_argument("--daemon", action="store_true", help="integrated scheduler, for Docker")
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
        run_job(args.limit, args.fake, mode)
    except Exception as exc:  # noqa: BLE001
        sys.exit(f"Error: {exc}")


if __name__ == "__main__":
    main()
