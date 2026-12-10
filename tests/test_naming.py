# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""User-facing names say LampPost (lamppost.AC1.5).

The old product name survives only in the README's v0.6.0 upgrade notes and the release notes below them.
Literals are built from parts, so this file carries none of the phrases it checks for.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
README = PROJECT / "README.md"
THIS_FILE = "tests/test_naming.py"
OLD_NAME = " ".join(["fluxer", "activity", "panel"])
OLD_PHRASE = " ".join(["activity", "panel"])
PHRASES = (OLD_NAME, OLD_PHRASE)
RELEASE_HEADING = "### v0.6.0"


def tracked_text_files() -> list[str]:
    listing = subprocess.run(["git", "-C", str(PROJECT), "ls-files", "-z"], capture_output=True, check=True,
                             timeout=60).stdout
    names = [name for name in listing.decode("utf-8", "surrogateescape").split("\0") if name]
    return [name for name in names if name != THIS_FILE]


def _has_phrase(text: str) -> bool:
    lowered = text.lower()
    return any(phrase in lowered for phrase in PHRASES)


def test_old_name_appears_only_in_the_v0_6_0_release_notes():
    offenders = []
    for name in tracked_text_files():
        try:
            text = (PROJECT / name).read_text("utf-8")
        except UnicodeDecodeError:
            continue
        if name == "README.md":
            lines = text.splitlines()
            start = lines.index(RELEASE_HEADING)
            # Notes for v0.6.0 and older releases sit below the v0.6.0 heading. Everything above it is current text.
            current = "\n".join(lines[:start])
            if _has_phrase(current):
                offenders.append(name)
        elif _has_phrase(text):
            offenders.append(name)
    assert offenders == [], f"the old product name may only appear in README release notes: {offenders}"


def test_readme_first_heading_is_lamppost():
    first_heading = next(line for line in README.read_text("utf-8").splitlines() if line.startswith("# "))
    assert first_heading == "# LampPost"
