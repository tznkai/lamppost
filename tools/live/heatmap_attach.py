# SPDX-FileCopyrightText: 2026 K. Chen
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Hand-run live check: does a multipart edit attach the weekly heatmap, does a JSON edit keep it, and does a
multipart post attach an image.

Run from the project root: .venv/bin/python tools/live/heatmap_attach.py (needs .env; not run by CI).

Steps, all in LIVE_CHANNEL_ID of the private guild:
  1. Post a test message.
  2. Multipart-edit it with a PNG and attachments=[{"id": 0, "filename": "heatmap.png"}]. The PNG is drawn by
     lamppost_draw, or a fixed 1x1 PNG when Pillow is missing.
  3. Read the message back and check that heatmap.png is attached.
  4. JSON-edit its content. No attachments are passed, so none are sent.
  5. Read it back and check that heatmap.png is still attached.
  6. Post a separate image message with a multipart POST, and read it back to check its attachment.
  7. ATTACH_FILES is not checked here. _live does not read channel permissions, and this script may not change them.
  8. Delete both test messages, even when a step failed.

Not covered live: the fallback when the bot lacks ATTACH_FILES in a channel. Reproducing a refused upload needs a
second channel without that permission, and this script must not change channel permissions, so that path is
covered only by the fake REST tests in tests/test_report_sink.py.

check_safety keeps the run to the private guild. Every line goes through out(), which redacts the token and the ids.
"""
from __future__ import annotations

import base64
from typing import Any

from _live import Redactor, Results, live, main, out
from fluxer_client.rest import FluxerHTTPError

FILENAME = "heatmap.png"
CONTENT_TYPE = "image/png"
ATTACHMENTS: list[dict[str, object]] = [{"id": 0, "filename": FILENAME}]
NO_MENTIONS = {"parse": []}
FALLBACK_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4//8/AAX+Av4N70a4AAAAAElFTkSuQmCC"
)
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def sample_png() -> tuple[bytes, str]:
    """A heatmap drawn by lamppost_draw, with the same labels the bot uses, or the fixed 1x1 PNG when Pillow is
    missing. Returns the bytes and a short description of how they were made."""
    from lamppost.stats.template import Block
    from lamppost.views import WeeklyReport
    from lamppost_draw import DrawUnavailable, HeatmapLabels, available, render_heatmap
    from lamppost_fluxer import text

    if not available():
        return FALLBACK_PNG, "fixed 1x1 PNG (Pillow missing)"
    report = WeeklyReport(
        server_id=0, title="", week_start="2000-01-03", blocks=(Block(start_slot=0, end_slot=96),),
        cells=tuple((1.0,) for _ in range(7)), busiest=(0, 0), peak=1, hours_played=1.0, insufficient_data=False,
    )
    labels = HeatmapLabels(weekdays=tuple(text.HEATMAP_WEEKDAYS[day] for day in DAYS),
                           no_data=text.HEATMAP_NO_DATA, legend=text.HEATMAP_LEGEND)
    try:
        return render_heatmap(report, labels), "drawn by lamppost_draw"
    except DrawUnavailable:
        return FALLBACK_PNG, "fixed 1x1 PNG (Pillow missing)"


def attachment_names(message: Any) -> list[str]:
    """The filenames of a message's attachments. Ids are never printed."""
    if not isinstance(message, dict) or not isinstance(message.get("attachments"), list):
        return []
    return [entry["filename"] for entry in message["attachments"]
            if isinstance(entry, dict) and isinstance(entry.get("filename"), str)]


async def step(res: Results, redactor: Redactor, name: str, call: Any) -> Any:
    """Runs one REST call. A Fluxer error is a FAIL with its status and code. Returns the reply, or None on a FAIL."""
    try:
        reply = await call()
    except FluxerHTTPError as exc:
        res.fail(name, f"HTTP {exc.status} {exc.code}")
        return None
    if not isinstance(reply, dict):
        res.fail(name, f"unexpected reply; shape {redactor.shape(reply)}")
        return None
    res.ok(name)
    return reply


async def read_back(rest: Any, res: Results, name: str, channel: str, message_id: str) -> None:
    """GETs the message and checks that heatmap.png is among its attachments."""
    try:
        message = await rest.get_message(channel, message_id)
    except FluxerHTTPError as exc:
        res.fail(name, f"read failed: HTTP {exc.status} {exc.code}")
        return
    names = attachment_names(message)
    if FILENAME in names:
        res.ok(name)
    else:
        res.fail(name, f"heatmap.png not attached; attachments {names}")


async def run() -> Results:
    async with live(gateway=False) as lv:
        res = Results(lv.redactor)
        rest, redactor = lv.rest, lv.redactor
        channel = lv.env["LIVE_CHANNEL_ID"]
        png, how = sample_png()
        out(redactor, f"image: {how}, {len(png)} bytes")
        made: list[str] = []
        try:
            try:
                sent = await rest.send_message(channel, content="heatmap attach test v0")
            except FluxerHTTPError as exc:
                res.fail("post test message", f"HTTP {exc.status} {exc.code}")
                return res
            mid = str(sent["id"])
            redactor.label(mid, "message")
            made.append(mid)

            # 2. Multipart edit of the test message.
            await step(res, redactor, "multipart edit with heatmap.png",
                       lambda: rest.edit_message(channel, mid, file=(FILENAME, png, CONTENT_TYPE),
                                                 attachments=ATTACHMENTS, allowed_mentions=NO_MENTIONS))
            # 3. Read back after the multipart edit.
            await read_back(rest, res, "read back after multipart edit", channel, mid)
            # 4. JSON edit of the content. No attachments are passed, so none are sent.
            await step(res, redactor, "JSON content edit",
                       lambda: rest.edit_message(channel, mid, content="heatmap attach test v1"))
            # 5. Read back after the JSON edit.
            await read_back(rest, res, "read back after JSON edit keeps heatmap.png", channel, mid)
            # 6. Separate image message from a multipart post.
            image = await step(res, redactor, "multipart post with heatmap.png",
                               lambda: rest.send_message(channel, file=(FILENAME, png, CONTENT_TYPE),
                                                         allowed_mentions=NO_MENTIONS))
            if image is not None:
                image_id = str(image["id"])
                redactor.label(image_id, "message")
                made.append(image_id)
                await read_back(rest, res, "read back after multipart post", channel, image_id)
            # 7. ATTACH_FILES is not checked here: see the docstring.
        finally:
            # 8. Delete the test messages, whatever happened above.
            for message_id in made:
                try:
                    await rest.delete_message(channel, message_id)
                except FluxerHTTPError as exc:
                    res.fail("delete test message", f"HTTP {exc.status} {exc.code}")
                else:
                    out(redactor, "deleted test message")
        return res


if __name__ == "__main__":
    main(run)
