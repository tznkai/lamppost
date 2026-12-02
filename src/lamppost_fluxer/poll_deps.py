# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The poll use-case bundle for this adapter. It takes the admins, the settings and the channel each scope posts in from
the configuration, and the binding check from `bindings`. Callers that only close polls pass no configuration: the close
path needs none of it."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from lamppost.domain.dm_backoff import DmBackoff
from lamppost.domain.locks import CardLocks
from lamppost.store.db import Database
from lamppost.usecases import polls as uc
from lamppost_fluxer import bindings
from lamppost_fluxer.admin import admins_of
from lamppost_fluxer.config import Config
from lamppost_fluxer.scope import scope_target


def make_deps(*, db: Database, locks: CardLocks, chat: Any, clock: Callable[[], float],
              config: Config | None = None, backoff: DmBackoff | None = None,
              kick: Callable[[], None] | None = None, checked_target: Any = None, publish: Any = None) -> uc.Deps:
    """The core's poll bundle. `config` supplies the settings, the admins and the scope channels; without it the bundle
    can close and read polls but not start, vote or change them. `checked_target` (the pre-lock channel check, which
    needs REST) and `publish` (the 📅 session) are the adapter's, and only starting a poll and scheduling need them."""
    optional: dict[str, Any] = {}
    if config is not None:
        optional["settings"] = uc.PollSettings(
            length_seconds=config.poll_length_seconds, max_length_seconds=config.poll_max_length_seconds,
            ballot_size=config.poll_ballot_size, max_recipients=config.poll_max_recipients,
            reminders=config.poll_reminder, tz=config.session_time_zone)
        optional["admins"] = admins_of(config)
        optional["channel_for"] = lambda card, scope: scope_target(card, config, scope)
    if checked_target is not None:
        optional["checked_target"] = checked_target
    if publish is not None:
        optional["publish"] = publish
    if kick is not None:
        optional["kick"] = kick
    return uc.Deps(db=db, locks=locks, chat=chat, clock=clock, is_shown=bindings.is_bound_poll, backoff=backoff,
                   **optional)
