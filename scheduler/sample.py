"""附件 3 的排程输入。所有时间均以 D1 08:00 为起点，单位为分钟。"""


def sample_case(conflict=False):
    """冲突版只收紧法兰盘交期，用来演示三种决策之间的取舍。"""
    horizon = 2160
    machines = [
        dict(machine_id=mid, available=ok, grade=2 if ok else 0,
             windows=[[0, horizon]] if ok else [],
             reason="正常" if ok else "主轴振动超限")
        for mid, ok in (("M1", True), ("M2", True), ("M3", True), ("M4", False))
    ]

    def order(oid, name, due, release, steps):
        operations = []
        for i, (label, hours) in enumerate(steps, 1):
            # 原例未区分精度，教学补充设定为车削允许粗加工，其余要求精加工。
            turning = label == "车削"
            operations.append(dict(
                op_id=f"{oid}-{i}", name=label, duration=hours * 60,
                machines=["M1", "M2"] if turning else ["M3", "M4"],
                grade=1 if turning else 2,
            ))
        return dict(order_id=oid, name=name, due=due, release=release, operations=operations)

    return dict(
        case_id="conflict" if conflict else "teacher", horizon=horizon,
        setup=30, machines=machines,
        orders=[
            order("WO101", "轴套", 480, 0, [("车削", 4), ("铣键槽", 3)]),
            order("WO102", "法兰盘", 570 if conflict else 1680, 0, [("车削", 5), ("钻孔", 2)]),
            order("WO103", "支架", 2040, 360, [("铣削", 6)]),
        ],
        event=dict(at=120, order=order(
            "WO104", "衬套", 600, 120, [("车削", 2), ("铣削", 1)]
        )),
    )
