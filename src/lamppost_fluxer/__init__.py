# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""LampPost: the Fluxer adapter (cards, sessions, polls)."""

from lamppost.logs import register_id_keys

# Chat vocabulary: these keys name Fluxer ids, so only the adapter may log them. Importing this package allows them.
register_id_keys(("guild_id", "channel_id", "message_id", "user_id", "role_id"))
