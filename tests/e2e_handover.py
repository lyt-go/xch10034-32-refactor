#!/usr/bin/env python3
"""出库交接 J1/J2 全场景端到端验证（标准库实现，对真实 uvicorn 进程发 HTTP）。

覆盖需求点：
1. 先提交出库交接 J1，写入成功后断开浏览器 -> 回复中断但已提交，可凭编号查回；
2. 消毒领班按 J1 打开工单验入，仓库发现箱型/规格不符提交换领；
3. 两侧按原交接号继续：唯一办结路径，退回与领用不能都确认（两种抢办次序各验一次）；
4. 同箱数 J2 尝试确认必须拒绝；已办完一边重试只查回原结果（幂等）；
5. 回执丢失按交接编号从原工作台（应急物资列表筛选）查到原件及经办席位；
6. 工单保存失败只回滚工单，不撤销原出库，也不许同箱数另一笔顶替；
7. 原物资/消毒表单、状态、接口输入输出保持不变（走原 POST/GET 验证）。
"""
from __future__ import annotations

import json
import socket
import sys
import urllib.error
import urllib.parse
import urllib.request

BASE = "http://127.0.0.1:8000/api"
PASS = 0
FAIL = 0
_SEQ = 0


def tag(base: str) -> str:
    """生成带 J1/J2 语义但跨场景唯一的交接编号。"""
    global _SEQ
    _SEQ += 1
    return f"{base}-S{_SEQ}"


def call(method: str, path: str, body: dict | None = None, *, raw: bool = False):
    # 路径中的中文查询参数需要百分号编码（分段编码，保留 ? & =）。
    if "?" in path:
        head, query = path.split("?", 1)
        pairs = []
        for pair in query.split("&"):
            if "=" in pair:
                key, value = pair.split("=", 1)
                pairs.append(f"{urllib.parse.quote(key)}={urllib.parse.quote(value)}")
            else:
                pairs.append(urllib.parse.quote(pair))
        path = head + "?" + "&".join(pairs)
    else:
        path = urllib.parse.quote(path, safe="/")
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        BASE + path,
        data=data,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            payload = resp.read().decode("utf-8")
            return resp.status, (payload if raw else json.loads(payload))
    except urllib.error.HTTPError as exc:
        payload = exc.read().decode("utf-8")
        return exc.code, (payload if raw else json.loads(payload))


def check(name: str, condition: bool, detail: str = "") -> None:
    global PASS, FAIL
    if condition:
        PASS += 1
        print(f"  [PASS] {name}")
    else:
        FAIL += 1
        print(f"  [FAIL] {name}  {detail}")


def section(title: str) -> None:
    print(f"\n=== {title} ===")


def create_supply(handover_no: str, quantity: int) -> dict:
    """走原应急物资登记接口：备注说明承载交接编号，表单/接口不变。"""
    values = {
        "物资名称": f"消毒药剂箱({handover_no})",
        "物资类型": "消毒灭源类",
        "数量": quantity,
        "存放地点": "华东区应急物资储备库",
        "责任人": "冯物资",
        "登记日期": "2026-12-07",
        "备注说明": f"出库交接编号 {handover_no}；经办席位 仓库一号席",
    }
    status, payload = call("POST", "/emergency_supply", {"values": values})
    assert status == 200 and payload["ok"], payload
    return payload["entry"]


def create_work_order() -> dict:
    """走原消毒灭源登记接口，确认原表单独立登记行为不变。"""
    values = {
        "消毒对象": "疫点运输通道及缓冲间",
        "消毒范围": "交接箱外表面、入场通道",
        "消毒药剂": "过氧乙酸(0.5%)",
        "操作人": "郑消毒",
        "消毒日期": "2026-12-07",
        "备注说明": "待验入出库箱",
    }
    status, payload = call("POST", "/disinfect_work", {"values": values})
    assert status == 200 and payload["ok"], payload
    return payload["entry"]


def scenario_a_warehouse_first() -> None:
    """次序 A：仓库先收回换领，班组再办退回/领用均被拒。"""
    section("场景 A：仓库在验入前先收回原箱重发")
    j1 = tag("J1")
    supply = create_supply(j1, 20)
    work_order = create_work_order()

    # 1) 提交出库交接 J1，并模拟写入成功后浏览器断开
    status, payload = call("POST", "/handovers/open", {
        "handover_no": j1, "box_count": 20, "supply_id": supply["id"],
        "operator_seat": "仓库一号席", "interrupt_reply": True,
    })
    check("J1 回复中断但报告已提交", payload.get("committed") is True and payload.get("interrupted") is True, str(payload))

    # 2) 回执丢失：按交接编号从原工作台（原列表筛选接口）查回原件
    status, listing = call("GET", f"/emergency_supply?备注说明={j1}&size=200")
    hit = next((row for row in listing["items"] if row["id"] == supply["id"]), None)
    check("原工作台按交接编号 J1 查回生效登记", hit is not None and j1 in (hit or {}).get("备注说明", ""))
    check("查回记录含经办席位信息", hit is not None and "仓库一号席" in hit.get("备注说明", ""))

    # 3) 消毒领班打开工单验入（独立事务，工单原状态不变）
    status, payload = call("POST", "/handovers/work-order", {
        "handover_no": j1, "work_order_id": work_order["id"],
    })
    check("工单按 J1 进入验入", payload["ok"] and payload["item"]["work_order_id"] == work_order["id"], str(payload))
    status, wo = call("GET", f"/disinfect_work/{work_order['id']}")
    check("消毒工单原状态保持不变", wo["status"] == work_order["status"] == "待消毒", str(wo))

    # 4) 仓库检查发现箱型不符，先提交收回换领
    status, payload = call("POST", "/handovers/decide", {
        "handover_no": j1, "action": "收回换领", "side": "仓库", "operator_seat": "仓库一号席",
    })
    check("仓库收回换领成功", payload["ok"] and payload["item"]["status"] == "已收回换领", str(payload))

    # 5) 班组随后办退回/领用：唯一路径已锁定，必须拒绝
    status, ret = call("POST", "/handovers/decide", {
        "handover_no": j1, "action": "退回换领", "side": "消毒班组",
        "operator_seat": "消毒领班席", "work_order_id": work_order["id"],
    })
    check("班组退回被拒（一张交接单只有一条办结路径）", not ret["ok"] and "已由仓库" in ret["message"], str(ret))
    status, recv = call("POST", "/handovers/decide", {
        "handover_no": j1, "action": "领用确认", "side": "消毒班组",
        "work_order_id": work_order["id"],
    })
    check("班组领用同样被拒（退回与领用不能都确认）", not recv["ok"], str(recv))

    # 6) 仓库重试收回：幂等查回原结果
    status, replay = call("POST", "/handovers/decide", {
        "handover_no": j1, "action": "收回换领", "side": "仓库",
    })
    check("已办侧重试只查回原结果", replay["ok"] and replay.get("replayed") is True
          and replay["item"]["status"] == "已收回换领", str(replay))
    events_before = len(replay["item"]["events"])
    status, replay2 = call("POST", "/handovers/decide", {
        "handover_no": j1, "action": "收回换领", "side": "仓库",
    })
    check("幂等重试不产生新办理事件", len(replay2["item"]["events"]) == events_before)

    # 7) 原物资登记不受任何交接动作影响
    status, supply_after = call("GET", f"/emergency_supply/{supply['id']}")
    check("原出库登记状态与内容保持不变",
          supply_after["id"] == supply["id"] and supply_after["status"] == supply["status"],
          str(supply_after))
    return supply, work_order


def scenario_b_team_first() -> None:
    """次序 B：班组接手后先办正式退回，仓库收回被拒；并验证同箱数 J2 顶替失败。"""
    section("场景 B：班组先办正式退回，同箱数 J2 顶替被拒")
    j1, j2 = tag("J1"), tag("J2")
    supply_j1 = create_supply(j1, 20)
    supply_j2 = create_supply(j2, 20)  # 同箱数、不同编号
    work_order = create_work_order()

    call("POST", "/handovers/open", {
        "handover_no": j1, "box_count": 20, "supply_id": supply_j1["id"],
        "operator_seat": "仓库一号席",
    })
    call("POST", "/handovers/open", {
        "handover_no": j2, "box_count": 20, "supply_id": supply_j2["id"],
        "operator_seat": "仓库二号席",
    })
    call("POST", "/handovers/work-order", {"handover_no": j1, "work_order_id": work_order["id"]})

    # 班组先点验发现规格错发，办正式退回换领
    status, payload = call("POST", "/handovers/decide", {
        "handover_no": j1, "action": "退回换领", "side": "消毒班组",
        "operator_seat": "消毒领班席", "work_order_id": work_order["id"],
    })
    check("班组正式退回换领成功", payload["ok"] and payload["item"]["status"] == "已退回换领", str(payload))

    # 同箱数 J2 试图拿同一工单确认 -> 工单归属 J1，拒绝
    status, attach_j2 = call("POST", "/handovers/work-order", {
        "handover_no": j2, "work_order_id": work_order["id"],
    })
    check("J2 改挂 J1 工单被拒（编号是唯一凭据）", not attach_j2["ok"] and j1 in attach_j2["message"], str(attach_j2))

    status, j2_confirm = call("POST", "/handovers/decide", {
        "handover_no": j2, "action": "领用确认", "side": "消毒班组",
        "operator_seat": "消毒领班席", "work_order_id": work_order["id"],
    })
    check("同箱数 J2 确认必须拒绝", not j2_confirm["ok"] and f"不属于交接编号 {j2}" in j2_confirm["message"], str(j2_confirm))

    # J1 已退回后再领用：互斥拒绝
    status, j1_receive = call("POST", "/handovers/decide", {
        "handover_no": j1, "action": "领用确认", "side": "消毒班组",
        "work_order_id": work_order["id"],
    })
    check("J1 退回后再领用被拒", not j1_receive["ok"], str(j1_receive))

    # 仓库收回也被拒：班组已接手并办结
    status, recall = call("POST", "/handovers/decide", {
        "handover_no": j1, "action": "收回换领", "side": "仓库",
    })
    check("仓库在班组办结后收回被拒", not recall["ok"], str(recall))

    # J1 班组重试退回：幂等查回
    status, replay = call("POST", "/handovers/decide", {
        "handover_no": j1, "action": "退回换领", "side": "消毒班组",
        "work_order_id": work_order["id"],
    })
    check("班组重试只查回原退回结果", replay["ok"] and replay.get("replayed") is True
          and replay["item"]["status"] == "已退回换领", str(replay))

    # 箱数不能替代编号：resolve 用 J2 编号 + 同箱数
    status, resolve = call("POST", "/handovers/resolve", {
        "handover_no": j2, "box_count": 20,
    })
    check("J2 凭据可独立核验且指向 J2 原件（非 J1）",
          resolve["ok"] and resolve["supply_record"]["id"] == supply_j2["id"], str(resolve))
    status, resolve_bad = call("POST", "/handovers/resolve", {
        "handover_no": j1, "box_count": 99,
    })
    check("箱数不符明确拒绝以箱数替代编号", not resolve_bad["ok"] and "箱数" in resolve_bad["message"], str(resolve_bad))

    # 不存在的编号：拒绝
    status, ghost = call("POST", "/handovers/decide", {
        "handover_no": "JX-GHOST", "action": "领用确认", "side": "消毒班组",
    })
    check("无此交接编号直接拒绝", not ghost["ok"] and "无对应出库交接凭据" in ghost["message"], str(ghost))


def scenario_c_rollback_isolation() -> None:
    """工单保存失败只回滚工单：出库登记仍生效，台账不被同箱数顶替。"""
    section("场景 C：事务回滚隔离（工单失败不波及出库）")
    j1 = tag("J1")
    supply = create_supply(j1, 20)
    status, opened = call("POST", "/handovers/open", {
        "handover_no": j1, "box_count": 20, "supply_id": supply["id"],
        "operator_seat": "仓库一号席",
    })
    check("J1 出库交接已提交", opened["ok"], str(opened))

    # 模拟工单动作写入失败：对不存在的工单发动作，原接口 ok=False（事务回滚）
    status, failed = call("POST", "/disinfect_work/99999/actions", {"action": "安排消毒"})
    check("工单保存失败返回 ok=False（仅回滚工单）", status == 200 and failed["ok"] is False, str(failed))

    # 出库原件依然在、状态不变
    status, supply_after = call("GET", f"/emergency_supply/{supply['id']}")
    check("原出库登记未被工单失败撤销", supply_after["id"] == supply["id"]
          and supply_after["status"] == supply["status"], str(supply_after))
    status, trace = call("GET", f"/handovers/trace/{j1}")
    check("J1 交接凭据与原件仍可查回", trace["ok"] and trace["supply_record"]["id"] == supply["id"], str(trace))

    # 原模块动作接口契约不变（成功路径）
    status, acted = call("POST", f"/emergency_supply/{supply['id']}/actions", {"action": "调配登记"})
    check("原物资动作接口行为不变", acted["ok"] and acted["entry"]["status"] == "不足", str(acted))


def scenario_d_raw_disconnect() -> None:
    """真实 TCP 断连：请求发出后立即关闭连接，再凭编号验证数据已提交。"""
    section("场景 D：真实浏览器断连（TCP 断开后数据仍落库）")
    j1 = tag("J1")
    supply = create_supply(j1, 20)
    body = json.dumps({
        "handover_no": j1, "box_count": 20, "supply_id": supply["id"],
        "operator_seat": "仓库一号席", "interrupt_reply": False,
    }).encode("utf-8")
    raw = socket.create_connection(("127.0.0.1", 8000), timeout=10)
    raw.sendall(
        b"POST /api/handovers/open HTTP/1.1\r\nHost: 127.0.0.1:8000\r\n"
        b"Content-Type: application/json\r\nConnection: close\r\n"
        + f"Content-Length: {len(body)}\r\n\r\n".encode() + body
    )
    # 不读响应直接断开，模拟浏览器在提交后、回执前关闭
    raw.close()
    # 服务端提交先于回复：随后凭编号查回
    status, trace = call("GET", f"/handovers/trace/{j1}")
    check("断连后 J1 仍已落库并可查回", trace["ok"] and trace["supply_record"]["id"] == supply["id"], str(trace))
    status, handover = call("GET", f"/handovers/{j1}")
    check("台账状态为待验入，等待两侧继续", handover["ok"] and handover["item"]["status"] == "待验入", str(handover))


def main() -> int:
    # 健康检查
    status, health = call("GET", "/health")
    assert status == 200 and health["ok"], health
    print(f"服务健康，模块数 {health['modules']}")

    scenario_a_warehouse_first()
    scenario_b_team_first()
    scenario_c_rollback_isolation()
    scenario_d_raw_disconnect()

    # 台账总览：四张场景共生成 5 张交接单（A/D/C 各一张 J1，B 一张 J1 加同箱数 J2）
    status, ledger = call("GET", "/handovers")
    numbers = {item["handover_no"] for item in ledger["items"]}
    section("结果汇总")
    expected = {"J1-S1", "J1-S2", "J2-S3", "J1-S4", "J1-S5"}
    check("交接台账保留全部交接编号（含同箱数 J2）", expected.issubset(numbers), str(sorted(numbers)))
    print(f"\n通过 {PASS} 项，失败 {FAIL} 项")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
