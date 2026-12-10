# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The web process's logging: the core's JSON setup, plus a filter on aiohttp's loggers. aiohttp logs a malformed
request with the peer address and the request bytes, and an unhandled error with its traceback, so its records cannot
meet the log contract as they are. The filter keeps each record's level and replaces its text with one fixed event."""

from __future__ import annotations

import logging
from typing import TextIO

from lamppost.logs import FIELDS_ATTR, clean_fields, setup_logging

PROTOCOL_EVENT = "web_protocol_error"


class ProtocolRecordFilter(logging.Filter):
    """Rewrites every record from the aiohttp logger tree to `web_protocol_error`, with the exception's type name as
    its reason. The message, its arguments, the traceback and the stack are dropped, so nothing the client sent or the
    peer address can reach the output. The level stays as aiohttp logged it."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.name != "aiohttp" and not record.name.startswith("aiohttp."):
            return True
        reason = record.exc_info[0].__name__ if record.exc_info and record.exc_info[0] is not None else "log"
        record.msg = PROTOCOL_EVENT
        record.args = ()
        record.exc_info = None
        record.exc_text = None
        record.stack_info = None
        setattr(record, FIELDS_ATTR, clean_fields({"reason": reason}))
        return True


def configure_logging(level: str, stream: TextIO | None = None) -> logging.Handler:
    """The web process's logging setup: setup_logging with the protocol filter on its handler. Returns the handler."""
    handler = setup_logging(level, [], stream)
    handler.addFilter(ProtocolRecordFilter())
    return handler
