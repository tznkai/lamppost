# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Chat-neutral use cases. Each one changes state in one transaction under the card's lock, then shows the result
through the chat port. They return `Done` or `Refused`, a reason key the adapter maps to its own wording."""
