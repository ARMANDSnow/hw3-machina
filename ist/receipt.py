"""供 IST 单文件机理模型与本机复核器共用的 B1 短回执。"""


def selection_receipt(case_id, snapshot, notice, choice, plan, report):
    """按排程顺序记录每道工序、机床、换型起点、开工、完工。时间为相对 D1 08:00 的分钟。"""
    if report["valid"] is not True or plan["strategy"] != choice:
        raise ValueError("MX-06 不能为校验失败或策略不一致的方案出具回执")
    if not isinstance(snapshot, str) or not snapshot.strip() or any(c in snapshot for c in "|\r\n"):
        raise ValueError("缺少有效的资源快照编号")
    window = "none"
    if notice:
        window = (f'{notice["notice_id"]}/{notice["version"]}/{notice["machine_id"]}/'
                  f'{notice["start"]}-{notice["end"]}')
    m = report["metrics"]
    ops = ",".join(f'{r["op_id"]}/{r["machine_id"]}/{r["setup_start"]}/{r["start"]}/{r["end"]}'
                   for r in plan["operations"])
    return (f'B1|case={case_id}|snapshot={snapshot}|notice={window}|choice={choice}|valid=1'
            f'|frozen={",".join(report["frozen"])}|on_time={m["on_time_count"]}/{m["order_count"]}'
            f'|makespan={m["makespan"]}|delta={m["makespan_delta"]}'
            f'|changed={m["change_count"]}/{m["original_op_count"]}|moved={m["moved_minutes"]}'
            f'|urgent_delay={m["urgent_delay"]}|original_delay={m["original_delay"]}|ops={ops}')
