"""Temporary authenticated teaching demo. Start: python -m services.temporary.
Stop: Ctrl+C or create STOP in the private directory printed on launch.
"""
import argparse
import json
import os
import re
import secrets
import signal
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, build_opener

import uvicorn
from starlette.responses import JSONResponse

from .client import NoRedirect, fetch_inputs
from .server import create_app


BASE = "http://127.0.0.1:8766"
# https://localhost.run/docs/security
PIN = "SHA256:pG6qrBxubYfWa1Zadu/V0NUgjEDiBds/7e2xzte/QNM"


def check(base, token):
    opener = build_opener(NoRedirect())
    for path in ("/inventory", "/mcp"):
        req = Request(base + path, data=b"{}" if path == "/mcp" else None)
        try:
            with opener.open(req, timeout=8):
                raise RuntimeError("unauthenticated access allowed")
        except HTTPError as exc:
            if exc.code != 401:
                raise
    result = fetch_inputs(base, ["WO101", "WO104"], token)
    if len(result["inventory"]) != 2 or len(result["tooling"]) != 4:
        raise RuntimeError("snapshot mismatch")


class TunnelRoute:
    """Validate the temporary host and reject explicit plaintext forwarding."""
    host = None

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            headers = dict(scope["headers"])
            host = headers.get(b"host", b"").split(b":")[0]
            if host == self.host:
                scheme = headers.get(b"x-forwarded-proto", b"").split(b",")[-1].strip().lower()
                forwarded = headers.get(b"forwarded", b"").lower().split(b",")[-1]
                if scheme == b"http" or b"proto=http" in forwarded.split(b";"):
                    return await JSONResponse({"error": "https required"}, 403)(scope, receive, send)
                headers[b"host"] = b"127.0.0.1:8766"
                scope = dict(scope, headers=list(headers.items()))
            if self.host and scope.get("path") in ("/inventory", "/mcp"):
                supplied = headers.get(b"authorization", b"")
                kind = "none" if not supplied else "bearer" if supplied.startswith(b"Bearer ") else "other"
                async def reply(msg):
                    if msg["type"] == "http.response.start":
                        print(scope["path"], "auth", kind, "status", msg["status"], flush=True)
                    await send(msg)
                return await self.app(scope, receive, reply)
        await self.app(scope, receive, send)


def start_tunnel(folder):
    key = subprocess.check_output(["ssh-keyscan", "-T", "8", "-t", "ed25519", "localhost.run"])
    fingerprint = subprocess.check_output(["ssh-keygen", "-lf", "-"], input=key, text=False).decode()
    if not fingerprint or any(line.split()[1] != PIN for line in fingerprint.splitlines()):
        raise RuntimeError("localhost.run host fingerprint mismatch")
    (folder / "known_hosts").write_bytes(key)
    with (folder / "tunnel.log").open("w") as log:
        return subprocess.Popen([
            "ssh", "-F", "/dev/null", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=12",
            "-o", "IdentityAgent=none", "-o", "PubkeyAuthentication=no",
            "-o", "StrictHostKeyChecking=yes", "-o", "ExitOnForwardFailure=yes",
            "-o", "UserKnownHostsFile=" + str(folder / "known_hosts"),
            "-o", "ServerAliveInterval=30", "-R", "80:127.0.0.1:8766",
            "nokey@localhost.run", "--", "--output", "json", "--inject-http-proxy-headers",
        ], env={"PATH": os.environ["PATH"], "HOME": str(folder)},
            stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)


def quick_tunnel(folder):
    """Anonymous Quick Tunnel. Do not attach the user's production connector."""
    with (folder / "tunnel.log").open("w") as log:
        return subprocess.Popen(["cloudflared", "tunnel", "--no-autoupdate", "--protocol", "http2",
                                 "--url", BASE], stdin=subprocess.DEVNULL, stdout=log,
                                stderr=subprocess.STDOUT, env={"PATH": os.environ["PATH"], "HOME": str(folder)})


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--cloudflare", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    folder = Path(tempfile.mkdtemp(prefix="machina-stage-", dir="/private/tmp"))
    print("Private session directory:", folder, flush=True)
    token = secrets.token_urlsafe(32)
    os.environ.pop("MACHINA_PUBLIC_HOST", None)
    os.environ["MACHINA_TOOLS_TOKEN"] = token
    route = TunnelRoute(create_app())
    config = uvicorn.Config(route, host="127.0.0.1", port=8766,
                            proxy_headers=False, ws="none", access_log=False)
    server = uvicorn.Server(config)
    worker = threading.Thread(target=server.run, daemon=True)
    worker.start()
    tunnel = None
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, lambda *_: stop.set())
    deadline = time.monotonic()+3600
    try:
        for _ in range(100):
            if server.started:
                break
            if not worker.is_alive() or stop.wait(0.1):
                raise RuntimeError("local server startup failed")
        if not server.started:
            raise RuntimeError("startup timeout")
        check(BASE, token)
        print("Loopback API + MCP passed. Anonymous inventory and MCP returned 401.", flush=True)
        tunnel = quick_tunnel(folder) if args.cloudflare else start_tunnel(folder)
        (folder / "session.json").write_text(json.dumps(dict(server=os.getpid(), tunnel=tunnel.pid)))
        while (time.monotonic() < deadline and worker.is_alive() and tunnel.poll() is None
               and not (folder / "STOP").exists() and not stop.wait(0.5)):
            data = (folder / "tunnel.log").read_text(errors="replace")
            hosts = re.findall(r"https://([a-z0-9-]+\.trycloudflare\.com)\b", data) if args.cloudflare else []
            for line in data.splitlines():
                if not line.startswith("{") or not line.endswith("}"):
                    continue
                event = json.loads(line)
                name = event.get("data", {}).get("address", "")
                if re.fullmatch(r"[a-z0-9-]{8,64}\.(?:app\.)?lhr\.life", name):
                    hosts.append(name)
            if hosts and not route.host:
                route.host = hosts[-1].encode("ascii")
                (folder / "url").write_text("https://" + hosts[-1])
                (folder / "token").write_text(token)
                print("Tunnel address and token saved privately.", flush=True)
            if hosts and hosts[-1].encode("ascii") != route.host:
                print("Tunnel hostname changed. Closing.", flush=True)
                break
    finally:
        if tunnel and tunnel.poll() is None:
            tunnel.terminate()
            try:
                tunnel.wait(timeout=8)
            except subprocess.TimeoutExpired:
                tunnel.kill()
                tunnel.wait()
        server.should_exit = True
        worker.join(4)
        (folder / "token").unlink(missing_ok=True)
        print("Tunnel closed and temporary token removed.", flush=True)


if __name__ == "__main__":
    main()
