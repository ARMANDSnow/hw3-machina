"""Exercise two read-only transports against an isolated loopback server."""

import asyncio
import importlib.util
import os
import socket
import threading
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from services.client import fetch_inputs

sdk_available = all(importlib.util.find_spec(name) for name in ("mcp", "uvicorn", "httpx"))
if sdk_available:
    import httpx
    import uvicorn
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    from services.server import create_app


class ClientInputTests(unittest.TestCase):
    def test_reject_unsafe_or_ambiguous_input(self):
        with self.assertRaises(ValueError):
            fetch_inputs("http://example.org", ["WO101"], token="test")
        with self.assertRaises(ValueError):
            fetch_inputs("http://127.0.0.1", ["WO101,WO104"])
        with self.assertRaises(ValueError):
            fetch_inputs("https://example.org/?token=demo", ["WO101"])
        with self.assertRaises(ValueError):
            fetch_inputs("https://example.org", ["WO101", "WO101"])

    @unittest.skipUnless(sdk_available, "install services/requirements.txt")
    def test_snapshot_transport_errors_are_bounded_sanitized_and_never_redirected(self):
        for response, expected in (
            (httpx.Response(302, headers={"Location": "https://other.test/"}), HTTPError),
            (httpx.Response(401, text="sensitive-body"), HTTPError),
            (httpx.Response(530, text="sensitive-body"), HTTPError),
            (httpx.Response(200, content=b"." * 1_000_001), ValueError),
            (httpx.ConnectError("sensitive-body"), OSError),
            (httpx.ReadTimeout("sensitive-body"), TimeoutError),
        ):
            with self.subTest(error=expected):
                calls = []
                def handle(request):
                    calls.append(request.url.host)
                    if isinstance(response, Exception):
                        raise response
                    return response

                factory = httpx.Client
                with patch.object(httpx, "Client", side_effect=lambda **kw: factory(
                        transport=httpx.MockTransport(handle), **kw)), self.assertRaises(expected) as raised:
                    fetch_inputs("https://tools.test", ["WO101"], "fixture")
                self.assertEqual(calls, ["tools.test"])
                self.assertNotIn("sensitive-body", str(raised.exception))
                self.assertNotIn("fixture", str(raised.exception))
                if isinstance(response, httpx.Response) and response.status_code >= 300:
                    self.assertEqual(raised.exception.code, response.status_code)
                    raised.exception.close()


@unittest.skipUnless(sdk_available, "install services/requirements.txt for HTTP + MCP integration")
class ServiceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.token = "test-only-token"
        with patch.dict(os.environ, {"MACHINA_PUBLIC_HOST": "", "MACHINA_TOOLS_TOKEN": cls.token}):
            app = create_app()
        sock = socket.socket()
        cls.addClassCleanup(sock.close)
        sock.bind(("127.0.0.1", 0))
        cls.base = f"http://127.0.0.1:{sock.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        cls.addClassCleanup(thread.join, 5)
        cls.addClassCleanup(setattr, server, "should_exit", True)
        deadline = time.monotonic() + 5
        while not server.started:
            if time.monotonic() > deadline or not thread.is_alive():
                raise RuntimeError("loopback server did not start")
            time.sleep(0.02)

    def test_teacher_then_urgent(self):
        first = fetch_inputs(self.base, ["WO101", "WO102", "WO103"], self.token)
        self.assertEqual([row["order_id"] for row in first["inventory"]], ["WO101", "WO102", "WO103"])
        self.assertEqual([r["op_id"] for r in first["tooling"]],
                         ["WO101-1", "WO101-2", "WO102-1", "WO102-2", "WO103-1"])
        for row in first["inventory"][:2]:
            self.assertEqual(row["required"], row["on_hand"] - row["reserved"] - row["pending_qc"])
        delivery = first["inventory"][2]["arrivals"][0]
        self.assertEqual(delivery["eta"], 360)
        self.assertEqual(delivery["qty"], first["inventory"][2]["required"])
        urgent = fetch_inputs(self.base, ["WO104"], self.token)
        self.assertEqual([r["op_id"] for r in urgent["tooling"]], ["WO104-1", "WO104-2"])
        self.assertNotIn(self.token, repr(urgent))
        self.assertEqual([x["status"] for x in urgent["evidence"]["calls"]], [200, 200, 202, 200, 200])

    def test_pool_is_shared_within_a_snapshot_and_closed_before_the_next_one(self):
        clients, counts = [], []
        factory = httpx.Client
        def create(**kwargs):
            self.assertFalse(kwargs["follow_redirects"])
            self.assertFalse(kwargs["trust_env"])
            calls = []
            client = factory(**kwargs, event_hooks={"request": [lambda req: calls.append(req.url.path)]})
            clients.append(client)
            counts.append(calls)
            return client

        with patch.object(httpx, "Client", side_effect=create):
            for item in ("WO101", "WO104"):
                result = fetch_inputs(self.base, [item], self.token)
                self.assertEqual(result["inventory"][0]["order_id"], item)
                self.assertTrue(clients[-1].is_closed)
        self.assertEqual(len(clients), 2)
        self.assertEqual(counts, [["/inventory", "/mcp", "/mcp", "/mcp", "/mcp"]] * 2)

    def test_official_sdk_discovery_and_errors(self):
        async def scenario():
            async with httpx.AsyncClient(headers={"Authorization": "Bearer " + self.token},
                                         trust_env=False) as http:
                async with streamable_http_client(self.base + "/mcp", http_client=http) as streams:
                    async with ClientSession(*streams[:2]) as session:
                        init = await session.initialize()
                        self.assertEqual(init.serverInfo.name, "Machina Tooling")
                        listing = await session.list_tools()
                        self.assertEqual([t.name for t in listing.tools], ["lookup_tooling"])
                        tool = listing.tools[0].name
                        response = await session.call_tool(tool, {"order_ids": ["WO103"]})
                        self.assertFalse(response.isError)
                        op = response.structuredContent["tooling"][0]
                        self.assertEqual(op["op_id"], "WO103-1")
                        self.assertEqual(op["approved_version"], op["required_version"])
                        for bad in [[], ["WO101", "WO101"], ["WO999"]]:
                            result = await session.call_tool(tool, {"order_ids": bad})
                            self.assertTrue(result.isError)
        asyncio.run(asyncio.wait_for(scenario(), 10))

    def test_bad_queries_and_read_only(self):
        for path, method, status in [
            ("/inventory?order_ids=WO101,WO101", "GET", 400),
            ("/inventory?order_ids=WO999", "GET", 400),
            ("/inventory?order_ids=WO101&order_ids=WO104", "GET", 400),
            ("/inventory", "POST", 405),
        ]:
            req = Request(self.base + path, method=method, headers={"Authorization": "Bearer " + self.token})
            with self.assertRaises(HTTPError) as context:
                urlopen(req, timeout=3)
            self.assertEqual(context.exception.code, status)
            context.exception.close()

    def test_service_requires_configured_token(self):
        for path in ("/inventory", "/mcp"):
            with self.assertRaises(HTTPError) as context:
                urlopen(self.base + path, timeout=3)
            self.assertEqual(context.exception.code, 401)
            context.exception.close()
        with patch.dict(os.environ, {"MACHINA_PUBLIC_HOST": "example.org", "MACHINA_TOOLS_TOKEN": ""}):
            with self.assertRaises(ValueError):
                create_app()


@unittest.skipUnless(sdk_available, "install services/requirements.txt")
class InventoryKeyTests(unittest.IsolatedAsyncioTestCase):
    async def test_scoped_file_key(self):
        from pathlib import Path
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            key = Path(folder, "inventory")
            key.write_text("inventory-only\n")
            with patch.dict(os.environ, MACHINA_TOOLS_TOKEN="tools-test",
                            MACHINA_INVENTORY_KEY_FILE=str(key)):
                app = create_app()
                key.write_text("tools-test")
                with self.assertRaises(ValueError):
                    create_app()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="https://localhost") as client:
            self.assertEqual((await client.get("/inventory?key=inventory-only")).status_code, 401)
            client.headers["X-Machina-Key"] = "wrong"
            self.assertEqual((await client.get("/inventory")).status_code, 401)
            client.headers["X-Machina-Key"] = "inventory-only"
            response = await client.get("/inventory")
            self.assertEqual(len(response.json()["inventory"]), 4)
            self.assertEqual(response.headers["cache-control"], "no-store")
            self.assertEqual((await client.post("/mcp")).status_code, 401)
            self.assertEqual((await client.post("/inventory")).status_code, 401)
            client.headers["X-Forwarded-Proto"] = "http"
            self.assertEqual((await client.get("/inventory")).status_code, 403)

    async def test_stock_backend_requires_key_and_excludes_mcp(self):
        with patch.dict(os.environ, MACHINA_STOCK_ONLY="1", MACHINA_INVENTORY_KEY="stock-test"):
            stock = create_app()
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=stock),
                                     base_url="http://machina-stock:8080") as client:
            self.assertEqual((await client.get("/inventory")).status_code, 401)
            client.headers["X-Machina-Key"] = "stock-test"
            self.assertEqual((await client.post("/mcp")).status_code, 401)
            response = await client.get("/inventory?order_ids=WO103")
            self.assertEqual(response.json()["inventory"][0]["arrivals"][0]["eta"], 360)

    async def test_adapter_validates_http_reply(self):
        from services.server import lookup_inventory
        from unittest.mock import AsyncMock
        req = httpx.Request("GET", "http://machina-stock:8080/inventory")
        row = {"snapshot":"teacher-fixtures-v1","inventory":[{"order_id":"WO103"}]}
        with patch.dict(os.environ, MACHINA_INVENTORY_KEY="stock-test"), patch.object(
                httpx.AsyncClient, "get", new_callable=AsyncMock) as get:
            get.return_value = httpx.Response(200, json=row, request=req)
            self.assertEqual(await lookup_inventory(["WO103"]), row)
            self.assertEqual(get.call_args.kwargs["headers"]["X-Machina-Key"], "stock-test")
            with self.assertRaises(ValueError):
                await lookup_inventory(["WO104"])
            get.return_value = httpx.Response(401, request=req)
            with self.assertRaises(httpx.HTTPStatusError):
                await lookup_inventory(["WO103"])
