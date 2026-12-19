# Machina · 智铣

[离线工作台](web/index.html) 直接用浏览器打开。参阅[案例复核与结果比较](docs/案例复核.md)。项目为课程场景一教学原型，不能向真实机床派工。

![交期冲突场景](docs/evidence/conflict.png)

## 实时运行

在已配置的 iMac 上访问 [本机工作台](http://127.0.0.1:8767/)。如果服务尚未运行，打开 `启动智铣.command` 后刷新网页。选“交期冲突”，保留默认机床日历。

目前已验证的路径是 **IST 配对**。智铣已在 IST 构建部署，工作台和已登录的 IST 智能体对话通过 MCP 交换任务、候选和 B1 回执。云节点 A2A 端口未从本机连通。终端独立登录收到 HTTP 401，使用配对时无需重新登录终端。

1. 若页面显示“IST 配对”，点“创建 IST 配对”，复制指令，在“打开 IST 智铣”进入的新对话中发送一次。保留原对话。已独立登录且显示“IST 实时”时，直接发起排程。
2. 回到工作台核对 B0 和三套候选。切换预览不会采纳，也不会生成 B1。点“确认采纳”后本轮只接受这一项选择。
3. 等待工作台复查资源并提交选择。若原会话已暂停或只在对话中显示回执，把“复制继续指令”的内容发回同一对话。工作台收到、复算并核对七道工序后才开放 B1 导出。选择结果未明时先重新查询状态。

如果智能体在交回候选前停住，认领 90 秒后工作台会显示“复制续排指令”。先看 IST 是否仍在运行，确认停止后才发回原对话，避免重复开单。

配对仅在内存保留 15 分钟，单轮接收上限为 6 分钟。刷新当前标签可恢复本机进程仍保留的运行。重启工作台前请导出 B0、候选记录和 B1。原始 IST 会话导出可能含有内部记录，请留在个人电脑，勿上传。

首次安装需按[部署说明](docs/长期接入方案.md)配置业务接口和授权。工作台还会从仅限本人读写的 `~/.config/machina/ist.json` 读取 `gateway`（课程平台根地址加 `/backend/api/v1`）、`agent_id`、`tools_url`（教学接口的 HTTPS 根地址）及 `transport`。使用 `paired` 配对或 `auto` 自动选择。后者在本机有独立会话时使用会话网关。可用 `登录智铣.command` 单独登录，工作台不读取浏览器凭据。

## 录屏时核对五个检查点

| 检查点 | 建议展示的操作与结果 |
|---|---|
| 六个业务环节 | 从 IST 的点检、齐套、准备看到全量排程和插单重排。回工作台预览三个候选，确认「保护承诺」，展示 B1 校验通过后才可导出。 |
| 四种工具调用 | 展开 IST 工具记录中的排程机理模型、振动小模型、库存查询和工装查询。库存由适配器请求独立 HTTP API，工装走 MCP。对照[实测记录](docs/IST验收记录.md#配对验收)。 |
| 文档解析与动态装载 | 展示知识库中的规则与[维护通知](knowledge/notice.txt)。比较原例和加载通知后的同一策略，M3 在 15:00 至 16:00 停机，WO104 从 16:30 推迟到 17:30 完工。 |
| 规则如何影响决策 | 展开知识条款和工序详情，核对 M4 停用、WO103 最早 14:00 开工、两道在制工序保持不动。振动模型只提示复检。 |
| 结果和校验报告 | 用[原例对比表](docs/案例复核.md)核对 B0、局部重排与另一次全体重排。局部重排移动两道共 180 分钟，全体重排移动一道共 540 分钟。两者均无硬约束违规。 |

录屏请避开登录、配对码和个人信息。切到离线页面时保留回放标识，便于区分现场运行和已验证的历史结果。

## 离线复核

直接打开 `web/index.html`，选“交期冲突”。切换三个候选，观察 WO104 是否按期以及 WO102 的代价。点甘特图的工序可以查看换型、移动与交期。六步证据可展开 MX 规则原文。导入的外来 JSON 仅供预览。

原例、交期冲突、维护通知与两者叠加的组合案例取自六份实际 IST 运行。每份均用本机校验器复核 B0、候选和 B1，并与服务端记录对照。切换策略时，页面单独说明该策略有无历史采纳回执。三份振动监测案例来自本机实验。离线采纳只用于本页试算，导出文件名含 `.offline.`，不会向 IST 写入选择。

| 冲突场景 | 急单延误 | 原单合计延误 | 原工序变更 | 累计移动 |
|---|---:|---:|---:|---:|
| 急件优先 | 0 | 90 分钟 | 2 / 5 | 180 分钟 |
| 保护承诺 | 60 分钟 | 0 | 1 / 5 | 90 分钟 |
| 最少改动 | 450 分钟 | 0 | 0 / 5 | 0 |

没有唯一正确答案。默认按总延期分钟最少推荐，平局先考虑急件，必须由人选择。三种策略均服从明确设置的硬截止。对照老师原始样例时，急件优先和保护承诺恰好相同，展示两种不同结果即可。原例 WO104 16:30 完工，原工序变更率 40%，工期由 16 小时变成 17.5 小时。若不保留原未开工队列顺序，用全体重排作对照，只移动一道工序也可能使累计移动增加到 540 分钟。核对 [teacher.json](outputs/teacher.json) 的 replan_cp 和 evaluation 字段。

## 复现方式

在 hw3 目录运行。基础重算只用 Python 标准库。首次运行以下两行保存为单独的临时文件，不覆盖发布数据。

~~~sh
python3 demo.py --case conflict --output outputs/tmp/options.json
python3 demo.py --from-result outputs/tmp/options.json --choose protect --output outputs/tmp/accepted.json
~~~

在线本地测试在两个终端操作。第一窗口启动只监听本机的业务服务。若该服务已经运行，跳过启动命令。

~~~sh
uv venv --python 3.12 .venv-lab
uv pip install --python .venv-lab/bin/python -r requirements.txt
.venv-lab/bin/python -m services.server
~~~

第二窗口逐项重建。最后两行产生平台单文件与独立可回放页面。

~~~sh
.venv-lab/bin/python demo.py --live --optimize
.venv-lab/bin/python demo.py --live --case conflict --optimize
.venv-lab/bin/python demo.py --live --notice knowledge/notice.txt --output outputs/notice.json
.venv-lab/bin/python demo.py --live --case health --signal early --output outputs/health-early.json
.venv-lab/bin/python demo.py --live --case health --signal late --output outputs/health-warning.json
.venv-lab/bin/python demo.py --live --case health --signal late --confirmed --output outputs/health-late.json
.venv-lab/bin/python ist/build.py
.venv-lab/bin/python web/build.py
~~~

~~~
.venv-lab/bin/python -m pytest -q tests
~~~

完整测试还需 Node 和 jsdom。缺少可选依赖时检查跳过项。训练、原始信号复算与训练包制作另见[训练说明](training/README.md)。轴承末段识别的误报较多，在案例中仅提示复检。示例中的 confirmed 表示另有仿真假设的复检不合格结论，不能当成模型测出的加工精度。

### 复核其他规模

- `python -m experiments.workshop` 按固定种子生成两组仿真车间。每组 10 次，分别为 12 台机床 30 单、20 台机床 100 单。[本机统计](outputs/experiments/workshop.json)中 20 份全量和 60 份局部计划均通过校验。100 单档每次搜索都达到 1,200 个候选上限，不能据此声称全局最优。
- `python -m experiments.fjsp` 需要 OR-Tools，默认下载固定版本的两份算例。也可用 `--source-dir` 指向对应的本地算例目录。[静态对照](outputs/experiments/fjsp.json)只比较最大完工时间，未加入换型、物料、日历或插单，与 IST 响应耗时分开记录。

## 运行边界

- 每次运行一个紧急订单。原始设备精度、工装配套和库存数量中附件没有给出的字段是教学补充。库存 API 和 MCP 是独立的真实协议接口，业务记录为仿真。局部枚举保留原设备及队列相对顺序，不能保证任意规模的全局最优。
- [本地单文件生成器](ist/build.py) 从相同源码生成两个 IST 模型，入口均为 main。示例输入见 [plan_example.json](ist/plan_example.json)，仅用于单独调试，不能充当在线业务调用。完整说明见 [Skills 说明书](ist/skills.md)。
- [维护通知](knowledge/notice.txt) 是独立动态更新案例，按 MX-08 解析，在全量排程之前从 M3 可用时间中扣去 D1 15:00–16:00。使用通知后急件推迟到 17:30 完成。正式 IST 会话须获取原文或经核准的通知字段。
- [隔离部署与验证](docs/长期接入方案.md) 使用独立 Docker 网络及教学子域。原始训练集、依赖环境、凭据、临时地址不进入仓库。

## IST 在线验收

[平台实测与脱敏日志](docs/IST验收记录.md)记录了助手如何查规则、调用振动模型、取得库存和工装、生成基线与插单候选并等待人工选择。库存 API 由已认证的 MCP 适配器发起真实 HTTP 请求，独立库存容器只连仓储网。IST 原生 API 模型直连未传递认证头，单测仍为 401。Colab T4 训练和本地七折复核见[训练报告](training/README.md)。

[实时配对样例](outputs/live/)按案例分目录保存工作台导出的 B0、options、B1 和核对摘要 checks。带 recovered 的目录保留了异常恢复过程。持有私有导出的开发者可用 `python -m ist.verify_run 路径/前缀` 检查同前缀的 `-B0.json`、`-options.json`、`-B1.json` 和 `-trace.json`。公开文件可独立复核排程和指标。工具轨迹需要原始会话才能重新核实。

在 IST 的机加工排程助手里新开会话，输入下列任一指令。请等待实际工具调用完成。选定前保留 B0 和候选，避免在同一会话中混用两个不同的机床日历。

> 请执行 teacher 原例。振动样本用 late。先排 WO101、WO102、WO103，再模拟 D1 10:00 插入 WO104。无维护通知。每种外部工具各查四单一次。依次完成六个环节，最后直接展示 options 的 brief，等我选择。

> 运行 teacher。排程前已核准智铣机加工车间临时维护通知 MX-N01 v1，请从私有库读取并应用。振动样本用 late。先排 WO101、WO102、WO103，再模拟 D1 10:00 插入 WO104。每种外部工具各查四单一次。依次完成六个环节，最后直接展示 options 的 brief，等我选择。

若要观察三个不同的候选，在第一条指令里把 teacher 换成 conflict。调试时可展开 machina_plan 的 options 返回值，核对 brief、status 和候选表。选定本轮有效方案后，可在对话中要求按所选策略生成 B1。
