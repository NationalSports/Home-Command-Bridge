"""The bridge against a pretend Home Assistant, Home Command and Supabase Realtime."""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path

BRIDGE_DIRECTORY = Path(__file__).resolve().parents[1] / "home_command_bridge"
sys.path.insert(0, str(BRIDGE_DIRECTORY))

try:
    import aiohttp
    from aiohttp import web
except ImportError:  # pragma: no cover
    aiohttp = None
else:
    import bridge as bridge_module
    import live_line

TOPIC = "torch-test"


@unittest.skipIf(aiohttp is None, "aiohttp is not installed")
class BridgeConnectionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.ha_sockets: list = []
        self.lines: list = []
        self.calls: list = []
        self.queue: list = []
        self.acks: list = []
        self.states: list = []
        self.asked = 0
        self.ha_open = True
        self.offer_line = True
        self.refuse_line = False
        app = web.Application()
        app.router.add_get("/core/websocket", self.home_assistant)
        app.router.add_get("/realtime/v1/websocket", self.realtime)
        app.router.add_get("/api/bridge/relay/commands", self.commands)
        app.router.add_post("/api/bridge/relay/commands/ack", self.ack)
        app.router.add_post("/api/bridge/relay/state", self.state)
        self.runner = web.AppRunner(app, shutdown_timeout=0.1)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.url = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        for name, value in {
            "CREDENTIALS_PATH": Path(folder.name) / "credentials.json",
            "OPTIONS_PATH": Path(folder.name) / "options.json",
            "CORE_WEBSOCKET_URL": self.url.replace("http", "ws") + "/core/websocket",
        }.items():
            old = getattr(bridge_module, name)
            setattr(bridge_module, name, value)
            self.addCleanup(setattr, bridge_module, name, old)
        self.bridge = bridge_module.HomeCommandBridge()
        self.bridge.base_url = self.url + "/"
        self.bridge.sync_domains = {"light"}
        self.bridge.credentials = {"homeId": "home", "bridgeRelaySecret": "secret"}
        self.bridge.log.disabled = True
        self.tasks: list = []

    async def asyncTearDown(self) -> None:
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        if self.bridge.http:
            await self.bridge.http.close()
        await self.runner.cleanup()

    async def start(self, *loops: str) -> None:
        self.bridge.http = aiohttp.ClientSession()
        self.tasks = [asyncio.create_task(getattr(self.bridge, loop)()) for loop in loops]

    async def until(self, condition, patience: float = 5) -> None:
        async with asyncio.timeout(patience):
            while not condition():
                await asyncio.sleep(0.01)

    # The pretend servers

    async def home_assistant(self, request):
        if not self.ha_open:
            return web.Response(status=502)
        socket = web.WebSocketResponse()
        await socket.prepare(request)
        await socket.send_json({"type": "auth_required"})
        await socket.receive_json()
        await socket.send_json({"type": "auth_ok"})
        self.ha_sockets.append(socket)
        async for message in socket:
            command = message.json()
            result = {}
            if command["type"] == "get_states":
                result = [{"entity_id": "light.a", "state": "off", "attributes": {}}]
            elif "registry" in command["type"]:
                result = []
            elif command["type"] == "call_service":
                self.calls.append((command["service"], asyncio.get_running_loop().time()))
            await socket.send_json({"id": command["id"], "type": "result", "success": True, "result": result})
        return socket

    async def realtime(self, request):
        socket = web.WebSocketResponse()
        await socket.prepare(request)
        join = await socket.receive_json()
        status = "error" if self.refuse_line else "ok"
        await socket.send_json({
            "topic": join["topic"], "event": "phx_reply", "ref": join["ref"],
            "payload": {"status": status, "response": {}},
        })
        self.lines.append((socket, join))
        async for _ in socket:
            pass
        return socket

    async def commands(self, _request):
        self.asked += 1
        commands, self.queue = self.queue, []
        live = {"url": self.url, "key": "public", "topic": TOPIC} if self.offer_line else None
        return web.json_response({"commands": commands, "live": live})

    async def ack(self, request):
        self.acks.append(await request.json())
        return web.json_response({})

    async def state(self, request):
        self.states.append((await request.json(), asyncio.get_running_loop().time()))
        return web.json_response({})

    def tap(self, number: int = 1) -> None:
        self.queue.append({"id": f"tap-{number}", "domain": "light", "service": "turn_on"})

    async def signal(self) -> None:
        await self.lines[-1][0].send_json({
            "topic": f"realtime:{TOPIC}", "event": "broadcast", "ref": None,
            "payload": {"type": "broadcast", "event": "look", "payload": {}},
        })

    # Reconnecting

    async def test_reconnects_after_home_assistant_restarts(self) -> None:
        await self.start("home_assistant_loop")
        await self.until(self.bridge.ha_connected.is_set)
        self.ha_open = False
        await self.ha_sockets[0].close()
        await self.until(lambda: not self.bridge.ha_connected.is_set())
        self.ha_open = True
        await self.until(self.bridge.ha_connected.is_set)
        self.assertEqual(len(self.ha_sockets), 2)
        await self.bridge.ha.command({"type": "call_service", "service": "turn_on"})
        self.assertEqual(len(self.calls), 1)

    async def test_sends_no_old_states_while_home_assistant_is_away(self) -> None:
        await self.start("home_assistant_loop", "state_loop")
        await self.until(lambda: self.states)
        self.ha_open = False
        await self.ha_sockets[0].close()
        await self.until(lambda: not self.bridge.ha_connected.is_set())
        sent = len(self.states)
        self.bridge.dirty.set()
        await asyncio.sleep(1.5)
        self.assertEqual(len(self.states), sent)

    async def test_a_command_waits_out_a_short_restart_but_not_a_long_one(self) -> None:
        self.bridge.http = aiohttp.ClientSession()
        now = asyncio.get_running_loop().time()
        late = now - bridge_module.COMMAND_PATIENCE_SECONDS
        await self.bridge.execute_command({"id": "old", "domain": "light", "service": "turn_on"}, late)
        self.assertEqual(self.acks[0]["status"], "failed")
        self.assertIn("not answering", self.acks[0]["error"])

        waiting = asyncio.create_task(
            self.bridge.execute_command({"id": "new", "domain": "light", "service": "turn_on"}, now)
        )
        self.tasks = [waiting, asyncio.create_task(self.bridge.home_assistant_loop())]
        await asyncio.wait_for(waiting, 5)
        self.assertEqual(self.acks[1]["status"], "completed")

    # The instant signal

    async def test_a_signal_brings_a_tap_to_the_house_at_once(self) -> None:
        await self.start("home_assistant_loop", "command_loop", "live_loop")
        await self.until(lambda: self.lines and self.bridge.ha_connected.is_set())
        config = self.lines[0][1]["payload"]["config"]
        self.assertFalse(config["private"])
        await asyncio.sleep(0.3)
        waits = []
        for number in range(5):
            start = asyncio.get_running_loop().time()
            self.tap(number)
            await self.signal()
            await self.until(lambda: len(self.calls) == number + 1)
            waits.append(self.calls[-1][1] - start)
        self.assertLess(max(waits), 0.3)

    async def test_taps_still_arrive_without_a_line(self) -> None:
        for refused in (False, True):
            self.offer_line = refused
            self.refuse_line = refused
            with self.subTest(refused=refused):
                self.calls.clear()
                await self.start("home_assistant_loop", "command_loop", "live_loop")
                await self.until(self.bridge.ha_connected.is_set)
                self.tap(int(refused))
                await self.until(lambda: self.calls, 3)
                for task in self.tasks:
                    task.cancel()
                await asyncio.gather(*self.tasks, return_exceptions=True)
                await self.bridge.http.close()

    async def test_the_line_comes_back_after_it_drops(self) -> None:
        await self.start("command_loop", "live_loop")
        await self.until(lambda: self.lines)
        await self.lines[0][0].close()
        await self.until(lambda: len(self.lines) == 2)

    async def test_a_change_is_reported_quickly_but_not_more_than_once_a_second(self) -> None:
        await self.start("home_assistant_loop", "state_loop")
        await self.until(lambda: self.states)
        await asyncio.sleep(1.2)
        before = len(self.states)
        loop = asyncio.get_running_loop()
        start = loop.time()
        for state in ("on", "off", "on"):
            await self.ha_sockets[0].send_str(json.dumps({"type": "event", "id": 9, "event": {
                "event_type": "state_changed",
                "data": {"entity_id": "light.a", "new_state": {"entity_id": "light.a", "state": state, "attributes": {}}},
            }}))
        await self.until(lambda: len(self.states) > before)
        report, sent_at = self.states[before]
        self.assertEqual(report["entities"][0]["state"], "on")
        self.assertLess(sent_at - start, 0.5)
        self.bridge.dirty.set()
        await self.until(lambda: len(self.states) > before + 1)
        self.assertGreater(self.states[before + 1][1] - sent_at, 0.9)

    def test_only_a_complete_line_counts(self) -> None:
        self.assertIsNone(live_line.live_line(None))
        self.assertIsNone(live_line.live_line({"url": "https://a.example", "key": "k"}))
        self.assertIsNone(live_line.live_line({"url": "file:///etc", "key": "k", "topic": "t"}))


if __name__ == "__main__":
    unittest.main()
