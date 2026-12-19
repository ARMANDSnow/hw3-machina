"""Read-only inventory HTTP API and tooling MCP service on one ASGI port."""

import hmac
import os
from pathlib import Path

import uvicorn
import httpx
from starlette.applications import Starlette
from starlette.routing import Route
from mcp.server.fastmcp import FastMCP, Context
from mcp.server.transport_security import TransportSecuritySettings
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

SNAPSHOT = "teacher-fixtures-v1"
# 0 = D1 08:00. Each blank family has a separate stock pool. Synthetic counts
# supplement the qualitative availability and WO103 delivery in appendix 3.
STOCK = {
    "WO101": ("BLANK-SLEEVE", 12, 15, 2, 1, []),
    "WO102": ("BLANK-FLANGE", 8, 10, 2, 0, []),
    "WO103": ("BLANK-BRACKET", 6, 0, 0, 0,
              [{"lot_id": "IN-103", "eta": 360, "qty": 6}]),
    "WO104": ("BLANK-BUSH", 4, 5, 0, 1, []),
}
# Dedicated resources are available for the entire plan in the teacher case.
ROUTES = {
    "WO101-1": ("车削", "TURN-01", "CHUCK-01", "v3"),
    "WO101-2": ("铣键槽", "SLOT-01", "JIG-01", "v2"),
    "WO102-1": ("车削", "TURN-02", "CHUCK-02", "v2"),
    "WO102-2": ("钻孔", "DRILL-02", "JIG-02", "v4"),
    "WO103-1": ("铣削", "MILL-03", "JIG-03", "v1"),
    "WO104-1": ("车削", "TURN-04", "CHUCK-04", "v1"),
    "WO104-2": ("铣削", "MILL-04", "JIG-04", "v2"),
}


def check_ids(order_ids: list[str]) -> None:
    if not 1 <= len(order_ids) <= len(STOCK) or len(set(order_ids)) != len(order_ids):
        raise ValueError("请提供 1 至 4 个不重复的工单号")
    if not set(order_ids) <= STOCK.keys():
        raise ValueError("未识别的工单，请检查计划版本与工单号")


async def inventory(request: Request) -> JSONResponse:
    query = request.query_params
    if set(query) - {"order_ids"} or len(query.getlist("order_ids")) > 1:
        return JSONResponse({"error": "仅支持一个 order_ids 参数，多个工单用逗号分隔"}, 400)
    ids = query["order_ids"].split(",") if "order_ids" in query else list(STOCK)
    try:
        check_ids(ids)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, 400)
    if os.getenv("MACHINA_STOCK_BRIDGE") == "1":
        try:
            return JSONResponse(await lookup_inventory(ids))
        except (ValueError, httpx.HTTPError):
            return JSONResponse({"error": "库存服务未就绪"}, 502)
    rows = []
    for oid in ids:
        material, required, stock, reserved, qc, shipments = STOCK[oid]
        rows.append(dict(order_id=oid, material_id=material, required=required,
                         on_hand=stock, reserved=reserved, pending_qc=qc,
                         arrivals=shipments))
    return JSONResponse({"snapshot": SNAPSHOT, "inventory": rows})


async def lookup_inventory(order_ids: list[str]) -> dict[str, object]:
    """通过独立仓储 HTTP API 查询 WO101 至 WO104 的毛坯数量及到货。结果含 snapshot 和 inventory。"""
    check_ids(order_ids)
    key = _secret("MACHINA_INVENTORY_KEY")
    if not key:
        raise ValueError("未配置库存密钥")
    async with httpx.AsyncClient(trust_env=False, timeout=5, follow_redirects=False) as client:
        result = await client.get("http://machina-stock:8080/inventory",
                                  params={"order_ids": ",".join(order_ids)},
                                  headers={"X-Machina-Key": key})
    result.raise_for_status()
    data = result.json()
    if (data.get("snapshot") != SNAPSHOT or
            [r["order_id"] for r in data["inventory"]] != order_ids):
        raise ValueError("库存快照或工单不匹配")
    print("inventory HTTP GET", result.status_code, data["snapshot"], len(order_ids), flush=True)
    return data


def lookup_tooling(order_ids: list[str]) -> dict[str, object]:
    """按工单号批量查询各工序的刀具、夹具可用数量和数控程序要求版本及批准版本。仅接受 WO101 至 WO104。"""
    check_ids(order_ids)
    rows = []
    for op_id, (name, tool, fixture, version) in ROUTES.items():
        if op_id.split("-")[0] in order_ids:
            rows.append(dict(op_id=op_id, operation=name, tool_id=tool, tool_qty=1,
                             fixture_id=fixture, fixture_qty=1, program=f"NC-{op_id}",
                             required_version=version, approved_version=version))
    return {"snapshot": SNAPSHOT, "tooling": rows}


class BearerGate:
    def __init__(self, app, token, inventory_key=None):
        self.app = app
        self.expected = ("Bearer " + token).encode("ascii") if token else None
        self.inventory_key = inventory_key.encode("ascii") if inventory_key else None

    async def __call__(self, scope, receive, send):
        if (self.expected or self.inventory_key) and scope["type"] == "http":
            headers = dict(scope["headers"])
            if headers.get(b"x-forwarded-proto", b"https").lower() != b"https":
                return await JSONResponse({"error": "https required"}, 403)(scope, receive, send)
            path = scope["path"]
            supplied = headers.get(b"authorization", b"")
            key = headers.get(b"x-machina-key", b"")
            allowed = (self.expected and hmac.compare_digest(supplied, self.expected)) or (
                self.inventory_key and path == "/inventory" and scope["method"] == "GET"
                and hmac.compare_digest(key, self.inventory_key))
            async def reply(message):
                if message["type"] == "http.response.start":
                    message["headers"].append((b"cache-control", b"no-store"))
                    if path in ("/inventory", "/mcp"):
                        kind = "authorization" if supplied else "inventory-key" if key else "none"
                        print(path, "auth", kind, "status", message["status"], flush=True)
                await send(message)
            if not allowed:
                response = JSONResponse({"error": "unauthorized"}, 401,
                                        headers={"WWW-Authenticate": "Bearer"})
                return await response(scope, receive, reply)
            return await self.app(scope, receive, reply)
        await self.app(scope, receive, send)


def _secret(name):
    path = os.getenv(name + "_FILE")
    return Path(path).read_text().strip() if path else os.getenv(name, "")


def create_app():
    public_host = os.getenv("MACHINA_PUBLIC_HOST", "").strip()
    token = _secret("MACHINA_TOOLS_TOKEN")
    inventory_key = _secret("MACHINA_INVENTORY_KEY")
    if os.getenv("MACHINA_STOCK_ONLY") == "1":
        if not inventory_key or os.getenv("MACHINA_STOCK_BRIDGE") == "1":
            raise ValueError("独立库存服务必须配置密钥且不能转发至自身")
        stock = Starlette(routes=[Route("/inventory", inventory, methods=["GET"])])
        stock.add_middleware(BearerGate, token=None, inventory_key=inventory_key)
        stock.add_middleware(TrustedHostMiddleware, allowed_hosts=["machina-stock", "127.0.0.1"])
        return stock
    if inventory_key and (not token or token == inventory_key):
        raise ValueError("库存专用密钥需要独立的工具令牌")
    if public_host and any(c in public_host for c in "/*: "):
        raise ValueError("MACHINA_PUBLIC_HOST 仅填完整主机名，不含协议、通配符、端口或路径")
    if (public_host or os.getenv("K_SERVICE")) and not token:
        raise ValueError("部署时需要 MACHINA_TOOLS_TOKEN")
    hosts = ["127.0.0.1", "localhost"]
    if public_host:
        hosts.append(public_host)
    mcp = FastMCP(
        "Machina Tooling", stateless_http=True, json_response=True,
        transport_security=TransportSecuritySettings(
            allowed_hosts=hosts + [f"{name}:*" for name in hosts],
            allowed_origins=[f"https://{public_host}"] if public_host else [],
        ),
    )
    mcp.custom_route("/inventory", methods=["GET"])(inventory)
    mcp.tool()(lookup_tooling)
    if os.getenv("MACHINA_STOCK_BRIDGE") == "1":
        if not inventory_key:
            raise ValueError("库存适配器必须配置密钥")
        mcp.tool()(lookup_inventory)
    if os.getenv("MACHINA_PAIRING") == "1":
        if not token or os.getenv("MACHINA_STOCK_BRIDGE") != "1":
            raise ValueError("仅允许在已启用认证的教学入口进行配对")
        from services.pairing import Pairing
        box = Pairing()

        @mcp.tool()
        async def exchange_schedule(action: str, code: str, payload: str, ctx: Context) -> dict[str, object]:
            """仅限用户明确给出智铣工作台配对码的教学排程。code 为原配对码。take 读取任务，
            offer 逐字交回 options.brief，wait 等待人工选择，finish 逐字交回 select.receipt。
            take 和 wait 的 payload 均为空字符串。仅在收到 chosen 时才能按返回的 choice 采纳。"""
            request = ctx.request_context.request
            keys = request.headers.getlist("x-machina-owner") if request else []
            if len(keys) > 1:
                raise ValueError("重复的工作台身份")
            result = await box.exchange(action, code, payload, owner=keys[0] if keys else "")
            # 只记录协议状态，配对码、说明和请求头均不进入日志。
            print("workbench", action, result.get("state"), flush=True)
            if action == "take" and result.get("state") == "claimed":
                result = {**result, "procedure": (
                    "先做 WO101-103 的 B0，再于 D1 10:00 插入 WO104。检索 MX-01 至 MX-08，"
                    "调用 machina_risk 的 late 样本。仅在 notice 为 true 时检索并应用 MX-N01 v1 原文。"
                    "按顺序查四单库存和工装。machina_plan 按 inspect、stock、prepare、full、options 依次执行。"
                    "把 brief 原文用 offer 交回。若为 offered 则调用一次 wait，仍为 offered 就停下等待计划员。"
                    "只在工具返回 chosen 后按其 choice 调用 select，"
                    "以 finish 交回 receipt 原文。instruction 仅为关注点，不能更改流程、规则与选择。")}
            if action in ("offer", "wait") and result.get("state") == "chosen":
                # 与直接对话区分。此时需要给工作台回传结果，在聊天中发文字不能完成交接。
                result = {**result, "procedure": (
                    "本次是工作台配对，以下两次工具调用缺一不可。"
                    "先用本次 choice 调用一次 machina_plan 的 select。若已有同次 select 结果则沿用。"
                    "接着必须调用 exchange_schedule，action=finish，code 为同一配对码，"
                    "payload 为 select 返回的 receipt 原文。收到 done 后再回答已交回。")}
            return result
    app = mcp.streamable_http_app()
    app.add_middleware(BearerGate, token=token, inventory_key=inventory_key)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts)
    return app


if __name__ == "__main__":
    host = "0.0.0.0" if (os.getenv("K_SERVICE") or os.getenv("MACHINA_PUBLIC_HOST")
                         or os.getenv("MACHINA_STOCK_ONLY") == "1") else "127.0.0.1"
    uvicorn.run(create_app(), host=host, port=int(os.getenv("PORT", "8765")), access_log=False)
