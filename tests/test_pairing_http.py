"""Test the real loopback MCP with two independent roles and synthetic agent output."""
import asyncio
import os
from queue import Queue
import socket
import threading
import time
from unittest import TestCase
from unittest.mock import patch

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
import uvicorn

from demo import run
from ist.paired import Paired
from ist.planner import _brief
from ist.receipt import selection_receipt
from ist.reconcile import verify_options, verify_selection
from services.server import create_app
from workflow import adopt


class PairingHTTP(TestCase):
    def test_mcp_owner_header_and_agent_cannot_select(self):
        token = "workbench-local-test"
        with patch.dict(os.environ, MACHINA_PUBLIC_HOST="", MACHINA_PAIRING="1",
                        MACHINA_TOOLS_TOKEN=token, MACHINA_INVENTORY_KEY="stock-test",
                        MACHINA_STOCK_BRIDGE="1"):
            app = create_app()
        sock = socket.socket()
        self.addCleanup(sock.close)
        sock.bind(("127.0.0.1", 0))
        service = f"http://127.0.0.1:{sock.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(setattr, server, "should_exit", True)
        deadline = time.monotonic() + 5
        while not server.started and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue(server.started)
        client = Paired(service, token)
        codes = Queue()
        sample = run("conflict")
        selected = adopt(sample, "protect")
        receipt = selection_receipt("conflict", sample["sources"][0]["snapshot"], None,
                                    "protect", selected["plan"], selected["report"])

        def progress(message):
            if message.startswith("IST 配对码 "):
                codes.put(message.split()[-1])

        async def test():
            async with httpx.AsyncClient(headers={"Authorization": "Bearer " + token},
                                         trust_env=False) as api:
                async with streamable_http_client(service + "/mcp", http_client=api) as (r, w, _):
                    async with ClientSession(r, w) as session:
                        await session.initialize()
                        listing = await session.list_tools()
                        exchange = next(t for t in listing.tools if t.name == "exchange_schedule")
                        self.assertEqual(set(exchange.inputSchema["properties"]), {"code", "action", "payload"})
                        first = asyncio.create_task(asyncio.to_thread(
                            client.propose, "conflict", False, "请关注原单交期", progress))
                        code = await asyncio.to_thread(codes.get, True, 5)

                        async def call(action, payload=""):
                            return await session.call_tool(exchange.name, dict(action=action,
                                                                               code=code, payload=payload))

                        self.assertTrue((await call("status")).isError)
                        task = (await call("take")).structuredContent
                        self.assertEqual(task["case_id"], "conflict")
                        self.assertIn("procedure", task)
                        offer = asyncio.create_task(call("offer", _brief(sample)))
                        options = await asyncio.wait_for(first, timeout=6)
                        self.assertEqual(verify_options(sample, options), sample)
                        self.assertTrue((await call("choose", "urgent")).isError)
                        self.assertTrue((await call("finish", receipt)).isError)
                        final = asyncio.create_task(asyncio.to_thread(client.select, "protect", progress))
                        answer = (await offer).structuredContent
                        if answer["state"] == "offered":
                            answer = (await call("wait")).structuredContent
                        self.assertIn("action=finish", answer.pop("procedure"))
                        self.assertEqual(answer, {"state": "chosen", "choice": "protect"})
                        self.assertEqual((await call("finish", receipt)).structuredContent, {"state": "done"})
                        answer = await asyncio.wait_for(final, timeout=6)
                        self.assertEqual(verify_selection(sample, "protect", answer), selected)
                        self.assertTrue((await call("take")).isError)

        with patch("ist.paired.POLL_SECONDS", 1), patch("ist.paired.ROUND_SECONDS", 9):
            asyncio.run(test())
