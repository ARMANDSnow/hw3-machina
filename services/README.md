# 智铣教学车间 · 仓储与工装只读服务

本机用一个进程承载两个独立入口。普通 HTTP API 查询仓库，官方 Python MCP SDK 的 Streamable HTTP 服务查询刀具、夹具和程序。服务不写库存、不保存排程，适合按同一输入重复联调。

## 本地复现

在 hw3 目录运行。已有 Python 3.12 虚拟环境时只需安装一次依赖。

```sh
uv venv .venv-tools --python 3.12
uv pip install --python .venv-tools/bin/python -r services/requirements.txt
.venv-tools/bin/python -m services.server
```

另开终端，在相同目录运行以下命令。第一条仅请求三个原单，第二条仅请求急单。第三条自动创建独立临时端口，用官方 SDK 客户端检查协议、工具发现和错误处理。

```sh
python3 -m services.client
python3 -m services.client --orders WO104
.venv-tools/bin/python -m unittest discover -s tests -p test_services.py -v
```

[基线实测](evidence/teacher.json)和[急单实测](evidence/urgent.json)保存本机请求的回包数据、协商版本、发现工具及状态码。可用上面的前两条命令重现。MCP 的 notifications/initialized 返回 202，后续工具发现和调用均返回 200。证据仅覆盖本机 HTTP，后续还需保留 IST 发起的两类调用记录。

## 数据定义

- 附件 3 给出的 WO101、WO102、WO104 毛坯在库，WO103 在途。时间起点为 D1 08:00，WO103 批次 IN-103 的 eta 为 360 分钟，即当天 14:00。
- 全部数量、物料编码、批次号、工装号与程序版本均为教学补充数据。可用量取现存减预留减待检，预留与待检集合互斥。四种毛坯分池，每项专用资源在计划期内始终可用。版本变更要同步更新服务中的 SNAPSHOT。
- 未知、空白或重复工单会产生业务错误。仓储返回 HTTP 400。MCP 应检查 isError，不能只看 HTTP 状态。未授权访问返回 401。

## IST 联调与容器

| 项目 | 配置 |
|---|---|
| 机理模型的 API 类型 | 选 GET，根地址填实际可达服务，端点 /inventory，用 order_ids 传逗号分隔的工单号，省略参数时返回四单 |
| MCP Servers | 选 Streamable HTTP，服务地址为同一根地址加 /mcp。测试并刷新后确认发现 lookup_tooling |
| 工装查询参数 | `{"order_ids":["WO101","WO102","WO103"]}`，急单另查 `{"order_ids":["WO104"]}` |
| 两个入口的认证 | 远程服务使用 Authorization 请求头与 Bearer 令牌，凭据须来自授权配置，验证时不写入脚本或录屏 |

容器构建上下文是 services 目录。在启用 Docker 的设备上执行 `docker build -t machina-tools:local services`。本次未部署。镜像只包含运行依赖和服务端文件，默认端口 8080，可读取 PORT。部署前须指定实际服务域名 MACHINA_PUBLIC_HOST，使用不带协议、路径或端口的完整域名。通过秘密配置注入独立的 MACHINA_TOOLS_TOKEN。仅在本地无远程部署配置时默认绑定 127.0.0.1。

先确认目标环境能访问服务。若使用云网关额外认证，应单独验证网关与应用的认证头兼容性。通过 VPN 从 Mac 发出的成功测试无法证明 IST 可回连个人电脑。服务未提供面向浏览器的跨域接口，建议由后端代理本机工作台请求。

## 临时教学联调

只在明确允许给外部平台测试时运行。要有 openssh 和本地业务依赖，使用 `python -m services.temporary`，或在安装 cloudflared 时选择 `python -m services.temporary --cloudflare`。匿名临时隧道可能限流、轮换域名或断线，不应用于长期部署。脚本不会操作现有命名隧道。

本机单独监听 127.0.0.1:8766，先校验未授权请求被拒和授权调用可用，随后才启动转发。临时目录权限限制为当前用户。控制台仅记录端点、是否为 Bearer 认证及状态码。url 和 token 分开放置，禁止复制到仓库或报告。确认平台通过 HTTPS 访问这个临时地址。测试后按 Ctrl+C 或在打印的会话目录新建 STOP 文件。关闭后确认服务端口释放、临时 token 已删除、过期地址已不再使用。超过一小时、隧道进程退出或检测到域名轮换都会自动结束本次服务。

## iMac 长期部署

[Docker Compose](compose.yaml) 启动两个进程，分别负责独立库存 HTTP 服务和支持鉴权的入口。见[部署说明](../docs/长期接入方案.md)。上文单进程启动仍适用于本地测试，此时只注册 lookup_tooling。部署版还注册 lookup_inventory，先验证工单编号，再访问固定的仓储地址。库存报错、快照不符或返回工单集合异常时终止，不能回退到本地样本。请求头由服务端读取，模型没有凭据。
