"""The bridge's side of the instant signal: hears at once that a command is waiting.

Home Command sends an empty "look" message over Supabase Realtime after it saves a
command. The bridge then asks Home Command for its commands as it always does, so
this line never carries anything to act on. Without it, the regular asking goes on.
https://supabase.com/docs/guides/realtime/protocol
"""

from __future__ import annotations

import asyncio
from contextlib import suppress
from typing import Any, Callable
from urllib.parse import quote

import aiohttp

HEARTBEAT_SECONDS = 20.0
# Every heartbeat is answered, so a longer silence means that the line is dead.
SILENCE_SECONDS = 45.0


def live_line(value: Any) -> dict[str, str] | None:
    """What Home Command said about the line, if it is complete."""
    if not isinstance(value, dict):
        return None
    line = {name: value.get(name) for name in ("url", "key", "topic")}
    if not all(isinstance(item, str) and item for item in line.values()):
        return None
    return line if line["url"].startswith(("https://", "http://")) else None


async def listen(
    session: aiohttp.ClientSession,
    line: dict[str, str],
    on_signal: Callable[[], None],
) -> None:
    """Calls `on_signal` for every signal. Raises when the line is refused or lost."""
    channel = f"realtime:{line['topic']}"
    address = (
        "ws" + line["url"].rstrip("/").removeprefix("http")
        + f"/realtime/v1/websocket?apikey={quote(line['key'], safe='')}&vsn=1.0.0"
    )
    async with session.ws_connect(address) as socket:
        await socket.send_json({
            "topic": channel,
            "event": "phx_join",
            "payload": {
                "config": {
                    "broadcast": {"ack": False, "self": False},
                    "presence": {"enabled": False},
                    "postgres_changes": [],
                    "private": False,
                }
            },
            "ref": "1",
            "join_ref": "1",
        })

        async def beat() -> None:
            ref = 1
            while True:
                await asyncio.sleep(HEARTBEAT_SECONDS)
                ref += 1
                await socket.send_json(
                    {"topic": "phoenix", "event": "heartbeat", "payload": {}, "ref": str(ref)}
                )

        heartbeat = asyncio.create_task(beat())
        try:
            while True:
                message = await socket.receive(timeout=SILENCE_SECONDS)
                if message.type != aiohttp.WSMsgType.TEXT:
                    raise RuntimeError("the line was closed")
                content = message.json()
                if not isinstance(content, dict) or content.get("topic") != channel:
                    continue
                event = content.get("event")
                payload = content.get("payload")
                payload = payload if isinstance(payload, dict) else {}
                if event == "phx_reply":
                    if payload.get("status") != "ok":
                        raise RuntimeError("the line was refused")
                    # Catches a command that came while there was no line.
                    on_signal()
                elif event == "broadcast" and payload.get("event") == "look":
                    on_signal()
                elif event in {"phx_error", "phx_close"}:
                    raise RuntimeError("the channel was closed")
        finally:
            heartbeat.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await heartbeat
