"""Small synchronous client for this service's stateless, JSON-only MCP replies."""

import json
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler


class NoRedirect(HTTPRedirectHandler):
    """Do not forward the bearer token on redirects."""

    def redirect_request(self, *args):
        return None


def fetch_inputs(base_url, order_ids, token=None):
    """Read one consistent pair of inventory and tooling snapshots over HTTP."""
    base_url = base_url.rstrip("/")
    parsed = urlsplit(base_url)
    if (not parsed.hostname or parsed.username is not None or parsed.password is not None
            or parsed.query or parsed.fragment or "\\" in base_url or any(c.isspace() for c in base_url)):
        raise ValueError("Invalid tool service URL")
    if parsed.scheme != "https" and not (
        parsed.scheme == "http" and parsed.hostname in ("127.0.0.1", "localhost")
    ):
        raise ValueError("Only loopback HTTP or HTTPS is supported")
    ids = list(order_ids)
    if (not ids or not all(isinstance(x, str) and x and "," not in x for x in ids)
            or len(set(ids)) != len(ids)):
        raise ValueError("Expect a nonempty list of order IDs")
    # CLI replay remains standard-library only. Online runs already use HTTPX
    # for pairing. Reuse a connection for this single five-request snapshot,
    # never across different decisions, authentication contexts or retries.
    import httpx
    headers = {"Accept": "application/json, text/event-stream",
               "User-Agent": "Machina-Workshop/1.0"}
    if token:
        headers["Authorization"] = "Bearer " + token
    try:
        with httpx.Client(headers=headers, trust_env=parsed.scheme == "https", follow_redirects=False,
                          timeout=httpx.Timeout(10, connect=8),
                          limits=httpx.Limits(max_connections=1, max_keepalive_connections=1)) as client:
            return _snapshot(client, base_url, ids)
    except httpx.TimeoutException:
        raise TimeoutError("Tool snapshot timed out") from None
    except httpx.HTTPError:
        raise OSError("Tool snapshot unavailable") from None


def _snapshot(client, base_url, ids):
    calls = []

    def request(path, body=None):
        method = "GET" if body is None else "POST"
        with client.stream(method, base_url + path, json=body) as response:
            if not response.is_success:
                raise HTTPError(path.split("?")[0], response.status_code, "Tool request rejected", {}, None)
            calls.append({"method": body["method"] if body else "GET /inventory",
                          "status": response.status_code})
            raw = bytearray()
            for chunk in response.iter_bytes():
                raw.extend(chunk)
                if len(raw) > 1_000_000:
                    raise ValueError("Response exceeds the expected teaching snapshot size")
            return json.loads(raw) if raw else None

    def rpc(method, params, sequence=None):
        body = {"jsonrpc": "2.0", "method": method, "params": params}
        if sequence is not None:
            body["id"] = sequence
        msg = request("/mcp", body)
        if sequence is None:
            return
        if (not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or type(msg.get("id")) is not int
                or msg["id"] != sequence or not isinstance(msg.get("result"), dict) or "error" in msg):
            raise RuntimeError(f"Unexpected MCP response to {method}")
        return msg["result"]

    inventory = request("/inventory?" + urlencode({"order_ids": ",".join(ids)}))
    init = rpc("initialize", {
        "protocolVersion": "2025-11-25", "capabilities": {},
        "clientInfo": {"name": "machina-replay", "version": "1.0"},
    }, 1)
    if init.get("protocolVersion") not in ("2025-11-25", "2025-06-18", "2025-03-26"):
        raise ValueError("Unsupported MCP version")
    client.headers["MCP-Protocol-Version"] = init["protocolVersion"]
    rpc("notifications/initialized", {})
    tools = rpc("tools/list", {}, 2)["tools"]
    tool_names = [tool["name"] for tool in tools]
    if "lookup_tooling" not in tool_names:
        raise RuntimeError("MCP tool lookup_tooling missing")
    result = rpc("tools/call", {"name": "lookup_tooling", "arguments": {"order_ids": ids}}, 3)
    if result.get("isError"):
        raise RuntimeError("The tooling query failed")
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
