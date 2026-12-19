"""No public tunnel. Exercise authentication and redacted diagnostics in process."""
import io
import unittest
from contextlib import redirect_stdout

try:
    import httpx
    from services.temporary import TunnelRoute, create_app
except ImportError:
    httpx = None


@unittest.skipIf(httpx is None, "install services/requirements.txt")
class TunnelTest(unittest.IsolatedAsyncioTestCase):
    async def test_only_protected_teaching_routes(self):
        import os
        from unittest.mock import patch
        from secrets import token_urlsafe
        token = token_urlsafe()
        with patch.dict(os.environ, MACHINA_PUBLIC_HOST="", MACHINA_TOOLS_TOKEN=token):
            route = TunnelRoute(create_app())
        route.host = b"classroom.example"
        log = io.StringIO()
        transport = httpx.ASGITransport(app=route)
        async with httpx.AsyncClient(transport=transport, base_url="https://classroom.example") as client:
            with redirect_stdout(log):
                client.headers["x-forwarded-proto"] = "http"
                self.assertEqual((await client.get("/inventory")).status_code, 403)
                client.headers["x-forwarded-proto"] = "https"
                self.assertEqual((await client.get("/inventory")).status_code, 401)
                self.assertEqual((await client.post("/mcp")).status_code, 401)
                client.headers["authorization"] = "Bearer " + token
                self.assertEqual((await client.get("/inventory")).status_code, 200)
                self.assertEqual((await client.get("/unavailable")).status_code, 404)
                self.assertEqual((await client.get("/inventory",headers={"Host": "wrong.example"})).status_code,400)
        self.assertIn("/inventory auth bearer status 200", log.getvalue())
        self.assertNotIn(token, log.getvalue())
