# Machina · 智铣

[离线工作台](web/index.html) 直接用浏览器打开。参阅[案例复核与结果比较](docs/案例复核.md)。项目为课程场景一教学原型，不能向真实机床派工。

![交期冲突场景](docs/evidence/conflict.png)

## 一分钟复核

打开工作台，选“交期冲突”。先切换三个候选，观察 WO104 是否按期以及 WO102 的代价，再点“采纳此方案”并导出。切换候选或案例会清空选择。展示数据来自已执行的本地工具，未连接实时 IST。仅导入外来 JSON 时限制为预览。

| 冲突场景 | 急单延误 | 原单合计延误 | 原工序变更 | 累计移动 |
|---|---:|---:|---:|---:|
| 急件优先 | 0 | 90 分钟 | 2 / 5 | 180 分钟 |
| 保护承诺 | 60 分钟 | 0 | 1 / 5 | 90 分钟 |
| 最少调整 | 450 分钟 | 0 | 0 / 5 | 0 |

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
uv pip install --python .venv-lab/bin/python -r services/requirements.txt ortools pytest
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

## 运行边界

- 每次运行一个紧急订单。原始设备精度、工装配套和库存数量中附件没有给出的字段是教学补充。库存 API 和 MCP 是独立的真实协议接口，业务记录为仿真。局部枚举保留原设备及队列相对顺序，不能保证任意规模的全局最优。
- [本地单文件生成器](ist/build.py) 从相同源码生成两个 IST 模型，入口均为 main。示例输入见 [plan_example.json](ist/plan_example.json)，仅用于单独调试，不能充当在线业务调用。完整说明见 [Skills 说明书](ist/skills.md)。
- [维护通知](knowledge/notice.txt) 是独立动态更新案例，按 MX-08 解析，在全量排程之前从 M3 可用时间中扣去 D1 15:00–16:00。使用通知后急件推迟到 17:30 完成。正式 IST 会话须获取原文或经核准的通知字段。
- [隔离部署与验证](docs/长期接入方案.md) 使用独立 Docker 网络及教学子域。原始训练集、依赖环境、凭据、临时地址不进入仓库。

## 平台联调进度

[IST 验收记录](docs/IST验收记录.md)按界面实测、独立测试和回放区分证据。已在真实 Flash 对话验证知识检索、振动推理和 MCP 工装查询。排程在平台工具包内用样例数据实测成功。平台库存 API 的请求缺失授权头，返回 401，整轮在线调度尚未验收。临时隧道已关。Colab T4 训练和本地七折复核见[训练报告](training/README.md)。
