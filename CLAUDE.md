<!-- SPDX-FileCopyrightText: 2026 K. Chen -->
<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->

# LampPost

Last verified: 2026-12-03

Standalone project. Its packages under `src/` are `lamppost` (the chat-neutral core), `lamppost_sources` (the game
inputs), `fluxer_client` (a panel-agnostic Fluxer REST and gateway client), `lamppost_fluxer` (the LampPost bot built on
them), `lamppost_draw` (the optional heatmap renderer) and `lamppost_web` (the read-only web applet, its own process).
`fluxer_panel` is a two-file shim that keeps `python -m fluxer_panel` working for existing deployments. `README.md` has
the user-facing description, the purge status file format and the "Exit 3" recovery steps.

## Purpose and boundary

- `lamppost` (the core, `src/lamppost/`) is chat-neutral. It holds the domain ports and their views, the card domain, logging, the store, the job loop, the server tick, and the poll, wake, play-now, follow, admin, press, scope and limiter decisions (`usecases/`). It imports no adapter: not `lamppost_fluxer`, `lamppost_sources`, `lamppost_web`, `lamppost_draw`, `fluxer_panel`, `fluxer_client`, PIL, aiohttp, yarl, mcstatus or a2s.
- `lamppost_sources` (`src/lamppost_sources/`) holds the game inputs: host managers and probes. It imports from the project only `lamppost.ports` and `lamppost.logs`, and its own package. It never imports `lamppost_fluxer` or `fluxer_client`.
- `lamppost_web` (`src/lamppost_web/`, the read-only web applet) imports only the core's public modules and its own package. It never imports `lamppost_fluxer`, `lamppost_draw`, `lamppost_sources`, `fluxer_client` or `fluxer_panel`, and no `_`-prefixed core name or module (`WEB_FORBIDDEN`, `web_boundary_offenders`). The core never imports it.
- `lamppost_draw` (`src/lamppost_draw/`) imports from the project only `lamppost.views` and `lamppost.stats`, and no
  adapter, `lamppost_web`, `lamppost_sources`, `fluxer_client`, aiohttp or network library (`DRAW_FORBIDDEN`).
- `fluxer_client` imports no other package of this project (not the core, `lamppost_fluxer`, `fluxer_panel`,
  `lamppost_draw` or `lamppost_web`) and never Pillow (`FLUXER_CLIENT_FORBIDDEN`).
- `lamppost_fluxer` (the Fluxer adapter) may import the public modules of the core, `lamppost_sources`, `fluxer_client`
  and `lamppost_draw` (the heatmap renderer). It never imports a `_`-prefixed module or name of the core,
  `lamppost_sources` or `lamppost_draw`, and never `lamppost_web`.
- No code here imports the source bot package. `tests/test_repo_hygiene.py` enforces all of these with `boundary_offenders` (which also scans imports under `if TYPE_CHECKING:`), `adapter_boundary_offenders`, `web_boundary_offenders`, `fluxer_client_offenders` and `pil_import_offenders`.
- Core vocabulary: the core's Python code (strings and comments included) and its migrations numbered 0011 and up name no chat vocabulary. That means no `snowflake`, `emoji`, `embed`, `reaction`, `allowed_mentions` or `webhook` in any case, and no emoji or symbol character (U+1F000-U+1FAFF, U+2600-U+27BF, U+FE0F). `guild` is allowed, because guild ids are opaque place ids. The one exemption is the legacy SQL names `rsvp_reaction` and `reaction_degraded` in migration files (`LEGACY_SQL_NAMES`). `core_vocabulary_offenders` in `tests/test_repo_hygiene.py` enforces it, with planted-violation tests.
- Log keys: the core logs only its own keys (`OTHER_KEYS` and the id keys `actor_id`, `place_id` and `role_ref_id`). `lamppost_fluxer` registers `guild_id`, `channel_id`, `message_id`, `user_id` and `role_id` when it is imported (`logs.register_id_keys`), and a registered key is kept only when its value is a decimal id. A core `log_event` call may not pass one of the five Fluxer keys as a keyword (`core_fluxer_log_offenders`, `tests/test_repo_hygiene.py`).

Migrations: core migrations live in `src/lamppost/store/migrations/`. From core 11 on, versions are kept in the
`schema_versions` table, with `PRAGMA user_version` mirrored for core. Other components' versions live only in
`schema_versions`, and their migration sets are registered in `src/lamppost/app.py`.

## Layout

- `src/fluxer_client/`: `ids.py` (snowflake checks), `rest.py` (REST client), `gateway.py`, `events.py`
  (gateway dispatches to frozen dataclasses; unknown or malformed payloads give `None` and log the field name only),
  `roles.py`.
- `src/fluxer_panel/`: the deprecated entry point, `__init__.py` and `__main__.py` only. `tests/test_repo_hygiene.py`
  enforces that it holds nothing else.
- `src/lamppost/`: the chat-neutral core. `logs.py` (JSON logging and redaction), `ports.py` (identity refs, outcome
  enums, the game-source port), `app.py` (the composition root: the migration-set registry and `open_database`),
  `store/db.py` (single SQLite connection), `store/fsutil.py` (atomic file writes), `store/migrations/` (numbered SQL,
  see Database), `views.py` (the frozen view models `ServerCard`, `Board` and the rest, which carry data and reason keys,
  never text), `jobs/loop.py` (the due-time job loop) and `jobs/server_tick.py` (`ServerTick`: each live server is
  evaluated, its home card and copies are built as views, and the chat port is called under the card's lock).
  `domain/` holds the chat-neutral card code: `cards.py` (card store and dataclasses), `subscriptions.py` (copies of a
  card), `locks.py` (`CardLocks`, one lock per card), `card_fields.py` (the chat-neutral field validators),
  `resolver.py` (status from manager and probe results; the core decides the kind), `scope.py` (the scope a press or a
  row belongs to: home, or one local/both subscription; `resolve_scope` reads the mode again inside the caller's
  transaction) and `policy.py` (`Admins`, the admin set, and the `NonAdminLimiter` and `PressLimiter`), and the pure poll, wake,
  play-now and reaction-setting stores: `polls.py`, `poll_count.py`, `poll_reply.py`, `poll_letters.py`,
  `poll_recipients.py`, `wake_requests.py`, `play_now.py`, `dm_backoff.py`, `interaction_settings.py`,
  `games_guard.py` and `actions.py`. Session code: `domain/sessions.py` (the session store, caps,
  presence and RSVP writes), `domain/rsvp.py` (the pure RSVP engine `apply`), `domain/session_time.py` (typed times and
  slots), `usecases/sessions.py` (the session use cases and `view_by_id`), `jobs/session_jobs.py` (`SessionJobs`: ends,
  weekly series, heads-up) and `jobs/purge.py` (the retention purge and its status file). `views.py` also holds
  `SessionView`, and `ports.py` holds the `Scrubber` port.
- `src/lamppost/usecases/`: the core decisions, each over the ports. `polls.py` (`start_poll`, `vote`, `poll_action`
  with its `_schedule` and `_runoff` paths, `close_poll`, `close_poll_locked`, `sort_poll`, `extend_poll`, and the
  recipient read in `open_poll`), `wake.py` (`press_wake`, `close_requests`), `play_now.py` (`press_play_now`,
  `mention_role`, `expire_play_now`), `follow.py` (`toggle_follow`), `admin.py` (`admin_command`), `presses.py`
  (`press_gate`), `scopes.py` (`end_scope_locked`, `archive_server_locked`, the scope plan) and `sessions.py` (the
  session use cases). `jobs/poll_jobs.py` (`PollJobs`: due closes and halfway reminders) is core too.
- `src/lamppost/stats/`: player statistics. `timeline.py`, `schedule.py`, `template.py` and `report.py` are pure (no I/O).
  `samples.py` (`classify`, `write_sample`, `forget_server`), `sweep.py` (the sweep and its fold) and `reader.py`
  (`SqliteStatsReader`, the `StatsReader` port) run SQL on a connection the caller gives them. `jobs/stats_jobs.py`
  (`StatsSweep`, `WeeklyReportJob`) and `usecases/stats.py` (`adopt_stats`) are core too. See Statistics.
- `src/lamppost_sources/`: game inputs. `base.py` (result types re-exported from `lamppost.ports`, plus the probe
  helpers), `registry.py` (the kind-to-plugin map), `pterodactyl.py`, `minecraft.py`, `a2s.py`, `_probe_util.py`.
- `src/lamppost_fluxer/`: `__main__.py` (`run|purge` entry point), `config.py`, `admin.py`, `bot.py`. `report_sink.py` (`FluxerReportSink`, the core's weekly `ReportSink`: the heatmap edits, the
  stored PNG and the fallback; see Heatmap output). `bindings.py` holds the card, copy, board, session, poll, ballot, play-now and wake DM bindings (where each is
  posted; migration set `fluxer`, `migrations/`). `chat.py` (`FluxerChat`, the `ChatAdapter` the core calls: it renders,
  posts, edits, reposts and seeds the messages it is given, and remembers their ids through `bindings`). Sessions:
  `scope.py` (the Fluxer scope targets and the checked play-now channel; its `resolve_scope` wraps the core's
  `domain/scope.py`), `scope_cleanup.py` (ends a scope and deletes its mirrors and rows, for a
  mode change away from local/both and for unsubscribe), `rsvp_reactions.py`
  (the RSVP emoji and `choice_for`; the pure engine is core `domain/rsvp.py`, and the typed-time parser and slots are core
  `domain/session_time.py`), `session_flow.py` (the 📅 DM flow;
  in-memory drafts; its `publish` calls `usecases/sessions.py` `propose_session`), `session_post.py` (every REST call on a session message; the games-channel guard),
  `session_commands.py` (`!session`, calling the core use cases), `session_chat.py` (`SessionChat`: the session
  surfaces and notices that `FluxerChat` delegates to, including the message binding), `session_jobs.py` (the facade:
  draft expiry, then the core `SessionJobs` pass and the adapter work for each shown session), `dm_router.py` (the
  DM entry point; the non-admin path). Polls: core `domain/polls.py` (the store for polls, options, ballots and votes),
  core `domain/poll_letters.py` (option letters from positions), core `domain/poll_reply.py` (the pure ballot-reply
  parser), core `domain/poll_count.py` (the pure approval and instant-runoff counts), `poll_deps.py` (the adapter's wiring of the core poll use cases), `poll_view.py` (the view a
  renderer reads, with the linked session's message id), `poll_members.py` (the follow-role holders from the member list, and the recipient cap), `poll_post.py`
  (every REST call on a poll message and a ballot DM, with debounced edits), `poll_flow.py` (🗳️ starts a poll, 📅 and 🔁
  on a closed poll, ballot replies, runoffs), `poll_close.py` (the one close path), `poll_commands.py` (`!poll`) and
  `poll_jobs.py` (the due closes and the halfway reminders). Cards: `card_fields.py`
  (the Fluxer field checks; the chat-neutral validators are `domain/card_fields.py`), `card_commands.py` (`!card`
  subcommands), `status_text.py` (the status line and next-action wording), `render.py` (embed, outside text and the
  summary board's payload), `text.py` (user-facing strings), `poller.py` (the facade: `Poller` composes the core's
  `ServerTick` with `FluxerChat`, keeps its constructor and methods, and keeps the reconcile, the message-delete handler
  and the job loop). The card ticks, the summary board and each card's copies are decided in the core
  (`jobs/server_tick.py`, `views.py`) and sent through `chat.py`. The summary board's single-row store is `bindings.py`
  (the board's Fluxer message, in `fluxer_board_message`). Card subscriptions (copies of a card in other text channels) are stored by `domain/subscriptions.py`.
  The mirrors of home sessions, polls and play-now posts in a `both` copy are stored by `mirrors.py` (`fluxer_mirror_message`), and the RSVP origins (the message an RSVP reaction was seen on, `fluxer_rsvp_origin`) by `session_presence.py`, which the core calls through its `RsvpOrigins` port inside the presence write's transaction. `reaction_health.py` stores the degraded channels. Those are the only modules that write a `fluxer_*` table besides `bindings.py`. `mirror_post.py`
  makes every REST call on a mirror, `mirror_backfill.py` posts a both copy's mirrors when it enters both, and
  core `domain/games_guard.py` holds the `GamesChannelRefused` check that session, poll and mirror posts share. Reactions:
  `presses.py` (filters, rate limits and removals for presses; the only module that knows presses are reactions),
  `interactions.py` (the press handler), `seeding.py` (adds and removes the bot's own reactions), `pacer.py` (the
  per-channel reaction budget), `games.py` (the games community lookup and the bot's identity), `notify.py` (DMs to the
  admins and to one user; `dm_user` applies the DM backoff unless `bypass`), core `domain/interaction_settings.py` (the global
  switch and the per-card off switch), `reaction_health.py` (the degraded channels and their retry claims) and `follow_roles.py` (the only module that changes a role:
  the bell (U+1F514) follow toggle and each card's follow role). `wake.py` (wake presses, and closing a request on ready
  or expiry), core `domain/wake_requests.py` (the request store), `request_commands.py` (`!request list|clear`). core `domain/play_now.py` is
  the play-now store: one row per press, live until its expiry, then expired. The play-now send itself is
  `interactions.send_play_now`.
- `src/lamppost_draw/`: the optional heatmap renderer (`heatmap.py`, Pillow imported lazily). Its public API is
  `available`, `render_heatmap`, `HeatmapLabels` and `DrawUnavailable`. It holds no user-facing strings.
- `src/lamppost_web/`: the read-only web applet, run as `python -m lamppost_web`. `config.py` (its variables, read through `lamppost.config_parse`), `store.py` (`open_read_only`, `check_schema`, `SchemaMismatch`), `app.py` (`make_app`: the four JSON routes over the core's `SqliteStatsReader`, the static index, `_security_headers` and the parameter validation), `logs.py` (`configure_logging`: the core's JSON setup plus `ProtocolRecordFilter` on aiohttp's loggers), `__main__.py` (exit codes and log events). `static/` is the client, with no bundler: `index.html`, `app.css`, the ES modules `app.mjs`, `api.mjs`, `state.mjs`, `explore.mjs`, `filters.mjs`, `editor.mjs`, `template.mjs` (the client's block template parser), `heatmap_data.mjs`, `heatmap.mjs`, `cache.mjs` (the bucket cache), `labels.mjs` (the time-series chart's text), `series.mjs` and `timeseries.mjs`. The Node tests are in `tests/js/`, outside the served tree. `static/vendor/` holds the vendored Apache ECharts 6.1.0 ES-module build and its notice. See Web applet rules.
- `src/lamppost/config_parse.py`: the environment parsers that the Fluxer adapter and the web applet share (`opt`, `positive_int`, `zone`, `log_level`). Each error names its variable and never its value.
- `tools/gen_reblock_cases.py` writes `tests/fixtures/reblock_cases.json`, the seeded grids with the core's block means (`cell_values`) that the client re-blocking is checked against. `tests/test_web_client.py` recomputes them and fails on drift, so regenerate the fixture only when the core's block maths changes on purpose.
- `tests/`: pytest suite. `tests/test_web_*.py` cover the web applet. `tests/fakes.py` holds the fake REST and gateway servers. `tests/fake_ptero.py` and `tests/fake_probes.py` hold the Panel and probe fakes. `tests/test_review_refs.py`
  and `tests/test_repo_hygiene.py` are the structural checks.
- `tools/live/`: hand-run live scripts and the shared harness `_live.py` (see Live tools).
- `docs/`: `fluxer-notes.md` (live-run observations, recorded against a server build). The panel brief is a
  private design document kept outside this repository; it is not in the tree and is not linked from it.
- `REVIEW.md`: review guide. Its references are checked by `tests/test_review_refs.py`.
- `.github/workflows/ci.yml`: the CI workflow.

## Commands (run from this directory)

- Setup: `uv venv -p 3.12 .venv` then `uv pip install --python .venv/bin/python -e '.[dev]'`
- Tests: `.venv/bin/python -m pytest -q -W error` (warnings are errors)
- Lint: `.venv/bin/ruff check src tests tools`
- Licensing: `.venv/bin/reuse --root . lint`
- Run: `.venv/bin/python -m lamppost_fluxer [run|purge]` (`run` is the default). `purge` runs one retention purge,
  writes the status file and exits without connecting to Fluxer.
- Web applet: `.venv/bin/python -m lamppost_web` (its own process; read-only on the bot's database).
- CI runs exactly these three checks on every push and pull request. The Node tests (`tests/js/`) run inside the
  pytest suite only when `node` is on `PATH`, so they run locally (see Web applet rules).
- Config comes from environment variables only (names in `lamppost_fluxer/config.py`, `lamppost_web/config.py` and
  `.env.example`). The code never loads `.env`; the operator sources it in the shell.

## Rules

- This directory is public: it is published by git subtree split. Keep it self-contained.
- No secrets, IDs, hostnames or instance details in tracked files. Test fixtures use fake values
  (`"1001"`, `"https://fluxer.invalid"`). Never write a run of 15+ digits. `tests/test_repo_hygiene.py` fails on
  any IP address or URL or bare host outside its allowlist, so a new public name needs an allowlist entry there.
- Never read or print `.env`. `.env.example` is the only tracked env file.
- The private denylist is `docs/private/lamppost/denylist.txt` in the main checkout. `denylist_path`
  in `tests/test_repo_hygiene.py` finds it through the git common directory, so worktrees use the same file. It is
  gitignored and absent in the published split, so the check skips there. Never print its entries or copy them into
  a tracked file. Denylist findings name the path and line only.
- `tools/history_scan.py` is a hand-run check of the subtree split's full history against the same denylist, the
  network-name rule and the long-digit rule of `tests/test_repo_hygiene.py`. It does not check bidi characters. Run it from
  this directory with `.venv/bin/python tools/history_scan.py`. It checks commit messages,
  diff paths and every added or removed line, and prints a short commit sha and a kind per hit, never the matched
  text. Exit 0 is clean, 1 means hits, and 2 means refused (no denylist, or git cannot make the split). A hit in
  history is raised with the user before anything is rewritten. The scan never rewrites history.
  A commit-message line that starts with `Co-Authored-By:` or `Claude-Session:` is exempt from the host check for
  the exact assistant hosts in `ATTRIBUTION_HOSTS` only; every other check still applies to it.
- Bidi overrides, isolates and zero-width characters are refused in tracked text
  (`test_no_bidi_or_zero_width_characters_in_tracked_files`). A finding names the path and line, never the character.
- Every new file needs an SPDX header or a `REUSE.toml` entry, or `reuse lint` fails.
- Do not modify `../green-oaks-bot`. It is the source of the copied client code and is read-only here.
- `fluxer_client` never imports Pillow or card rendering (it was cut loose from the source bot on purpose). Pillow is an
  optional extra (`lamppost[draw]`), imported only by `lamppost_draw` (and by `lamppost_web` if it ever needs it).

## REVIEW.md

`REVIEW.md` lists security- and privacy-sensitive spots as `path:line` references with the text expected on that
line. `tests/test_review_refs.py` checks every reference, so a code move or edit that shifts an anchor fails the test.
Any change that moves referenced code must update `REVIEW.md` in the same change.

## lamppost_fluxer rules

- Exit codes: 0 clean stop (a signal, or a gateway that returns without error); 1 fatal runtime or gateway error
  (`FatalGatewayError` or any uncaught exception, including a failure to open the DB that is not a refusal); 2 config
  or usage error; 3 database refused (`DatabaseRefused`: quarantined, schema newer or unavailable). The DB is opened
  before `asyncio.run`, so a refused DB exits before any network connection.
- Logging: bot code logs only through `log_event(logger, name, level=..., **fields)`. It never logs message content,
  card text, locations, addresses, hosts, probe details, user names, channel names or URLs. The database stores a
  verified voice channel's display name (`card_voice.channel_name`) and a verified text channel's display name
  (`card_text_channel.channel_name`). Those are channel names, not people's, and they are never logged.
  `clean_fields` allowlists fields: id keys (the core's `actor_id`, `place_id` and `role_ref_id`, and the Fluxer keys
  `lamppost_fluxer` registers) must be decimal ids, the snowflake rule, and other keys must be numbers, bools or
  identifier-like strings. Known exception: `__main__.main` calls `log.exception("fatal_error")`,
  and no code enforces the no-URL rule for traceback text there. `fluxer_client` records are plain text that only
  get token redaction and may contain URLs.
- `setup_logging` installs one JSON stdout handler with `TokenRedactionFilter`, which replaces the token (raw and
  repr- or json-escaped up to three nested levels, `_ESCAPE_ROUNDS`) in message, args and traceback. Deeper nesting
  is not covered. It also calls `logging.captureWarnings(True)`.
- Token handling: the token is `repr=False` in `Config`, config errors name the variable and never its value, and
  the token goes only in the `Authorization` header or the gateway identify/resume frames.
- Admin: `admin.authorize` (adapter `admin.py`) is the single check for DM commands: DM only (no guild id), non-bot author, author id a valid snowflake, author id in
  `ADMIN_USER_IDS`. The adapter checks the id is a snowflake and calls core `usecases/admin.py` `admin_command`, which
  decides the DM, bot and admin rules (`Refused` reasons `not_direct`, `bot` and `not_admin`; the admin set is
  `domain/policy.py` `Admins`). Every admin command goes through `handle`, which calls `authorize` first. Denials log `admin_denied`.
  The core's starter-or-admin check (`usecases/polls.py` `poll_action`, through `_is_admin` and `Admins`, with no DM requirement) is the only other check, used for 📅 and 🔁 on a poll message.
  The bot skips its own messages only. Every other message goes to `DmRouter.route` (`dm_router.py`), which sends guild
  messages, bot or non-snowflake authors and admin heads to `handle`. `handle` ignores anything that is not a command.
  Other DMs take the non-admin path (see Sessions rules). A command from a bot or from a guild channel reaches `authorize`, is refused and logged as `admin_denied`
  (ids only), and gets no reply, so nothing is posted in a guild channel.
- Only `follow_roles.py` calls the role methods (`add_member_role`, `remove_member_role`, `create_role`,
  `set_role_mentionable`), enforced by `tests/test_role_callers.py`. Each call is preceded by the allowlist check
  (`cards.follow_role_ids`) and the hierarchy check against freshly fetched roles, because Fluxer returns the same 403
  for a hierarchy refusal and a missing permission. The bot never deletes roles and never creates a role with
  permissions.
- The publish-time role step, a manual `!card set <slug> follow_role` and `!card clear <slug> follow_role` are serialised
  per card by their own lock (`follow_roles.FollowLocks`), separate from the card lock. That role step never runs under
  the card lock; the bell toggle's member-role calls do run under it, by design.

- Card config: `GAMES_CHANNEL_ID` (a snowflake, optional). `PTERODACTYL_URL` and `PTERODACTYL_API_KEY` are both or
  neither, and setting one refuses to start with exit 2. `POLL_INTERVAL_SECONDS`, `SCHEDULE_REFRESH_SECONDS`,
  `POLL_CONCURRENCY`, `PROBE_TIMEOUT_SECONDS` and `PROBE_GRACE_SECONDS` are positive integers with defaults 60, 600,
  8, 3 and 600. `README.md` lists every variable.
  `FLUXER_INSTANCE_URL` is at most 128 UTF-16 code units (`config.INSTANCE_URL_MAX`; an astral character counts two),
  which keeps each channel slot's field inside Fluxer's 1024-unit field limit. `FLUXER_API_URL` has no cap.
- Reaction config: `PLAY_NOW_CHANNEL_ID` (a snowflake, optional, never `GAMES_CHANNEL_ID`) and `FOLLOW_ROLE_PREFIX`
  (1-40 of `a-z0-9_-`, default `card_subscription_`; it becomes part of a visible role name). `WAKE_REQUEST_EXPIRY_SECONDS`,
  `PLAY_NOW_EXPIRY_SECONDS`, `PLAY_NOW_COOLDOWN_SECONDS`, `BOARD_REPOST_MIN_INTERVAL_SECONDS`,
  `PRESS_USER_WINDOW_SECONDS`, `PRESS_CARD_WINDOW_SECONDS` and `PRESS_CARD_BURST` are positive integers with defaults
  7200, 3600, 1800, 300, 10, 10 and 10.
- Session config: `SESSION_TIME_ZONE` is required (an IANA name). Without it a config error exits 2, for `run` and
  `purge` alike. `SESSION_SLOTS_WEEKDAY` and `SESSION_SLOTS_WEEKEND` take 1 to 6 distinct `HH:MM` times. The
  `SESSION_LENGTH_SECONDS`, `SESSION_RETENTION_SECONDS` and `DM_BACKOFF_SECONDS` positive integers have defaults.
  `README.md` lists every variable.

- Poll config: `POLL_LENGTH_SECONDS` and `POLL_MAX_LENGTH_SECONDS` are positive integers, and the maximum must be at least
  the length (exit 2 otherwise). `POLL_BALLOT_SIZE` is 1 to 20, `POLL_MAX_RECIPIENTS` is a positive integer, and
  `POLL_REMINDER` is `on` or `off`. `README.md` lists every variable.
- Stats config: `STATS_CARRY_SECONDS` (default 180) is a positive integer. `STATS_SAMPLE_RETENTION_SECONDS` (default
  172800) is a positive integer at least `BUCKET_SECONDS + SWEEP_GRACE_SECONDS + STATS_CARRY_SECONDS` (900 + 60 + carry,
  so 1140 by default), and a smaller value is refused with exit 2; the message names the variable and the floor, never
  the value (`_sample_retention` in `config.py`). `STATS_HEATMAP_BLOCKS` (default `02:00,08:00,15:00-24:00/15m`) and `STATS_WEEKLY_AT` (default `MON 09:00`)
  are refused with exit 2 and their variable named when malformed. A range in `STATS_HEATMAP_BLOCKS` may start at
  `00:00` and end at `24:00` (midnight adds no boundary); a plain `00:00` is refused as not increasing. `STATS_ANNOUNCE_CHANNEL_ID` is a snowflake, and when
  unset the announcement goes to `GAMES_CHANNEL_ID`. `README.md` lists the five variables.

## Cards and sources rules

- `!card` subcommands are `card_commands.SUBCOMMANDS` (new, set, clear, show, list, publish, archive, subscribe,
  unsubscribe, interactions, stats, help), routed by `admin.handle` after `authorize`. Fields are `SETTABLE` and `CLEARABLE`;
  `README.md` documents syntax and fields. A card is `draft`, `live` or `archived` (`cards.CARD_STATES`); only a live
  card is posted, and only to `GAMES_CHANNEL_ID`. With that unset, a live card's active copies are still posted
  (`jobs/server_tick.py`), so `!card publish` replies with one of three texts: `text.CARD_PUBLISHED` (a games channel is
  set), `text.PUBLISHED_COPIES_ONLY` (no games channel, at least one active copy) or `text.PUBLISHED_NO_CHANNEL`
  (no games channel and no active copy, so nothing is posted). Rows without a slug (v1 data) are never read or listed.
  `!card publish` on a card that is already live replies `text.ALREADY_LIVE` and runs the same follow-role step as a
  fresh publish (`_publish_follow`), so a card published before following existed gets its role and bell. A live card
  is not kicked, and the role step makes no call without a games channel. Its only effects are the stored role and
  the bell seeds that follow from it.
- `!request list` and `!request clear <slug>` are the admin head `request`, routed by `admin.handle` after `authorize`
  to `request_commands.handle`, and documented in `README.md`. `clear` closes the card's open rows as `cleared` through
  `WakeRequests.close` (adapter `wake.py`), which calls core `usecases/wake.py` `close_requests(status="cleared")`, so
  each requester gets one close DM.
- `!card help` lists the subcommands; `!card help fields` lists every field with limits, ranges and kinds taken from
  the code that enforces them (`card_fields`, `lamppost_sources/registry.py`). `tests/test_card_help.py` checks they match and
  that each reply fits one message, so a new field or limit needs no hand edit of the help numbers but a new field
  needs a line in `text.HELP_FIELDS`. A manager plugin must give a ref hint for the help.
- Every send, edit and store for a card (its message, its copies) runs under that card's lock from
  `lamppost.domain.locks.CardLocks`, which `!card archive` also takes, so a card cannot be posted after it is archived.
  The exception is the reaction seeding after a post, which runs after the lock is released (see Reactions rules).
- A plugin's `power_state` and `probe` never raise. `validate_ref` raises only `CardFieldError`, and
  `next_power_action` may raise `SourceError`, which the caller hides.
- No library message, Panel body, player name or command payload leaves a plugin. Errors leave as fixed reason keys.
- The Pterodactyl module is GET-only over three read paths. `tests/test_pterodactyl_ast.py` enforces it.
- Every card send and edit uses `allowed_mentions={"parse": []}` and goes through `render`. The one exception is the
  weekly heatmap edit, which sends only the file, `attachments` and `allowed_mentions` (see Heatmap output).
- `outside_location` takes a bool, never the location text.
- Card replies and card text live in `text.py`, which never says "guild". `tests/test_text.py` enforces it.
- `!card list` sends its lines in messages under `card_commands.LIST_CHUNK` UTF-16 units each (`render.units`), so a
  message stays under Fluxer's 2000-unit limit. `!card show`'s outside preview is fitted to the same limit in units.
- Adding a plugin is one module plus one line in `lamppost_sources/registry.py`.
- Card subscriptions (`subscriptions.py`, migration 0005): a copy of the full card message in another text channel. Its
  payload is the card's own, from `render.card_message`, with `allowed_mentions={"parse": []}`. The server tick
  asks for each copy's update under the card's lock, after the card's own message, and `FluxerChat` posts, edits and
  reposts it through the card's `_sync` path. A failed post
  or edit of the card's own message is logged and the copies still run. A copy is never on the board, and a board link
  never points at one. `subscriptions.MAX_SUBSCRIPTIONS` (20) is checked in `subscriptions.add`, in the insert's
  transaction. A 403 on a copy's post or edit, or a 404 on its post (the channel is gone), pauses it and DMs the admins
  once: the pause changes a row only while it is active. The DM takes `text.SUBSCRIPTION_PAUSED_ALERT` (403) or
  `text.SUBSCRIPTION_CHANNEL_GONE_ALERT` (404), with the card slug and channel id as its only inputs. A 404 on an edit
  reposts the copy. `!card subscribe` on a paused channel resumes it, which clears a 403 pause; `!card unsubscribe`
  clears a channel-gone pause. `!card archive` first ends every scope, the card's own and each local or both copy's,
  and any object a copy left behind when it became `redirect`, under the card lock: it cancels every upcoming session
  of the card in one `cancel_card_sessions_locked` call, every scope included, and clears every weekly series of the
  card, ended occurrences included (their successors would still post). Their messages are edited and their
  attendees DMed); it closes every open poll of the card with no winner (`polls.open_for_card_any`, one
  `close_poll_locked(..., outcome_override="none")` per poll in `usecases/polls.py`, called from `usecases/scopes.py` (`_close_open_polls_locked`); a failed close is logged as
  `poll_archive_failed` and the archive goes on); and it expires every live play-now post of every scope
  (`play_now.live_for_card`). Before the mirror rows are deleted, `reaction_targets` lists each expired post's message
  and its mirrors, and their reactions are cleared after the lock (`clear_reactions`), so a mirror whose delete fails
  still loses its reactions. It then deletes every mirror, then every copy, and the card's message last. A 404 counts
  as deleted. Any failed mirror delete (not a 404) is named in the reply and never stops the archive; its row is
  forgotten either way. A 403 on a copy or the card's own message leaves that message in place, the archive goes on,
  and the reply names each channel left: `text.CARD_ARCHIVED_SOME_LEFT` with one `text.ARCHIVE_LEFT_LINE` per channel,
  split into several messages when long (`card_commands._archive_reply`). `text.CARD_ARCHIVED` is used only when nothing
  is left. Any other failure on a copy or the card's own message stops the archive while the card stays live, and the
  copies it already deleted are forgotten so the poller posts them again. A copy with no stored message is skipped: it is
  not deleted, forgotten or counted, so it never kicks the poller. `!card unsubscribe` removes the row whatever
  the delete outcome, and says so when the copy is left. Copies log ids and exception types only.
- `!card archive` (core `usecases/scopes.py` `archive_server_locked`) deletes the card's `stat_sample` and `stat_bucket`
  rows in the archive transaction (`stats/samples.py` `forget_server`). Its `stat_grid` rows stay (see Statistics).
- Summary board (`render.board_message`, `bindings.py`, `jobs/server_tick.py`, `chat.py`): one message, always on when `GAMES_CHANNEL_ID` is
  set. It is posted to that channel when none is stored, and then it stays in the channel it was posted in: a changed
  `GAMES_CHANNEL_ID` never moves it, as with cards. Its payload comes only from `render.board_message`, which escapes
  each title with `escape`, fits it to `LIMITS["board_title"]` and keeps the whole message under `BOARD_CHAR_LIMIT`
  UTF-16 code units (`render.units`). Its statuses are the cards' own status lines from the resolver, and a card whose
  evaluation failed shows the dash. A status is a link only through `jump_link`, and only for a card whose message is
  in the board's channel, so the community is the one looked up for that channel. Board sends and edits use
  `allowed_mentions={"parse": []}`. Cards always post first: each card is published right after its own evaluation,
  and the board is brought up to date after them, so a board posted with no stored message sits below them. A stored
  board is edited when its hash changed. The board stays the games channel's newest message: a board check runs at the
  end of each games-channel tick when it is armed, by a post in the board's channel, by a MESSAGE_CREATE there (the
  bot only arms it, `Poller.on_games_message`, and never kicks), and by startup. An armed check reads the newest message
  with `GET messages?limit=1`. When that isn't the board, a re-post is due `BOARD_REPOST_MIN_INTERVAL_SECONDS` after the
  last one, and the run loop's wait is cut short to reach it (`_wait_timeout`). The re-post posts the new board in the
  stored board's channel, stores it, then deletes the old one. The old message's own MESSAGE_DELETE causes no post. A
  failed delete is retried by each later check. Edits never arm the check. No admin is sent a pin request, and no DM
  goes out on a board post. A failed read of the stored board at the start of a tick is logged. The cards then publish as they would
  with a board stored, and no new board is posted in that tick (a stored board is still edited); the next tick
  posts it. `chat.py` logs the board's ids and exception types only: never a title, a status or a link.

## Subscriptions and scopes

- A subscription's mode is `redirect`, `local` or `both` (`subscriptions.MODES`). Only `local` and `both` are scopes
  (`Subscription.is_scope`, `subscriptions.LOCAL_MODES`).
- The mode, local channel and role are set by `!card subscribe <slug> <channel> [mode=] [channel=] [role=]`
  (`card_fields.subscription_options`), under the card lock, with every refusal decided before the first write. A copy
  in the games community is always `redirect` (`text.SUBSCRIPTION_MODE_IN_GAMES`), and `channel=` and `role=` need a
  scope mode. The mode write is compare-and-set (`subscriptions.set_mode_if`). A change to `redirect` forgets the local
  channel; `both` to `local` deletes the mirrors only. A copy that enters `both` is back-filled under the lock. A
  `channel=` change on a copy that stays `both` moves its mirrors the same way: `delete_mirrors_locked`, the new local
  channel stored, then `backfill_locked`, all under the lock, with the seeds after it. Its RSVP rows are kept, also
  across a restart (the new mirror cannot show them, see the Sessions rules), and a mirror that cannot be deleted is
  named in the reply.
- Each local or both subscription has its own follow role in its own community (`subscription_follow_role`), set by
  `follow_roles.ensure_follow_role(..., sub_id=)` after the card lock. Its bell toggles that role only; with none
  stored the copy gets no bell. `cards.follow_role_ids` (the role-call allowlist) includes these roles.
- The scope rule: every session, poll and play-now row has a scope. NULL `scope_sub_id` is home; a row with an id
  belongs to that one subscription. No home object posts in a local channel, and a copy's own objects never post home.
  Mirrors exist only for `both`.
- A scope is resolved by `scope.resolve_scope` (the adapter's wrapper over the core's `domain/scope.py` function) from
  the press's surface, inside the caller's transaction, so a mode
  changed since the press wins. A surface outside the games community with no scope of its own (a redirect copy, a far
  card or a far play-now post) resolves to `ELSEWHERE`, which only points back to the card.
- Caps: a card has 20 subscriptions (`subscriptions.MAX_SUBSCRIPTIONS`, checked in the insert's transaction). Sessions
  are capped per scope: 10 upcoming per card and 3 per proposer, counted with the scope's own rows only
  (`sessions.check_caps`), so a full home scope never blocks a subscription's scope. A scope has one open poll at a time
  (`polls_open_once`).
- Leaving a scope (a mode change away from `local` or `both`, or unsubscribe) goes through `usecases/scopes.py` (the core plan, `end_scope_locked`) with `scope_cleanup` as its Fluxer executor: it ends
  the scope's upcoming sessions and open poll, clears every weekly series in the scope (ended occurrences included,
  through `cancel_card_sessions_locked`), expires its play-now posts, and deletes its mirrors. A series whose copy is
  gone, or no longer local or both, is cleared by `jobs/session_jobs.py` `_plan_tx` and posts nothing. A paused copy's series is
  kept and waits, posting again once `!card subscribe` resumes the copy. Unsubscribe then deletes the scope's rows, so
  `scope_sub_id ... ON DELETE RESTRICT` never blocks it.

## Mirror rules

- `mirror_post.py` (`MirrorPost`) is the only REST path for a mirror message. It refuses the games channel
  (`games_guard.GamesChannelRefused`) before any REST call, as sessions and polls do.
- The first post of a mirror carries the caller's `allowed_mentions` (a play-now mirror pings only its copy's own role,
  through `interactions.play_now_mentions`). Every mirror edit sends `{"parse": []}`, so an edit never re-pings.
- Mentions: a session or poll mirror mentions nobody, at its first post or after. Only a play-now mirror's first post
  may mention, under the one mention rule in Reactions rules. A 404 on a mirror drops its row (`mirrors.delete_if`);
  a 403 or another failure is logged with ids and status only, and the row is kept.
- A mirror row is stored only while its copy is `both` and active (`mirrors.py` checks the copy in the insert's
  `WHERE EXISTS`).
- A home session, poll or play-now call is mirrored when it is published (`SessionPost.sync_mirrors`,
  `PollPost` (the poll's mirror sync in `poll_post.py`), `Interactions._post_mirrors`); later edits update only the stored mirrors.
  An RSVP on a mirror counts for the home session (`rsvp_presence.via_sub_id`), and a far user's DM links to that mirror.
- The poller never back-fills a mirror. Back-fill runs only when a copy enters `both` (`mirror_backfill.py`), under the
  card lock, and a mirror the copy lost on a 404 stays gone until it enters `both` again.
- No reaction REST call runs under the card lock. A mirror's reactions are seeded after the lock is released, as the
  card's own are.
- The purge's scrub also edits each stored mirror of a session (`session_post._scrub_mirrors`), before the rows are
  deleted.

## Sessions rules

Each session rule names its home. Core (`lamppost/`): `usecases/sessions.py` (the use cases and `view_by_id`),
`domain/sessions.py` (the store, caps, presence and `write_rsvps`), `domain/rsvp.py` (the pure engine),
`domain/session_time.py` (typed times and slots), `jobs/session_jobs.py` (ends, weekly series, heads-up) and
`jobs/purge.py`. Adapter (`lamppost_fluxer/`): `session_flow.py` (the 📅 DM flow), `session_post.py` (every REST call on
a session message), `session_commands.py` (`!session`), `session_chat.py` (the chat side the core calls),
`session_jobs.py` (the facade), `rsvp_reactions.py` (the RSVP emoji), with `interactions.py`, `presses.py`,
`dm_router.py` around them.

- A session has no retire: `SessionChat.retire` returns `FAILED` and touches no binding or message. Session retire
  semantics are still undefined; defining them is a design decision.
- The core's session permission check (`usecases/sessions.py` `_may_change`) is looser than `admin.authorize`: it accepts any configured admin id without the DM-only and non-bot rules. It relies on the adapter's session commands calling `admin.authorize` first; a new caller of the core must do the same.
- A raising `shown` hook in `SessionJobs` is logged as `session_job_hook_failed` (session id and exception type) and does not stop the other sessions of its step.
- Session caps are per scope (see Subscriptions and scopes). Core: `domain/sessions.py` `check_caps`, called from
  `usecases/sessions.py` `propose_session` and from the weekly series in `jobs/session_jobs.py`.
- Sessions are never posted to the games channel. Adapter: `session_post.send_session` and `edit_session` raise
  `GamesChannelRefused` before any REST call. The recurrence posts through `send_session` to the session's own channel:
  the core job asks for it through `chat.show`, and `session_chat.py` sends it there. `tests/test_games_channel_sessions.py`
  runs a full scenario and checks it.
- Session messages come only from `render.session_message` (adapter), and their `allowed_mentions` is `{"parse": []}`.
  The sender (`session_post.py`) passes that field on unchanged.
- RSVP reactions (✅ going, ❔ maybe, ❌ no) on a session message are state. Adapter: `presses.on_reaction` hands them to
  `Interactions.rsvp_changed` before the kill switch and the rate limit, and that calls core `usecases/sessions.py`
  `set_rsvp`. They are never removed and never unseeded.
- 📅 and 🔁 on a poll message are routed by message id to `Interactions.poll_reaction` in `presses.on_reaction` (adapter),
  before the kill switch and the rate limit, as RSVPs are. Only an add counts. `PollFlow.on_poll_reaction` removes the
  presser's reaction first, then the core acts only for the poll's starter or an admin (`usecases/polls.py` `poll_action`).
- The RSVP engine decides every RSVP row. Core: `rsvp.apply` (`domain/rsvp.py`) decides it, and `sessions.write_rsvps`
  (`domain/sessions.py`) is the only code that rewrites `rsvps` after a session exists. `sessions.add` writes the
  proposer's first going row when the session is created, and `sessions.add_presence` replaces the implicit presence row
  of any user who reacts. Any user may hold an implicit row: the proposer's going, and each maybe that
  `sessions.add(..., maybe=...)` writes for a scheduled poll's voters. Adapter: the reconcile (`interactions.py`) drops
  the implicit row of every user with a reaction before it adds that user's real row. The startup reconcile also carries
  a real row whose origin mirror is unreadable (403, dropped on 404, or no longer stored because the copy left both or
  was unsubscribed): it stays with its origin, unless a readable message shows that user with the same choice
  (`interactions._carry_unreadable`). A row made before its origin's current mirror was posted is carried the same way,
  since that mirror cannot show it: the message its origin row holds is no longer the origin's current mirror message
  (adapter `session_presence.predated_rows`, over `fluxer_rsvp_origin`). A mirror reaction records the mirror message it was seen on, and a re-reaction
  on a newer mirror updates only that id (core `sessions.add_presence`, with the origin written by `session_presence.py` in the same transaction), never the seq, so the effective choice does not
  change. A removal the bot can see is read at the next startup.
- The non-admin paths are adapter code: `dm_router` with `help`/`!help` (the command heads; admin heads only when
  `admin.authorize` passes; answered before a draft or ballot takes the reply), `!session` (`session_commands.py`), `!poll`,
  and ballot replies. `NonAdminLimiter.admit` (core `domain/policy.py`, called by `dm_router.py` and `session_flow.py`) allows 5 DM commands, draft or ballot replies, or 📅 DM
  reactions per 60 seconds per non-admin user. Admins are exempt. A `!session` change needs the session's proposer, a
  `!poll` sort, shown, extend or close needs the poll's starter, and either may be done by `admin.authorize`. A guild
  message goes to `admin.handle` and never reaches the session path.
- DM backoff (core `domain/dm_backoff.py`, in memory, keyed by `ActorRef`): a user whose DM failed gets no ordinary DM for
  `DM_BACKOFF_SECONDS`. `notify.dm_user` decides the bypass from the notice's `reason` key against the core's
  `BYPASS_NOTICES`: promotion, cancel, move, series-stopped and the wake close DMs (ready, expired and cleared) are in it.
  `session_chat.py` and `wake.py` pass the notice reason; `session_post.dm_attendees` (cancel) and `dm_promoted` pass
  their reason. Admin DMs (`notify.dm_admins`) never use the backoff. A 📅 start is refused while the proposer is in backoff (`session_flow.py`).
- A reaction with no guild id (a DM reaction) goes to `session_flow.on_dm_reaction` (adapter) and never to `presses`.
- A `!session` change is one compare-and-set transaction under the card's lock that reads the session again (core
  `usecases/sessions.py`); the message edit and the DMs run after the lock is released. The exceptions are
  `cancel_card_sessions_locked` (core; `!card archive` holds the lock) and `session_commands.on_message_gone` (adapter),
  which takes no card lock. A 404 on a session edit (its message was deleted) cancels an upcoming session through that
  hook (`SessionPost.set_on_gone`, wired to `session_commands.on_message_gone`).
- Session jobs: core `SessionJobs.run` (`jobs/session_jobs.py`) runs on every poller tick (session ends, the weekly
  series, the admins' heads-up `domain/sessions.HEADSUP_WINDOW` before a session with people going), and its next due
  time shortens the poller's wait. The adapter facade (`lamppost_fluxer/session_jobs.py`) runs draft expiry first, then
  the core pass. Draft expiry is adapter state and reaches the core's next due time through `extra_due`; `FluxerChat.due`
  is the board repost only. A tick whose card pass did not finish runs the pass with `headsup=False`, because the
  heads-up reads the cached statuses; that heads-up stays pending and goes out on the next tick whose card pass
  finishes. Each job lists without a lock and acts under the card's lock. Known limitation: a weekly occurrence is stored
  at most once, but a lost send response can post a second visible message, which has no row.
- Store, then show. Core: `propose_session` stores the row, then calls `chat.show`, all under the card lock. A failed show
  deletes the row and returns `Refused("show_failed")`. A weekly occurrence (`jobs/session_jobs.py` `_store_tx`) also
  clears its predecessor's `next_posted` when its show fails (`_undo_tx`), so the next tick retries it. Adapter:
  `session_chat.show` posts the message and binds it in `fluxer_session_message` (`bindings.set_session_message`); if the
  bind fails, it deletes the message (`delete_unstored`) and the core then deletes the row. Between the store and the show,
  or after a failed show and before its row is deleted, a stored session has no binding. Such a session renders as its
  time and going count with no jump link (`render.next_session_for_render`), its edit is skipped, and the startup
  reconcile skips it (`session_reconcile_skipped`, reason `reactors_no_message`), so the next-session line shows the
  time and count only. An unbound upcoming session can exist only between a store and its show, or until the next
  start: `__main__.clear_unbound_sessions` runs before the gateway connects and deletes every such row
  (`bindings.clear_unbound_upcoming`, core `sessions.delete_unshown`), and a weekly occurrence's predecessor is unmarked
  so the next session-jobs run posts it again. An occurrence that already posted its successor does not unmark its
  predecessor, because that successor carries the series on. A weekly occurrence whose predecessor is gone ends its
  series when it is cleared, logged as `session_unbound_series_ended`.
  The adapter's `publish` kicks the poller after a `show_failed` refusal, so a tick that built the row's view before the
  delete does not keep that line until its next interval.
- Known behaviour, kept on purpose (do not change it without a decision):
  - Typed times and `!session move` refuse only times at or before now, while the 📅 poll schedule enforces the one-hour
    lead (`poll_count.LEAD_SECONDS`).
  - Lowering seats never demotes a going user (core `usecases/sessions.py` `_seats_tx`, `domain/sessions.py` `recompute`).
  - `text.SESSION_CAP` and `text.SESSION_SERIES_STOPPED` hard-code the numbers 3 and 10 (adapter `text.py`), so a cap
    change needs those strings changed too.
  - The startup reconcile order is an integer sort of user ids (core `domain/sessions.py` `arrival_key`). It preserves
    today's order from the old snowflake sort; in the core, user ids are opaque strings.
- Recorded deviations from the design:
  - The draft expiry job stays in the adapter. It reaches the core jobs through `extra_due`, not `FluxerChat.due`.
  - Admin notices (`session_headsup`) skip the DM backoff and go as one DM per admin (`session_chat.py` `_notify_admin`).
  - `session_edit_failed` is logged by `session_chat.py`. It carries `status` for an HTTP error, and the exception type
    otherwise.
  - The `rsvp_changed` log comes from core `usecases/sessions.py`.

## Polls rules

Core (`lamppost/`): `usecases/polls.py` (`start_poll`, `vote`, `poll_action` with its `_schedule` and `_runoff` paths,
`close_poll` and `close_poll_locked`, `sort_poll`, `extend_poll`, and `open_poll`, which reads the recipients),
`domain/polls.py` (the store), `domain/poll_count.py`, `domain/poll_reply.py`, `domain/poll_letters.py`,
`domain/poll_recipients.py`, and `jobs/poll_jobs.py` (`PollJobs`: due closes and halfway reminders). Adapter
(`lamppost_fluxer/`): `poll_flow.py` (the 🗳️, 📅 and 🔁 presses and ballot replies, mapped to the core), `poll_post.py`
(the `poll` surface's `FluxerChat` backend: every REST call on a poll message and a ballot DM, the debounced edits and
the poll's mirrors), `poll_close.py` (`PollCloser`), `poll_commands.py` (`!poll`), `poll_jobs.py` (the facade),
`poll_members.py`, `poll_view.py` and `poll_deps.py` (the wiring), with `bindings.py` for the bound message ids.

- Poll caps: a poll has at most `polls.MAX_OPTIONS` (702) options, and one open poll per scope. Core: `usecases/polls.py`
  `start_poll` refuses a second open poll in a scope (the `poll_already_open` notice, linking the open poll); the
  `polls_open_once` index is the backstop.
- Poll content is never posted to the games channel. Adapter: `PollPost.send_poll`, `flush` and the closed-poll reactions
  (`seed_closed`, `unseed_closed`, `remove_reaction`) refuse it through `games_guard.GamesChannelRefused` before any REST
  call. `tests/test_games_channel_polls.py` runs a full scenario and checks it.
- `poll_post.py` makes every REST call on the poll message (send, edit, delete, reactions) and sends each ballot DM
  through `notify.dm_user`. Core: `start_poll` sends each ballot as `Notice("poll_ballot")` through `chat.notify`, and the
  adapter delivers it through `notify.dm_user`. Every poll send and edit uses `allowed_mentions={"parse": []}`. Other poll
  DMs (reminders, scheduling links, refusals) go through `notify.dm_user`. `!poll` replies and vote answers go to the
  reply channel.
- Poll state is in the database. Core: a change to a poll is one compare-and-set statement, guarded on the poll still
  being open or on the value it expects, in one transaction. A vote is parsed and written in the same transaction
  (`usecases/polls.py` `_vote_tx`, called by `vote`).
- `domain/poll_reply.py`, `domain/poll_count.py` and `domain/poll_letters.py` are pure (no database, chat or logging).
- A poll posts to the channel from `scope.scope_target` (adapter), the rule sessions share: home is the card's verified
  play-now channel, else `PLAY_NOW_CHANNEL_ID`; a local or both scope is its local channel, else its copy's channel.
  `PollPost` requires the bot `identity`, because unseeding removes the bot's own reactions.
- Letters come from positions; only `!poll sort` moves positions (core `sort_poll`); votes point at option ids. A typed
  time that would take a poll past 702 options refuses the whole reply (`POLL_FULL`, adapter `poll_flow.py`).
- The member list is read once per poll the core opens, a start or a runoff, in ids only (core `open_poll`, through
  `chat.followers`, capped by the recipient limit). A failed read refuses the start (`members_unavailable`): the adapter
  raises `FollowersUnavailable` for a `poll_members.MembersUnavailable` read.
- Store, then show. A new poll (🗳️ or a runoff) is stored under the card lock first: the poll, its options and its
  ballots, from `polls.create` in `usecases/polls.py`. The core then shows it through `chat.show`. The adapter posts it
  and binds its message (`bindings.set_poll_message`), all under that same lock, and ballot DMs go out only after the
  bind, so no ballot reaches a user before the poll is shown. A failed show deletes the stored poll (`_undo`), so nothing
  is left behind and no message is posted for a failed store. A failed bind deletes the posted message
  (`delete_unstored`) and the poll. A failed post, or a reply with no valid message id, is the same path, and the
  adapter DMs the presser `POLL_POST_FAILED` (`poll_post.py`). A stored poll with no binding is not reachable. The core
  checks it through the adapter's `Deps.is_shown` predicate (`bindings.is_bound_poll`) in a vote (`_vote_tx`), the close
  job, the reminders, the scope's open-poll lookup (`_shown_open`, used by the early check and the under-lock check in
  `open_poll`, and by the `poll_id is None` branch). The adapter checks `bindings.is_bound_poll` in the DM reply lookup
  (`open_ballots`), in `!poll` by number or link (`poll_commands._shown_poll`), in the poll list (`_listing`) and in the
  mirror back-fill (`mirror_backfill._poll_mirror`). A second press waits for the card lock and then links the bound
  poll. A press on a scope held by an unbound leftover (a failed undo) is refused with `poll_post_failed` (the earlier post
  failed; there is no message to link) until the next start removes the leftover.
- Startup cleanup of unbound polls: once per start, before the gateway connects, `__main__.clear_unbound_polls` deletes
  every open poll with no `fluxer_poll_message` row (`bindings.clear_unbound_open_polls`, which calls the core
  `polls.delete_open`). No post is in flight at that point. It logs `poll_unbound_cleared` with the poll id only. A removed
  runoff child leaves its parent as it is: the parent keeps its winner and its row, and `child_of` no longer finds the
  child, so the parent can start a new runoff. A message posted by a crash between the post and the bind stays in the
  channel as an orphan. Poll ids are not AUTOINCREMENT, as before, so a removed newest poll's id can be reused; nothing
  references a removed poll, so reuse is safe.
- A runoff closes at min(now + `POLL_LENGTH_SECONDS`, earliest candidate time - 1 h - 10 min) (core `_runoff`, with
  `RUNOFF_CLOSE_MARGIN`). With under 15 minutes left (`MIN_RUNOFF_SECONDS`), 🔁 is refused (`too_soon`, text
  `POLL_RUNOFF_TOO_SOON`) and the presser is told to use 📅. A runoff keeps the parent's starter, and its candidates are
  the top three usable times that have votes; fewer than two is refused. The README's `### Polls` states the same rule.
- 📅 and 🔁 exclude each other on one poll. Core `poll_action` runs both under the poll's lock, after the re-read:
  `_schedule` refuses when `polls.child_of` finds a runoff (`runoff_exists`), and `_runoff` refuses when
  `poll.session_id` is set (`scheduled`). Each refusal DMs the presser a link to the other (adapter `poll_flow.py`: the
  `_NO_LINK` text when the instance URL is unset or, for 🔁, the session row is gone). A runoff's own 📅 is unaffected.
  Once a runoff exists for a poll, that poll is never scheduled or re-run again (`child_of` stays set even when the runoff
  has no winner or its message is gone), so a new poll is the recovery.
- `!poll extend` on a runoff is capped too: core `_extend_tx` refuses, and changes nothing, when the new close is past
  `min(option starts_at) - poll_count.LEAD_SECONDS - RUNOFF_CLOSE_MARGIN`. The reply is `text.POLL_EXTEND_RUNOFF_CAP`.
  Approval polls keep only the creation cap (`POLL_MAX_LENGTH_SECONDS`), which applies to runoffs as well.
- Poll logs carry `poll_id`, `card_id`, counts and reason keys only, never typed text, names or user ids. Core poll logs
  come from `lamppost.usecases.polls`; the 📅 and 🔁 press is `poll_action`.
- The card lock covers the post and insert of a poll, the close transaction and the `!poll` changes; DMs and edits run
  after it. Archive closes polls through core `close_poll_locked` (`usecases/polls.py`), called from `usecases/scopes.py` (`_close_open_polls_locked`) with `PollCloser.deps` (adapter `poll_close.py`), under the card lock.
  The 404 hook (`PollPost.set_on_gone`) runs after the poll's lock is released and ignores a poll that is not open.
- Ballot DMs and reminders obey `DmBackoff`. Core `jobs/poll_jobs.py` skips a recipient in backoff before it marks the
  reminder, so a skipped reminder is not marked. It marks the reminder (`polls.mark_reminded_if`) before its
  `Notice("poll_reminder")` goes out, so it is never sent twice, and `mark_reminded_if` also requires the poll to be
  open, so a close that commits first stops the reminder. The reminder is not a bypass reason. Close-time changes are
  edits, not new DMs.
- A voter's maybe on a scheduled session is an implicit RSVP row, replaced by any real reaction.
- 📅 on a closed poll schedules the winner. Core `_schedule` calls the adapter's session publish port: the starter is the
  proposer, each voter for the winner a `maybe`, and `notify_proposer=False` is passed by `poll_flow.py`, so every session
  post still goes through `SessionPost`. It keeps the proposer cap (`cap_proposer`; a presser who is not the starter is
  sent `poll_starter_at_cap`). It is refused under `poll_count.LEAD_SECONDS` before the winning time, and
  `polls.set_session_if_unset` links one session only.
- `PollJobs.run` (`jobs/poll_jobs.py`: due closes, halfway reminders) runs on every poller tick after the session jobs,
  even when the tick raised (`Poller.set_poll_jobs`), and its `due` shortens the poller's wait. It never raises.

## Reactions rules

- `presses.py` is the only code that knows presses are reactions. Core `usecases/presses.py` `press_gate` checks a
  chat-neutral `Action` (`domain/actions.py`): the global switch and the per-card switch (`Refused("interactions_off")`,
  `domain/interaction_settings.py`), then `PressLimiter` (`domain/policy.py`): it returns the limiter's own reason,
  `user_window` (the same actor's last handled press on the same card and action is inside `PRESS_USER_WINDOW_SECONDS`)
  or `card_burst` (the card already has `PRESS_CARD_BURST` handled presses inside `PRESS_CARD_WINDOW_SECONDS`). It limits every press that reaches
  the gate, card 📅 (`SESSION`) and 🗳️ (`POLL`) included, and skips none; `RUNOFF` is limited like the others. Only the
  presses the adapter routes before the gate bypass it: poll-message 📅 and 🔁, RSVPs and Me Too. The adapter keeps the
  emoji, the filters and the removals.
- Every reaction REST call in `lamppost_fluxer` goes through `ChannelPacer.wait()`, so each channel's reaction calls share
  one budget.
- Seeding (core switches in `domain/interaction_settings.py`; adapter `seeding.py`; `FluxerChat._post` queues each seed, `FluxerChat.after_publish` runs it through
  `seed_surface`): the adapter seeds a card's message or a copy after posting it, never after an edit, and on reconcile
  (`Poller.reconcile`) it checks each stored card message and copy. It adds only the
  emoji that are missing and never removes one. Wanted: the wake emoji (U+25B6 U+FE0F) always; the follow emoji (bell,
  U+1F514) when the card has a follow role; the play-now emoji (U+1F64B) when the surface has a play-now target. The calendar (U+1F4C5) is wanted when the
  surface has a session channel: a card or a home copy, and a local or both copy too (its scope has its own channel),
  never a redirect far copy or a play-now post (`seeding.has_session_channel` with `sub`). A card
  message is always at home, and a copy is at home when its community is the games channel's. A card message's play-now
  target is its own verified play-now channel or `PLAY_NOW_CHANNEL_ID`; a home copy always has one, and a copy elsewhere
  has one when the card does. A redirect copy elsewhere carries the bell and the raised hand too, but a press there
  makes no role call and no post: it gets a DM pointing at the card (`text.FOLLOW_ELSEWHERE`, `text.PLAY_NOW_ELSEWHERE`).
  A local or both copy always has a play-now target (its scope's channel), and its bell follows `seeding.follow_for`.
  Seeding runs only while `Seeder.enabled_for` allows it (the global switch on and the card not switched off), and
  `Seeder.seed` asks again before each add. It runs after the card's lock is released, so a reaction send is the one
  card call not under the lock. A failure is logged as `seed_failed` with the card id and the exception type, and the
  next surface is still seeded.
- The ballot box (🗳️, U+1F5F3 U+FE0F) is wanted after the calendar, on the same surfaces (`seeding.has_session_channel`).
  A poll message gets only 📅 and 🔁, from `PollPost.seed_closed`: both on a closed approval poll with a winner, and 📅
  alone on a closed runoff.
- `!card interactions on|off [slug]` (the kill switch, core `domain/interaction_settings.py`, with the adapter's `Seeder.unseed`): off removes all reactions of the wake,
  follow, play-now, calendar and ballot-box emoji (`Seeder.unseed`: the bot's seeds and any users' left over) from every card message and
  active copy in scope; on re-seeds them. It never touches a poll message, and it closes no poll. It runs with
  no card lock held. Unseeding is the only place the bot removes its own seeded reactions.
- Follow presses: core `usecases/follow.py` `toggle_follow` decides the role (the scope's subscription role, else the
  card's follow role; `Refused("elsewhere")` and `Refused("no_role")` refuse). The adapter's `follow_roles.toggle_follow`
  makes the change and stays the only role caller (`tests/test_role_callers.py`).
- Wake presses: core `usecases/wake.py` `press_wake` opens one request per card and requester, for an ASLEEP,
  wake-capable card. The adapter `wake.py` keeps the admin DM binding (`fluxer_wake_dm`).
- Press logs: a `press` log carries `event_type`, `card_id`, `action` and `surface`, and never a `user_id`. `user_id` is
  logged only on `press_absorbed`. Me Too on a play-now post is a state change, so it is never rate limited or removed.
- Play-now targets (core `usecases/play_now.py` `press_play_now` for the cooldown and `offers_wake`; adapter
  `interactions._play_now_targets` for the targets): a press on the card posts once, in the card's target (its
  verified `play_now_channel`, else `PLAY_NOW_CHANNEL_ID`). A press on a home copy posts in the copy's channel and, when
  the card's target is another channel, in that too. Each post gets its own play-now row and seeds, and both count as
  one press for the cooldown. A press that resolves to a subscription's scope posts once, in that scope's target
  (`scope.checked_target`), never at home. The cooldown is per scope (`play_now.latest_for_scope`). Only a home call
  is mirrored, into each active both copy, under the card lock. One failed post is logged (ids and status only) and
  the other is kept; the presser is DMed only when no post succeeds.
- Play-now posts are sent only by `interactions.send_play_now` (the adapter's one sender of a `PlayNowCall` view), which refuses a games-channel target before any REST
  call (`GamesChannelRefused`). `PLAY_NOW_CHANNEL_ID` must differ from `GAMES_CHANNEL_ID`, or the bot refuses to start.
- The one mention rule: only a play-now post, or a play-now mirror's first post, may mention anyone, and only the
  follow role of its own scope (the card's for a home post). Session and poll mirrors mention nobody.
  Core decides the role (`usecases/play_now.py` `mention_role`, the view's `PlayNowCall.mention_role`). The adapter's
  `interactions.play_now_mentions` allows that role only when it belongs to the target's community (`_scope_role_in`);
  otherwise `{"parse": []}`. An edit never re-pings. Never users, `@everyone` or another role. `REVIEW.md` anchors these
  lines.

## Recorded deviations (Phase 5)

Phase 5 moved these decisions into the core. Each entry is an operator-visible detail that changed or a rule's wording
that now names a different place.

- The poll log event `poll_reaction` is now `poll_action` (core `usecases/polls.py`). The poll and scope loggers moved:
  core poll logs come from `lamppost.usecases.polls` and the scope plan's from `lamppost.usecases.scopes`.
- The `mirror_delete_failed` log moved from `lamppost_fluxer.scope_cleanup` to `lamppost_fluxer.chat` (`chat.py`, the
  mirror delete the core's scope plan calls through `retire`). It carries the same keys.
- `subscription_paused` logs `place_id` where it logged `channel_id` (Task 12). The value is the same channel id.
- Scheduling a poll winner keeps the proposer cap: the core passes the publish through the session port, and a
  `cap_proposer` refusal is kept (the presser who is not the starter is sent `poll_starter_at_cap`).
- Archive replies are sent after the card lock is released. The no_such_card, already_archived and retry replies, and
  the stop path's kick, moved out of the lock (`card_commands._archive`). The success reply (`_archive_reply`, after
  `scopes.archive_server_locked` returns) was already sent after the lock at b7a0932.
- A mode change keeps the scope rows, and unsubscribe deletes them (`scope_cleanup.delete_scope_rows_locked`, called only
  by unsubscribe in `card_commands.py`).
- A play-now row and its message binding are stored in one transaction (`interactions._store_play_now`).
- The admin wake DM stays in the adapter (`WakeRequests.press` in `wake.py`: edit-or-new through the `fluxer_wake_dm`
  binding, `bindings.put_wake_dm`). The core sends no admin notice on a press: `press_wake` returns only Done or Refused.
- The DM backoff bypass is decided from the notice's reason key, against one definition, `domain/dm_backoff.BYPASS_NOTICES`.
- The `rsvp_reaction` table is `rsvp_presence` from core 0015 (the schema section says so).
- `play_now_expire_failed` (core `usecases/play_now.py`) logs `card_id` and `reason` only. The adapter's version it
  replaced also carried the HTTP `status` for an HTTP error. The core cannot see an HTTP status, so that field is
  dropped; the reason is the exception type.

## Statistics

Player statistics live in the core (`stats/`, `jobs/stats_jobs.py`, `usecases/stats.py`) and are chat-neutral. Each
rule names its place. The Fluxer config is in `lamppost_fluxer/config.py`; `README.md` documents the variables.

- Tick order (`Poller.tick`, `lamppost_fluxer/poller.py`): the server tick, then `StatsSweep.run`, then
  `WeeklyReportJob.run`, then the after-tick passes, then the session and poll jobs. The stats steps sit in the tick's `try` after the server tick,
  so a tick where the server tick raised skips them. Both `due` values shorten the poller's wait.
- Sample classification (`stats/samples.py` `classify`, the plan's table): no probe, no sample at all. A raised
  evaluation is `failed`. Manager `OFFLINE` or `SUSPENDED` is `off` (online 0, max NULL). Any other non-`RUNNING`
  manager state (`STARTING`, `STOPPING`, `UNKNOWN`) is `failed`. A `ProbeResult` with no manager or a `RUNNING`
  manager is `up` (the online and max counts). A `ProbeFailed`, or no probe run, is `failed`.
- The sample is written by `ServerTick._record_sample` in its own transaction, after the evaluation and before the
  card publishes, outside the card lock. The INSERT is guarded (`write_sample`, `WHERE EXISTS ... state = 'live'`), so a
  card archived since its evaluation gets no sample. A failed write logs `stat_sample_failed` (card id only) and the card
  still updates (AC4.2).
- Carry (`stats/timeline.py` `segments`): an `up` or `off` sample holds its value from its time until the earlier of
  `ts + STATS_CARRY_SECONDS` (default 180) and the next `up` or `off` sample. A `failed` sample holds nothing and neither
  ends nor extends the previous hold. `off` holds 0 with no capacity. Time no sample covers is a gap: it is not in
  `observed_s`. A bucket with nothing observed gets no row. A stopped server therefore counts as 0 players, not a gap.
- Bucket statistics (`timeline.bucket`): min, max, the time-weighted mean, the lower weighted median (the smallest value
  whose covered seconds reach at least half of `observed_s`), `observed_s`, and the capacity, which is the largest `max`
  among the held `up` segments of the bucket, or NULL.
- Sweep (`stats/sweep.py`): a bucket `[s, s + 900)` closes once `now >= s + 900 + 60` (`SWEEP_GRACE_SECONDS`). The
  watermark (`stat_sweep`) is the first unswept bucket start. With no watermark the sweep starts at the bucket of the
  oldest sample, and with no samples at all it sets the watermark to the current bucket and stops. After downtime the
  sweep walks every closed bucket from the watermark, in one transaction per run.
- Idempotence: each bucket is written with `INSERT OR IGNORE` on its primary key `(server_id, start_ts)`. The fold runs
  only when that insert actually added the row (`if inserted == 1`). So a second run, or a watermark moved back, makes no
  duplicate bucket and no second fold.
- Fold: only buckets with `observed_s >= 450` (`FOLD_MIN_OBSERVED`, half a bucket) fold into the grid. The bucket row
  is stored either way. A fold adds the bucket's mean to `stat_grid` for the local weekday and slot
  (`hour * 4 + minute // 15`) in the session zone, and increments `n`.
- DST: the fold reads the local wall time of the bucket's start. A repeated local hour folds both of its occurrences into
  the same weekday and slot, so `n` counts both. A skipped local hour has no UTC bucket that maps to it, so its slots get
  no fold that day. The weekly time (`stats/schedule.py`): a wall time in a gap moves forward in 15-minute steps, and a
  repeated wall time takes its first occurrence (fold=0).
- Retention and archive: the purge deletes samples older than `STATS_SAMPLE_RETENTION_SECONDS`, buckets older than 14
  days, and every sample and bucket of an archived server, in its one transaction (`_purge_tx`). Archiving a server
  (`usecases/scopes.py` `archive_tx`) drops that server's samples and buckets through `forget_server`. The grid is
  kept by both paths. Its only deletion is adoption.
- Adoption (`usecases/stats.py` `adopt_stats`): merges the archived server's grid sums and counts into the target, deletes
  the source grid, and inserts `stat_adoption`. It refuses a non-admin (`not_admin`), the same server twice
  (`same_server`), a source that is not archived (`source_not_archived`), a missing or archived target
  (`target_not_found`) and a source already adopted (`already_adopted`), with nothing changed. `!card stats adopt <new> <old>`
  calls it (`card_commands._stats`, tested in `tests/test_card_stats_command.py`).
- Weekly report (`jobs/stats_jobs.py` `WeeklyReportJob`): the week is the local Monday (`week_start`, ISO date) of the
  scheduled run. The run does nothing before the scheduled instant, then claims the week with one
  `INSERT OR IGNORE INTO stat_report`, and only the run whose insert added the row publishes. Publishing builds one
  report per live server with a probe, gives them to each sink (a sink's failure logs `weekly_report_sink_failed` and the
  others go on), sends the announcement to each chat only when a sink published at least one report, and then sets
  `done_at` (`weekly_report_published`, count only). Restarts and kicks after the claim find the row and post nothing.
  A failed claim (the transaction raises) logs `weekly_report_failed`, publishes nothing, and is retried on the next
  tick: `due` stays at or before now until a claim succeeds. A failure after a successful claim, including a crash,
  leaves the week claimed with `done_at` NULL, and nothing retries it, so that week is skipped; `due` moves to the next
  week. Once `due` is in the future a run returns before it touches the database, so the later ticks and kicks of the
  week write nothing.
- The Fluxer sink is `lamppost_fluxer/report_sink.py` (`FluxerReportSink`), passed in `__main__.py`. A week with no
  drawable report (no Pillow, or no surface shows the image) publishes nothing and is not announced. Its claim is still
  marked done, so the week is not redrawn later. The announcement is `FluxerChat.announce`, to
  `STATS_ANNOUNCE_CHANNEL_ID`. The heatmap itself is described under Heatmap output.
- `insufficient_data` (`stats/report.py` `build_report`) is true while the grid holds fewer than 7 * 96 folds in total
  (the sum of `n` over all cells). The heatmap draws the no-data state: every cell grey, and `text.HEATMAP_NO_DATA`
  centred over the grid.
- Logs carry only `card_id`, counts and reason keys (the exception type name). They are `stat_sample_failed`,
  `stats_swept` (only from a run that stores a bucket), `stats_sweep_failed`, `stats_purged`, `stats_adopted`, `weekly_report_published`,
  `weekly_report_failed`, `weekly_report_sink_failed` and `weekly_announce_failed`, plus the heatmap events under
  Heatmap output. None carries a title, host, channel
  name or player name.

## Heatmap output

The weekly heatmap is drawn by `lamppost_draw` (Pillow, the `draw` extra) and delivered by `lamppost_fluxer/report_sink.py`
(`FluxerReportSink`). The bot runs without Pillow: see the skip below. `fluxer_client.rest.edit_message` is the upload path.

- Weekly edit: for each report the PNG is rendered with the labels from `text.py`, then stored (`bindings.set_heatmap`,
  one latest PNG per card). Under the card's lock, each surface with a stored message gets one multipart edit: the home
  card, then each active copy. A paused copy and a copy with no stored message get none. The edit sends `file`,
  `attachments=[{"id": 0, "filename": "heatmap.png"}]` and `allowed_mentions={"parse": []}`, and no embeds, so the card's
  text stays as it was. The multipart guard (`_FILENAME`) runs before any request.
- Minute edits are JSON. `chat._edit` sends `embeds` and `allowed_mentions` and never `attachments`, so the image stays.
  Whether a JSON edit keeps attachments is settled by the live check `tools/live/heatmap_attach.py` (see
  `docs/fluxer-notes.md`), not by the docs.
- Repost: `chat._post` sends the card's stored PNG as a multipart POST (`fluxer_heatmap`, latest per card, kept across
  archive) through `chat._send_with_heatmap`. A card with no stored PNG is posted as JSON. A 404 on an edit reposts
  through `_post`, so the repost carries the image (AC5.7). A repost the channel refuses as an upload (the same
  `report_sink.refused_upload` rule) is posted once more as JSON, with no image and no fallback, and logged as
  `card_repost_without_image`. Only that refusal is retried: any other refusal raises as before, so a copy is paused
  only for a refusal of its own message.
- Refused upload: the fallback covers a refused weekly edit only. A 403 (any 403, since Fluxer gives the same answer for
  every missing permission), or a 400 or 413 whose code names an attachment or a file, refuses the edit. Then one
  fallback image message is posted in the surface's channel, with no mentions, and stored in `fluxer_heatmap_fallback`
  (`sub_id` 0 for the home card, else the copy's subscription id). The fallback is an upload too: in a channel without
  Attach Files it is refused as well, so no image shows there, and the surface is counted as refused (below). The
  previous week's fallback is deleted after the new one is stored; a 404 on that delete counts as done. A later week in
  which the upload succeeds on that surface deletes its fallback and clears the row.
- Board: a fallback posted in the board's channel arms the board check. The bot drops its own MESSAGE_CREATE events, so
  the sink calls its `arm_board` callback (`Poller.on_games_message`, wired in `__main__`), as the announcement does.
- Gone: a 404 on the weekly edit means the message was deleted. It gets no fallback. Its binding is cleared, so the next
  minute tick reposts the surface.
- Other errors: `heatmap_edit_failed` with `card_id`, `sub_id` and `code`. No fallback, and no retry until next week.
- Retire: a copy's retire deletes its fallback message and row, in `FluxerChat.retire` (`report_sink.retire_copy_fallback`)
  and in the unsubscribe (`card_commands._unsubscribe`, under the card lock, before the row goes). The card's message retire
  does the same for `sub_id` 0 (`retire_home_fallback`). A 404 counts as done. The archive also calls
  `report_sink.retire_card_fallbacks` once it has finished (`card_commands._archive`, under the card lock): the core
  skips a copy with no stored message, so its fallback is cleared there, and the copy's row is kept.
- Admin DM: one `notify.dm_admins` per weekly run when at least one surface got a fallback image or was refused one, with
  two counts (`text.HEATMAP_FALLBACK_ALERT`): `posted`, the surfaces that got a fallback image, and `failed`, the surfaces
  that could not show the image at all (the fallback was refused too). The text asks the admins to check Attach Files.
- Announcement: when any report showed the image, the weekly job calls `FluxerChat.announce`, which posts
  `text.WEEKLY_STATS_UPDATED` to `STATS_ANNOUNCE_CHANNEL_ID` (default `GAMES_CHANNEL_ID`) with no mentions. A post in the
  games channel arms the board check, so the board is reposted below it.
- Skip without Pillow: `publish_weekly` returns 0 and logs `heatmap_unavailable` once per sink, with no REST call and no
  announcement. The card tick still posts the cards.
- Boundary decision: `lamppost_fluxer` may import `lamppost_draw`'s public API (the four names above) and never a
  `_`-prefixed name in it. `fluxer_client` never imports PIL or `lamppost_draw`.
- Logs: `heatmap_published` (count), `heatmap_fallback` and `heatmap_fallback_failed` (ids and `code` or the exception
  type), `heatmap_edit_failed`, `heatmap_fallback_delete_failed` (status or the exception type) and `heatmap_alert_failed`.
  None carries a title, host or player name.

## Database

- `store/db.py` owns the single SQLite connection. All DB work goes through `await db.run(fn)`: one transaction per
  call, on a single-thread executor.
- Startup order: read-only integrity and version check; quarantine on corruption (never reset to an empty DB);
  refuse a newer schema without touching the file; otherwise take one backup per run and apply pending migrations.
  The backup is `<db>.pre-v<N>` (N = the first pending core version) when core has pending migrations. Otherwise it
  is `<db>.pre-<component>-v<N>`, named for the first pending registered set. The directory and file pre-checks
  (`_check_directory`, `_check_writable`) run before any lookup or `_inspect`, and the write probe in `_connect` stays
  authoritative.
- Migration tests: a test for version N pins the database with `open_at(path, monkeypatch, core=N)` from
  `tests/migration_util.py`, which also takes `extra={component: N}` for a registered set. It pins to the version
  whose schema its assertions describe, never the latest, so later migrations do not change it. A test that needs a
  database but no particular migration uses `open_test_db(path)` from `tests/dbutil.py`, which opens every
  registered migration set. `tests/test_schema.py` and `tests/test_schema_bindings.py` are the exception: they run at
  the latest schema and are exempt from pinning, because they are the latest-schema gates. A migration that adds a
  column or a table must update their allowlists on purpose.
- Primary codes READONLY, CANTOPEN, BUSY and PERM map to `DatabaseRefused("unavailable")` and leave the file alone.
  Only corruption codes quarantine. Quarantine moves files aside under new names and never overwrites.
- Card slots (migration 0007): `card_voice`, `card_text_channel` and `card_address` are each keyed by
  `(card_id, slot)`, slot 1-3, and each row has an optional `suffix` with a CHECK that mirrors `card_fields.suffix`.
  The 0007 rebuild moved each v6 voice and address row to slot 1 with no suffix. The field names are
  `card_fields.SLOT_FIELDS` (voice, voice2, voice3, text_channel, text_channel2, text_channel3, address, address2,
  address3), plus `SUFFIX_FIELDS` and `PUBLIC_FIELDS`. `text_channel` was `text_channel1`, which is refused with
  `text.FIELD_RENAMED` and never read as an alias. A suffix or public flag is written only on a slot with a value
  (`cards.set_suffix`, `set_address_public` report a miss); clearing a slot deletes its row, suffix and flag included,
  and never moves another slot. Each slot renders as its own embed field, labelled `render.slot_label`, in the order
  voice, text channel, address. A card embed stays within `render.EMBED_CHAR_LIMIT` (6000 units) and
  `EMBED_MAX_FIELDS`; at the worst case `render._fit_budget` shortens first_time, then description, then join.
- Card tables (migrations 0002, 0003; `card_seats` is from 0001): `cards` gains `slug`, `state` and the base fields;
  one slot table per optional field (`card_voice`, `card_text_channel` keyed by slot 1-3, `card_address` with
  `public`, `card_location`, `card_seats`, `card_manager`, `card_probe`) and `card_runtime` (probe
  alert state). Slot table names are fixed in `cards.SLOT_TABLES` and `cards.SLOT_KIND_TABLES`, never built from input.
  Hosts are never logged,
  and the outside text shows an address only when it is public (`render.outside_address`, the one helper for all
  three address slots).
- `card_subscription` (migration 0005, rebuilt by 0010) holds one row per card and channel and cascades with its card.
  Its key is a surrogate `id` (`INTEGER PRIMARY KEY AUTOINCREMENT`, so an id is never reused), and `UNIQUE (card_id,
  channel_id)` keeps one row per channel. `paused` is 0 or 1. `pause` and `resume` change a row only in the state they
  expect. The cap of twenty (`subscriptions.MAX_SUBSCRIPTIONS`) is app-level, not a CHECK.
- Fluxer message bindings (`lamppost_fluxer` migration 0001, `bindings.py`, `after-core: 11`): `fluxer_card_message`
  (card id, channel, message id, rendered hash), `fluxer_copy_message` (subscription id, message id, content hash) and
  `fluxer_board_message` (`id = 1`, channel, message id, content hash). Each message id is unique, and each row cascades
  with its card, subscription or board. The hash writes and the `*_if` clears are compare-and-set on the message they
  name, and a new post replaces whatever was stored. The archive's forgets (`forget_card_message`, `clear_copy_messages`)
  are unconditional and run under the card lock. This migration copied the core's message columns (`cards.channel_id`,
  `cards.message_id`, `card_runtime.rendered_hash`, `card_subscription.message_id` and `content_hash`, and `board`'s
  message columns); core 0012 then dropped them.
  Core tables hold no message id, hash or origin (core 15). Each `fluxer_*` table is read and written only by its adapter
  store: `bindings.py` (card, copy, board, session, poll, ballot, play-now and wake DM), `mirrors.py` (mirrors),
  `session_presence.py` (RSVP origins) and `reaction_health.py` (degraded channels).
- Heatmap tables (`lamppost_fluxer` migration 0005, untagged, so it runs after the last core version; the plan called it
  0004, but 0004 is the remaining-bindings copy): `fluxer_heatmap` keeps the latest PNG per card (`week_start`, and `png`
  between 8 bytes and 8 MiB; it cascades with its card). `fluxer_heatmap_fallback` holds one fallback message per card
  and surface (`sub_id` 0 is the home card, else the copy's subscription id). `sub_id` has no foreign key, so the store
  deletes those rows itself. `message_id` is unique. Tests: `tests/test_migration_fluxer_0005.py`.
- Session message binding (`lamppost_fluxer` migration 0002, `after-core: 12`, `fluxer_session_message`, keyed by session
  id): core 13 drops `sessions.message_id` after this copy (`-- needs-extra-sets`, `-- foreign-keys: off`, 12-step
  rebuild). A session is stored first and shown second: a stored session with no binding is never shown, and a failed
  show removes its row. Until the show binds it, the session has no jump link, its edit is skipped, and reconcile skips
  it (`reactors_no_message`), so the next-session line shows the time and count only. Each migration script commits on
  its own: a refused core 0013 leaves fluxer at 2 and core at 12, and a retry after the fix runs only 0013.
- Poll message and ballot DM bindings (`lamppost_fluxer` migration 0003, `after-core: 13`): `fluxer_poll_message` (poll id,
  message id) and `fluxer_ballot_message` (poll id, user id, DM channel, DM message; keyed by the ballot, so it cascades
  with `poll_ballots`). The migration copies the core's `polls.message_id` and the ballot DM columns: every ballot with both
  DM columns set is copied, keyed by its own ballot, so a DM message id that several ballots share keeps one row per
  ballot. Core 0014 (`-- needs-extra-sets`, `-- foreign-keys: off`, 12-step rebuild of `polls` and `poll_ballots`) drops those columns and keeps every other index, CHECK and the one open
  poll per scope index. Poll and ballot ids are kept: neither table is AUTOINCREMENT, as before, so a deleted newest poll's
  id can be reused exactly as it could before. The fluxer test pins at `core=13, extra={"fluxer": 3}` because the copy
  reads the columns that core 0014 drops; the core test pins at `core=14`. Only `bindings.py` reads these tables
  (`poll_message`, `set_poll_message`, `poll_for_message`, `is_bound_poll`, `ballot_message`, `ballot_messages`,
  `set_ballot_message`, `clear_poll_message_if`, `clear_unbound_open_polls`). Core polls hold no poll message or DM id.
- Remaining binding tables (`lamppost_fluxer` migration 0004, `after-core: 14`; core 0015, `-- needs-extra-sets`, `-- foreign-keys: off`, 12-step rebuilds of `play_now` and `rsvp_reaction`): `fluxer_play_now_message` (play-now id, message id), `fluxer_mirror_message` (the core `mirror_message` columns and CHECKs, `content_hash` included), `fluxer_rsvp_origin` (session, user, choice and the message the reaction was seen on; its foreign key names `rsvp_presence` and cascades with the presence row), `fluxer_wake_dm` (the admin DMs about a wake request) and `fluxer_reaction_degraded`. Core 0015 drops `mirror_message`, `wake_request_dm`, `reaction_degraded`, `play_now.message_id` and `rsvp_reaction.via_message_id`, and renames `rsvp_reaction` to `rsvp_presence` (the rename rewrites the origin's foreign key; `rsvp_presence_seq` has the old index's definition). Both rebuilt tables keep their ids: neither is AUTOINCREMENT, as before, so a purged play-now id can be reused. That is safe, because the purge cascades its binding and its mirrors. A play-now post is stored and bound in one transaction (`interactions._store_play_now`), so no committed post lacks its message and no startup cleanup is needed for it. The fluxer test pins at `core=14, extra={"fluxer": 4}` and the core test at `core=15, extra={"fluxer": 4}`. `tests/test_schema_bindings.py` runs at the latest schema: every seeded id is in its `fluxer_*` table and nowhere else.
- Reaction tables (migration 0006): `requests` is rebuilt with statuses `open`, `ready`, `expired` and `cleared`, and a
  partial unique index `requests_open_once` keeps one open row per card and requester. New tables: `wake_request_dm`
  (the admin DMs about a request), `card_follow_role` (`role_id` unique: a role follows one card), `card_play_now_channel`,
  `play_now`, `interactions` (one row, the global switch), `card_interactions_off` and `reaction_degraded`.
- Session tables (migration 0008): `sessions` is rebuilt, since migration 0001 created it with `group_role_id` and no state
  columns. Its `state` is `upcoming`, `ended` or `cancelled`, and `closed_at` is set exactly when it is not upcoming.
  It also has `recurrence`, `series_id`, `next_posted` and `moved`. `rsvp_reaction` (renamed `rsvp_presence` in core 0015) holds the presence rows (`implicit = 1`
  for the proposer's going and a scheduled poll's voters' maybes), and `rsvps` is rebuilt as the computed state (`waitlist_pos` for a waiting user).
  Both `rsvps` and `rsvp_presence` cascade with their session.
- Schema: every table is `STRICT`. Ids are `TEXT` with CHECKs that they are digits only and at most 25 long; names are
  not stored, except a verified voice or text channel's display name (`card_voice.channel_name`,
  `card_text_channel.channel_name`). The snowflake bound is 25 in code and schema; Fluxer documents at most 19, so do
  not tighten without a new migration.
- Poll tables (migration 0009, schema 9): `polls` (`kind` is `approval` or `runoff`, `state` is `open` or `closed`,
  `outcome` is `winner`, `none` or `removed`; `parent_poll_id` links a runoff; `session_id` is `ON DELETE SET NULL`),
  `poll_options` (positions and `starts_at` unique per poll; `origin` is `offered` or `typed`), `poll_ballots` (one per
  recipient, with `answered`, `reminded` and the DM ids), and `poll_votes` (one row per pick, with `rank` for a runoff).
  The indexes are `polls_open_once` (one open poll per scope), `polls_message`, `polls_state_closes`, `polls_parent`,
  `poll_votes_rank`, `poll_votes_option` and `poll_ballots_user`. Every table is `STRICT`, and the ids are checked as
  digits, as elsewhere.
- Subscription modes (migration 0010, schema 10): `card_subscription` gains `mode` (`redirect`, `local` or `both`,
  default `redirect`, so every existing row is `redirect`) and `local_channel_id`, and is rebuilt with the AUTOINCREMENT
  id above. `subscription_follow_role` (`sub_id` primary key, `role_id` unique) holds one follow role per subscription,
  cascading with it. `sessions`, `polls` and `play_now` gain `scope_sub_id` (NULL is the home scope) with
  `ON DELETE RESTRICT`, so a subscription that owns scoped rows cannot be deleted by SQL. `poll_ballots.via_sub_id` and
  `rsvp_presence.via_sub_id` are plain integers with no foreign key, because an id is never reused.
  `rsvp_reaction.via_message_id` (migration 0010) was the origin mirror's message id, or NULL
  for home. Core 0015 dropped it; the origin message is `fluxer_rsvp_origin`. `mirror_message` (now `fluxer_mirror_message`) holds one row per home session, poll or play-now post re-posted in a `both` subscription
  (exactly one object id per row, cascading with the subscription and the object).
- Migrations: `src/lamppost/store/migrations/NNNN_name.sql`, numbered and contiguous from `0001`. Never edit a migration
  after release; add a new file instead. Do not put `BEGIN`, `COMMIT` or `PRAGMA user_version` in a file: the runner adds them.
- An adapter migration that must run before a core migration starts with `-- after-core: N`.
- Migration headers (comment lines before the first statement). `-- after-core: N` (N at least 11) on an extra set's
  migration runs it right after core N, before core N+1; untagged extra migrations run after the last core version.
  A tagged migration still pending once core is past N is refused (`db_migration_order`) and the file is untouched.
  `-- foreign-keys: off` runs the migration with foreign keys off, in one transaction that commits only when
  `foreign_key_check` is empty (`db_migration_fk_violation` otherwise). Use it for a 12-step table rebuild of a table
  that other tables reference.
  `-- needs-extra-sets` marks a core migration that copies data out for an adapter's set (core 12 drops the message
  ids that `lamppost_fluxer` 0001 copies). On a file with data (core already past 0) that is pending, the runner
  refuses it (`db_migration_order` with that core version, `unavailable`) before any backup or write, unless the
  open passes its extra sets. A fresh file is not refused.
- `Database.open(path, extra_sets)` takes `extra_sets` as a required argument. Every caller states its sets:
  `lamppost.app.open_database` passes `MIGRATION_SETS`, and a caller that has none passes `()` on purpose.
  The header check reads only the header block, so a later comment line does not count.
- `secure_delete = ON` is set, so purged rows do not survive in free pages. `.pre-v<N>` backups are not covered by that
  and keep rows purged before they were taken.
- Core 0016 (stats, `store/migrations/0016_stats.sql`) adds `stat_sample` (one row per evaluation: state `up`, `off` or
  `failed`), `stat_bucket` (one row per 15-minute bucket, primary key `(server_id, start_ts)`), `stat_sweep` (the single
  watermark row), `stat_grid` (weekday by quarter-hour sums and counts), `stat_report` (one row per week, claimed then
  done) and `stat_adoption`. `stat_sample` and `stat_bucket` reference `cards` with `ON DELETE CASCADE`. `stat_grid`
  has no foreign key and is never deleted except by adoption (`usecases/stats.py`), so it outlives its server.

## Retention purge (`lamppost/jobs/purge.py`)

The purge is core code. `jobs/purge.py` holds `purge` (the scrub, then the delete), `_purge_tx`, `run_purge`, `purge_loop`
and `write_status`. The due rule is `domain/sessions.py` `PURGE_DUE_SQL`: `closed_before` reads it, and the delete
re-checks it. The scrub is the core `Scrubber` port (`ports.py`), which the adapter implements through `session_post.py`
(`scrub`, and `_scrub_mirrors` for each stored mirror of the session). `lamppost_fluxer/__main__.py` passes `session_post`
to the `run` purge and nothing to the `purge` subcommand.

- A session is due when it has been ended or cancelled (`closed_at`) for more than `SESSION_RETENTION_SECONDS` (default
  7 days), except a weekly occurrence whose successor isn't posted yet (`PURGE_DUE_SQL`). In `run`, each due session's
  message is first edited to its closed form without the location (the scrub, `session_post.py`). Then the rows are
  deleted, even if the edit failed; core `purge.py` logs `session_scrub_failed` with the session id. The `purge`
  subcommand has no network, so it leaves due sessions in place and reports `sessions_deferred` (status file schema 2).
  Upcoming sessions are never purged. RSVP rows go with their session by `ON DELETE CASCADE`.
- A request expires when `created_at` is more than 30 days ago, whatever its status (`jobs/purge.py`, `REQUEST_RETENTION`).
- A play-now post expires when `created_at` is more than 30 days ago, in either state (`jobs/purge.py`).
- A closed poll is deleted when it was closed more than `SESSION_RETENTION_SECONDS` ago, in the same transaction as the
  sessions (`_purge_tx`). Its options, ballots and votes go by cascade, with no REST call, so the `purge` subcommand
  deletes them too. The count is `deleted.polls` in the status file.
- Stats rows go in the same purge transaction (`_purge_tx`): samples older than `STATS_SAMPLE_RETENTION_SECONDS` (default
  48 hours), buckets whose start is more than 14 days old, and every sample and bucket of an archived server whatever
  its age. The grid is never purged. `stats_purged` logs the stat row count on each run. The `purge` subcommand deletes
  stat rows too, since they need no REST call. The status file is unchanged: it has no stats keys and `deleted` keeps
  its five counts.
- Cutoffs are strict: a row exactly at a cutoff is kept. The due sessions are read first, in their own transaction
  (`closed_before`). Each due session is then scrubbed, outside any transaction. Every delete runs in one transaction that
  re-checks the due rule, and a WAL checkpoint follows.
- `run` purges at startup and then every `PURGE_INTERVAL_SECONDS`: `lamppost_fluxer/__main__.py` starts the core
  `purge_loop`. A failed purge logs `purge_failed` (core `run_purge`), is recorded in the status file, and the bot keeps
  running.
- The status file (`PURGE_STATUS_PATH`, default `DATA_DIR/purge-status.json`) is written by core `write_status`
  atomically, mode 0644, and holds only timestamps and counts. A checkpoint failure after the commit is reported as
  `ok: false` with zero counts, though the rows may already be gone.
- `purge` subcommand exit codes (`lamppost_fluxer/__main__.py`): 0 success, 1 purge failed, 2 config error, 3 database
  refused.

## Web applet rules

- Read-only: `store.open_read_only` opens `file:<path>?mode=ro` and sets `PRAGMA query_only = ON`. Each request opens and closes its own connection (`app.make_app`, `read`). The applet never creates the database file, and a missing database is refused before any connection (`__main__.main`). The web process must run as the bot's OS user, or as a user with write access to `DATA_DIR`, because a read-only open of a WAL database can create `-wal` and `-shm` side files. That is a deployment rule, documented in README, and the code does not work around it.
- Schema check: `store.check_schema` compares the core version (`schema_versions`, or `PRAGMA user_version` when that table is absent) with `LATEST_VERSION`, and any difference raises `SchemaMismatch`. `__main__.main` exits 3 with `web_schema_mismatch`. A missing file exits 3 with `web_database_missing`, and a SQLite error exits 3 with `web_database_unavailable`. Exit 2 is for configuration and command-line errors only, and writes stderr with no log event. Exit 1 is `web_bind_failed`, for an `OSError` from `run_app`, and logs no address.
- Schema per request: `app.read` runs `check_schema` on every connection, so a migration made after start is refused. A mismatch is a 503 `{"error": "schema_mismatch"}` with `web_schema_mismatch` (`code` is the version found).
- CSP: `app._security_headers` is registered with `on_response_prepare`, so every response (API, index and static) gets `CSP` (`default-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'; object-src 'none'`), `X-Content-Type-Options: nosniff` and `Referrer-Policy: no-referrer`. Test: `test_every_response_carries_the_csp_and_the_two_extra_headers`.
- No inline script or style: `index.html` has no inline `<script>` or `<style>` and no `style=` attribute. It loads only `/static/app.css` and `/static/app.mjs` (`test_index_has_no_inline_script_or_style_and_links_only_its_own_assets`).
- Client DOM: the page's sources (not `vendor/`) never use `innerHTML`, `outerHTML`, `insertAdjacentHTML`, `document.write`, `eval(`, `new Function`, `setAttribute('style'` or a `style=` attribute in markup (`DOM_ESCAPES`). A style is set through the CSSOM, for example `handle.style.left = ...`, which the CSP allows.
- ECharts: the charts use `renderer: 'canvas'` and `tooltip.renderMode: 'richText'` (`timeseries.mjs` and `heatmap.mjs`, checked by `test_echarts_uses_the_canvas_renderer_and_rich_text_tooltips`), so no HTML tooltip writes inline styles. The heatmap is a `custom` series drawn per cell.
- Vendored file: `static/vendor/echarts.esm.min.mjs` (Apache ECharts 6.1.0, with `ECHARTS-NOTICE.txt`) is pinned by SHA-256 in `VENDORED` (`tests/test_repo_hygiene.py`). The tree scans for digit runs, network names and bidi characters skip pinned vendored files, and `tools/history_scan.py` checks their hunks for the denylist only, while their path headers are checked in full. The denylist still applies everywhere. Updating the file means a new pin in the same change, and a new vendored file needs its own `VENDORED` entry.
- Node tests: `tests/js/*.test.mjs` import the static modules by path and run through `node --test tests/js/` from `tests/test_web_client.py`, with the project as the working directory when `node` is on `PATH`, and are skipped otherwise. CI runs only its three checks (`test_ci_runs_the_three_checks`), so the Node tests run locally.
- Template parser: `static/template.mjs` mirrors `lamppost/stats/template.py`: the same grammar, rule names and canonical form. A range may start at `00:00` (midnight adds no boundary), a run that reaches the end of the day is written `24:00`, and a plain `00:00` is refused. Both sides accept only ASCII digits `0-9` and strip only ASCII whitespace around an entry, and the core's canonical form is checked against the browser's for every fixture case.
- Errors: `app._map_errors` covers every route. A `sqlite3.Error` is a 503 `database_unavailable` with `web_database_error`, any other exception a 500 `request_failed` with `web_request_failed`. Each logs `reason` as the exception's type name only: no message, no traceback. The CSP and the two headers apply to these responses (`test_a_database_error_is_a_503_...`, `test_an_unexpected_error_is_a_500_...`).
- Logs: `app._log_request` logs `web_request` with `status` and `duration_ms` only. The aiohttp access log is off (`access_log=None` in `__main__`). Paths and queries are never logged (`test_the_request_paths_and_queries_are_never_logged`).
- aiohttp's own loggers: `logs.ProtocolRecordFilter`, installed on the handler by `logs.configure_logging`, rewrites every record from `aiohttp` and `aiohttp.*` to `web_protocol_error`. It keeps the level and sets `reason` to the exception type name, and drops the message, its arguments, the traceback and the stack. So a malformed request's peer address and bytes never reach the log (`tests/test_web_protocol_logs.py`).
- Known gap: aiohttp answers a malformed HTTP request at the protocol level, before `on_response_prepare`, so that 400 is `text/plain` and has neither the CSP nor the two extra headers. It carries no applet data, and the risk is low.
- Parameters: `app._check_names` returns 400 for a name outside the route's allowlist, `_single` for a repeated name, and `_number` for any value that is not 1 to 12 ASCII digits. `buckets` returns 400 when `from >= to`, and clamps `from` up to `to - 14 days`. An unknown server is 404 (`_UnknownServer`).
- Responses carry only ids, titles, kinds, buckets and grid cells. No host, address, port or player name is in a response, and no log line carries one.

## Live tools (`tools/live/`)

- Hand-run only. CI never runs them, and they need a local `.env`.
- The scripts that use `live()` may only use the private guild. `check_safety` refuses unless the channel is in the guild and the user is a member.
  It also refuses if the guild reports more than two members (no refusal when the count is not reported).
- Never print the token or raw ids. `Redactor` replaces the token with `[REDACTED]`, labels known ids and replaces any
  other 15+ digit run with `<id>`. Extra secrets (a Panel URL, a probe host) are replaced too, whatever the case of the match, and `label_text` gives any
  other value a stable label. `out()` is the only print path. Error output is the exception type and redacted message.
- Exit codes: 0 pass; 1 any FAIL or error; 2 refusal; 130 Ctrl+C.
- Scripts wait with `wait_for_enter()` (a daemon-thread read), never `input()`, so Ctrl+C still exits 130.
  Run them in a real terminal, not a non-interactive prompt.
- Scripts: `reactions.py`, `edit.py`, `reaction_remove.py`, `roles.py`, `dm.py`. Removal is exercised only in a guild channel;
  DM removal is untested (see `docs/fluxer-notes.md`).
- Reaction scripts, run by hand against the private guild: `seed_reactions.py` (the wake, bell and raised-hand seeds,
  their echo and the stored names; it does not cover the calendar), `role_ping.py` (a test role's `mention_roles`, the role's mentionable flag and the above-the-bot 403,
  which needs `LIVE_HIGH_ROLE_ID`; it never deletes a role), `board_last.py` (`last_message_id` and `messages?limit=1` after
  deletes; it deletes only its own test messages) and `reaction_bulk.py` (reactor paging, bulk removal and a rate probe).
- `heatmap_attach.py`, run by hand against the private guild: a multipart edit attaches the heatmap, a JSON edit keeps
  it, and a multipart post attaches an image (see Heatmap output). It deletes its own test messages and never changes
  channel permissions, so the refused-upload fallback is covered only by `tests/test_report_sink.py`.
- Card and Panel scripts, run by hand. Each prints only redacted labels:
  - `ptero_live.py` (needs `PTERODACTYL_URL`, `PTERODACTYL_API_KEY` and `LIVE_PTERO_SERVERS`): for each server, the bot
    user's permissions, the power state and the filtered schedules. A schedule name is printed as its length only.
    It flags any permission other than `schedule.read` or `websocket.connect`. It does not connect to Fluxer.
  - `probes_live.py` (needs `LIVE_PROBES`, a comma-separated list of `kind:host:port`): each target's counts, or its
    failure reason. Hosts and ports are never printed, and a map name is printed as its length only (`map_len=N`),
    since map names are operator-chosen. Version and game mode are printed as given. It does not connect to Fluxer.
  - `markup_live.py` (needs `LIVE_VOICE_CHANNEL_ID` and `LIVE_OTHER_GUILD_ID`, a community the bot is not in): posts
    test messages to `LIVE_CHANNEL_ID` for the timestamp, channel-link, masked-link, jump-link, board-sample, mention,
    edit-burst and escaping checks (the jump check posts a target and a masked link to it; the board sample posts six
    placeholder cards with fake statuses, and the operator judges it on desktop and web), reads the voice channel type, the posting text channel's type and the other community's status, then
    deletes its messages. The channel-link check builds its bare link, masked link and `<#...>` mention for `LIVE_VOICE_CHANNEL_ID`, the channel the card's
    Voice field links to, because a link to the posting channel does nothing when clicked. The instance URL's forms
    (the URL as given and as normalised, each host in its decoded and punycode spellings, with host:port and
    [host]:port, from `endpoint_secrets`) are redacted from every printed line, the operator's typed NOTE included,
    whatever the case of the match. The operator judges the rendering on the web and mobile clients.
- The `LIVE_*` variables are listed in `.env.example`, with `LIVE_PTERO_SERVERS` (comma-separated 8-hex server ids),
  `LIVE_PROBES`, `LIVE_VOICE_CHANNEL_ID` and `LIVE_OTHER_GUILD_ID` commented out.

### Web applet (`web_smoke.py`)

- `tools/live/web_smoke.py` is the hand-run browser check of the web applet under its strict CSP (README, Web applet). It
  is the exception to this section: it reads no `.env`, does not use `_live.live()`, and needs no Fluxer setup. It seeds
  a temporary data directory with synthetic servers, runs `python -m lamppost_web` on `127.0.0.1`, and drives headless
  Chromium. It needs the `smoke` extra and `playwright install chromium`.
- It exits 0 when every check passes, 1 on a failed check or a run error, and 2 when Playwright or Chromium is missing.
  Its output carries no host beyond `127.0.0.1` and no id beyond the seeded synthetic ones. CI never runs it.
