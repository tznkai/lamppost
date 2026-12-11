<!-- SPDX-FileCopyrightText: 2026 K. Chen -->
<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->

# LampPost

LampPost keeps game-server status cards, sessions and polls in Fluxer.

This project holds two Python packages under `src/`:

- `fluxer_client`: a panel-agnostic Fluxer client with REST, gateway, role cache
  and snowflake id helpers.
- `lamppost_fluxer`: the LampPost bot built on `fluxer_client`.

Configuration comes from environment variables. See `.env.example` for the names. The code
never loads `.env`; the operator sources it in the shell.

## Human to Huamn

Hi, human author here. I wrote this section of the README myself so you don't have get through Claudese to understand what's happening. This project tries to solve two problems I have with the games I serve on my homelab: how do players see what games are available, and how do I encourage people to get together and play? My solution is a Fluxer bot that reports important game details to cards in Fluxer communities and uses push notifications and scheduling to help drive players towards more games. This solution is me-shaped, it's built for the games I serve, the players I and my family play with, and using the chat service I self-host. 

Outside of this section of the README, including the rest of this file, this project, was directed by K.Chen through iterative instruction and testing, orchestrated by Claude Code using Opus 5.5, and audited and coded by various Claude models of that generation. The Fluxer client was carried over from my green-oaks-bot project, which was coded the same way except springing off of my own previous work. This presents certain risks to you. Your best way to alleviate those risks is what it always is with free and open source software: audit the code yourself, and fork as required.

## Bot setup

The operator does these steps in the Fluxer community LampPost serves:

1. Give the bot these permissions. Manage Roles creates follow roles and adds or removes a member's follow role.
   Manage Messages removes a member's reaction after a press. Add Reactions lets the bot seed the buttons.
   Attach Files (`ATTACH_FILES`) lets the bot post the weekly heatmap image. Without it, no heatmap image shows in that
   channel (see Player statistics).
   Fluxer has no "Mention Roles" permission: a follow role is pinged only while it is mentionable.
2. Place the bot's top role above every follow role it changes. A role at or above the bot is refused. Fluxer
   answers that refusal with the same 403 as a missing permission, so the bot checks the hierarchy before it acts.
3. Make the games channel (`GAMES_CHANNEL_ID`) read-only for members, so the bot's posts are the only messages
   in it.
4. Follow roles: when a card is published, the bot creates a role named `<FOLLOW_ROLE_PREFIX><slug>` with no
   permissions. Fluxer ignores the mentionable flag on create, so the bot then makes the role mentionable in a
   second call and reads it back. It adopts a matching role instead when exactly one exists. It never deletes a
   role. To drop a card's follow role, use `!card clear <slug> follow_role`, then delete the role by hand in Fluxer
   if you want it gone.
   Cards published before following existed have no role. To give one a role and its bell, run `!card publish <slug>`
   on it again: the reply still says the card is already live, then adds the following line. The bot makes the role
   the same way as for a fresh publish, and seeds the bell on the card and its copies.

## Configuration

Every setting is an environment variable. A setting marked "default" can be left unset.
Positive-integer settings must be whole numbers above zero.

Core:

- `FLUXER_TOKEN` (required): the bot token. It is never logged, and `repr` does not show it.
- `FLUXER_INSTANCE_URL` (required unless `FLUXER_API_URL` is set): the instance's base URL, at most
  128 UTF-16 code units (an emoji or other character outside the Basic Multilingual Plane counts two). The
  API and gateway addresses are discovered from it.
- `FLUXER_API_URL` (optional): the API base URL. When it is set, no discovery is needed.
- `FLUXER_GATEWAY_URL` (optional): the gateway URL (`ws` or `wss`). When it is unset, the API
  reports the gateway address.
- `ADMIN_USER_IDS` (required): comma-separated user ids that may run admin and `!card` commands
  in direct messages. A command sent by a bot or in a guild channel is refused: the bot logs `admin_denied`
  with the user and channel ids, and posts nothing in the channel.
- `COMMAND_PREFIX` (default `!`).
- `DATA_DIR` (default `data`): the directory for the database and the purge status file.
- `DB_PATH` (default `DATA_DIR/panel.db`).
- `PURGE_STATUS_PATH` (default `DATA_DIR/purge-status.json`).
- `PURGE_INTERVAL_SECONDS` (default `3600`).
- `LOG_LEVEL` (default `INFO`): one of `DEBUG`, `INFO`, `WARNING`, `ERROR` or `CRITICAL`.

Cards and sources:

- `GAMES_CHANNEL_ID` (optional): the channel where published cards and the summary board are posted.
  Without it, neither a card nor the board is posted, and the log says `games_channel_unset`. A live card's
  copies (see Subscriptions) are still posted in their own channels. The publish reply says which of these
  will happen.
  Changing it does not move anything already posted. A card or the board stays in the channel it was
  posted in, and its edits go there. New cards go to the new channel. To move the board or a card,
  delete its message by hand, and the bot posts it again in the current channel.
- `PTERODACTYL_URL` and `PTERODACTYL_API_KEY`: the Panel's base URL and a client API key. Set both
  or neither. Setting only one refuses to start with exit code 2. Without both, no Panel host
  manager is registered.
- `POLL_INTERVAL_SECONDS` (default `60`): how often the card poller runs when nothing kicks it.
- `SCHEDULE_REFRESH_SECONDS` (default `600`): how often a card re-reads its Panel schedules and the
  names of its verified voice and text channels.
- `POLL_CONCURRENCY` (default `8`): how many cards are polled at once.
- `PROBE_TIMEOUT_SECONDS` (default `3`): the timeout for one probe.
- `PROBE_GRACE_SECONDS` (default `600`): how long a running server's failing probe is tolerated
  before its card shows Ready without counts. The admins then get one direct message.
- `PLAY_NOW_CHANNEL_ID` (optional): the channel where play-now posts are made. It must differ from
  `GAMES_CHANNEL_ID`, and the bot refuses to start when they are equal. A press on a card posts there (or in
  the card's own `play_now_channel`). A press on a copy in the games community posts in the copy's channel too,
  and in the card's play-now channel when that is a different channel (see Play now).
- `FOLLOW_ROLE_PREFIX` (default `card_subscription_`): the prefix for follow-role names. It is 1 to 40
  characters of `a-z`, `0-9`, `_` or `-`.
- `WAKE_REQUEST_EXPIRY_SECONDS` (default `7200`): how long a wake request stays open before it expires.
- `PLAY_NOW_EXPIRY_SECONDS` (default `3600`): how long a play-now post stays live before it expires.
- `PLAY_NOW_COOLDOWN_SECONDS` (default `1800`): the wait between play-now posts for one card.
- `BOARD_REPOST_MIN_INTERVAL_SECONDS` (default `300`): the least time between reposts of the summary board.
- `PRESS_USER_WINDOW_SECONDS` (default `10`): the window in which one user's repeated presses are limited.
- `PRESS_CARD_WINDOW_SECONDS` (default `10`): the window over which presses on one card are counted.
- `PRESS_CARD_BURST` (default `10`): how many presses on one card are allowed within `PRESS_CARD_WINDOW_SECONDS`.

Sessions (see Sessions under Cards):

- `SESSION_TIME_ZONE` (required): an IANA time zone name, such as `America/New_York` or `UTC`. Typed and offered
  session times are in this zone. Startup exits with code 2 without it, and so does `purge`.
- `SESSION_SLOTS_WEEKDAY` (default `16:00,19:00`): 1 to 6 distinct 24-hour `HH:MM` times offered on Monday to Friday.
- `SESSION_SLOTS_WEEKEND` (default `10:00,14:00,19:00`): the same, for Saturday and Sunday.
- `SESSION_LENGTH_SECONDS` (default `7200`): how long a session lasts.
- `SESSION_RETENTION_SECONDS` (default `604800`): how long an ended or cancelled session is kept before the purge
  scrubs its message and deletes it. Only sessions use it.
- `DM_BACKOFF_SECONDS` (default `3600`): after a direct message to a user fails, the bot sends that user no ordinary
  direct message for this long. Promotion, cancel, move and series-stopped messages, and the wake request close
  messages (ready, expired and cleared), bypass the backoff. Admin messages never use it.

Polls (see Polls under Cards). Every one has a default, so none is required. A bad value exits with code 2:

- `POLL_LENGTH_SECONDS` (default `86400`): how long a poll stays open after it starts.
- `POLL_MAX_LENGTH_SECONDS` (default `604800`): the most a poll may run, counted from its start. It caps `!poll extend`.
  It must be at least `POLL_LENGTH_SECONDS`.
- `POLL_BALLOT_SIZE` (default `6`): how many options a ballot shows, from 1 to 20.
- `POLL_MAX_RECIPIENTS` (default `50`): how many people a poll sends a ballot to. The starter counts toward it.
- `POLL_REMINDER` (default `on`): `on` or `off`. When it is on, each recipient who has not answered gets one reminder
  at the halfway point.

`POLL_INTERVAL_SECONDS` is the poller's tick, not a poll setting.

### Player statistics

Each live server with a probe is sampled after each evaluation. Samples are swept into 15-minute buckets, which are
kept for 14 days, and each finished bucket is folded into a weekly grid of weekday and quarter-hour slots that is kept
for good. The weekly report reads that grid. These variables tune it:

- `STATS_CARRY_SECONDS` (default `180`): how long a player count holds after its sample. A failed sample never extends
  it, and time past the hold is a gap, not zero players.
- `STATS_SAMPLE_RETENTION_SECONDS` (default `172800`, 48 hours): how long raw samples are kept. It must be at least
  900 + 60 + `STATS_CARRY_SECONDS` (the bucket, the sweep grace and the carry), so `1140` with the default carry. A smaller
  value, or one that is not a positive integer, is refused at start-up with exit 2.
- `STATS_HEATMAP_BLOCKS` (default `02:00,08:00,15:00-24:00/15m`): the blocks of the weekly heatmap, as comma-separated
  quarter-hour boundaries or `HH:MM-HH:MM/<N>m` ranges, strictly increasing. A range may start at `00:00` and end at
  `24:00`; midnight adds no boundary, and a plain `00:00` is refused.
- `STATS_WEEKLY_AT` (default `MON 09:00`): the local weekday and time of the weekly report, as a three-letter day and
  `HH:MM`. Each week's report is claimed once, so a restart never posts it twice.
- `STATS_ANNOUNCE_CHANNEL_ID` (default: `GAMES_CHANNEL_ID`): where the weekly announcement goes. The announcement is sent
  only when a report was shown.

Time zone: grid cells fold into the weekday and slot of the zone in force at the time, using `SESSION_TIME_ZONE`.
Changing that zone does not re-fold the cells already in the grid.

Weekly heatmap: each week the bot draws a PNG heatmap of the average player count by weekday and time block, and
uploads it to every card and active copy. The heatmap needs Pillow, the optional extra: `pip install 'lamppost[draw]'`.
The bot runs without it: the heatmap and its announcement are skipped, and `heatmap_unavailable` is logged once.
The weekly edit is refused when the bot lacks Attach Files in that channel (`ATTACH_FILES`), or when Fluxer rejects
the file. Then the surface gets one fallback image message in its own channel, and the previous week's fallback is
deleted. The fallback is an upload too, so in a channel without Attach Files it is refused as well and no image shows
there. The admins get one DM per week that says how many channels got a fallback image and how many could not show the
image at all, with a reminder to check Attach Files. A card or copy that is posted again carries the stored image. In a
channel that refuses the upload it is posted without the image, and a copy is not paused for that refusal. When the
heatmap is on the cards, the announcement is a short message that mentions nobody, sent to
`STATS_ANNOUNCE_CHANNEL_ID`.

Hand-run tools only (`tools/live/`, see `CLAUDE.md`): `LIVE_GUILD_ID`, `LIVE_CHANNEL_ID`,
`LIVE_USER_ID`, `LIVE_ROLE_ID`, `LIVE_HIGH_ROLE_ID`, `LIVE_PTERO_SERVERS`, `LIVE_PROBES`,
`LIVE_VOICE_CHANNEL_ID` and `LIVE_OTHER_GUILD_ID`. The
bot never reads them. `.env.example` lists them all.

### Web applet

`python -m lamppost_web` serves a read-only statistics view of the bot's database, as a single page in the browser.

What it shows:

- A server picker, listing each server by its title and kind.
- "Players over time": the last 14 days of 15-minute buckets for the chosen servers, shown as the mean, median, minimum
  or maximum.
- "Typical week": a weekday-by-time heatmap of the player counts, from the long-term grid or from the last 14 days.
  The page can filter the servers by kind and the weekdays by hour window. The block editor re-blocks the day, and the
  "copy template" button gives a `STATS_HEATMAP_BLOCKS` value for the blocks it shows.
- The page's controls cross-filter the chart and the heatmap, and a brush or a slider zooms the time axis. The view is
  kept in the URL hash, so a link restores it.

It shows titles only. The API returns each server's id, title and kind, and never a host, an address, a port or a
player name.

Install and run it:

```
pip install 'lamppost[web]'
DATA_DIR=/var/lib/lamppost SESSION_TIME_ZONE=Europe/London python -m lamppost_web
```

Running it is what "on" means. There is no setting in the bot for it, and the page is served only while the process runs.
Stop the process to turn it off.

Variables. The applet reads the bot's own variables, with the same defaults, and never needs `FLUXER_TOKEN`:

- `DATA_DIR` (default `data`) and `DB_PATH` (default `DATA_DIR/panel.db`): the database to read.
- `SESSION_TIME_ZONE` (required, as for the bot): an IANA zone name. The grid is folded and shown in this zone.
- `STATS_HEATMAP_BLOCKS` (default `02:00,08:00,15:00-24:00/15m`): the default blocks, and the value "copy template"
  is written against.
- `POLL_INTERVAL_SECONDS` (default `60`): the bot's poll interval. The applet only reports it through the API.
- `LOG_LEVEL` (default `INFO`).
- `WEB_BIND` (default `127.0.0.1`): the address to listen on, an IP address or `localhost`.
- `WEB_PORT` (default `8086`): the port, from 1 to 65535.

A bad value exits 2 and the message names the variable, never its value. `.env.example` lists the same variables.

Access control. The applet has no login of its own. Put forward authentication in front of it, such as a reverse proxy
that checks the user before it passes the request on. It binds to `127.0.0.1` by default. A `WEB_BIND` on any other
address makes the page reachable without that check, so only do that behind the proxy.

Read-only. The database is opened with `mode=ro` and `PRAGMA query_only`, and the applet never writes to it. It never
creates the database file: a missing database is refused. Because the bot's database is in WAL mode, a read-only open can create the
`-wal` and `-shm` side files in `DATA_DIR`. Run the applet as the bot's OS user, or as a user that can write to
`DATA_DIR`. Side files owned by another user can block the bot from writing.

Exit codes and log events. The process writes JSON logs to stdout.

- `2`: a configuration error, or any command-line argument. The message goes to stderr and names the variable. No log
  event is written.
- `1`: the address could not be bound (in use, or not permitted). The log has `web_bind_failed`, and no address.
- `3`: the database refused the applet, and the file is left as it is. The log has one of these events:
  `web_database_missing` (no file at the path), `web_database_unavailable` (the file is not a readable SQLite
  database), or `web_schema_mismatch` (the core schema version in the database is not the one this build was made for;
  the record's `code` is the version found). For a mismatch, run the applet from the same LampPost version as the bot.
- Each request writes one `web_request` log record with its status and duration only. The request paths and queries are
  not logged, and the aiohttp access log is off.
- While it runs, every request checks the schema again. A mismatch, a database error or any other error gives that request
  a 503 (`schema_mismatch`, `database_unavailable`) or a 500 (`request_failed`), with one log event (`web_schema_mismatch`
  with the `code` found, `web_database_error` or `web_request_failed`) whose `reason` is the exception's type name. The
  aiohttp library's own log records are rewritten to `web_protocol_error`, so a malformed request writes no client address
  and no request bytes.

Smoke check. `tools/live/web_smoke.py` is a hand-run browser check of the page under its strict policy. It seeds a
temporary data directory with synthetic servers and 15 days of samples, starts the applet on localhost, and drives
headless Chromium through the explorer: the load, a CSP positive control, the filters, the slider zoom, the brush, a
heatmap cell, the hash restore (dates, weekdays and hours included), the copy-template button, the status line of a
failed request and a heatmap of a grid with no data. It prints one PASS or FAIL line per check, and it fails on any
console error, page error or policy violation, apart from the CSP reports that its own checks cause on purpose. It does not read a `.env` file, and CI never runs it. To run it:

```
uv pip install --python .venv/bin/python -e '.[smoke]'
.venv/bin/playwright install chromium
.venv/bin/python tools/live/web_smoke.py
```

The exit codes are 0 when every check passes, 1 when a check fails or the run errors, and 2 when Playwright or Chromium is
missing.

## Commands

- `python -m lamppost_fluxer run` (the default) connects to Fluxer and runs the bot.
- `python -m lamppost_fluxer purge` runs one retention purge, writes the status file and exits.
  It needs the same configuration as the bot (`FLUXER_TOKEN`, the instance URL and
  `ADMIN_USER_IDS` are all required), but it never connects to Fluxer. It exits 0 when the
  purge succeeded, 1 when it failed (the log has `purge_failed`), 2 on a configuration error
  and 3 when the database is refused. Due sessions are left in place and counted as `sessions_deferred`,
  because this subcommand has no network to scrub their messages.

## Retention purge

`run` purges once at startup, after it has resolved its endpoints, and then every
`PURGE_INTERVAL_SECONDS` (default 3600). A purge that fails is logged and recorded in the
status file, and the bot keeps running.

A session is due when it was ended or cancelled more than `SESSION_RETENTION_SECONDS` ago (default 7 days).
Upcoming sessions are never purged. For each due session, `run` first edits its message to its closed form
without the location (the scrub). Then it deletes the session and its RSVPs. The delete happens even when the edit
failed; a failed scrub is logged as `session_scrub_failed` with the session id. A weekly session is kept while its
next occurrence is not posted yet, so purging one occurrence cannot end its series.

The `purge` subcommand has no network, so it does not scrub. It leaves due sessions in place and reports them as
`sessions_deferred` in the status file. The running bot scrubs and deletes them at its next purge.

The purge also deletes:

- a request created more than 30 days ago, whatever its status.
- a play-now post created more than 30 days ago, whatever its state.
- a closed poll that was closed more than `SESSION_RETENTION_SECONDS` ago, with its options, ballots and votes. A closed
  poll has no REST call, so the `purge` subcommand deletes these too.

The cutoffs are strict: a row exactly at a cutoff is kept.

Scope history is deleted sooner. Unsubscribing a `local` or `both` copy deletes that scope's sessions, polls and
play-now posts at once, not at the cutoff (see Subscriptions). When the purge scrubs a session, it scrubs each of its
mirrors too, then deletes the rows with the mirrors. An RSVP whose only reaction is on a mirror the bot can no longer
read is kept as it stands, because the bot cannot tell that the reaction was removed.

### Status file

The status file is `purge-status.json` in the data directory, or the path in
`PURGE_STATUS_PATH`. It is rewritten after every attempt. It is world-readable (mode 0644)
so a monitor running as another user can read it. It holds only timestamps and counts:

```json
{
 "last_success_at": 1767225600,
 "last_attempt_at": 1767225600,
 "ok": true,
 "deleted": {"sessions": 0, "rsvps": 0, "requests": 0, "play_now": 0, "polls": 0},
 "sessions_deferred": 2,
 "schema_version": 2
}
```

- `last_success_at`: when the last successful purge ran. It is `null` until the first success,
  and a failed attempt keeps the previous value.
- `last_attempt_at`: when the latest attempt ran, successful or not.
- `ok`: whether the latest attempt succeeded. `deleted` holds that attempt's counts (zeros on failure):
  `sessions`, `rsvps`, `requests`, `play_now` (the play-now posts deleted) and `polls` (the closed polls deleted).
  A checkpoint failure after the commit is reported as `ok: false` with zero `deleted`, but the rows may already be
  gone. The next run checkpoints again.
- `sessions_deferred`: the number of due sessions that the `purge` subcommand left in place, because it cannot scrub
  them. Deferred sessions are not counted in `deleted`. A `run` purge always reports 0 here. The running bot deletes
  the deferred sessions at its next purge. `schema_version` is 2 for this layout; the `polls` key was added without
  a version change.

Alert when `last_success_at` is `null` or older than twice `PURGE_INTERVAL_SECONDS`. A missing
file means the bot has never run a purge.

## Cards

Admins manage cards by direct message with `!card` commands. A card is one message in the games
channel. It shows how to join, what a first-timer should know, and optional extras: up to three voice channels,
up to three text channels, up to three server addresses, an in-person location and seats. A card for a game
server can also show a status line, such as Asleep, Waking up or Ready with a player count.

Anyone can send `help` or `!help` to the bot by direct message for a list of the command families: `!session` and
`!poll`, each with its own `help`. An admin's list also names `!card`, `!request` and `!admin ping`. In a channel the
bot does not answer it, and it counts toward the non-admin limit of 5 commands per 60 seconds.

### Lifecycle

- **Draft:** `!card new` creates a card as a draft. A draft is never posted.
- **Live:** `!card publish` makes the card live. The poller posts it in the games channel on its
  next tick, and edits the message when its content changes. Without `GAMES_CHANNEL_ID` the card is not
  posted, but its active copies are. Publishing a card that is already live does not repost it, but it does
  give the card a follow role if it has none (see Follow roles).
- **Archived:** `!card archive` ends every scope, deletes the mirrors, the copies and the card's message, and keeps
  the card. Publishing it again makes it live.

A card message that is deleted by hand is posted again. The delete kicks the poller, so the
repost does not wait for the next poll interval.

### Subscriptions

An admin can subscribe a card to other text channels. Each subscription is a copy of the full card
message, rendered exactly as the games-channel card, with the same embed and status and no mentions.
Copies are posted, edited on change and posted again after a hand delete, the same way the card is.
Subscriptions never appear on the board. A board link still points only at the card's message in the
games channel.

- **Channel:** `<channel>` is a pasted channel link or `<community id> <channel id>`, as for a text
  channel field. The bot must be in that community, and the channel must be a text channel there. A
  channel the bot cannot check gets the retry reply, and `GAMES_CHANNEL_ID` is refused, since the card
  is already posted there.
- **Limit:** a card has at most twenty subscribed channels. A paused channel counts toward the twenty.
- **Modes:** `mode=` sets what the channel does, and takes `redirect`, `local` or `both`. The default is `redirect`.
  - `redirect`: the copy of the card, and nothing else. Its sessions, polls and play-now posts stay in the games
    channel's community.
  - `local`: the copy also runs its own sessions, polls and play-now posts. They are kept apart from the card's
    (the home sessions and polls are not shown there). A local copy gets a follow role in its own community, so
    members of that community can follow it with the bell. The role is created, or an unmanaged role with the
    same name is adopted, and it must be mentionable, below the bot's top role, and have no permissions. A
    second subscription of the same card in the same community clashes on that name, so it is refused with a
    reply that asks for `role=<role id>`.
  - `both`: `local`, and the home objects are mirrored into the copy's channel as well (see Mirrors below).
    Changing a copy to `both` posts its mirrors of the upcoming home sessions and the open home poll at once, under
    the card's lock. Changing back from `both` to `local` deletes them.
- **Mirrors (both):** a `both` copy shows some of the home objects in its own channel. What is pushed there: the home
  play-now posts, the upcoming home sessions and the open home poll. What flows back: RSVPs, Me Too presses on a
  play-now mirror and poll votes made from a far ballot, which count toward the home object they mirror. Nothing a
  `both` copy starts goes home: its own sessions, polls and play-now posts stay in its scope. A far user's session
  or poll link goes to their own copy's mirror, never to the home message. A mirror is stored only while its copy is
  `both` and active. A mirror that Fluxer refuses to edit (403) is logged and kept. A mirror whose message is gone (404)
  is dropped, and a dropped mirror is not re-posted until its copy enters `both` again. The poller never back-fills
  a mirror, so the only ways a mirror is posted are its object's first publish and the copy's change to `both`.
- **Next-session line:** a `local` copy shows its own next session. A `both` copy shows the sooner of its own next
  session and the home one, and the home one links to its mirror in this copy when there is one. A `redirect` copy
  shows the home session; outside the games community it carries no link.
- **Channel and role options:** `channel=<channel>` sets the channel a local or both copy posts in, as a link or
  a channel id. The channel must be a text channel of the copy's community, and not the games channel. Without
  it, the copy's own channel is used. `role=<role id>` gives the copy a follow role that already exists in its
  community, in place of the one the bot would create. Both need `mode=local` or `mode=both`, and a refused
  option changes nothing. Changing `channel=` on a copy that stays `both` moves its mirrors: the bot deletes the
  old ones and posts fresh ones in the new channel, as when a copy leaves both and enters it again. Anyone who
  already RSVPed through a mirror stays counted, across restarts too: the new mirror cannot show that reaction, so the
  startup check keeps it. Removing the reaction from the new mirror, while the bot can see it, removes the RSVP. A
  mirror the bot cannot delete is named in the reply.
- **Games community:** a copy in the games community always points at the card, so `local` and `both` are
  refused there.
- **Already subscribed:** subscribing an active channel again changes nothing and says so.
- **Pause:** when Fluxer refuses a copy's post or edit with 403, or its post returns 404 (the channel is gone),
  that copy is paused and the bot stops posting and editing there. Each pause sends each admin one direct
  message, which names the card by its slug and the channel by a mention, and carries no other card text;
  `!card show` lists each card's channels. A 403 pause is cleared by `!card subscribe` for that channel,
  which resumes it. A channel-gone pause is cleared by `!card unsubscribe` for that channel.
- **Resume:** `!card subscribe` on a paused channel resumes it. The next check posts the copy, or edits
  it if the card changed.
- **Failures:** a copy whose edit returns 404 is posted again, as the card is. Any other failure is
  logged with the ids and the exception type, and retried on the next check. A failing copy never stops
  the card or the other copies.
- **Unsubscribe:** deletes the copy and removes the subscription. A copy that is already gone counts as
  removed. If the bot cannot delete it for another reason, the subscription is still removed, and the
  reply says the copy is still there, to delete by hand.
- **Archive:** ends every scope first: the card's own, and each local or both copy's, and also any session, poll or
  play-now post a copy left behind when it became `redirect`. Upcoming sessions are cancelled (with DMs to their
  attendees), every open poll closes with no winner, and live play-now posts expire, with their reactions cleared,
  the mirrors' too. Then it deletes the mirrors, then every copy, and the card's message last.
  The reply may span several messages when many channels are left. A mirror that cannot be deleted, for any reason,
  is named in the reply as left, and the archive goes on. A 403 on a copy or on the card's own message is handled the
  same way: that message stays where it is, the archive goes ahead, and the reply lists each channel left, as a
  mention, to delete by hand. The reply says the message was removed only when nothing is left; otherwise it says the
  card is archived and its settings are kept. Any other failure to delete a copy or the card's message (not already
  gone) stops the archive while the card is still live: the copies deleted before the
  stop are posted again by the next check, the mirrors deleted before the stop stay deleted, and the card's message
  stays in place, so running it again is safe. The subscriptions are kept. Publishing again posts every subscription
  that is not paused.
- **Leaving a scope:** changing a copy from `local` or `both` back to `redirect` cancels its upcoming sessions (with
  DMs to their attendees), closes its open poll with no winner, expires its play-now posts, and deletes its
  mirrors. Its calendar and ballot-box reactions come off the copy. Its follow role is kept.
- **Unsubscribe and scope history:** unsubscribing a copy that is `local` or `both` first ends its scope as above.
  Then it deletes the scope's sessions, polls and play-now posts, scrubbing each session's location first, and
  removes the subscription. A copy that was local and is now `redirect` is deleted the same way. Its follow role
  is kept in Fluxer, since the bot never deletes a role.
- **Show:** `!card show` lists each subscribed channel with its mode. A `local` or `both` copy also shows the
  channel it posts in and its follow role (or "no follow role"). A paused channel is marked "(paused)".
- **Rate:** each copy costs one send, or one edit, each time the card's content changes, and nothing
  when it does not. Each poll compares every copy's stored hash, but sends nothing for an unchanged copy.
  A card with five copies sends six messages in one burst. The poller does not throttle copies. Fluxer's
  rate limits apply, and the REST client retries a 429.

### Summary board

When `GAMES_CHANNEL_ID` is set, the bot keeps one more message in the games channel: the summary
board. It is always on, with no setting of its own. It lists every live card, in the same order as
`!card list`, as one inline cell: the card's title as the name and its status line as the value. A
card with no manager and no probe shows a dash, and so does a card whose status check failed in the
last poll. When the card's message is in the board's channel, its status is a link to the card's
message. The board is laid out for the desktop and web clients. Phones show the full cards as before.

- **Posting:** the cards are posted first in each poll, and the board is posted after them, so a new board
  sits below them. A new board links every card that is already posted in the board's channel. If the
  stored board cannot be read at the start of a poll, the cards are still posted, and no new board is
  posted in that poll. The next poll posts it.
- **Staying the newest message:** the board is kept as the newest message in its channel. When a card or
  another message lands below it, the bot checks at the next poll and, if the board is no longer the newest,
  posts a new board and then deletes the old one. Several messages within `BOARD_REPOST_MIN_INTERVAL_SECONDS`
  cause one re-post, and the next poll is brought forward to the time the re-post is due. Edits
  never cause a re-post. A failed re-post is logged and tried again at the next check, after the interval.
- **The board's channel:** the board is posted in the games channel and then stays there. A stored board
  is edited where it was posted, whatever `GAMES_CHANNEL_ID` is now. Its links go to the channel's own
  community, and a card is linked only when its message is in the same channel as the board. To move the
  board, delete its message by hand. The bot then posts a new board in the current games channel.
- **Edits:** the board is edited when its content changes, for example when a status or a title changes.
  When a board is stored, each card is posted as soon as its own check ends, so a slow check does not hold
  back the other cards. The board is brought up to date after all the cards.
- **No pin request.** The bot does not pin the board and sends no admin a DM when it posts one.
- **Size:** the board shows at most 240 cards. The bot keeps the whole board message under 6000 characters of
  text, which is Fluxer's limit on embed text. The count is in UTF-16 code units, so an emoji counts two. A
  board with long titles, long links or many cards shows only the cards that fit, and a note at the bottom
  says that some games are not shown.
- **Failed checks:** a card whose status check fails in a poll stays on the board, with the dash. Its
  message is not edited in that poll.
- **Deleted by hand:** a board message that is deleted is posted again, the same way a card is.
- **No live cards:** the board still posts, with "No games are live."

### Syntax

```
!card new <slug> <title…>                  creates a draft
!card set <slug> <field> <value…>          sets one field
!card clear <slug> <field>                 clears one field
!card show <slug>                          the inside embed and the outside text
!card list                                 slug, state and title, by sort order; a long list is sent in several
                                           messages, each under 1900 UTF-16 code units
!card publish <slug>                       draft or archived -> live
!card archive <slug>                       deletes the message and every subscription copy, keeps the card
!card subscribe <slug> <channel> [mode=redirect|local|both] [channel=<channel>] [role=<role id>]
                                            posts a copy of the card in another text channel, and with
                                            mode=local or both runs its own sessions and polls there
!card unsubscribe <slug> <channel>         deletes that copy and stops posting there
!card interactions on|off [slug]           turns the reaction taps off or on, for every card or for one
!card stats adopt <new> <old>              moves an archived card's player statistics into a live card
!card help                                 the subcommands and the field names
!card help fields                          each field, its format and its limits
```

The last argument takes the rest of the line, so no quoting is needed. `!card stats adopt <new> <old>` adds an archived card's player statistics to a live card and then deletes the
archived card's own statistics, so each archived card can be adopted once. The new card must not be archived. `!card help` and
`!card help fields` are the replies to read when you forget a format or a limit.

### Wake requests

A member who presses the wake reaction on an asleep card opens a request: the admins get a direct
message, and the card shows "Requested" with the number of people who asked. A request closes when the
card is ready, when it expires (`WAKE_REQUEST_EXPIRY_SECONDS`), or when an admin clears it. Each
requester gets one direct message when a request closes. Admins manage open requests by direct message:

```
!request list                              each card with an open request: its slug, the number of people and the age
!request clear <slug>                      closes the card's open requests as cleared
```

### Play now

A press on a card's play-now reaction (the raised hand) posts "Someone wants to play <card> now" in the card's
play-now channel, or in `PLAY_NOW_CHANNEL_ID` when the card has none. The post is never made in the games channel.
It mentions only the card's follow role, and only when that role is in the same community as the post.

A press on the raised hand on a copy of the card in the games community posts in two places: the copy's own
channel, and the card's play-now channel when that is a different channel. Each post gets its own reactions and
expires on its own. The cooldown (`PLAY_NOW_COOLDOWN_SECONDS`) counts the press once, so a press inside it posts
nothing in either channel and the presser gets a link to the latest post. If one of the two posts fails and the
other succeeds, the one that succeeded stays and the failure is logged. A redirect copy outside the games community
shows the raised hand when the card has a play-now target (its own verified play-now channel, or `PLAY_NOW_CHANNEL_ID`),
and the bell when the card has a follow role, but neither works there: a press posts nothing and changes no role,
and the presser gets a direct message pointing at the card in the games channel.

### Sessions

A card can plan sessions, posted in the card's session channel: its own verified play-now channel, or
`PLAY_NOW_CHANNEL_ID` when the card has none. With neither set, a press on the calendar says the card has no channel
for sessions yet, and the calendar is not added to the card.

**Proposing.** A press on the calendar (📅) on the card, on a home copy in the games community, or on a local or both
copy, opens a direct message with up to six offered times, one per keycap.
React with a keycap to pick a time, or reply with a time instead:

```
sat 14:00          tomorrow 19:30          today 9:05          2026-11-14 14:00
```

Times are 24-hour, in `SESSION_TIME_ZONE`. A weekday name means the next such day, so a weekday name for today is
refused (write `today HH:MM`). A typed time must be in the future and at most 60 days away. The offered times come
from `SESSION_SLOTS_WEEKDAY` and `SESSION_SLOTS_WEEKEND`, start at least an hour from now and fall within the next
14 days. The prompt expires after 15 minutes, and a new press on the calendar replaces an open prompt. A redirect copy
outside the games community only points back to the card. A local or both copy plans its sessions in its own channel.

Picking a time sends a confirmation. React ✅ to post the session. The confirmation adds a line when the proposer is
already going to an overlapping session. A proposer may have three upcoming sessions for one card, and a card may
have ten upcoming sessions.

**RSVPs.** The session message has three reactions: ✅ going, ❔ maybe and ❌ can't. The message counts update as
people react. A session's seats are its own, set with `!session seats`, or else the card's `seats` field. When the
seats are full, a ✅ joins the waitlist, and a waiting user who gets a seat is sent a direct message. A session that
has ended or been cancelled takes no RSVP changes.

**Commands.** A session is changed by `!session` in a direct message to the bot. A session is named by its number,
as `!session list` shows it, or by its message link. The proposer and admins can run every change. `list` shows a
member their own upcoming sessions, and an admin every upcoming session with its counts. A guild channel never gets
a reply to `!session`.

```
!session list                              your upcoming sessions; an admin sees every upcoming session
!session cancel <session>                  cancels it, edits its message and DMs its attendees
!session move <session> <time>             moves it, keeping its length and RSVPs, and DMs its attendees
!session repeat <session> weekly|off       marks the session's series weekly, or stops it
!session location <session> <text|clear>   sets or clears the location
!session seats <session> <n|clear>         sets the seats (1 to 999), or clears them back to the card's seats
!session help                              lists these commands
```

Cancel and move DM each going and waiting attendee, except the person who made the change. Cancelling leaves a weekly
series in place; run `!session repeat <session> off` before cancelling, or on the next occurrence, to stop it.
`!card archive` cancels the card's upcoming sessions the
same way and stops their series. When a session's message is deleted, the session is cancelled and its attendees are
told.

### Polls

A time poll asks a card's people which of several times they can make. It is posted in the card's session channel, so
a card needs one, as for sessions. Polls never post to the games channel.
A local or both subscription runs its own polls in its channel, with ballots to the holders of its own role. Someone
who follows a card in two places may get two ballots, one for each open poll.

**Starting.** A press on the ballot box (🗳️) on the card, on a home copy in the games community, or on a local or both
copy, posts that scope's poll and DMs a ballot to each recipient. The poll offers up to six times, soonest first, from
the same slots as 📅. The recipients are the starter and the holders of that scope's follow role (the card's, or a local
or both copy's own), bots excluded. A home poll also sends ballots to the holders of each both copy's follow role, in
the order the copies were added. A user who holds more than one of these roles gets one ballot, by the first route. The
list is capped at `POLL_MAX_RECIPIENTS`, the starter included, and the cut comes from the end of that order: the home
holders are kept first, so the holders of a both copy's role are cut first, and within a group the highest ids are cut
first. The starter is told how many were left out. A scope with no follow role sends a ballot only to the starter, and
the starter is told that too; a home poll counts as having no follow role only when neither the card nor any both copy
has one. If the member list cannot be read, the start is
refused with a direct message, and nothing is posted. A scope has one open poll at a time (the home scope, or each local
or both copy): a second press in the same scope links the open one. A redirect copy outside the games community only
points back to the card.

**Voting.** A ballot is a direct message to the bot. Its first line names the poll, as `Time poll 7 for <card>.` or
`Runoff 8 for <card>.`, so a voter with several ballots can tell them apart. Reply with letters, like `a, c`, to pick times. Or type a time in
`SESSION_TIME_ZONE`, in a form 📅 accepts, like `fri 20:00`, to add a time to the poll for everyone. A typed time must
be at least an hour away and within 60 days. Mix both, like `a, fri 20:00`. `all` picks every time the ballot shows, and
`clear` removes your picks. Each reply replaces your last one. A refused reply names the item that failed, such as
`Item 2: That time is less than an hour away.`. With more than one open poll, a plain reply changes nothing and lists the
open polls: reply with `!poll vote <poll> <reply>` to pick one.

**The poll message.** It lists the times with their votes, the current leader, how many people have answered, and the
close time. It never shows who voted.

**Closing.** A poll closes at its close time, which is `POLL_LENGTH_SECONDS` after it starts unless `!poll extend`
moves it. The poller wakes for that time, so the poll closes at that time or on the first tick after it. A time less
than an hour away is left out of the count, so a winner is always a time that can still be scheduled. The winner is the
time with the most votes, and a tie goes to the soonest time. A poll with no votes has no winner. When reminders are on,
each recipient who has not answered gets one reminder at the halfway point. A recipient in DM backoff is skipped, and can
still get the reminder if the backoff ends before the close.

After a close with a winner, the poll message gets 📅 and 🔁 for the starter and admins to press. A runoff's message gets
only 📅. Pressing either removes the presser's reaction, and only the starter or an admin acts.

- 📅 schedules the winning time as a session in the card's session channel. The starter is the proposer, and each voter
  for that time is a maybe. The starter and each voter get one direct message with the link. A winning time less than an
  hour away, or a starter at the limit of upcoming sessions for the card, gets a direct message to the presser and
  nothing is created. A poll that already has a session does nothing.
- 🔁 starts a runoff on a closed poll with a winner. Its candidates are the top three usable times that have votes,
  ranked by votes and then soonest. They are offered as letters a to c in that rank order. The ballots go to the
  starter and the follow role's current holders (the member list is read again), and the runoff keeps the starter.
  Voters rank the times they can make,
  favourite first, like `b, a, c`, and may rank as many as they like. Runoff replies take letters only, so `all` does
  not work there.
  The runoff is counted by instant runoff. A time with more than half of the first choices still counting wins.
  Otherwise the time with the fewest first choices is dropped, a tie for fewest drops the later time, and its ballots
  move to their next choice. With two times left and no majority, the time with more first choices wins, and a tie goes
  to the soonest.
  A poll can have one runoff. 🔁 is refused with a direct message when there already is one, when fewer than two usable
  times have votes (the message says to press 📅 instead), and when there is too little time for one.
  A runoff closes at the earlier of two times: `POLL_LENGTH_SECONDS` after it starts, or one hour and ten minutes
  before its earliest candidate time. The ten minutes are a margin, so every candidate is still usable when a late tick
  closes it. If less than 15 minutes would remain, 🔁 is refused and the presser is told to use 📅. A closed runoff gets
  only 📅. `!poll extend` cannot move a runoff past that close time: an extension that would is refused, and nothing changes.

📅 and 🔁 exclude each other on one poll. Once a session exists, 🔁 is refused with a direct message that links to
the session. Once a runoff exists, 📅 on the parent is refused with a direct message that links to the runoff. The
runoff's own 📅 still schedules its winner.
Once a runoff has been started from a poll, that poll can no longer be scheduled or re-run, even if the runoff ends with
no winner or its message is deleted. To poll the times again, start a new poll with the ballot box (🗳️).

**Commands.** A poll is named by its number, which its footer shows as `Poll <n>` and `!poll list` shows, or by its
message link. A member's `!poll list` shows the polls they started or were sent, newest first. An admin's also shows
every open poll. Poll commands and ballot replies share the direct-message limit for non-admins, 5 per 60 seconds, and
admins are exempt. An admin can run every command.

```
!poll list                        your polls, newest first; an admin also sees every open poll
!poll vote <poll> <reply>         a ballot reply, needed when you have more than one open poll
!poll sort <poll>                 re-letters the times by votes, then soonest (starter or admin)
!poll shown <poll> <1-20>         how many times a ballot shows, from the next sort (starter or admin)
!poll extend <poll> [duration]    moves the close later; the duration is described below (starter or admin)
!poll close <poll>                closes it now, with the winner so far (starter or admin)
!poll help                        lists these commands
```

`!poll extend` takes an optional duration: a number of minutes (`m`), hours (`h`) or days (`d`), from 1 to 9999, in
upper or lower case, like `90m`, `12h` or `2d`. Without one, it adds `POLL_LENGTH_SECONDS`. It cannot make a poll run
longer than `POLL_MAX_LENGTH_SECONDS` from when it started. `!poll shown` does not
change the ballots until the next `!poll sort`, which also re-letters the times.

**Archive and the kill switch.** `!card archive` closes the card's open polls, in every scope, with no winner,
before it deletes the card's messages. A poll whose message the bot finds deleted when it next edits it closes as
removed. `!card interactions off` removes the ballot box (🗳️) from the card's messages and copies. It does not close
open polls and does not touch poll messages, so 📅 and 🔁 stay on closed polls.

### Fields

- `title` (up to 200 characters), `description`, `join` (how to join) and `first_time` (up to 1000
  characters each): text. Control characters and bidirectional overrides are refused.
- `sort`: an integer from 0 to 9999. `seats`: an integer from 1 to 999.
- `location`: text up to 200 characters. Outside Fluxer it shows only a fixed placeholder.
- `voice`, `voice2` and `voice3 <guild_id> <channel_id>`, or a pasted channel link: three slots for voice
  channels. When the bot is in that community, the channel must be a voice channel there, and its name is stored
  and kept up to date. When the bot is not in it, the channel is stored unverified and the reply says so.
- `text_channel`, `text_channel2` and `text_channel3`: three slots for text channels. Each takes the same input
  as `voice`, and each is checked the same way, except that the channel must be a text channel there.
  `text_channel` was called `text_channel1`; the old name is refused with a reply that gives the new one.
- `address`, `address2` and `address3 <host>:<port>`: three slots for server addresses, for example a Java and a
  Bedrock address for a Paper server with Geyser. `address_public`, `address2_public` and `address3_public` (`yes`
  or `no`, default `no`) decide, for each slot on its own, whether the outside text and the play-now post show
  that address. The card itself, and every subscription copy of it in any community, shows all address slots.
- `<slot>_suffix <label>`, for each of the nine slots above (`voice_suffix`, `voice2_suffix` … `address3_suffix`):
  a short label that tells the slot apart, shown as "Voice (Raid night)" on the card and as "Fluxer voice channel
  (Raid night)" outside Fluxer. It is 1 to 20 characters of letters, digits, spaces and `- + . '`; spaces at the
  ends are trimmed and runs of spaces become one. A suffix, or a public flag, can be set only on a slot that has a
  value.
- Each slot is its own line on the card, in this order: the voice slots, the text channel slots, then the address
  slots, each in slot order. Empty slots are skipped. Slots are independent: `!card clear <slug> voice` clears the
  first voice slot with its suffix (and an address slot with its public flag), and never moves another slot up into
  its place. `!card clear <slug> voice_suffix` clears only the suffix.
- `manager <kind> <ref>`: a configured host manager and its reference. Only `pterodactyl` exists.
- `probe <kind> <host> <port>`: a probe kind (`minecraft_bedrock`, `minecraft_java` or `a2s`) with
  its host and port. An `a2s` probe counts people only: Source servers include their bots in the player
  count, and the probe takes the bots out.
- `show map,version,game_mode`: any subset of those three, or `none`. These are the probe details
  a card shows.
- `follow_role <role id>`: the card's follow role, which the bot creates at publish or adopts from a matching
  role. The role must have no permissions, be mentionable and sit below the bot's top role. A role id that fails
  any of those is refused, and nothing is stored. `!card clear <slug> follow_role` forgets the role but keeps it in
  Fluxer. The bot never deletes a role. Following needs `GAMES_CHANNEL_ID`.
- `play_now_channel <guild_id> <channel_id>`, or a pasted channel link: the text channel where the card's play-now
  messages go. It is checked as a text channel slot is, but it must be verified: when the bot is not in that
  community, the channel is refused and nothing is stored. The games channel is refused. Without it, play-now messages
  go to `PLAY_NOW_CHANNEL_ID`, and without that the press is refused. A press on a copy in the games community posts
  in the copy's channel and also here, when this is a different channel. `!card clear <slug> play_now_channel` removes it.

Every reply names the field and the rule, never the value you sent. Replies use the word
"community".

## Adding a host manager or probe

Plugins are modules in `src/lamppost_sources/`.

1. Write a module that implements a protocol from `lamppost_sources/base.py`: `HostManager` (`kind`,
   `validate_ref`, `power_state`, `next_power_action`) or `Probe` (`kind`, `probe`).
2. Add one line to `MANAGER_PLUGINS` or `PROBES` in `lamppost_sources/registry.py`. A manager plugin is
   `ManagerPlugin(create, ref_hint)`: `create` returns `None` when its settings are absent, and `ref_hint` is the
   ref's shape for the card help (for example `<8-character server id>`). A manager module therefore also exposes a
   `REF_HINT` string. A blank hint is refused.
3. Add a fake under `tests/` and tests for the plugin, as the existing probe tests do.
4. Return `ProbeFailed` or `PowerState.UNKNOWN` instead of raising. `validate_ref` raises
   `CardFieldError`, and `next_power_action` may raise `SourceError`; the caller handles both.

A result or an error must never carry a library message, a Panel response body, a player name or
a command payload. Errors leave a plugin as fixed reason keys.

## Development

```sh
uv venv -p 3.12 .venv
uv pip install --python .venv/bin/python -e '.[dev]'
```

The weekly heatmap uses Pillow, the `draw` extra. A wheel install takes it with `pip install 'lamppost[draw]'`. The bot
runs without it; only the heatmap is skipped.

Run the three checks:

```sh
.venv/bin/python -m pytest -q -W error
.venv/bin/ruff check src tests tools
.venv/bin/reuse --root . lint
```

## Exit 3: database refused

LampPost opens its SQLite database before it connects to Fluxer. If the database
cannot be used safely, it exits with code 3 and logs one of these events. Nothing is
connected and the file is not written to except as described.

- **`db_quarantined` or `db_quarantine_pending`**: the database was corrupt (or failed
  its integrity check). LampPost moved `panel.db` (and any `-wal`, `-shm` or `-journal` files) to
  `panel.db.corrupt`, or `.corrupt.1` and so on on repeat. LampPost refuses every
  start until the operator acts. Either restore `panel.db` from `panel.db.corrupt` if
  that file is recoverable, from a `panel.db.pre-v<N>` backup, or from an external
  backup; or move the `panel.db.corrupt*` files out of the data directory. Starting
  with an empty database is always a deliberate operator choice: LampPost never
  creates one on its own while quarantined files are present.
- **`db_schema_newer`**: the database was written by a newer version of the code (its
  schema version is higher than this build knows). The file is left unchanged. Deploy
  the code that knows that schema version (for example, the code was rolled back, and
  the newer release should be redeployed).
- **`db_unavailable`**: the database, or the data directory it lives in, cannot be read or
  written by this process, or the database could not be used. The file was not touched.
  LampPost checks that it can write the database before it connects, so this covers:
  - the data directory is not readable, writable and searchable by this process. The panel
    needs to read it to look for quarantined files, and to write and search it to create
    `panel.db`, `panel.db-wal` and `panel.db-shm`. This includes a missing database in a
    read-only data directory, and a data directory that cannot be created because a parent
    directory is not writable. Fix the permissions or ownership of the data directory, then
    start again. A refused start creates no new side files.
  - a database file that is not readable or writable. Fix the permissions or ownership of
    `panel.db`, then start again.
  - another connection holding the write lock for longer than 5 seconds. Stop the other
    process, then start again.
  - a `panel.db-journal` file next to `panel.db`. This is a pre-WAL rollback journal left
    behind by an interrupted transaction, and LampPost refuses to read past it. LampPost
    does not roll it back itself. Open the database once with a read-write SQLite client (for
    example the `sqlite3` shell, where it is installed, running `PRAGMA user_version;`). That
    open rolls the journal back and removes it. Do not delete the journal by hand.

LampPost does not prevent a second instance from running against the same database.
Running two LampPost bots against one database is unsupported.

Exit 1 with a `fatal_error` event means something else failed while opening the database,
such as the data directory could not be created (for example, its parent is a regular file).
That is not a refusal and does not quarantine anything.

## Release notes

### v0.6.1

- An `a2s` probe no longer counts bots as players. Source and GoldSrc servers include their bots in the player count,
  and the probe now takes them out, so a card's online count and the statistics show people only. The maximum is
  unchanged. Samples, buckets and the weekly grid recorded before this release still include the bots.
- The web applet's time-series chart shows its dates and times in the viewer's browser locale, so the date order and
  the 12- or 24-hour clock follow the browser's settings. It used a fixed day-first, 24-hour format.
- No schema change and no configuration change. Upgrade the package and restart the bot and the web applet.

### v0.6.0

- The project was called Fluxer Activity Panel up to v0.5.0. It is now renamed LampPost. Its distribution and package
  names are `lamppost` and `lamppost_fluxer`. Existing cards, sessions, polls and settings carry over, and no
  configuration change is required.
- Player statistics. Each evaluation of a server with a probe records a player sample. The samples become 15-minute
  buckets and a long-term weekday grid (see Player statistics). Once a week, at `STATS_WEEKLY_AT`, every card and
  active copy gets a heatmap image of its typical week, and one "weekly stats updated" message goes to
  `STATS_ANNOUNCE_CHANNEL_ID` (the games channel by default), mentioning nobody. The image needs Pillow, the optional
  `lamppost[draw]` extra; without it the weekly image is skipped and everything else works. The bot needs Attach Files
  (`ATTACH_FILES`) for the image. `!card stats adopt <new> <old>` moves an archived server's grid into a re-added one.
- New optional variables: `STATS_CARRY_SECONDS`, `STATS_SAMPLE_RETENTION_SECONDS`, `STATS_HEATMAP_BLOCKS`,
  `STATS_WEEKLY_AT` and `STATS_ANNOUNCE_CHANNEL_ID`. Their defaults work as they are.
- Web applet. `python -m lamppost_web` (the optional `lamppost[web]` extra) serves a read-only page of the statistics
  as its own process, bound to `127.0.0.1:8086` by default (`WEB_BIND`, `WEB_PORT`). It has no login, so put forward
  auth in front of it if it is reachable by others (see Web applet).
- Back up the database before upgrading. The bot also writes a `.pre-v11` copy beside the database before it applies
  the migrations. The core schema moves to 16, and the Fluxer message ids move into the bot's own tables (component
  `fluxer`, version 5). v0.5.0 refuses the upgraded database (exit 3, reason `schema_newer`) and leaves the file
  unchanged, so a downgrade means restoring the `.pre-v11` backup.
- Log changes: the poll event `poll_reaction` is now `poll_action`, and `subscription_paused` logs the channel as
  `place_id`.

#### Upgrading from Fluxer Activity Panel

- The package and distribution names are now `lamppost_fluxer` and `lamppost`. `python -m fluxer_panel` still works
  and logs `deprecated_entry_point` once. `python -m lamppost_fluxer` is the new entry point, so update any service
  command to use it.
- Environment variable names, `DATA_DIR`, `panel.db` and `purge-status.json` are unchanged. The bot still opens the
  same database and writes the same status file, so the data does not move.
- The public repository is renamed from `fluxer-activity-panel` to `lamppost`. Update an existing clone with
  `git remote set-url origin <new-repository-url>`.
- The gateway identify name is now `lamppost`, which is how the bot describes itself to Fluxer.

### v0.5.0

- Subscription modes. `!card subscribe` takes `mode=redirect|local|both`, `channel=` and `role=` (see Subscriptions).
  A `local` copy runs its own sessions, polls and play-now posts in its own community, with its own follow role. A
  `both` copy does that too, and also mirrors the home sessions, polls and play-now posts. RSVPs, Me Too presses and
  votes made from a far ballot count toward the home object they mirror.
- No new variable is required.
- Back up the database before upgrading. The bot also writes a `.pre-v10` copy beside the database before it applies
  the migration.
- The schema moves to 10. Every existing subscription becomes `redirect` and behaves as before, and `!card show <slug>`
  now marks each copy with its mode. v0.4.0 refuses a v10 database (exit 3, reason `schema_newer`) and leaves the file
  unchanged, so a downgrade means restoring the `.pre-v10` backup.
- A card may now have twenty subscribed channels, up from five.
- A copy set to `local` or `both` creates (or adopts) a follow role in its own community, so the bot needs Manage
  Roles there. Without it the mode is kept with no role, and the reply says why.
- `!card archive` now ends every scope of the card before it deletes its messages: the card's own, and each copy's.
- The live checks for this release are in `docs/fluxer-notes.md`, under "Live sub-mode checks".

### v0.4.0

- v0.3.0 was not released on its own. Upgrading from v0.2.0 applies both sets of notes below, and the database moves
  from schema 7 to 9 in one start, writing a single `.pre-v8` copy (no `.pre-v9`).
- `help` or `!help` in a DM lists the command heads; admins also get the admin heads.
- No new variable is required. Every poll setting has a default. A bad value exits with code 2, and so does a
  `POLL_MAX_LENGTH_SECONDS` below `POLL_LENGTH_SECONDS`.
- Back up the database before upgrading. The bot also writes a `.pre-v9` copy beside the database before it applies
  the migration.
- The schema moves to 9 and adds the poll tables: polls, their options, ballots and votes. v0.3.0 refuses a v9 database
  (exit 3, reason `schema_newer`) and leaves the file unchanged, so a downgrade means restoring the `.pre-v9` backup.
- Cards and home copies that have a session channel gain 🗳️ after 📅, which is seeded on the next reconcile.
- The purge status file gains `deleted.polls`. `schema_version` stays 2.
- Starting a poll, and each runoff, reads the community's member list once to find the follow role's holders. A
  failed read refuses the start. The live check for this is in `docs/fluxer-notes.md`.

### v0.3.0

- `SESSION_TIME_ZONE` is now required. Startup exits with code 2 without it, so set it (for example
  `America/New_York` or `UTC`) before you upgrade. The other session settings have defaults.
- Back up the database before upgrading. The bot also writes a `.pre-v8` copy beside the database before it applies
  the migration.
- The schema moves to 8. v0.2.0 refuses a v8 database (exit 3, reason `schema_newer`) and leaves the file unchanged,
  so a downgrade means restoring the backup.
- Cards gain a 📅 reaction, which is seeded on the next reconcile on cards and home copies that have a session
  channel.
- Every card message is edited once after the upgrade, to carry the new footer and field rules.
- The `purge` subcommand defers sessions (`sessions_deferred`, status file schema 2) and leaves them in place. The
  running bot scrubs and deletes them.
