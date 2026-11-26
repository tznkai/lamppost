# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""`python -m fluxer_panel [run|purge]`: the pre-LampPost entry point, kept so existing deployments start unchanged."""

import sys

from lamppost_fluxer.__main__ import main

if __name__ == "__main__":
    sys.exit(main(deprecated_entry=True))
