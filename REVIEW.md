<!-- SPDX-FileCopyrightText: 2026 K. Chen -->
<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->

# Review guide

Each security- and privacy-sensitive spot is listed as a reference: the path, the line, the text expected on that line, and why it matters. `tests/test_review_refs.py` checks every reference against the code, so a reference that no longer points at its anchor fails the test. Moving code means updating this file in the same change.

Paths are relative to this directory.

## Token handling

- `src/lamppost_fluxer/config.py:28` `_TOKEN = re.compile(` — the token must be printable ASCII with no spaces, because it is placed in an `Authorization` header.
- `src/lamppost/config_parse.py:21` `Message names the variable, never its value.` — configuration errors name the variable, so a bad token is reported without being echoed. This is the docstring's intent; the enforcement is in the raise lines below.
- `src/lamppost_fluxer/config.py:160` `raise ConfigError("FLUXER_TOKEN must be printable ASCII without spaces")` — the bad-token message states the rule and names the variable, and it never includes the token.
- `src/lamppost_fluxer/config.py:42` `raise ConfigError(message) from None` — a URL that fails to parse raises the generic message, and the parser's own text (which may echo the value) is dropped.
- `src/lamppost_fluxer/config.py:101` `token: str = field(repr=False)` — the token is left out of `repr(Config)`, so a logged or printed config does not show it.
- `src/fluxer_client/rest.py:102` `self._headers = {"Authorization": f"Bot {token}"}` — the only place REST sends the token. It goes in a header, never in a URL or a log line.
- `src/fluxer_client/gateway.py:135` `"token": self.token, "session_id"` — the resume frame (op 6) carries the token.
- `src/fluxer_client/gateway.py:173` `"token": self.token,` — the identify frame (op 2) carries the token.
- `src/lamppost_fluxer/__main__.py:287` `print(f"Configuration error: {exc}"` — one of the two panel prints (the other is the usage line below). It writes to stderr a configuration message, which names variables and never values.
- `src/lamppost_fluxer/__main__.py:282` `print(USAGE, file=sys.stderr)` — the second panel print, for a bad command line. It writes the fixed `USAGE` text to stderr, which names no values.
- `src/lamppost_fluxer/__main__.py:289` `setup_logging(config.log_level, [s for s in (config.token, config.pterodactyl_api_key) if s])` — the token and the Pterodactyl key are handed to the redaction filter before anything can log.
- `src/lamppost_fluxer/__main__.py:306` `last resort: log (redacted) and exit 1` — the last-resort catch-all logs through the redacting handler and returns 1. No raw traceback reaches stderr.

## Logging

- `src/lamppost/logs.py:21` `_ID_KEYS: set[str] = {` — the only keys whose values may be logged as ids: the core's opaque ids, plus the ones an adapter registers (`register_id_keys`). `clean_fields` keeps one only if it is a decimal id.
- `src/lamppost/logs.py:16` `OTHER_KEYS = frozenset(` — the other keys that may be logged. Numbers and bools pass. Strings must match `_SAFE_TOKEN`.
- `src/lamppost/logs.py:24` `_SAFE_TOKEN = re.compile(` — string values for other keys must look like identifiers, so free text such as names or message content cannot be logged through them.
- `src/lamppost/logs.py:45` `def clean_fields(` — the allowlist. Any key not listed in `_ID_KEYS` or `OTHER_KEYS` is dropped.
- `src/lamppost/logs.py:82` `_ESCAPE_ROUNDS = 3` — the token is redacted when it is repr'd or json-escaped up to three nested levels. Deeper nesting is not covered.
- `src/lamppost/logs.py:95` `def token_variants(` — builds the raw and escaped forms of the token that the filter replaces.
- `src/lamppost/logs.py:114` `class TokenRedactionFilter` — the handler-level backstop. It replaces the token in the message, the args and the traceback before formatting.
- `src/lamppost/logs.py:134` `a malformed call must not raise` — a malformed log call is caught inside the filter, so it cannot raise into the code that logged it.
- `src/lamppost/logs.py:158` `handler.addFilter(redaction)` — the filter is installed on the one JSON handler that `setup_logging` creates.
- `src/lamppost/logs.py:166` `logging.captureWarnings(True)` — Python warnings go through logging, so they are JSON lines and are redacted too.
- `src/fluxer_client/events.py:26` `session_id: str = field(repr=False)` — the gateway session id from `Ready`, which with the token enables a session resume, is kept out of reprs.
- `src/fluxer_client/events.py:42` `content: str = field(repr=False)` — message text is kept out of reprs and therefore out of debug output.
- `src/fluxer_client/events.py:263` `log.warning("malformed %s payload: field %s", t, exc.field_name)` — a malformed payload is logged with the field name only.
- `src/fluxer_client/events.py:267` `field "?"` — the catch-all logs a placeholder, not the exception text, which may carry the value.
- `src/fluxer_client/gateway.py:76` `log.warning("gateway connection failed: %r", exc)` — a plain-text `fluxer_client` record. Its repr can include the instance host in stdout logs. That is acceptable because logs are not tracked, but reviewers should know it is there. Token redaction still applies.
- `src/lamppost_fluxer/chat.py:762` `log_event(log, "subscription_failed", level=logging.WARNING, card_id=card_id, channel_id=channel_id,` — a failed copy is logged with its card id, channel id and exception type only. No title, slug, channel name or message text is logged.

## Admin authorization

- `src/lamppost_fluxer/admin.py:31` `def authorize(` — the single authorization check. Four conditions follow.
- `src/lamppost/usecases/admin.py:15` `if not direct:` — admin commands work in DMs only. A command in a guild channel is refused.
- `src/lamppost/usecases/admin.py:17` `if is_bot:` — bot authors are refused.
- `src/lamppost_fluxer/admin.py:34` `is_snowflake(event.author_id)` — the author id must be a valid snowflake before it is compared.
- `src/lamppost/domain/policy.py:29` `return actor in self.actors` — exact membership in the configured admin list.
- `src/lamppost_fluxer/admin.py:65` `if not authorize(event, config):` — every admin subcommand passes through this check in `handle`.
- `src/lamppost_fluxer/admin.py:66` `log_event(log, "admin_denied"` — a refusal is logged with the user and channel ids only.
- `src/lamppost_fluxer/bot.py:65` `if msg.author_id == self.user_id:` — the bot skips its own messages, so its replies cannot loop. Every other message goes to `DmRouter.route`. Guild messages, bot or non-snowflake authors and admin heads still reach `admin.handle`, where `authorize` refuses a command from a bot or a guild channel.
- `src/lamppost_fluxer/poll_commands.py:145` `return event.author_id == poll.starter_id or admin.authorize(event, self._config)` — a poll change (sort, shown, extend, close) needs the poll's starter or an admin. A `!poll vote` is a ballot reply and needs neither.
- `src/lamppost/usecases/polls.py:501` `if actor.id != poll.starter_id and not _is_admin(deps, actor):` — the 📅 and 🔁 permission on a poll message: only the poll's starter or an admin acts. The check runs on the poll as first read, before the poll's lock is taken; the action then runs under that lock (line 504). The adapter has already removed the presser's reaction.
- `src/lamppost/usecases/polls.py:267` `def _is_admin(deps: Deps, actor: ActorRef) -> bool:` — the admin half of that check: `deps.admins.is_admin`, the same `Admins` set, with no DM or snowflake rule.
- `src/lamppost/usecases/sessions.py:181` `return actor.id == session.proposer_id or deps.admins.is_admin(actor)` — the core's session permission check. It accepts any configured admin id and skips `admin.authorize`'s DM-only, non-bot and snowflake rules, so it is looser than `authorize`. It relies on the adapter's session commands calling `admin.authorize` first.

## Role assignment

`src/lamppost_fluxer/follow_roles.py` is the only code in `lamppost_fluxer` that calls the role methods (`add_member_role`, `remove_member_role`, `create_role`, `set_role_mentionable`). A role change is a privilege change, so every check lives in that one module, and `tests/test_role_callers.py` fails if another module makes one of these calls. Fluxer answers a hierarchy refusal and a missing permission with the same 403, so the checks run before the call, never as a reaction to the 403.

- `src/fluxer_client/rest.py:66` `def _check_reason(` — the audit reason is fixed, printable ASCII, and at most 128 characters. Caller text must never reach it.
- `src/fluxer_client/rest.py:71` `audit reason must be 1-128 printable ASCII characters` — the refusal happens before any request is sent.
- `src/fluxer_client/rest.py:272` `def _role_path(` — builds the role URL from ids that have passed the snowflake check.
- `src/fluxer_client/rest.py:273` `/members/{require_snowflake(user_id)}"` — the user id is validated as a snowflake in the path.
- `src/fluxer_client/rest.py:276` `async def add_member_role(` — a PUT that grants a role. This is a privilege change, so the role allowlist and the role hierarchy must be checked before the call. Fluxer answers both a hierarchy refusal and a missing permission with the same 403 code.
- `src/fluxer_client/rest.py:280` `async def remove_member_role(` — a DELETE that removes a role. The same checks apply.
- `tools/live/roles.py:32` `await rest.add_member_role(guild, user, role, reason=REASON)` — the live tool's call, which runs only in the private guild.
- `src/lamppost_fluxer/follow_roles.py:115` `stored.role_id not in allow` — `toggle_follow` re-reads the stored role of the card or the subscription and the allowlist at press time. A role not in the allowlist is refused before any REST call.
- `src/lamppost_fluxer/follow_roles.py:132` `not manageable(` — the hierarchy check in `toggle_follow`, against freshly fetched roles and the bot's own member record, runs before the add or remove.
- `src/lamppost_fluxer/follow_roles.py:275` `if not zero_permissions(role):` — the adopt branch of `ensure_follow_role` refuses any role with permissions other than 0, so the bot never writes to a role that grants something.
- `src/lamppost_fluxer/follow_roles.py:283` `await deps.rest.set_role_mentionable(` — an adopted role is made mentionable only after every check passes, and nothing is stored if the call fails.
- `src/lamppost_fluxer/follow_roles.py:295` `deps.rest.create_role(` — the only role creation in the bot. The REST client fixes its permissions at 0.
- `src/lamppost_fluxer/follow_roles.py:305` `await deps.rest.set_role_mentionable(` — a created role is made mentionable and checked before its id is stored.
- `src/fluxer_client/rest.py:324` `"permissions": "0"` — every role the client creates has no permissions, and there is no parameter that changes it.
- `tests/test_role_callers.py:33` `assert files == {"follow_roles.py"}` — the structural test that fails when any module other than `follow_roles.py` uses a role method.

## Role creation

- `src/lamppost_fluxer/follow_roles.py:295` `created = await deps.rest.create_role(` — the only role creation in the bot. The role is created with the name, and its permissions are fixed at 0 by the REST client.
- `src/fluxer_client/rest.py:324` `"permissions": "0"` — every role the client creates has no permissions, and there is no parameter that changes it.
- `src/lamppost_fluxer/follow_roles.py:275` `if not zero_permissions(role):` — the adopt branch refuses any existing role with permissions other than 0 before it writes to it.
- `src/lamppost_fluxer/follow_roles.py:277` `if not manageable(role, roles, bot_roles, guild_id):` — the adopt branch's hierarchy check, against freshly fetched roles, runs before the PATCH.
- `src/lamppost_fluxer/follow_roles.py:320` `if role_id == guild_id:` — a manual set refuses the community's `@everyone` role, whose id is the guild id.
- `src/lamppost_fluxer/follow_roles.py:236` `async with deps.locks.get(card.id):` — the publish and the manual set take the card's own role lock, not the card lock. A second role step on the card waits and then reuses the role the first one stored, so it never creates a second role.

## Reaction removal

- `src/fluxer_client/rest.py:261` `def _reaction_path(` — builds the path from snowflake-checked ids and an encoded emoji.
- `src/fluxer_client/rest.py:268` `async def remove_reaction(` — a DELETE of one user's reaction. Fluxer requires Manage Messages for it. Removal has been exercised only in a guild channel. The DM case is not covered (see the client brief section).
- `tools/live/reaction_remove.py:80` `await rest.remove_reaction(channel, message_id, emoji, user)` — the only live exercise of removal.
- `tools/live/_live.py:224` `LIVE_CHANNEL_ID is not in LIVE_GUILD_ID` — the safety check that makes that live removal guild-only.

## Reactions and presses

- `src/lamppost_fluxer/presses.py:199` `if event.guild_id is None or event.user_id == self._identity.user_id or event.user_is_bot:` — DM reactions, the bot's own reactions and another bot's reactions never reach the press adapter.
- `src/lamppost_fluxer/presses.py:217` `in POLL_ACTION_EMOJI:` — 📅 and 🔁 on a poll message go to the poll flow before the kill switch and the rate limits, and only an add counts; a removal reaches nothing, because the poll flow removes the presser's reaction.
- `src/lamppost/usecases/polls.py:501` `if actor.id != poll.starter_id and not _is_admin(deps, actor):` — a 📅 or 🔁 on a poll message acts only for the poll's starter or a listed admin; anyone else's is removed and does nothing.
- `src/lamppost/usecases/polls.py:520` `runoff = await deps.db.run(lambda c: polls.child_of(c, poll_id))` — 📅 on a poll refuses when a runoff was started from it, checked under the poll's lock, so 📅 and 🔁 on one poll cannot both act.
- `src/lamppost/usecases/polls.py:559` `if view.poll.session_id is not None:` — 🔁 refuses when the winner is already scheduled, checked under the same lock as the 📅 path's check above it.
- `src/lamppost_fluxer/presses.py:234` `if found is None or not found.switched_on:` — the kill switch, the global one and the card's own, is read before any rate limit, so a switched-off surface absorbs nothing and counts nothing.
- `src/lamppost/domain/policy.py:92` `if last is not None and now - last < self._user_window:` — the per-user window. A repeated press from one user inside it is absorbed.
- `src/lamppost/domain/policy.py:100` `if len(times) >= self._card_burst:` — the per-card burst limit. A card's presses past the burst are absorbed.
- `src/lamppost/usecases/presses.py:31` `reason = deps.limiter.refusal(actor, card_id, now, action)` — the press gate hands every press that reaches it to the limiter and returns the limiter's reason (`user_window` or `card_burst`). Card 📅 and 🗳️ are limited here too; only the presses the adapter routes before the gate (poll-message 📅 and 🔁, RSVPs and Me Too) bypass it.
- `src/lamppost_fluxer/presses.py:316` `await self._pacer.wait(event.channel_id)` — the reaction removal waits for the channel's shared budget before the call.
- `src/lamppost_fluxer/presses.py:317` `await self._rest.remove_reaction(event.channel_id, event.message_id, event.emoji.name, event.user_id)` — after a press is handled, the user's reaction is removed, so the button resets for the next tap.
- `src/lamppost_fluxer/presses.py:320` `newly = await self._db.run(lambda c: reaction_health.mark_degraded(c, channel, int(now)))` — a removal refused with 403 marks its channel degraded, and the admins are DMed once. A later press retries the removal at most once a day, and a success clears the mark.

## Play-now mentions

- `src/lamppost_fluxer/interactions.py:97` `return {"parse": []}` — a play-now message with no follow role mentions nobody.
- `src/lamppost_fluxer/interactions.py:98` `return {"parse": [], "roles": [role_id], "replied_user": False}` — the play-now role ping. Only the follow role of the play-now post's own scope can be mentioned, and only when the core's `mention_role` has matched it (`_scope_role_in` turns that reference back into the id).
- `src/lamppost/usecases/play_now.py:86` `if role is None or community is None or role.guild_id != community:` — the scope-role community check, made by the core: a role from another community is never mentioned.
- `src/lamppost_fluxer/interactions.py:512` `if channel_id == self._config.games_channel_id:` — the play-now guard in `send_play_now`. A play-now message is never sent to the games channel.
- `src/lamppost_fluxer/interactions.py:513` `raise GamesChannelRefused` — the refusal happens before any REST call.

## Purge deletion

- `src/lamppost/domain/sessions.py:232` `PURGE_DUE_SQL = ("state <> 'upcoming' AND closed_at < ?` — the expiry rule, shared by the due list and the delete's re-check. A session expires when it has been ended or cancelled (`closed_at`) for more than the session retention (7 days by default).
- `src/lamppost/domain/sessions.py:232` `state <> 'upcoming' AND closed_at < ?` — an upcoming session (`closed_at` NULL) never matches, so it is never purged, however old its end.
- `src/lamppost/domain/sessions.py:233` `AND NOT (recurrence IS 'weekly' AND next_posted = 0)` — keeps a weekly occurrence whose successor is not posted yet, so its purge cannot end the series. `IS` is NULL-safe, so a non-recurring session (recurrence NULL) is not kept by this test and is still purged.
- `src/lamppost/jobs/purge.py:47` `def _purge_tx(` — one transaction: count the RSVPs of the due sessions, delete the due sessions, delete the old requests and play-now posts, and delete the closed polls past retention. The session delete re-checks the due rule, so a row that changed since it was read is kept.
- `src/lamppost/jobs/purge.py:62` `DELETE FROM sessions` — deletes the due sessions. Their RSVPs go with them by cascade.
- `src/lamppost/jobs/purge.py:63` `DELETE FROM requests` — deletes requests older than 30 days, whatever their status.
- `src/lamppost/jobs/purge.py:94` `await scrubber.scrub(session)` — the scrub runs before each due session's delete, so the edit is sent while the row exists. A failed scrub is logged with the session id, and the delete still runs.
- `src/lamppost/jobs/purge.py:114` `def write_status(` — the status file is written atomically and holds only timestamps and counts, and the deferred count.
- `src/lamppost/jobs/purge.py:135` `await db.checkpoint()` — a WAL checkpoint after each run. A checkpoint failure after the commit is reported as `ok: false`, though the rows may already be gone.
- `src/lamppost/jobs/purge.py:165` `log.exception("purge_loop_error")` — the per-iteration catch-all. A failing iteration is logged, and the loop goes on.
- `src/lamppost_fluxer/__main__.py:202` `purge_task = asyncio.create_task(purge_loop(` — the purge task and the poller start only once the gateway task exists, so a stop that wins discovery never starts either.
- `src/lamppost_fluxer/__main__.py:203` `scrubber=session_post,` — the `run` purge gets the session scrubber. The `purge` subcommand passes none, so it defers due sessions instead of deleting them.
- `src/lamppost_fluxer/__main__.py:221` `gw_task.cancel()` — `run()`'s finally cancels the gateway task first, so the session never closes under a live reconnect.
- `src/lamppost_fluxer/__main__.py:226` `poller_task.cancel()` — the card poller is cancelled and awaited after the gateway task and before the purge task, so no card write is in flight when the session closes.
- `src/lamppost_fluxer/__main__.py:233` `purge_task.cancel()` — the purge task is cancelled and awaited on every exit, after the poller.
- `src/lamppost/store/migrations/0008_sessions.sql:11` `REFERENCES cards(id) ON DELETE RESTRICT` — a card that still has sessions cannot be deleted.
- `src/lamppost/store/migrations/0008_sessions.sql:23` `state IN ('upcoming', 'ended', 'cancelled')` — the session states the purge reads.
- `src/lamppost/store/migrations/0008_sessions.sql:29` `CHECK ((state = 'upcoming') = (closed_at IS NULL))` — a session has a close time exactly when it is no longer upcoming, so `closed_at` is the purge's clock.
- `src/lamppost/store/migrations/0008_sessions.sql:47` `REFERENCES sessions(id) ON DELETE CASCADE` — RSVPs are removed with their session.

## Emoji and path encoding

- `src/fluxer_client/rest.py:49` `_CUSTOM_EMOJI = re.compile(` — custom emoji must be `name:id`. The name is letters, digits and underscore, and the id is numeric.
- `src/fluxer_client/rest.py:50` `_EMOJI_FORBIDDEN = (` — characters that could change the path are refused: slash, question mark, hash, dot-dot, percent and backslash.
- `src/fluxer_client/rest.py:53` `def encode_emoji(` — the only reaction path encoder. Unicode is percent-encoded. Custom emoji pass through after their check.
- `src/fluxer_client/rest.py:63` `return quote(emoji, safe="")` — `safe=""` encodes every reserved character, so a unicode emoji cannot add a path segment.
- `src/fluxer_client/ids.py:10` `_SNOWFLAKE = re.compile(` — snowflakes are 1 to 25 digits. The documented maximum is 19 (see the client brief section).
- `src/fluxer_client/ids.py:20` `raise ValueError("not a snowflake id")` — the rejected value never reaches the exception text, because it may be user-controlled.

## DB quarantine and backups

- `src/lamppost/store/db.py:31` `SIDE_FILES = ("-wal", "-shm", "-journal")` — a quarantined database takes its side files with it, including a hot `-journal`.
- `src/lamppost/store/db.py:116` `_UNAVAILABLE_CODES = frozenset(` — BUSY, READONLY, CANTOPEN and PERM mean this process cannot use the file right now. The panel refuses as `unavailable` and leaves the file alone. Corruption codes are the only ones that quarantine.
- `src/lamppost/store/db.py:135` `def _check_directory(` — refuses unless the data directory is readable, searchable and writable. This runs before any lookup in the directory.
- `src/lamppost/store/db.py:149` `def _check_writable(` — pre-checks the existing database file before SQLite creates any side file.
- `src/lamppost/store/db.py:165` `def _inspect(` — the startup check, through a read-only connection. Any error that is not corruption is refused as `unavailable`.
- `src/lamppost/store/db.py:174` `?mode=ro", uri=True)` — the inspection connection is opened read-only.
- `src/lamppost/store/db.py:265` `def _write_probe(` — proves the file can be written and its lock taken. It writes the same `user_version` and always rolls back.
- `src/lamppost/store/db.py:281` `def _quarantine(` — moves the damaged file and its side files aside under new names. Nothing is overwritten.
- `src/lamppost/store/db.py:303` `except PermissionError:` — a data directory the process cannot create is `unavailable`. Other `mkdir` errors stay exit 1.
- `src/lamppost/store/db.py:310` `path.parent.glob(glob.escape(path.name)` — after a quarantine, a missing database with a `.corrupt*` file beside it is refused. The panel never silently replaces it with an empty database.
- `src/lamppost/store/db.py:312` `log_event(log, "db_quarantine_pending"` — the refusal for the case above.
- `src/lamppost/store/db.py:202` `raise DatabaseRefused("schema_newer")` — a newer schema is refused, and the file is not touched.
- `src/lamppost/store/db.py:199` `latest = -1` — a component this build does not know is refused as `schema_newer`, so an unknown component never reaches the migration runner.
- `src/lamppost/store/db.py:106` `if not _COMPONENT.fullmatch(self.component)` — a migration set's component name must match the identifier pattern, or it is refused. The name is interpolated into SQL, so this check is what keeps that SQL safe.
- `src/lamppost/store/db.py:260` `# component matches _COMPONENT` — the interpolation in `_record_sql` is safe only because the name was checked by the line above. Any new caller must go through `MigrationSet` or pass the constant `CORE`.
- `src/lamppost/store/db.py:327` `_primary_code(exc) in _UNAVAILABLE_CODES` — a connection failure with an unavailable code becomes the `unavailable` refusal.
- `src/lamppost/store/db.py:347` `conn.execute("PRAGMA secure_delete = ON")` — deleted rows are overwritten on disk, so purged data does not survive in free pages. Backup copies are not covered (see the next reference).
- `src/lamppost/store/db.py:363` `next_free_path(path, suffix)` — the pre-migration backup. A `.pre-v<N>` backup keeps the rows that were purged before it was taken. Rotating those backups is a deployment concern, not a code one.
- `src/lamppost/store/db.py:369` `# the backup's directory entry must survive` — the backup's directory is fsynced before the migration commits.
- `src/lamppost/store/db.py:244` `if after < core_done:` — the runner's order check: a tagged migration is refused only when core is already past its version, and the file is left untouched.
- `src/lamppost/store/db.py:246` `raise DatabaseRefused("unavailable")` — the refusal for that case, before any backup or write.
- `src/lamppost/store/db.py:226` `raise DatabaseRefused("unavailable")` — a core migration marked `-- needs-extra-sets` is refused on a file with data when no extra sets are passed, so its copy of the message ids never runs unordered. Refused before any backup or write.
- `src/lamppost/store/db.py:391` `if conn.execute("PRAGMA foreign_key_check").fetchall():` — a foreign-keys-off rebuild that leaves a dangling child row is checked before its commit.
- `src/lamppost/store/db.py:392` `conn.execute("ROLLBACK")` — the rollback taken when that check finds a violation, so the rebuild's rows are restored.

## Live-tool redaction

- `tools/live/_live.py:27` `LONG_NUMBER = re.compile(` — any 15-plus-digit run that is not a known id is replaced with `<id>`.
- `tools/live/_live.py:33` `_redactor: Redactor | None = None` — set as soon as the token is loaded. `main()` reads it when it reports an error.
- `tools/live/_live.py:91` `class Redactor:` — maps known ids to labels and replaces the token and each extra secret (a Panel URL, a probe host, an instance URL and its host forms) with `[REDACTED]`, matching regardless of case.
- `tools/live/_live.py:129` `return LONG_NUMBER.sub("<id>", s)` — the last step: any remaining long digit run.
- `tools/live/_live.py:153` `def log_handler(` — the stderr log handler formats the whole record, message and traceback, through the redactor.
- `tools/live/_live.py:168` `def out(` — the only print path for the live scripts.
- `tools/live/_live.py:217` `async def check_safety(` — refuses unless the channel is in the guild and the user is a member. It also refuses if the guild reports more than two members (no refusal when the count is not reported).
- `tools/live/_live.py:229` `LIVE_USER_ID is not a member of LIVE_GUILD_ID` — a 404 on the membership check refuses. A mistyped user id never gets a DM.
- `tools/live/_live.py:240` `"Authorization": f"Bot {env['FLUXER_TOKEN']}"` — the version capture sends the token in a header and prints nothing from it.
- `tools/live/_live.py:254` `def gateway_failure(` — a gateway failure reports only the exception's type name. Its message is never printed, since it may echo the token or a payload.
- `tools/live/_live.py:386` `def error_redactor(` — resolved at the moment an error is printed, so a redactor set up later in the run still applies.
- `tools/live/_live.py:405` `f"ERROR {type(exc).__name__}: {exc}"` — error output is the type and the redacted message only, with no traceback.

## .env handling

- `.gitignore:10` `.env` — ignores the real env file, so a local `.env` is not committed by a plain `git add`.
- `.gitignore:11` `.env.*` — ignores every env file variant.
- `.gitignore:12` `!.env.example` — the one tracked env file, the blank template.
- `tests/test_repo_hygiene.py:28` `SECRET_GLOBS = (` — the denylist of key and PEM file names. The hygiene test lists tracked names and never opens them.
- `tests/test_repo_hygiene.py:32` `def is_secret(` — the check that a tracked name is a secret.
- `tools/live/_live.py:40` `def read_env_file(` — the live tool's own `KEY=VALUE` parser. It does no interpolation. Only the live tool reads a `.env` file.
- `tools/live/_live.py:61` `**read_env_file(env_file)` — values from the real environment override values from the `.env` file.
- `src/lamppost_fluxer/config.py:154` `def from_env(` — the panel reads environment variables only. It never opens `.env`; the operator sources the file in their shell.

## Published-tree hygiene

- `tests/test_repo_hygiene.py:187` `ALLOWED_IPS = frozenset(` — the only addresses a tracked file may contain are the loopback and unspecified ones.
- `tests/test_repo_hygiene.py:188` `ALLOWED_HOSTS = frozenset(` — the only named hosts allowed: reserved documentation names, the license host, Fluxer's public docs host, the two test placeholders `unused` and `override`, and `lamppost.app`. `lamppost.app` is the composition root's module name, which the host scanner reads as a `.app` host, so the entry exempts it; it also exempts a URL to that host.
- `tests/test_repo_hygiene.py:208` `URL_AUTHORITY = re.compile(` — every network-scheme URL host in a tracked file is checked against the allowlist.
- `tests/test_repo_hygiene.py:211` `DOTTED_IPV4 = re.compile(` — every dotted IPv4 address, zero-padded or not, is checked against the allowlist.
- `tests/test_repo_hygiene.py:218` `BARE_NAME = re.compile(` — a bare dotted name is checked only when it ends in a listed TLD, so file names and Python attribute access are ignored.
- `tests/test_repo_hygiene.py:274` `def network_offenders(` — the scan. Secrets are skipped before any read, and a finding names the file, line and kind, never the value.

## Pterodactyl read-only access

- `src/lamppost_sources/pterodactyl.py:35` `_ENDPOINTS = ("", "/resources", "/schedules")` — the only three paths the plugin reads: server details, `/resources` and `/schedules`.
- `src/lamppost_sources/pterodactyl.py:34` `_SERVER_ID = re.compile(r"[0-9a-f]{8}")` — a server id must be eight lowercase hex digits before it reaches a URL.
- `src/lamppost_sources/pterodactyl.py:99` `async with self._session.get(` — the one request call in the module, and it is a GET.
- `src/lamppost_sources/pterodactyl.py:100` `allow_redirects=False` — a redirect is not followed, so the key is never sent to another host.
- `src/lamppost_sources/pterodactyl.py:79` `"Authorization": f"Bearer {api_key}"` — the key goes only in this header, never in a URL or a log line.
- `src/lamppost_sources/pterodactyl.py:128` `details = await self._get(ref, "")` — a 409 on `/resources` falls back to the details endpoint, the only read that reports suspension.
- `src/lamppost_sources/pterodactyl.py:109` `status = resp.status` — only the status code is kept from an error reply. The error body is never read, so Panel text cannot reach an error message.
- `tests/test_pterodactyl_ast.py:43` `def test_no_write_or_socket_method_is_called` — the AST test that the module calls no write, socket or websocket method.
- `tests/test_pterodactyl_ast.py:73` `def test_endpoints_is_the_three_read_paths` — the allowlist test: `_ENDPOINTS` is exactly the three read paths, and every `_get` call uses one of them.

Residual risk: the Panel forces the `websocket.connect` permission onto the client key, and that permission allows reading the server console. The plugin never opens a websocket, and the AST test above keeps that true. The key itself still carries that scope, so it is accepted in the design and recorded here. Rotating the key is the remedy if it is ever exposed.

## Schedule payloads

- `src/lamppost_sources/pterodactyl.py:186` `power_payload = (` — a task payload is kept only when the action is `power` and the payload is one of the four power kinds. Every other payload is dropped at parse time, so command text and backup names never leave the parser.
- `src/lamppost_sources/pterodactyl.py:59` `name: str = field(repr=False)` — the schedule name is Panel text. It is kept out of `repr`, and nothing logs it.

## Probe details

- `src/lamppost_sources/base.py:30` `def sanitize_detail(` — strips Minecraft colour codes and control characters, collapses whitespace and caps the result, so a detail is printable and short before a card shows it.
- `src/lamppost_sources/base.py:26` `DETAIL_MAX = 48` — the length cap that `sanitize_detail` applies.
- `src/lamppost_sources/_probe_util.py:30` `len(value) > RAW_MAX` — a string longer than `RAW_MAX` before sanitising is an oversized reply. It becomes `malformed`, and it is not truncated.
- `src/lamppost_sources/minecraft.py:23` `async_status(tries=1)` — the Bedrock probe makes one request, so a silent server costs one request.
- `src/lamppost_sources/minecraft.py:43` `async_status(tries=1)` — the same single request for the Java probe.
- `src/lamppost_sources/minecraft.py:40` `mcstatus has already built the player sample` — mcstatus builds the Java player sample before this code runs. It is discarded right after parse and never read.
- `src/lamppost_sources/a2s.py:37` `game_mode=None,` — python-a2s does not parse the game mode, so the A2S probe never reports one.
- `src/lamppost/logs.py:23` `PINNED_LOGGERS = ("a2s", "mcstatus")` — the probe libraries' loggers are pinned to WARNING, because a2s logs raw packets at DEBUG.

## Plugin boundary

- `src/lamppost_sources/registry.py:40` `MANAGER_PLUGINS: dict` — the host-manager kinds, each with its factory and the ref it expects. Adding a kind is one line here.
- `src/lamppost_sources/registry.py:43` `PROBES: dict[str, Probe]` — the probe kinds, each mapped to one fixed instance.
- `src/lamppost_sources/registry.py:60` `if manager is not None:` — a factory that returns None (the manager is not configured) registers nothing, so the plugin is unreachable.
- `src/lamppost/ports.py:245` `class HostManager(Protocol):` — the host-manager contract. `validate_ref` raises only `CardFieldError`, and `power_state` never raises.
- `src/lamppost/ports.py:261` `class Probe(Protocol):` — the probe contract. A probe returns a result or `ProbeFailed` and never raises.
- `src/lamppost_sources/_probe_util.py:35` `async def _guard(` — every probe runs under this guard, which maps each failure to a fixed reason.
- `src/lamppost_sources/_probe_util.py:48` `never let a library message escape` — the catch-all. A library's error text is never returned.
- `tests/test_repo_hygiene.py:536` `def boundary_offenders(` — the import scan for the core and the sources, including imports under `if TYPE_CHECKING:`. It reports the path and module only.
- `tests/test_repo_hygiene.py:590` `def test_core_never_imports_an_adapter_or_the_client(` — the core imports no adapter, client, Pillow or aiohttp.
- `tests/test_repo_hygiene.py:609` `def test_sources_import_only_the_ports_logs_and_their_own_package(` — the sources import from the project only `lamppost.ports`, `lamppost.logs` and their own package.
- `src/lamppost/logs.py:34` `def register_id_keys(` — the only way an adapter's id keys reach the allowlist. A registered key is kept only when its value is a decimal id, and a key that is already an other key is refused. `lamppost_fluxer/__init__.py` registers the five Fluxer keys on import.
- `tests/test_repo_hygiene.py:997` `def core_vocabulary_offenders(` — the chat-neutral vocabulary scan of the core's Python and its migrations 0011 and up (snowflake, emoji, embed, reaction, allowed_mentions, webhook, emoji ranges). It reports `path:line` only.
- `tests/test_repo_hygiene.py:1170` `def test_the_adapter_imports_no_web_or_private_name(` — the adapter imports no `lamppost_web`, and no `_`-prefixed core, sources or draw module or name. Its use of `lamppost_draw`'s public API is allowed.
- `tests/test_repo_hygiene.py:1223` `def core_fluxer_log_offenders(` — the core's `log_event` calls may not pass one of the five Fluxer id keys as a keyword. It reports `path:line` only.

## Card rendering

- `src/lamppost_fluxer/render.py:94` `def neutralise(` — breaks the mention forms (`@everyone`, `<@id>`, `<#id>`) with a zero-width joiner, so card text cannot ping anyone or form a mention.
- `src/lamppost_fluxer/render.py:40` `_MD = re.compile(` — the markdown control characters that `escape` backslashes.
- `src/lamppost_fluxer/render.py:99` `def escape(` — the escape for all card text: neutralise first, then escape markdown. Every user text passes through it before it enters an embed.
- `src/lamppost_fluxer/render.py:129` `def code(` — a code span. Backticks are removed, because they cannot be escaped inside one.
- `src/lamppost_fluxer/render.py:110` `def fit(` — cuts escaped text to a limit in UTF-16 units, the unit Fluxer counts in, without leaving a dangling backslash that would escape the ellipsis.
- `src/lamppost_fluxer/render.py:378` `"allowed_mentions": {"parse": []}` — every card send and edit carries empty `allowed_mentions`.
- `src/lamppost_fluxer/render.py:412` `def outside_location(has_location: bool)` — takes a bool, so the location text cannot reach the outside line.
- `src/lamppost_fluxer/render.py:300` `fit(escape(channel.channel_name)` — a voice or text channel's name is escaped before it enters the field, so a name cannot form a link or a mention.
- `src/lamppost_fluxer/render.py:388` `def _outside_channel(` — a channel name on the outside line is mention-neutralised, and the line shows it only when the link is verified.
- `tests/test_render.py:707` `SENTINEL_LOCATION not in outside` — the test that the location text never appears in the outside rendering.
- `src/lamppost_fluxer/render.py:139` `def channel_link(` — the only place a channel link is built. Both ids pass the snowflake check first.
- `src/lamppost_fluxer/render.py:268` `suffix=escape(suffix)` — a slot's suffix is validated card text (`card_fields.suffix`), and it is escaped again before it enters the field name, as a second layer.
- `src/lamppost_fluxer/render.py:401` `def outside_address(address: Address, public: bool) -> str:` — the single helper that decides, for every address slot, whether the outside line shows the host or only says the address is in Fluxer. The host is shown only when `public` is true, with or without a suffix.
- `src/lamppost_fluxer/render.py:445` `lines.append(outside_address(address, address.public))` — the outside text sends each of the three address slots through that helper and has no other path to a host.
- `src/lamppost_fluxer/render.py:461` `if address is not None and address.public:` — the play-now and session messages (both through `_join_fields`) show an address slot only when that slot is public.
- `src/lamppost_fluxer/render.py:466` `value = (_channel_label(link, text.VOICE_UNNAMED) if far` — a mirror's voice slot shows only the channel name, so a mirror in a `both` copy never links into the games community or to the home message.
- `tests/test_render_slots.py:141` `assert LAN_HOST not in outside` — the leak test: a private address in any one of the three slots never appears outside Fluxer.
- `src/lamppost_fluxer/render.py:279` `def _fit_budget(` — keeps a card embed within 6000 UTF-16 units by shortening first_time, then the description, then join. No slot, label or link is cut.
- `tests/test_text.py:27` `"guild" in node.value.lower()` — the scan that fails on any user-facing string that mentions a guild.

- `src/lamppost_fluxer/render.py:147` `def jump_link(` — the only place a masked jump link is built. Its ids pass the snowflake check first.
- `src/lamppost_fluxer/render.py:324` `fit(escape(card.title), LIMITS["board_title"])` — a board cell's title is escaped before it is fitted, so a title cannot ping anyone or form a link.
- `src/lamppost_fluxer/render.py:348` `posted.channel_id == games_channel_id` — a board status is a jump link only for a card whose message is in the board's channel, so the link's community is the one looked up for that channel, and no link leaves it.
- `src/lamppost_fluxer/render.py:341` `return {"embeds": embeds, "allowed_mentions": {"parse": []}}` — the summary board message carries empty `allowed_mentions`.
- `src/lamppost_fluxer/chat.py:317` `payload=render.card_message(embed))` — the card's own message and a home copy are sent with this near payload, whose `allowed_mentions` is `{"parse": []}`. A copy mentions nobody, the same as the card.
- `src/lamppost_fluxer/chat.py:333` `jump=scope is not None or home)` — a redirect copy outside the games community is sent with this payload instead. It is the same card with the next session's jump link left out, and it has the same `allowed_mentions`, so that copy mentions nobody either.
- `src/lamppost_fluxer/chat.py:643` `return guild_id is not None and guild_id == await self._games_guild.get()` — the copy's community decides whether it gets the linked card rendering or the link-free one. A failed games-guild lookup (`None`) counts as far, so a copy gets the link-free rendering unless its community is confirmed to be the games community.
- `src/lamppost/jobs/server_tick.py:233` `sub.is_scope and sub.id in scopes` — a local or both copy with its own entry gets its own scope's next session instead, and its jump link points into the copy's community (`sessions.scope_session_view` for a local copy, `sessions.both_session_view` for a both copy, whose home session links only to its own mirror). The payload still comes from `render.card_message`, so its `allowed_mentions` is empty.

## Card commands

- `src/lamppost_fluxer/admin.py:69` `if head == "card":` — the `!card` branch runs only after `authorize` has passed, so card commands share the DM-only, admin-only check.
- `src/lamppost/ports.py:190` `super().__init__(f"{field}: {rule}")` — `CardFieldError` carries a field name and a rule key. The submitted value is never in the message.
- `src/lamppost/domain/card_fields.py:41` `def suffix(field: str, value: str) -> str:` — the suffix validator. Suffixes are card text and will come from members later, so they are untrusted: composed to NFC, trimmed of spaces only (a newline is refused, not trimmed), runs of spaces collapsed, then 1 to 20 characters. A refusal names the field and the rule, never the value.
- `src/lamppost/domain/card_fields.py:57` `def _suffix_char(` — the allowlist: Unicode letters, decimal digits and `SUFFIX_MARKS` (space and - + . '). Everything else is refused, parentheses, backticks, markdown, `@`, `<`, `#`, controls, format characters, bidi controls and emoji included, and so are the Hangul filler letters (`_BLANK_LETTERS`), which render blank.
- `src/lamppost/store/migrations/0007_card_slots.sql:19` `suffix NOT GLOB` — the schema's second layer for suffixes, on all three slot tables: length 1-20, trimmed, no double space, and no ASCII control or punctuation other than - + . '.
- `src/lamppost_fluxer/card_commands.py:252` `raise CardFieldError(field_name, "no_slot")` — a suffix is refused on an empty slot. The store's `set_suffix` writes only to a slot that still has a value, so a clear that lands first leaves no suffix behind.
- `src/lamppost/domain/cards.py:384` `table = SLOT_KIND_TABLES[kind]` — the suffix write's table name comes from a fixed map, never from input. An unknown kind raises before any SQL.
- `src/lamppost_fluxer/card_fields.py:51` `RENAMED_FIELDS = {"text_channel1": "text_channel"}` — the old field name is refused with a reply naming the new one. It is never read as an alias.
- `src/lamppost_fluxer/card_commands.py:362` `exc.status in (403, 404)` — a 403 or a 404 from `get_guild` means the bot is not in that community. Both get the same "unverified" reply.
- `src/lamppost_fluxer/card_commands.py:375` `if channel.get("type") != channel_type:` — the channel must be the type its slot takes: a voice channel for the voice slot, a text channel for a text slot.
- `src/lamppost_fluxer/card_commands.py:52` `TEXT_CHANNEL_TYPE = 0` — the text channel type, the same value as Discord's. It was confirmed on a live instance: `tools/live/markup_live.py` printed type 0 for the posting channel.
- `src/lamppost_fluxer/card_commands.py:377` `str(channel.get("guild_id")) != guild_id` — the channel must belong to the community the admin named.
- `src/lamppost/usecases/scopes.py:173` `cards.set_state(conn, card_id, "archived", now)` — archive keeps the card row and its slots. It clears the message and sets the state, so the card can be read again.
- `src/lamppost_fluxer/card_commands.py:791` `return text.SUBSCRIPTION_NOT_IN_COMMUNITY` — a subscription is refused unless the bot is in the community. `_check_channel` answers a 403 or 404 on the community lookup with an unverified link, and a subscription never stores one.

## Card poller

- `src/lamppost/jobs/server_tick.py:225` `log_event(log, "card_poll_failed", level=logging.WARNING, card_id=evaluation.card.id,` — one card's failure is logged with the card id and the exception type only. The other cards still run.
- `src/lamppost_fluxer/chat.py:695` `await self._rest.edit_message(channel_id, message_id, embeds=` — the edit sends embeds and `allowed_mentions` and never `content`, so an edit cannot erase the message text.
- `src/lamppost/jobs/server_tick.py:155` `cards.set_probe_tracking(c, card.id` — the alert state is saved before the DM goes out. A crash or a failed DM cannot send the alert a second time.
- `src/lamppost/jobs/server_tick.py:157` `await self._alert(card)` — the admin DM that follows that save.
- `src/lamppost_fluxer/chat.py:753` `for kind, slots, channel_type in (("voice", card.voices, VOICE_CHANNEL_TYPE),` — the name refresh covers every verified link in all three voice slots and all three text channel slots, each checked against the channel type its slot takes.
- `src/lamppost_fluxer/chat.py:622` `cards.set_voice_name_if(c, card_id` — a refreshed voice name is written only if that voice slot still holds the link that was read, so an admin's change during the lookup wins.
- `src/lamppost_fluxer/chat.py:624` `cards.set_text_channel_name_if(c, card_id, slot` — the same compare-and-set for a text channel, keyed by slot: a name is written only while that slot still holds the link that was read.
- `src/lamppost_fluxer/chat.py:611` `event = "voice_refresh_failed" if kind == "voice"` — a failed name check is logged with the card id and the exception type only. No channel name reaches the log.
- `src/lamppost_fluxer/chat.py:712` `bindings.set_card_hash_if(c, card_id` — the rendered hash is stored only if the message is still the same one, so a delete during an edit is not written back.
- `src/lamppost_fluxer/chat.py:41` `_DELETED_CAP = 256` — the remembered deletes are bounded. The oldest entries are evicted, which covers the window between a send and its commit.
- `src/lamppost_fluxer/chat.py:289` `self._deleted[(channel_id, message_id)] = None` — a repeated delete keeps its place, so eviction is by insertion order.
- `src/lamppost_fluxer/__main__.py:226` `poller_task.cancel()` — the poller is cancelled and awaited before the purge task, so no card write is in flight when the session closes.

- `src/lamppost_fluxer/chat.py:366` `log_event(log, "board_sync_failed"` — a failed board post or edit is logged with the exception type only, and the next tick retries it. No title or status is logged.
- `src/lamppost_fluxer/chat.py:422` `bindings.set_board_hash_if(c, channel_id` — the board hash is stored only while the board still holds that message, so a delete during an edit is not written back.
- `src/lamppost_fluxer/chat.py:725` `if bindings.clear_card_message_if(conn, channel_id, message_id) is not None:` — a MESSAGE_DELETE forgets a card message, a card's copy or the board message, in one transaction. Message ids are unique, so only one of the three can match.
- `src/lamppost_fluxer/chat.py:380` `channel_id = state.channel_id if state.channel_id is not None else self._config.games_channel_id` — a stored board is edited in the channel it was posted in, so a change of `GAMES_CHANNEL_ID` never moves it. Its community is looked up for that channel.
- `src/lamppost_fluxer/chat.py:376` `if state.message_id is None and not self._may_post_board:` — when this tick's first read of the stored board failed, no new board is posted in that tick, so a board is never posted while the stored state is unknown.
- `src/lamppost_fluxer/chat.py:335` `await self._sync(view.card.id, post_channel=sub.channel_id, edit_channel=sub.channel_id,` — a copy's post and edit run the card's own sync path, so each send carries the card's `allowed_mentions`. One copy's failure is caught here and does not stop the others.
- `src/lamppost_fluxer/chat.py:587` `alert.format(slug=card.slug, channel_id=sub.channel_id)` — the pause DM takes a fixed text, the card's slug (a-z, 0-9 and -) and a channel id. No title or other card text reaches it, and the channel is shown as a mention.
- `src/lamppost_fluxer/text.py:229` `SUBSCRIPTION_PAUSED_ALERT = (` — the 403 pause DM's text. Its placeholders are the card's slug and the channel id, and nothing else.
- `src/lamppost_fluxer/text.py:232` `SUBSCRIPTION_CHANNEL_GONE_ALERT = (` — the 404 pause DM's text. Its placeholders are the card's slug and the channel id, and nothing else.
- `src/lamppost_fluxer/bindings.py:66` `"WHERE card_id = ? AND channel_id = ? AND message_id = ?",` — a rendered hash is stored only while the binding still holds that message, so a message replaced or deleted during an edit is not written back.
- `src/lamppost/jobs/server_tick.py:173` `async with self._locks.get(card_id):` — every send, edit and store for a card in `publish` runs under the card's lock, the one `!card archive` also takes, so a card is never posted after its archive.
- `src/lamppost/jobs/server_tick.py:175` `if fresh is not None and fresh.state == "live"` — the live re-check under that lock: the card is read again, so a card archived after its evaluation is not published.
- `src/lamppost/jobs/server_tick.py:182` `await self._chat.after_publish(card_id)` — reaction seeding runs after the lock is released, so no reaction call holds the card lock.

## Statistics

- `src/lamppost/stats/samples.py:47` `WHERE EXISTS (SELECT 1 FROM cards WHERE id = ? AND state = 'live')` — the sample write is a no-op unless the card is still live, so a card archived after its evaluation gets no new sample.
- `src/lamppost/stats/sweep.py:62` `if inserted == 1:` — the fold runs only for a bucket row this run inserted, so a second run or a moved-back watermark never folds a bucket twice.
- `src/lamppost/stats/sweep.py:65` `_fold(conn, server_id, start, stats.mean, tz)` — the grid fold, reached only through the guard above. It adds the bucket's mean to one weekday and slot.
- `src/lamppost/jobs/stats_jobs.py:76` `INSERT OR IGNORE INTO stat_report` — the weekly claim. Only the run whose insert adds the row publishes, so a restart or kick never posts the week twice.

## Heatmap upload

- `src/fluxer_client/rest.py:250` `if not _FILENAME.fullmatch(filename):` — the multipart guard in `edit_message`: the attachment name is checked before the form is built or any request is sent, so a bad name never reaches the upload.
- `src/fluxer_client/rest.py:243` `if attachments is not UNSET:` — `attachments` enter the JSON body only when the caller passes them, so a JSON edit that leaves them out never sends the key.
- `src/lamppost_fluxer/chat.py:695` `await self._rest.edit_message(channel_id, message_id, embeds=payload["embeds"],` — the minute edit is JSON with embeds and `allowed_mentions` and no `attachments`, so the weekly image stays on the message.
- `src/lamppost_fluxer/report_sink.py:116` `if exc.status == 404:` — a 404 on the weekly edit means the message is gone: no fallback, its binding is cleared, and the next tick reposts it with the stored PNG.
- `src/lamppost_fluxer/report_sink.py:207` `if exc.status == 403:` — every 403 on the weekly edit is a refused upload, since Fluxer answers every missing permission the same way, so each one takes the fallback path.
- `src/lamppost_fluxer/report_sink.py:211` `return "ATTACH" in upper or "FILE" in upper` — a 400 or 413 is a refused upload only when its code names an attachment or a file; any other error is logged and not retried.
- `src/lamppost_fluxer/report_sink.py:139` `sent = await self._rest.send_message(channel_id, file=(FILENAME, png, CONTENT_TYPE),` — the fallback image is posted in the surface's own channel, with no mentions, and stored before the previous week's is deleted.
- `src/lamppost_fluxer/report_sink.py:154` `await _delete_fallback(self._rest, old.channel_id, old.message_id)` — the previous week's fallback is deleted only after the new one is stored; a 404 on that delete counts as done.
- `src/lamppost_fluxer/chat.py:686` `if not report_sink.refused_upload(exc):` — a card or copy repost refused as an upload is posted once more as JSON, and only that refusal is retried. Any other refusal raises, so a copy is paused only for a genuine refusal of its message.

## Web applet

- `src/lamppost_web/app.py:132` `async def _security_headers(` — the one place the policy is set. It runs for every response through `on_response_prepare`, so the API, the index and the static files all carry the CSP and the two extra headers.
- `src/lamppost_web/app.py:133` `response.headers["Content-Security-Policy"] = CSP` — the CSP value is `default-src 'self'` with no inline script or style allowed, so a script or style that the page writes into markup is refused by the browser.
- `src/lamppost_web/app.py:143` `app.on_response_prepare.append(_security_headers)` — the header hook is registered on the application. A route added later gets the headers without an extra step.
- `src/lamppost_web/store.py:21` `uri = f"{path.resolve().as_uri()}?mode=ro"` — the applet's database connection is read-only at the SQLite level, so a write fails and leaves the file as it is.
- `src/lamppost_web/store.py:23` `PRAGMA query_only = ON` — a second guard on the same connection, so a write is refused even if the URI flag were dropped.
- `src/lamppost_web/store.py:39` `if found != LATEST_VERSION:` — `check_schema` refuses any core version that is not the one this build was made for, so the applet never reads a schema it does not know.
- `src/lamppost_web/__main__.py:38` `if not config.db_path.is_file():` — a missing database is refused before any connection is opened, so the read-only open cannot create the file.
- `src/lamppost_web/app.py:66` `raise _BadParameter(name)` — a query name outside the route's allowlist returns 400 with the name, before any database read.
- `src/lamppost_web/app.py:80` `if DIGITS.fullmatch(raw) is None:` — `server`, `from` and `to` take only ASCII digits, so a signed, fractional or space-padded value is refused and never reaches SQL.
- `src/lamppost_web/app.py:177` `if since >= until:` — an empty or reversed window is refused with 400, so the bucket query always has a positive range.
- `src/lamppost_web/app.py:179` `since = max(since, until - WINDOW_SECONDS)` — the bucket window is capped at 14 days, whatever `from` asks for.
- `src/lamppost_web/__main__.py:55` `web.run_app(app, host=config.bind, port=config.port, print=None, access_log=None)` — the aiohttp access log is off, so request paths and queries are not written to the log.
- `src/lamppost_web/logs.py:17` `class ProtocolRecordFilter(logging.Filter):` — aiohttp logs a malformed request with the peer address and the request bytes, and an unhandled error with its traceback. The filter rewrites every record from the `aiohttp` loggers to one fixed event, and drops the message, its arguments, the traceback and the stack, so neither the address nor a client byte reaches the log.
- `src/lamppost_web/logs.py:38` `handler.addFilter(ProtocolRecordFilter())` — the filter sits on the web process's one handler, so it sees aiohttp's records whichever logger they came from.
- `src/lamppost_web/app.py:98` `async def _map_errors(` — the last line of defence on every route. A database error or a schema mismatch is a JSON 503, any other error a JSON 500, so aiohttp never logs an unhandled exception with its traceback.
- `src/lamppost_web/app.py:151` `check_schema(conn)` — the schema is checked on every request, not only at start-up, so a migration made after start is refused instead of being read by the old reader.

## Private denylist

- `tests/test_repo_hygiene.py:657` `return Path(common).parent / DENYLIST_RELATIVE` — the denylist lives in the main checkout's `docs/private/`, found through the git common directory, so a worktree reads the same file. The path is computed and the file is not opened here.
- `tests/test_repo_hygiene.py:685` `offenders.append(f"{path.relative_to(root)}:{number}")` — a finding is the path and the line only. The denylisted literal is never printed. Secret files are skipped before any read.
- `tests/test_repo_hygiene.py:740` `pytest.skip("private denylist absent")` — where the denylist is absent, as in the published split repository, the test skips.

## Session time parser

- `src/lamppost/domain/session_time.py:56` `if len(parts) != 2:` — a typed time is exactly a day word or date and a clock, so free text cannot ride along inside the time.
- `src/lamppost/domain/session_time.py:18` `_TIME = re.compile(` — the clock is 24-hour, `H:MM` or `HH:MM`, and it must match the whole token (`fullmatch`).
- `src/lamppost/domain/session_time.py:70` `raise TimeRefused("weekday_today")` — a weekday name for today is refused rather than read as the next week.
- `src/lamppost/domain/session_time.py:76` `raise TimeRefused("date") from None` — an impossible date is refused, and the parser's own message is dropped.
- `src/lamppost/domain/session_time.py:40` `if back != wall:` — a wall time that does not exist (the spring-forward gap) is refused as `gap`.
- `src/lamppost/domain/session_time.py:42` `if aware.utcoffset() != aware.replace(fold=1).utcoffset():` — a wall time that occurs twice (the fall-back fold) is refused as `fold`, so a session never lands on the wrong hour.
- `src/lamppost/domain/session_time.py:33` `later.astimezone(timezone.utc) - earlier` — elapsed time is taken in UTC. Python subtracts two datetimes with the same zone by wall clock, which is an hour off across a clock change.
- `src/lamppost/domain/session_time.py:83` `if elapsed > HORIZON:` — a time more than 60 days out is refused. The comparison is strict, so a time exactly at the horizon is accepted.

## Session purge scrub

- `src/lamppost/jobs/purge.py:92` `for session in due:` — the scrub loop in `run`. Every due session is visited before any row is deleted.
- `src/lamppost/jobs/purge.py:94` `await scrubber.scrub(session)` — the scrub edits the message to its closed form without the location, while the row still exists.
- `src/lamppost/jobs/purge.py:96` `"session_scrub_failed"` — a failed scrub is logged with the session id and the exception type only.
- `src/lamppost/jobs/purge.py:99` `_purge_tx(conn, now, session_ids=session_ids` — the delete runs for every due id after the loop, even when a scrub failed. The delete re-checks the due rule, so a row that changed since it was read is kept.
- `src/lamppost_fluxer/__main__.py:203` `scrubber=session_post,` — the `run` purge is the only caller that gets the scrubber.
- `src/lamppost_fluxer/__main__.py:272` `scrubber=None,` — the `purge` subcommand passes no scrubber, so due sessions stay in place and are reported as deferred.

## Session jobs (core)

- `src/lamppost/jobs/session_jobs.py:201` `async with deps.locks.get(candidate.card_id):` — the end job takes the card's lock before it reads the session again.
- `src/lamppost/jobs/session_jobs.py:78` `return sessions.end_if(conn, session_id, now)` — the compare-and-set that ends a session, made in the same transaction as the re-read.
- `src/lamppost/jobs/session_jobs.py:121` `if not sessions.mark_next_posted_if(conn, session.id):` — the compare-and-set that stops a second writer from storing the same weekly successor.
- `src/lamppost/jobs/session_jobs.py:149` `if not sessions.mark_headsup_if(conn, session.id):` — the compare-and-set that marks the heads-up sent, so a second run sends none.
- `src/lamppost/jobs/session_jobs.py:279` `async with deps.locks.get(card_id):` — the heads-up reads the server status and marks the heads-up under the card's lock.
- `src/lamppost/jobs/session_jobs.py:215` `async with self._deps.locks.get(candidate.card_id):` — the recurrence takes the card lock, reads the occurrence again, and under it stores the successor and shows it. This is the one chat call made under a card lock, by design; the edits and notices run after it.

## Session changes (core)

- `src/lamppost/usecases/sessions.py:256` `async with deps.locks.get(found.card_id):` — an RSVP change takes the card lock, and the change is one transaction that reads the session again, so a state read before the lock is not trusted.
- `src/lamppost/usecases/sessions.py:296` `if not sessions.move_if(conn, session_id, starts_at=starts, ends_at=starts + length):` — the move is a compare-and-set that changes only an upcoming session, so a move that lost a race is refused.
- `src/lamppost/usecases/sessions.py:354` `changed = await deps.db.run(lambda c: sessions.set_location_if(c, session_id, location))` — the location write is a compare-and-set on an upcoming session.
- `src/lamppost/usecases/sessions.py:368` `if not sessions.set_seats_if(conn, session_id, seats):` — the seats write is a compare-and-set on an upcoming session, so a seats change that lost a race is refused.
- `src/lamppost/domain/sessions.py:341` `DELETE FROM sessions WHERE id = ? AND state = 'upcoming'` — the startup cleanup deletes a stored-but-never-shown upcoming session only while it is still upcoming. It runs once, before the gateway connects, in the same transaction that found the row unbound, so no show can bind it in between.

## Waitlist promotion

- `src/lamppost/domain/rsvp.py:48` `and state[u] == "going"]` — a user who is already going stays going, so a later change in the list cannot move them.
- `src/lamppost/domain/rsvp.py:51` `newcomers = sorted(` — a new reaction is queued by the order it was added. A newcomer who finds the seats full joins the back of the waiting list.
- `src/lamppost/domain/rsvp.py:59` `while waiting and (seats is None or len(going) < seats):` — the promotion loop fills free seats from the front of the waiting list.
- `src/lamppost/domain/rsvp.py:62` `if state[u] == "waiting":` — `promoted` lists only users who were waiting before this run. A newcomer who takes a free seat is not reported as promoted.
- `src/lamppost/domain/sessions.py:420` `DELETE FROM rsvp_presence WHERE session_id` — a user's first real reaction replaces their implicit row (the proposer's going, or a poll voter's maybe), so both rows never coexist.
- `src/lamppost_fluxer/session_presence.py:28` `if row is not None and row[0] == via_sub_id:` — a reaction moves its origin only when the stored row came through that same mirror, or home. A reaction through another mirror leaves a predated origin predated, so the startup reconcile still carries it.
- `src/lamppost_fluxer/session_post.py:265` `async def dm_promoted(` — one promotion DM per promoted user. It bypasses the DM backoff.
- `src/lamppost/usecases/sessions.py:195` `async with deps.locks.get(card_id):` — the propose's store and show run under the card lock, and the target is checked again inside it.
- `src/lamppost/usecases/sessions.py:124` `if not sessions.cancel_if(conn, session_id, now):` — the cancel is a compare-and-set: it changes only an upcoming session, so a cancel that lost a race is refused.
- `src/lamppost/usecases/sessions.py:221` `await deps.db.run(lambda c: sessions.delete(c, session_id))` — a session whose show failed is removed in the same use case, so nothing stays stored without a message.
- `src/lamppost/usecases/sessions.py:264` `if deps.tickets.is_latest(session_id, ticket):` — an older RSVP change does not edit the message over a newer one, so the last edit shows the newest state.

## Session channel guard

- `src/lamppost_fluxer/session_post.py:60` `if channel_id == self._config.games_channel_id:` — `send_session` checks the games channel before any REST call.
- `src/lamppost_fluxer/session_post.py:61` `raise GamesChannelRefused` — the refusal for a session post.
- `src/lamppost_fluxer/session_post.py:94` `if session.channel_id == self._config.games_channel_id:` — `edit_session` makes the same check against the session's stored channel.
- `src/lamppost_fluxer/session_post.py:95` `raise GamesChannelRefused` — the refusal for a session edit.
- `src/lamppost_fluxer/session_chat.py:75` `sent = await self._post.send_session(session.channel_id, self._render(view))` — a recurrence posts the next occurrence to the session's own channel, which the guard above keeps out of the games channel.
- `src/lamppost_fluxer/mirror_post.py:164` `if channel_id == self._config.games_channel_id:` — `MirrorPost` checks the games channel before any post, edit or delete of a mirror, so a mirror never reaches the games community's channel.

## Mirror links and mentions

- `src/lamppost_fluxer/mirror_post.py:82` `allowed_mentions if allowed_mentions is not None else NO_MENTIONS` — the first post of a mirror carries the caller's allowed mentions (a play-now mirror pings only its own copy's role), and every other post carries none.
- `src/lamppost_fluxer/mirror_post.py:140` `allowed_mentions=NO_MENTIONS, **_content_field(payload))` — every mirror edit sends empty allowed mentions, so an edit never re-pings anyone.
- `src/lamppost_fluxer/interactions.py:456` `allowed_mentions=play_now_mentions(role_id))` — a play-now mirror's post mentions only the role its own copy resolved, or nobody.
- `src/lamppost_fluxer/interactions.py:470` `role = _scope_role_in(scope.scope_for_sub(conn, card, sub), sub.guild_id)` — a mirror takes only the copy's own community role, so no other subscription's role can be mentioned in it.
- `src/lamppost_fluxer/poll_post.py:89` `if via_sub_id is None:` — a home ballot links the home poll, and a far ballot links only its subscription's mirror, or nothing.
- `src/lamppost_fluxer/poll_post.py:120` `None if poll.session_id is None else session_jump(conn, poll.session_id, row.sub_id)` — each poll mirror's session link is its own copy's session mirror, or plain text: never the home session (AC3.6).
- `src/lamppost_fluxer/session_post.py:36` `via = sessions.presence_via(conn, session.id, user_id)` — a session DM links a far user's own mirror, and the home message only for a user with no far origin.
- `src/lamppost_fluxer/poll_post.py:543` `if sub_id is not None:` — the scheduled DM links the home session only to a home voter; a far voter gets their mirror, or no link.
- `src/lamppost_fluxer/render.py:196` `mirror = mirrors.get(conn, "session", session.id, scope.id)` — a both copy's next-session line shows the home session with its mirror's jump in this copy, never the home message.
- `src/lamppost_fluxer/render.py:693` `if instance_url is not None and poll_jump is not None` — a ballot with no jump gets no link, in both the open and the closed form.
- `src/lamppost_fluxer/mirrors.py:63` `WHERE EXISTS ` — a mirror row is stored only while its subscription is an active both copy, so a copy that left both cannot keep one.

## Subscription scopes and mirrors

- `src/lamppost/domain/scope.py:57` `if home_community else ELSEWHERE` — a far card or play-now post has no home scope. It resolves to ELSEWHERE, so its presses never create a scope object.
- `src/lamppost/domain/scope.py:63` `return ELSEWHERE` — a far surface whose subscription is not a scope (a redirect copy) resolves to ELSEWHERE, never to the home scope.
- `src/lamppost_fluxer/scope.py:46` `return scope.sub.local_channel_id or scope.sub.channel_id` — a local or both copy's scope posts only in its own channel: its local channel, else the copy's own channel.
- `src/lamppost_fluxer/follow_roles.py:114` `_stored(c, RoleTarget(card, sub_id))` — the bell toggle reads only the stored role of the card or of the one subscription, so it never acts on another subscription's role.
- `src/lamppost_fluxer/mirror_backfill.py:37` `async def backfill_locked(` — the back-fill entry point. It mirrors a card's upcoming home sessions and open home poll into a copy that enters `both`. The poller never calls it.
- `src/lamppost_fluxer/card_commands.py:828` `backfill_locked(card, sub_id)` — its callers: the mode change to `both` and a channel change on a copy that stays `both`, both under the card lock, after the copy's channel is stored.
- `src/lamppost_fluxer/poll_post.py:566` `jump = poll_jump(conn, poll, None if ballot is None else ballot.via_sub_id)` — a reminder links the poll message that the recipient's own ballot came from: home, or their far mirror. Without a ballot it takes the home link.
- `src/lamppost_fluxer/scope_cleanup.py:102` `await ctx.session_commands.scrub(session)` — unsubscribe scrubs each scoped session message before any row is deleted, so no location stays in Fluxer.
- `src/lamppost_fluxer/scope_cleanup.py:106` `_delete_scope_rows_tx(c, sub_id))` — the scope's play-now, poll and session rows are deleted only after those scrubs, in one transaction.
- `src/lamppost/usecases/scopes.py:144` `await session_uc.cancel_card_sessions_locked(deps.sessions, card_id=card_id, actor=actor)` — archive cancels the upcoming sessions of every scope in one call under the card lock, before any poll is closed or other message is touched. The default scope is every scope, so a redirect copy's session is cancelled too.
- `src/lamppost/usecases/scopes.py:222` `poll_uc.close_poll_locked(deps.polls, poll_id=poll.id, outcome_override="none")` — archive closes every open poll of the card, in every scope, with no winner (`polls.open_for_card_any`). A failed close is logged and the archive goes on.
- `src/lamppost/usecases/scopes.py:192` `play_now_uc.end_play_now_locked(deps.play_now, live, counts)` — archive expires every live play-now post of every scope, and their mirrors get the end edit. The reactions of each post and of its mirrors are listed before the mirror rows are deleted, and cleared after the lock.
- `src/lamppost/usecases/play_now.py:131` `if not await deps.db.run(lambda c, row_id=pn.id: play_now.expire_if(c, row_id)):` — the play-now expiry is a compare-and-set: a row another caller already expired is skipped, so its message is edited once.
- `src/lamppost_fluxer/interactions.py:91` `bindings.set_play_now_message(conn, row_id, message_id)` — a play-now row and its message binding are stored in one transaction, so a stored post always has its message. A failed bind deletes the posted message.
- `src/lamppost/usecases/play_now.py:154` `async with deps.locks.get(pn.card_id):` — each due call expires under its card's lock, and its reactions are cleared only after that lock is released.
- `src/lamppost/usecases/scopes.py:150` `left.extend(await retire_mirrors_locked(deps, sub.id))` — archive deletes each subscription's mirrors before the copies and the card's message. Any failed mirror delete (not a 404) is named in the reply and never stops the archive.
- `src/lamppost/usecases/scopes.py:155` `outcome = await deps.chat.retire(SurfaceRef("copy", card_id, scope_sub_id=sub.id))` — archive retires each copy after every mirror and before the card's own message. A copy that is left (403) is named; a failed copy stops the archive with the card live.
- `src/lamppost/usecases/scopes.py:163` `outcome = await deps.chat.retire(SurfaceRef("server", card_id))` — archive retires the card's own message last, after every copy, and only then changes the state to archived.
- `src/lamppost/usecases/scopes.py:158` `if outcome is ShowOutcome.FORBIDDEN:` — the outcome mapping for a copy: FORBIDDEN leaves that copy in place and the archive goes on, and the channel is named in the reply.
- `src/lamppost_fluxer/chat.py:719` `return ShowOutcome.FORBIDDEN if delete is Delete.LEFT else ShowOutcome.FAILED` — the adapter's half of the mapping: a 403 is FORBIDDEN, any other failure is FAILED, and a 404 is GONE (a deleted message).
- `src/lamppost/jobs/server_tick.py:242` `if not await self._db.run(lambda c: subscriptions.pause(` — the copy-pause compare-and-set: only the call that changes an active row sends the admin DMs, so a paused copy is announced once.
- `src/lamppost_fluxer/chat.py:344` `return ShowOutcome.FORBIDDEN` — a 403 on a copy's post or edit pauses the copy; the copy's message is not retried until an admin resubscribes.
- `src/lamppost_fluxer/chat.py:346` `return ShowOutcome.GONE` — a 404 the copy's sync could not recover by reposting means the channel is gone, and the copy is paused the same way.

## Poll channel guard

- `src/lamppost_fluxer/poll_post.py:193` `if channel_id == self._config.games_channel_id:` — `send_poll` checks the games channel before any REST call.
- `src/lamppost_fluxer/poll_post.py:194` `raise GamesChannelRefused` — the refusal for a poll send.
- `src/lamppost_fluxer/poll_post.py:193` `if channel_id == self._config.games_channel_id:` — `delete_unstored` refuses the games channel before any REST call.
- `src/lamppost_fluxer/poll_post.py:576` `if view.poll.channel_id == self._config.games_channel_id:` — `_refused` makes the same check against a stored poll's channel, for every flush, closed-poll seed, unseed and reaction removal (`remove_reaction`).
- `src/lamppost_fluxer/poll_post.py:659` `if self._refused(view):` — `_edit_marked` (run by `_flush_locked`) refuses a stored games channel before any edit.
- `src/lamppost_fluxer/poll_post.py:221` `sent = await notify.dm_user(self._rest, user_id, content, backoff=self._backoff)` — a ballot DM goes through the DM helper, which sends empty mentions and honours the DM backoff.
- `src/lamppost_fluxer/poll_post.py:723` `allowed_mentions={"parse": []})` — the ballot edit carries empty `allowed_mentions`.

## Poll store then show

- `src/lamppost_fluxer/poll_post.py:358` `await self._db.run(partial(bindings.set_poll_message, poll_id=poll.id, message_id=message_id))` — the bind comes after the post. A bind that fails deletes the posted message (`delete_unstored`) and the stored row (`_undo`), so neither is left behind.
- `src/lamppost/usecases/polls.py:440` `if poll is None or poll.state != "open" or not deps.is_shown(conn, poll_id):` — a vote on a stored poll that has no message is refused as closed, so a stored poll is not voted on before it is shown.
- `src/lamppost/usecases/polls.py:386` `return poll if poll is not None and deps.is_shown(conn, poll.id) else None` — a press that finds a stored poll still waiting for its message does not refuse with "already open": it waits for the card lock and then sees the bound poll.
- `src/lamppost/jobs/poll_jobs.py:50` `due = await deps.db.run(lambda c: [poll for poll in polls.due(c, now) if deps.is_shown(c, poll.id)])` — the close job closes only shown polls.
- `src/lamppost/usecases/polls.py:317` `async with deps.locks.get(card.id):` — start_poll's store-then-show runs under the card lock: the fresh read, the one-open check, the store and the show are one block, and the ballots come after it.
- `src/lamppost/usecases/polls.py:504` `async with deps.poll_locks.get(poll_id):` — 📅 and 🔁 run under the poll's own lock, after the starter-or-admin check, so the two cannot both act on one poll.
- `src/lamppost/usecases/polls.py:467` `if not polls.replace_picks_if_open(conn, poll_id, user_id, ids, ranked=poll.is_runoff):` — A vote is written compare-and-set on the poll being open, in the same transaction as its parsing, so a vote that loses to a close is refused as closed.
- `src/lamppost/usecases/polls.py:619` `if not polls.close_if_open(conn, poll_id, now=now, outcome=outcome, winner_option_id=winner):` — A close is compare-and-set on the poll being open, so a second close, or a close that loses to a vote, changes nothing.
- `src/lamppost/usecases/polls.py:701` `if not polls.extend_if_open(conn, poll_id, closes_at=new):` — `!poll extend` is compare-and-set on the poll being open, after the cap checks in the same transaction.
- `src/lamppost/usecases/polls.py:538` `linked = await deps.db.run(lambda c: polls.set_session_if_unset(c, poll_id, scheduled.session_id))` — 📅 links one session only: the compare-and-set on the poll having no session.
- `src/lamppost/jobs/poll_jobs.py:72` `polls.reminder_due(c, now)` — The reminder step lists only shown polls: a stored poll with no message gets no reminder.
- `src/lamppost/jobs/poll_jobs.py:88` `partial(polls.mark_reminded_if, poll_id=poll.id, user_id=user_id)` — A reminder is marked before its notice is sent, and only after its text can be built; a recipient in backoff is skipped unmarked.
- `src/lamppost_fluxer/__main__.py:197` `await clear_unbound_polls(db)` — before the gateway connects, open polls with no message are removed, so no ballot, reminder or close reaches a stored poll that was never shown.
- `src/lamppost/store/migrations/0014_drop_poll_message_ids.sql:4` `-- needs-extra-sets` — core 14 copies no data itself; it refuses a file with data unless the fluxer set (migration 0003) runs first.
- `src/lamppost_fluxer/migrations/0003_poll_bindings.sql:3` `-- after-core: 13` — the fluxer copy runs after core 13 and before core 14 drops the poll and ballot message columns.
- `src/lamppost_fluxer/poll_flow.py:139` `if bindings.is_bound_poll(c, poll.id)])` — a DM reply reaches only an open poll whose message is bound, so a stored poll with no message takes no ballot reply.
- `src/lamppost_fluxer/poll_commands.py:52` `if poll_id is None or not bindings.is_bound_poll(conn, poll_id):` — `!poll` by number or by message link finds only a poll whose message is bound; a stored poll with none answers as unknown.
- `src/lamppost_fluxer/poll_commands.py:67` `if message_id is None:` — `!poll list` leaves out a poll with no message, for a member and for an admin.
- `src/lamppost_fluxer/mirror_backfill.py:79` `if poll is None or not bindings.is_bound_poll(conn, poll.id):` — a back-fill never mirrors a stored poll with no message, so no mirror is left in a channel when startup removes that row.
- `src/lamppost/usecases/polls.py:329` `again = await deps.db.run(lambda c: _shown_open(c, deps, card.id, scope_sub_id))` — the under-lock already-open check counts only a shown poll, so an unbound leftover of a failed undo gives no "already open" DM.

## Non-admin DM path

- `src/lamppost_fluxer/dm_router.py:95` `if event.guild_id is not None:` — a guild message goes to `admin.handle`, which refuses a command and gives no reply. Nothing from a guild channel reaches the session path.
- `src/lamppost_fluxer/dm_router.py:98` `if event.author_is_bot or not is_snowflake(event.author_id):` — a bot or non-snowflake author goes to `admin.handle`, which refuses it and logs it.
- `src/lamppost_fluxer/dm_router.py:101` `if _is_help(event.content, self._config.prefix):` — `help` and `!help` are answered only after the guild and bot checks, so the list is sent to a DM and never to a guild channel. A non-admin's help goes through the same limiter, and the admin heads are listed only when `admin.authorize` passes.
- `src/lamppost/domain/policy.py:45` `def admit(self, actor: ActorRef) -> bool:` — `NonAdminLimiter.admit` allows 5 commands, replies or DM reactions per 60 seconds per non-admin user.
- `src/lamppost/domain/policy.py:46` `if self._admins.is_admin(actor):` — admins are exempt from the limit.
- `src/lamppost_fluxer/dm_router.py:108` `if not self._limiter.admit(notify.actor_of(event.author_id)):` — a `!session` command from a non-admin is rate limited before it is parsed.
- `src/lamppost_fluxer/dm_router.py:113` `poll_head = _head(event.content, self._config.prefix, "poll")` — a `!poll` command from a non-admin is admitted through the same non-admin limiter as `!session` (the admit call is the next branch), before it is parsed or reaches the poll commands.
- `src/lamppost_fluxer/dm_router.py:120` `if admin.parse_head(event.content, self._config.prefix) is not None:` — admin heads (`!admin`, `!card`, `!request`) go to `admin.handle` unchanged, and `authorize` checks them there.
- `src/lamppost_fluxer/session_flow.py:237` `if not self._limiter.admit(notify.actor_of(user)):` — a 📅 reaction in a DM uses the same limiter.
- `src/lamppost_fluxer/session_commands.py:145` `return event.author_id == session.proposer_id or admin.authorize(event, self._config)` — a session change needs the proposer or an admin.

## DM backoff

- `src/lamppost/domain/dm_backoff.py:28` `def blocked(self, actor: ActorRef) -> bool:` — the backoff is in memory. A user whose DM failed gets no further DM for the backoff window (`DM_BACKOFF_SECONDS`).
- `src/lamppost_fluxer/notify.py:44` `if backoff is not None and not bypass and backoff.blocked(key):` — the skip. It is logged as `user_dm_skipped` with reason `backoff`, and no request is made.
- `src/lamppost_fluxer/notify.py:35` `reason: str | None = None) -> tuple[str, str] | None:` — the bypass is decided here from the notice's reason: the promotion, cancel, move and series-stopped DMs, and the wake request close DMs (ready, expired and cleared), are in the core's `BYPASS_NOTICES`, so they go out even while the user is in backoff.
- `src/lamppost_fluxer/notify.py:20` `async def dm_admins(` — admin DMs never take the backoff path, so an admin is always told.
- `src/lamppost_fluxer/session_flow.py:173` `if self._backoff.blocked(notify.actor_of(user)):` — a 📅 start is refused while the proposer is in backoff, before any DM is sent.
- `src/lamppost/domain/dm_backoff.py:15` `BYPASS_NOTICES = frozenset(` — the notices that go out during a backoff: promotion, cancel, move, series-stopped and the wake close DMs. `notify.dm_user` decides the bypass from this set. Adding a reason here changes who is DMed while in backoff. The exact set is pinned by a test.
- `src/lamppost_fluxer/session_chat.py:37` `ADMIN_NOTICES = frozenset(` — the admin heads-up. It is one DM per admin through the admin path, which never consults the backoff, so an admin in backoff still gets it. The exact set is pinned by a test.

## What the polls prompt got wrong

This section compares the polls brief and plan with what was built. Each item was checked against the code.

- **Session time parser:** the brief assumed the parser enforced the one-hour minimum. `session_time.parse` takes the
  zone, raises `TimeRefused`, and has no minimum. Only the offered slots and the weekly series apply one. Polls check the
  minimum themselves, for typed replies and before 📅 schedules a winner.
- **Follow role storage:** the follow role is the `card_follow_role` table, with `role_id` unique, not a column on the
  card. Polls read it through `cards.get_follow_role`.
- **Poll to session link:** `polls.session_id` needed `ON DELETE SET NULL`. Without it, purging a session that a poll
  points at would fail against that reference.
- **Session post hook:** `SessionPost.set_on_gone` holds one callback, and a second registration replaces the first.
  Polls do not register on it. A poll message has its own hook, `PollPost.set_on_gone`.
- **Admin check for reactions:** `admin.authorize` is DM only, so it cannot check a guild reaction. A 📅 or 🔁 on a poll
  message is checked by the core's starter-or-admin rule in `usecases/polls.py` `poll_action` (anchored above), which
  uses the same `Admins` set without the DM rule.
- **Implicit RSVP rows:** the proposer's going row was the only implicit row. A scheduled poll also gives each voter a
  maybe row, so the reconcile removes a user's implicit row before it adds their real reaction, for any user who has one.
  The reconcile's own comment gives the reason: the two rows can share a key.
- **Runoff close:** a runoff gets a fresh poll length, which could outlast its candidates, and then an earlier candidate
  would no longer be usable when the runoff closed. Its close is capped at an hour and a margin before its earliest
  candidate, and a runoff with under 15 minutes left is refused.
- **Member list:** reading the community's member list to find the follow role's holders is new to this bot. Its response
  shape is checked only on a live server, in the member list check of the live poll checks.

## What the sessions brief got wrong

This section compares the sessions brief and its plan with the design and with what planning and execution found. The design's "Out of date in the prompt" list is the source for the first six items. The others come from planning and from the checks, and each one was checked against the code.

- **DM backoff and footer hint:** the prompt assumed an existing DM-failure backoff and footer hint. Neither existed. Both are new in this build.
- **Sessions and RSVP tables:** the first `sessions` and `rsvps` tables had `group_role_id` and no message or state columns. They were rebuilt, not extended.
- **The `purge` subcommand:** it has no REST, so it cannot scrub. It defers due sessions and reports them as `sessions_deferred`. Only the running bot scrubs and deletes them.
- **Failed scrubs:** a failed scrub edit is mostly a 404 (`UNKNOWN_CHANNEL` or `UNKNOWN_MESSAGE`), not a 403. A failure is logged, and the delete still runs.
- **Open-ended series:** the brief's rule that an open-ended series is never purged is replaced by a per-occurrence purge. A weekly occurrence whose successor is not posted yet is kept, so its purge cannot end the series.
- **Outcome section:** the reactions design has no "Outcome" section. Only the cards design does.
- **Reaction names:** `▶` (U+25B6) is wake and `🙋` (U+1F64B) is play-now. The 📅 seed is a fourth seeded emoji, after wake, bell and raised hand, and collides with neither.
- **Card status:** status is computed in memory from the stored fields and the probe results. It is never stored, so there is no status column to migrate.
- **Location limit:** the limit is 200 characters, from `card_fields.TEXT_LIMITS["location"]`.
- **The `moved` column:** migration 0008 adds `moved`, which records a time change, so the "Time changed" line survives later edits to the same session.
- **The purge keep rule:** the rule was first written as `recurrence = 'weekly'`. For a session with no recurrence that test is NULL, so `NOT (...)` was NULL and a non-recurring session could be kept past retention. The bug was found in a later check. The test uses the NULL-safe `IS`.
- **Elapsed time across a clock change:** two aware datetimes with the same zone subtract by wall clock, so an elapsed time across a DST change was an hour off. The time parser converts both values to UTC first.

## What the sources brief got wrong

This section compares the sources brief and its plan with what the design and the implementation decided. The design's deviations section for sources is the source for the first items. The others come from the implementation and its checks, and each one was checked against the code.

- **Source slots:** the prompt had one status source with an optional query. The design uses two independent slots, a host manager and a probe. `none` is no longer a query type. It means the probe slot is empty, and a probe-only card is allowed and shows "Not responding" on failure.
- **Query types:** the test servers are Bedrock, so a Java-only `minecraft` query was wrong for them. The query types are `minecraft_bedrock`, `minecraft_java` and `a2s`.
- **Probe details:** opt-in map, version and game mode details replace counts only.
- **Java names:** mcstatus builds the Java player sample into objects before panel code sees it, so the rule for Java is that the sample is discarded right after parse. For Bedrock and A2S the rule is that names are dropped at parse time.
- **Probe-failure fallback:** a running server whose probe fails past the grace period shows Ready without counts, and the admins get one DM.
- **Draft and publish:** cards start as drafts and appear in the games channel only when an admin publishes them.
- **Config names:** `PTERODACTYL_URL` and `PTERODACTYL_API_KEY` replace `PANEL_API_KEY`.
- **Key scope:** the key's real scope includes the Panel-forced `websocket.connect` permission, which allows reading the console. That was accepted, guarded by the path allowlist and its test, and is recorded as a residual risk.
- **Registry location:** the source registry is in its own module, `registry.py`, not in the base module. Placing it in the base module would make the base module import the plugins that import it back.
- **Suspended servers:** the Panel answers 409 on `/resources` for a suspended server, so the client falls back to the details endpoint to read the suspension flag. Any other 409 reads as unknown.
- **Name token:** the schema guard listed `name` as a forbidden column token. On 2026-11-02 the user decided that `name` alone is not personal data, because channel and map names use it. The token was removed, and every other token stays.
- **Community check:** a 403 and a 404 from `get_guild` both mean the bot is not in that community, and both get the same reply.
- **Alert flag:** `resolve` takes the persisted `alert_sent` flag, so the admin DM is sent at most once, even across a restart.
- **Oversized replies:** a probe reply longer than the raw limit is `malformed`. It is not truncated.
- **Location limit:** the location embed limit is 500 characters. A location is validated to 200 characters, and escaping can grow that text 2.5 times, so a 400-character limit would cut validated text.
- **Hosts:** an IPv6 zone id is refused in a host, and so is a host whose last label is all digits, because that label could be read as an IPv4 address.
- **Message deletes:** a MESSAGE_DELETE can race a post or an edit. The poller keeps a bounded set of remembered deletes, and it stores the rendered hash only if the message is still the same one.
- **Voice name refresh:** the refresh writes with a compare-and-set, so a concurrent admin change to the voice wins.

## What the roles and mentions brief got wrong

This section compares the roles and mentions brief and prompt with the design and with the first live run recorded in `docs/fluxer-notes.md` under "Live reaction checks". The design's "Out of date in the brief and the prompt" list is the source for the first four items. The others come from the live run.

- **Mention Roles:** the brief names a "Mention Roles" permission. Fluxer has no such permission. A role ping needs the role to be mentionable, or the bot to hold Mention Everyone.
- **Managed roles:** Fluxer has no managed roles, so the brief's checks for them have nothing to test.
- **Status unknown and Unavailable:** the brief's states remain in the resolver, and both refuse open requests.
- **Scheduling emoji:** the brief's calendar emoji (U+1F4C5) belongs to a later area. No code in the roles work reacts with it.
- **Role creation:** the create call ignores `mentionable`, so a role is created as not mentionable. The bot changes it with a second call, and reads the change back.
- **allowed_mentions shape:** the docs implied that `parse` together with `roles` is refused. Live, `{"parse": [], "roles": [...]}` was accepted, and the role was mentioned.
- **Reactor list:** the `/users` reply is a paged object with `items`, `has_more` and `next_after`, not a plain list.
- **last_message_id:** it does not go back down after the newest message is deleted. The board check therefore reads the newest surviving message with `messages?limit=1` and does not trust `last_message_id`.

## What the client brief got wrong

This section compares the client brief and its plan with what the investigation and the live run showed. The sources are the panel brief (a private design document kept outside this repository; its "Before any code" checks and build order step 1) and the client plan. The live results are in `docs/fluxer-notes.md`, recorded against server build 2026.1031.154542 and client build 2026.1017.133957. Where the brief is silent, the entry says so, and the assumption is attributed to the client plan's reading of Fluxer's documentation. That reading was not re-checked in this run.

### The green-oaks-bot client is not a clean base

- **Brief assumed:** the brief calls the client "working code" and says to extract its `fluxer/` layer into a shared package. The client plan treated it as a copy with small edits.
- **True:** green-oaks-bot's REST module imports its card-rendering helpers (`embed_colour` and `Reply`), and its render module imports Pillow. The layer was not self-contained.
- **Consequence:** the client build cut that seam. `reply_to_embed` went, `send_message` takes plain values, and `resolve_endpoints` takes plain values. Later work must not re-add the source bot's imports. `tests/test_repo_hygiene.py` enforces this.

### Snowflake length

- **Brief assumed:** the brief lists snowflake validation as something to carry over, without a length. The client plan says Fluxer documents snowflakes as at most 19 digits.
- **True:** the code accepts 1 to 25 digits (`src/fluxer_client/ids.py:10` `_SNOWFLAKE = re.compile(`). The database CHECK constraints in migration 0001 and the admin-id pattern in `config.py` use the same 25 bound. The live run did not test id length.
- **Consequence and recommendation:** do not tighten to 19 now. A looser bound only admits more digit strings, and the rejected value never reaches an error message. Tightening would have to change three places: `ids.py`, `config.py`, and the CHECK constraints in `0001_init.sql`. Migration 0001 must not be edited after release, so the CHECKs would need a new migration that rebuilds the STRICT tables. Record 19 as the documented maximum, and revisit with a migration only if Fluxer issues longer ids.

### Edit rate limit

- **Brief assumed:** the brief does not mention a rate limit. The client plan says Fluxer's documented edit limit applies to published messages in shared (announcement) channels.
- **True:** six rapid edits (values 0 to 5) of an ordinary message, with client retries off, all succeeded with no 429 (`docs/fluxer-notes.md`). Six edits prove nothing about the limit's size.
- **Consequence:** the client keeps its generic 429 retry in `FluxerREST.request` (`src/fluxer_client/rest.py:109` `async def request(`). The panel must not depend on edits being unlimited.

### Gateway intents

- **Brief assumed:** the brief lists reaction events among things to live-test. The client plan asked whether reaction events need intents.
- **True:** identify sends no intents, and reaction add and remove events arrived anyway, in guild and DM channels.
- **Consequence:** the gateway keeps identify without intents. The notes say guild `MESSAGE_CREATE` facts (`author.bot`, `member.roles`) were not re-observed in this run, so any work that depends on them must test them live first.

### Removing another user's reaction

- **Brief assumed:** the brief lists removing a user's reaction as a live-test item. The client plan says the removal works only in guild channels, so DM flows cannot reset reactions.
- **True:** removal was exercised only in a guild channel. `tools/live/reaction_remove.py` uses `LIVE_CHANNEL_ID`, and `check_safety` requires that channel to be in the guild. The DM case was never run. It is untested, not disproved.
- **Consequence:** the roles and sessions work must not depend on removing a reaction in a DM until a live test in a DM passes.

### Audit reason length

- **Brief assumed:** the brief does not mention audit reasons. The client plan says `X-Audit-Log-Reason` accepts 512 characters.
- **True:** the live Activity Log showed the reason text (`fluxer panel live test`) for both the add and the remove. The 512 limit was not tested.
- **Consequence:** the 128-character cap (`src/fluxer_client/rest.py:48` `REASON_MAX = 128`) is a local choice, and it is safe to keep. Every guild admin can read the reason, so reasons must be fixed text, which `_check_reason` enforces.

### PATCH with content null

- **Brief assumed:** the brief does not mention it. The client plan treated `content: null` as an edit option.
- **True:** the call was accepted. The returned content is an empty string, and the embed is kept. The behaviour is undocumented.
- **Consequence:** `rest.py` uses the `UNSET` sentinel (`src/fluxer_client/rest.py:36` `UNSET: Final = Unset.UNSET`), so "not given" is never sent as null. To change only the embed, omit `content`. Never send `content: null` by accident, because it erases the text.

### Hierarchy refusal and missing permission

- **Brief assumed:** the brief lists "role allowlist and hierarchy" as the highest-risk review item (the panel brief, roles section).
- **True:** a hierarchy refusal and a missing-permission refusal both return 403 with code `MISSING_PERMISSIONS`.
- **Consequence:** the client cannot tell them apart from the error. The roles work must check the role hierarchy before the call, not by reading the error.

### Unicode emoji shape

- **Brief assumed:** the brief's reaction buttons (`U+25B6 U+FE0F`, `U+1F64B`, `U+1F4C5`, `U+1F514`) are unicode emoji. It does not say what the events look like.
- **True:** a unicode emoji has no `id` key at all. It is not `id: null`.
- **Consequence:** the parser handles the missing key, and `encode_emoji` percent-encodes unicode (`src/fluxer_client/rest.py:63` `return quote(emoji, safe="")`). Matching a reaction to a button must compare names, not ids.

### DM reactions

- **Brief assumed:** the brief says reactions act as buttons and that DM flows stand in for modals. It does not say what DM reaction events carry.
- **True:** DM reactions have no `guild_id` and no `member`, so there are no roles. They carry an undocumented 32-character `session_id`.
- **Consequence:** DM reactions cannot be role-gated, so treat DMs as having no guild roles. The DM `session_id` is not parsed into any event. The reaction dataclasses have no field for it, and the reaction parser builds them from named fields only (`src/fluxer_client/events.py:182` `return ReactionAdd(`). Panel code never sees it. Any future parser that reads it must keep it `repr=False` and must not log it.

### Bulk reaction events

- **Brief assumed:** the client plan asked for the `MESSAGE_REACTION_ADD_MANY` shape.
- **True:** it was not observed. The live run also did not observe `MESSAGE_REACTION_REMOVE_ALL` or `MESSAGE_REACTION_REMOVE_EMOJI`.
- **Consequence:** `parse` returns `None` for `ADD_MANY` without logging, so a bulk add is silently dropped (`src/fluxer_client/events.py:256` `MESSAGE_REACTION_ADD_MANY`). Capture the shape before any feature depends on bulk reactions.

### Event parser

- **Brief assumed:** the client plan anticipated event shape corrections from the roles live review.
- **True:** the live run matched the parser, and no parser change was needed (`docs/fluxer-notes.md`).
- **Consequence:** the fixtures in `tests/test_events.py` reproduce the observed shapes and are the baseline. Re-run the live scripts whenever the server version changes.

### Interactive live scripts need a terminal

- **Brief assumed:** the client plan did not say how the live scripts would take input.
- **True:** `reaction_remove.py` waits for Enter on stdin. Run from Claude Code's `!` prompt, stdin is closed, and the script exits with `EOFError` before the permission step.
- **Consequence:** live scripts run in a real terminal. `wait_for_enter` in `tools/live/_live.py` reads stdin in a daemon thread, so Ctrl+C still exits with status 130.
