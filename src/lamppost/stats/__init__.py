# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Player statistics: maths over samples, buckets, the grid and the weekly report. The package reads no clock, network or
file. Its store functions take a connection the caller opened inside its own transaction and run SQL on that only."""
