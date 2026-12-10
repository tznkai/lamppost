# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fluxer-side card field checks: snowflakes, channel links, subscription options, and the refusal reply.

The chat-neutral validators live in `lamppost.domain.card_fields` and are re-exported here, so callers keep one import.
`manager` and `probe` check the configured sources as well.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from fluxer_client.ids import is_snowflake
from lamppost.domain import card_fields as core_fields
from lamppost.domain import subscriptions
from lamppost.domain.card_fields import (  # noqa: F401
    SUFFIX_MARKS,
    SUFFIX_MAX,
    TEXT_LIMITS,
    address,
    host,
    int_range,
    port,
    show,
    slug,
    suffix,
    text_value,
    yes_no,
)
from lamppost.domain.cards import CardFieldError
from lamppost_fluxer import text
from lamppost_fluxer.render import CHANNEL_LINK_RE
from lamppost_sources.registry import Sources, known_manager_kinds

SORT_RANGE = (0, 9999)
SEATS_RANGE = (1, 999)

# The slot fields, three of each kind, and the (kind, slot) each one writes. The kinds are cards.SLOT_KIND_TABLES'
# keys, and the slots are the store's, so no input picks a table or a slot. text_channel was text_channel1.
SLOT_FIELDS = {
    "voice": ("voice", 1), "voice2": ("voice", 2), "voice3": ("voice", 3),
    "text_channel": ("text_channel", 1), "text_channel2": ("text_channel", 2), "text_channel3": ("text_channel", 3),
    "address": ("address", 1), "address2": ("address", 2), "address3": ("address", 3),
}
# Each slot's optional suffix, and each address slot's public flag.
SUFFIX_FIELDS = {f"{name}_suffix": kind_slot for name, kind_slot in SLOT_FIELDS.items()}
PUBLIC_FIELDS = {"address_public": 1, "address2_public": 2, "address3_public": 3}
# The old name of text_channel. It is refused with a hint, never read as an alias.
RENAMED_FIELDS = {"text_channel1": "text_channel"}
# Every field name a validator may name in a refusal. A refusal for any other name uses a fixed label instead.
FIELD_NAMES = frozenset({"title", "description", "join", "first_time", "sort", "seats", "location", "manager",
                         "probe", "show", "follow_role", "play_now_channel", "slug",
                         *SLOT_FIELDS, *SUFFIX_FIELDS, *PUBLIC_FIELDS})
# The {limit} each length refusal names.
_LENGTH_LIMITS = {**TEXT_LIMITS, **dict.fromkeys(SUFFIX_FIELDS, SUFFIX_MAX)}
_SNOWFLAKE = re.compile(r"[1-9][0-9]{0,24}")          # same shape as config._ADMIN_ID


def snowflake(field: str, value: str) -> str:
    if not _SNOWFLAKE.fullmatch(value):
        raise CardFieldError(field, "snowflake")
    return value


def channel_target(field: str, value: str) -> tuple[str, str]:
    """A channel target for `field`: `<community id> <channel id>`, or a pasted channel link. A refusal names `field`."""
    stripped = value.strip()
    link = CHANNEL_LINK_RE.fullmatch(stripped)
    if link is not None:
        guild_id, channel_id = link.group(1), link.group(2)
    else:
        parts = stripped.split()
        if len(parts) != 2:
            raise CardFieldError(field, "channel_target")
        guild_id, channel_id = parts
    return snowflake(field, guild_id), snowflake(field, channel_id)


SUBSCRIPTION_OPTION_KEYS = frozenset({"mode", "channel", "role"})


@dataclass(frozen=True)
class SubOptions:
    """The `key=value` options of `!card subscribe`. Each is None when it was not given."""
    mode: str | None = None
    channel: str | None = None   # a channel link or a bare channel id, checked by the command
    role: str | None = None      # a role id


def subscription_options(tokens: Sequence[str]) -> tuple[list[str], SubOptions] | None:
    """Splits the `key=value` tokens off a subscribe command. Returns the other tokens (the target) and the options, or
    None when a token is an unknown key, a repeated key, an empty value, a mode that is not a subscription mode, or a
    role that is not a snowflake. The target tokens are returned unchanged."""
    rest: list[str] = []
    values: dict[str, str] = {}
    for token in tokens:
        key, sep, value = token.partition("=")
        if not sep:
            rest.append(token)
            continue
        key = key.lower()
        if key not in SUBSCRIPTION_OPTION_KEYS or key in values or not value:
            return None
        values[key] = value.lower() if key == "mode" else value
    mode = values.get("mode")
    if mode is not None and mode not in subscriptions.MODES:
        return None
    role = values.get("role")
    if role is not None and not is_snowflake(role):
        return None
    return rest, SubOptions(mode=mode, channel=values.get("channel"), role=role)


def local_channel_value(value: str) -> tuple[str | None, str]:
    """A `channel=` value: a channel link gives its community and channel, a bare id gives the channel only."""
    stripped = value.strip()
    link = CHANNEL_LINK_RE.fullmatch(stripped)
    if link is not None:
        return snowflake("channel", link.group(1)), snowflake("channel", link.group(2))
    return None, snowflake("channel", stripped)


def manager(value: str, sources: Sources) -> tuple[str, str]:
    kind, ref = core_fields.manager(value, known_manager_kinds())
    configured = sources.managers.get(kind)
    if configured is None:
        raise CardFieldError("manager", "not_configured")
    return kind, configured.validate_ref(ref)


def probe(value: str, sources: Sources) -> tuple[str, str, int]:
    return core_fields.probe(value, sources.probes.keys())


def refusal_reply(err: CardFieldError) -> str:
    """The reply for a refused field: the field name and the rule text, never the value. A field name outside
    FIELD_NAMES is replaced by a fixed label, so no text from the input can reach the reply through it."""
    field = err.field if err.field in FIELD_NAMES else text.FIELD_FALLBACK
    rule = text.RULES[err.rule].format(limit=_LENGTH_LIMITS.get(field, 0))
    return text.FIELD_ERROR.format(field=field, rule=rule)
