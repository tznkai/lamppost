# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Chat-neutral validators for card fields. Each returns the normalised value or raises CardFieldError(field, rule).

No validator puts the value it was given into its error, so a refusal names the field and the rule only. The Fluxer
adapter (`lamppost_fluxer.card_fields`) adds the channel-link and subscription parsers and the refusal wording.
"""

from __future__ import annotations

import ipaddress
import re
import unicodedata
from collections.abc import Collection

from lamppost.domain.cards import SHOW_ITEMS, CardFieldError

TEXT_LIMITS = {"title": 200, "description": 1000, "join": 1000, "first_time": 1000, "location": 200}
SUFFIX_MAX = 20
# A suffix may hold Unicode letters and decimal digits, the space, and these marks. Everything else is refused.
SUFFIX_MARKS = " -+.'"
_SLUG = re.compile(r"[a-z0-9-]{1,32}")
_LABEL = re.compile(r"(?!-)[A-Za-z0-9-]{1,63}(?<!-)")
_PORT = re.compile(r"[0-9]{1,5}")
_INT = re.compile(r"[0-9]{1,9}")
_BRACKETED = re.compile(r"\[([^\]\s]+)\]:([0-9]{1,5})")
_SPACES = re.compile(r" {2,}")
# Bidirectional overrides and isolates, written as escapes so no invisible character sits in the source.
_BIDI = frozenset("\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")


def text_value(field: str, value: str) -> str:
    cleaned = value.strip()
    if not 1 <= len(cleaned) <= TEXT_LIMITS[field]:
        raise CardFieldError(field, "length")
    if any(unicodedata.category(ch) == "Cc" or ch in _BIDI for ch in cleaned):
        raise CardFieldError(field, "control")
    return cleaned


def suffix(field: str, value: str) -> str:
    """A slot's suffix: composed to NFC, trimmed of spaces, internal runs of spaces collapsed, then 1 to SUFFIX_MAX
    characters of Unicode letters, decimal digits and SUFFIX_MARKS. Only the space is trimmed, so a newline at either
    end is refused with the rest. The render escapes it again, as a second layer."""
    cleaned = _SPACES.sub(" ", unicodedata.normalize("NFC", value).strip(" "))
    if not 1 <= len(cleaned) <= SUFFIX_MAX:
        raise CardFieldError(field, "length")
    if not all(_suffix_char(ch) for ch in cleaned):
        raise CardFieldError(field, "suffix_chars")
    return cleaned


# Letters (category Lo) that render as blank space: the Hangul fillers. A suffix of them would look empty.
_BLANK_LETTERS = frozenset(chr(code) for code in (0x115F, 0x1160, 0x3164, 0xFFA0))


def _suffix_char(ch: str) -> bool:
    if ch in _BLANK_LETTERS:
        return False
    category = unicodedata.category(ch)
    return category.startswith("L") or category == "Nd" or ch in SUFFIX_MARKS


def slug(value: str) -> str:
    if not _SLUG.fullmatch(value):
        raise CardFieldError("slug", "slug")
    return value


def _plain_ip(value: str) -> bool:
    """An IP address with no zone id. A zone id is free text that a reply could carry, so `%` is never accepted."""
    if "%" in value:
        return False
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return False
    return True


def host(field: str, value: str) -> str:
    if _plain_ip(value):
        return value
    labels = value.split(".")
    # A name whose last label is all digits can be read as a dotted IPv4 address, so it is refused.
    if len(value) > 253 or not all(_LABEL.fullmatch(label) for label in labels) or labels[-1].isdigit():
        raise CardFieldError(field, "host")
    return value


def port(field: str, value: str) -> int:
    if not _PORT.fullmatch(value) or not 1 <= int(value) <= 65535:
        raise CardFieldError(field, "port")
    return int(value)


def address(value: str, field: str = "address") -> tuple[str, int]:
    """An address slot's `host:port`. A refusal names `field`, the slot's own name."""
    stripped = value.strip()
    if stripped.startswith("["):
        match = _BRACKETED.fullmatch(stripped)
        if match is None:
            raise CardFieldError(field, "address")
        if not _plain_ip(match.group(1)):
            raise CardFieldError(field, "host")
        host_part, port_part = match.group(1), match.group(2)
    else:
        if stripped.count(":") != 1:
            raise CardFieldError(field, "address")
        host_part, port_part = stripped.split(":")
    return host(field, host_part), port(field, port_part)


def int_range(field: str, value: str, lo: int, hi: int) -> int:
    if not _INT.fullmatch(value) or not lo <= int(value) <= hi:
        raise CardFieldError(field, "range")
    return int(value)


def yes_no(field: str, value: str) -> bool:
    lowered = value.strip().lower()
    if lowered not in ("yes", "no"):
        raise CardFieldError(field, "yes_no")
    return lowered == "yes"


def show(value: str) -> tuple[str, ...]:
    lowered = value.strip().lower()
    if lowered == "none":
        return ()
    items = [item.strip() for item in lowered.split(",")]
    if any(item not in SHOW_ITEMS for item in items):
        raise CardFieldError("show", "show_item")
    return tuple(item for item in SHOW_ITEMS if item in items)


def manager(value: str, kinds: Collection[str]) -> tuple[str, str]:
    """Splits `<kind> <ref>` and checks the kind. The ref is returned unvalidated: the caller checks it with the
    configured plugin, which only the caller holds."""
    parts = value.split(maxsplit=1)
    if len(parts) != 2:
        raise CardFieldError("manager", "manager_format")
    kind, ref = parts
    if kind not in kinds:
        raise CardFieldError("manager", "unknown_kind")
    return kind, ref


def probe(value: str, kinds: Collection[str]) -> tuple[str, str, int]:
    parts = value.split()
    if len(parts) != 3:
        raise CardFieldError("probe", "probe_format")
    kind, host_part, port_part = parts
    if kind not in kinds:
        raise CardFieldError("probe", "unknown_kind")
    return kind, host("probe", host_part), port("probe", port_part)
