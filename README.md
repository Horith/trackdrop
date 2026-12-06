# Trackdrop

A Telegram bot that posts daily and weekly music listening stats from ListenBrainz.

Trackdrop reads public top-recording statistics from the ListenBrainz API. It does not need a Last.fm API key or a ListenBrainz user token. Your ListenBrainz account must have listens and its weekly statistics must be available.

## Configure

Clone the repository and copy the environment template:

```sh
git clone https://github.com/Horith/trackdrop.git
cd trackdrop
cp .env.example .env
```

Edit `.env` with your own values:

```dotenv
LISTENBRAINZ_USER=your-listenbrainz-username
TG_BOT_TOKEN=your-telegram-bot-token
TG_CHAT_ID=your-telegram-chat-id
TG_TEST_CHAT_ID=your-optional-test-chat-id
```

`LISTENBRAINZ_USER` is the username shown on your ListenBrainz profile. No music-service API key or token is needed.

## Run with Docker Compose

Compose builds the image directly from the repository's `main` branch, and the Dockerfile installs Python dependencies during the build. Its `pull_policy: build` tells Compose to skip registry pulls for this buildable service, so deployment tools can proceed to their build/start stages without trying to pull a nonexistent image. The Compose file and `.env` still need to be on the server. Start or update the bot with:

```sh
git pull
docker compose up -d --build
```

Each time the daemon starts, it posts a short online notice to `TG_CHAT_ID`. While running, it responds to `/trackstats` with the latest 10 ListenBrainz listens, including track and artist links, duration, local listen time, and a YouTube Music search link. In groups, use `/trackstats@TrackDR0Pbot` or mention the bot before the command (`@TrackDR0Pbot /trackstats`); a bare command may be hidden by Telegram's group privacy mode. Adding the command in BotFather only adds it to Telegram's command menu—it does not change message delivery. This uses Telegram long polling, so don't configure a webhook or run another `getUpdates` consumer with the same bot token.

Every day at 20:30 in `Europe/Rome`, the bot posts the track with the most ListenBrainz listens from that day's midnight through 20:30. The post includes the ListenBrainz track and artist pages when available, YouTube Music, and Spotify using the configured short link `https://bit.ly/4B8fTJy`; it attaches the album cover when ListenBrainz provides a release ID and Cover Art Archive has artwork. If no listens exist, no daily post is sent. The existing weekly top-5 report remains scheduled for Sundays at 10:00. Set `DAILY_SCHEDULE_HOUR`, `DAILY_SCHEDULE_MINUTE`, `LIMIT`, `TZ`, `SCHEDULE_WEEKDAY` (0=Monday through 6=Sunday), `SCHEDULE_HOUR`, and `SCHEDULE_MINUTE` in `compose.yaml` to change the defaults.

The bot stores ranking history in `last_week.json` and scheduler state in `last_run.txt` and `last_daily_run.txt` under `/data`. When updating an existing Compose deployment, first stop and remove its old containers, then copy either or both weekly state files into `/srv/appdata/listenbrainz-weekly/data` to preserve rank movements and avoid a duplicate scheduled send:

```sh
git pull
docker compose down --remove-orphans
mkdir -p /srv/appdata/listenbrainz-weekly/data
cp /srv/appdata/lastfm-weekly/data/last_week.json /srv/appdata/listenbrainz-weekly/data/  # optional
cp /srv/appdata/lastfm-weekly/data/last_run.txt /srv/appdata/listenbrainz-weekly/data/    # optional
docker compose up -d --build
```

## Run locally

Install dependencies and configure the same variables in your shell or a `.env` file:

```sh
python3 -m pip install -r requirements.txt
python3 bot.py --dry-run
```

Other useful options:

```sh
python3 bot.py --test       # send to TG_TEST_CHAT_ID without saving ranking history
python3 bot.py --fake --dry-run  # preview using sample tracks without an API request
python3 bot.py --daily --dry-run # preview today's most-listened track and platform links
python3 bot.py --daily --test    # send today's recap to TG_TEST_CHAT_ID
python3 bot.py --daemon     # run daily and weekly schedules
```
