"""按教学规则 MX-08 从受控文本扣除机床维护时间。仅用于排程前的日历更新。"""

import re
from copy import deepcopy


_CLOCK = r"D([1-9][0-9]?) ([01][0-9]|2[0-3]):([0-5][0-9])"
_NOTICE = re.compile(
    r"智铣机加工车间临时维护通知（教学仿真）\n"
    r"编号 (MX-N[0-9]{2})\n版次 (v[1-9][0-9]?)\n依据 MX-08\n"
    r"机床 (M[1-9][0-9]{0,3})\n开始 " + _CLOCK + r"\n结束 " + _CLOCK
    + r"\n措施 维护期间禁止换型和加工"
)


def _minute(day, hour, minute):
    return ((int(day)-1)*24 + int(hour)-8)*60 + int(minute)


def apply_notice(case, text):
    """解析一份严格限定格式的维护通知，返回深拷贝和证据。来源审批由调用方负责。"""
    if not isinstance(text, str) or len(text) > 512:
        raise ValueError("仅接受不超过 512 字的维护通知文本")
    source = text.lstrip("\ufeff").replace("\r\n", "\n").rstrip("\n")
    # 向量库预览可能把换行折叠为一个空格。只接受既定字段边界。
    normalized = source
    if "\n" not in source:
        for field in ("编号", "版次", "依据", "机床", "开始", "结束", "措施"):
            normalized = normalized.replace(" " + field + " ", "\n" + field + " ")
    parsed = _NOTICE.fullmatch(normalized)
    if not parsed:
        raise ValueError("通知字段或措施不符合 MX-08，拒绝装载")
    ref, version, mid, *time_parts = parsed.groups()
    start, end = _minute(*time_parts[:3]), _minute(*time_parts[3:])
    if not 0 <= start < end <= case["horizon"]:
        raise ValueError("维护起止时间无效或超出计划期")
    updated = deepcopy(case)
    matches = [m for m in updated["machines"] if m["machine_id"] == mid]
    if len(matches) != 1:
        raise ValueError("机床编号不存在或不唯一")
    machine = matches[0]
    before, after = machine["windows"], []
    for left, right in before:
        if end <= left or right <= start:
            after.append([left, right])
            continue
        if left < start:
            after.append([left, start])
        if end < right:
            after.append([end, right])
    machine["windows"] = after
    if not after:
        machine["available"] = False
    evidence = dict(
        rule_id="MX-08", notice_id=ref, version=version, machine_id=mid,
        start=start, end=end, before=before, after=deepcopy(after), source=source,
        removed_minutes=sum(b-a for a, b in before) - sum(b-a for a, b in after),
    )
    return updated, evidence
