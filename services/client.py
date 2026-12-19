"""Small synchronous client for this service's stateless, JSON-only MCP replies."""

import json
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class NoRedirect(HTTPRedirectHandler):
    """Do not forward the bearer token on redirects."""

    def redirect_request(self, *args):
        return None


def fetch_inputs(base_url, order_ids, token=None):
    """Read one consistent pair of inventory and tooling snapshots over HTTP."""
    base_url = base_url.rstrip("/")
    parsed = urlsplit(base_url)
    if not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("Invalid tool service URL")
    if parsed.scheme != "https" and not (
        parsed.scheme == "http" and parsed.hostname in ("127.0.0.1", "localhost")
    ):
        raise ValueError("Only loopback HTTP or HTTPS is supported")
    ids = list(order_ids)
    if not ids or not all(isinstance(x, str) and x and "," not in x for x in ids):
        raise ValueError("Expect a nonempty list of order IDs")
    headers = {"Accept": "application/json, text/event-stream",
               "User-Agent": "Machina-Workshop/1.0"}
    if token:
        headers["Authorization"] = "Bearer " + token
    opener = build_opener(NoRedirect())
    calls = []

    def request(path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = Request(base_url + path, data=data, headers=headers)
        if body is not None:
            req.add_header("Content-Type", "application/json")
        with opener.open(req, timeout=10) as response:
            calls.append({"method": body["method"] if body else "GET /inventory",
                          "status": response.status})
            raw = response.read()
            return json.loads(raw) if raw else None

    def rpc(method, params, sequence=None):
        body = {"jsonrpc": "2.0", "method": method, "params": params}
        if sequence is not None:
            body["id"] = sequence
        msg = request("/mcp", body)
        if sequence is None:
            return
        if not msg or msg.get("id") != sequence or "result" not in msg:
            raise RuntimeError(f"Unexpected MCP response to {method}")
        return msg["result"]

    inventory = request("/inventory?" + urlencode({"order_ids": ",".join(ids)}))
    init = rpc("initialize", {
        "protocolVersion": "2025-11-25", "capabilities": {},
        "clientInfo": {"name": "machina-replay", "version": "1.0"},
    }, 1)
    headers["MCP-Protocol-Version"] = init["protocolVersion"]
    rpc("notifications/initialized", {})
    tools = rpc("tools/list", {}, 2)["tools"]
    tool_names = [tool["name"] for tool in tools]
    if "lookup_tooling" not in tool_names:
        raise RuntimeError("MCP tool lookup_tooling missing")
    result = rpc("tools/call", {"name": "lookup_tooling", "arguments": {"order_ids": ids}}, 3)
    if result.get("isError"):
        raise RuntimeError(result["content"][0]["text"])
    tooling = result.get("structuredContent") or json.loads(result["content"][0]["text"])
    if inventory["snapshot"] != tooling["snapshot"]:
        raise ValueError("Inventory and tooling snapshot mismatch")
    return {
        "inventory": inventory["inventory"], "tooling": tooling["tooling"],
        "evidence": {
            "base_url": base_url, "snapshot": inventory["snapshot"], "order_ids": ids,
            "server": init["serverInfo"], "protocol": init["protocolVersion"],
            "tools": tool_names, "called": "lookup_tooling", "calls": calls,
        },
    }


if __name__ == "__main__":
    import argparse
    import os

    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8765")
    parser.add_argument("--orders", nargs="+", default=["WO101", "WO102", "WO103"])
    args = parser.parse_args()
    evidence = fetch_inputs(args.base_url, args.orders, os.getenv("MACHINA_TOOLS_TOKEN"))
    print(json.dumps(evidence, indent=2, ensure_ascii=False))
