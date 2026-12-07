"""出库交接领域：以交接编号为唯一继续凭据，收拢物资侧与消毒侧的共用生命周期。

设计约束（对应业务约定）：
- 交接编号写在原表单的“备注说明”里（旧表单本就支持），本台账只登记编号、
  箱数与指向的原模块记录 id，不新增任何业务表单字段、不改原状态机。
- 一张交接单只有一条继续路径：仓库“收回换领”与班组“领用/退回”互斥，
  谁先凭有效编号办结，终态即锁定，另一边再办只能查回原结果。
- 严格按交接编号匹配：箱数相同的另一笔（如 J2）不能替代原件。
- 台账事务与物资/工单模块事务彼此独立：工单保存失败只回滚工单，
  已提交的出库登记不受影响，也不允许同箱数的另一笔顶替。
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from app.services.base import DomainError
from app.store import store

# 交接生命周期状态
H_OPEN = "待验入"            # 出库已交接，班组尚未正式入场，两侧均可继续
H_RECALL = "已收回换领"      # 终态：仓库在验入前收回原箱，重发另开交接
H_RETURNED = "已退回换领"    # 终态：班组接手后办正式退回
H_RECEIVED = "已领用确认"    # 终态：班组点验无误正式领用

TERMINAL_STATES = (H_RECALL, H_RETURNED, H_RECEIVED)

# 终态 -> 办结时记录的动作（幂等重放时据此识别“原结果”）
TERMINAL_ACTIONS = {
    H_RECALL: "收回换领",
    H_RETURNED: "退回换领",
    H_RECEIVED: "领用确认",
}

SUPPLY_MODULE = "emergency_supply"
WORK_MODULE = "disinfect_work"
REMARK_FIELD = "备注说明"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class HandoverService:
    """交接台账服务：所有写操作都在独立的 handover 事务内提交/回滚。"""

    # ── 查询 ──

    def list_handovers(self) -> list[dict[str, Any]]:
        return store.list_handovers()

    def get_handover(self, handover_no: str) -> dict[str, Any] | None:
        with store.connect() as db:
            return store.read_handover(db, handover_no)

    def open_handover(
        self,
        handover_no: str,
        *,
        box_count: int,
        supply_id: int,
        operator_seat: str = "",
        interrupt_reply: bool = False,
    ) -> dict[str, Any]:
        """登记一次出库交接（提交出库之后调用）。

        提交成功后若 ``interrupt_reply`` 为真，模拟“写入成功、回复中断”：
        数据已 commit，调用方收不到回执，但可凭交接编号查回。
        """
        handover_no = str(handover_no or "").strip()
        if not handover_no:
            raise DomainError("交接编号不能为空")
        with store.edit_handover() as db:
            existing = store.read_handover(db, handover_no)
            if existing is not None:
                # 同编号重试是幂等查询，不重复建单。
                return existing
            handover = {
                "handover_no": handover_no,
                "box_count": int(box_count),
                "status": H_OPEN,
                "supply_module": SUPPLY_MODULE,
                "supply_id": int(supply_id),
                "work_order_id": None,
                "decided_side": None,
                "operator_seat": str(operator_seat or "").strip(),
                "interrupted": bool(interrupt_reply),
                "created_at": _now(),
                "updated_at": _now(),
                "events": [
                    {
                        "at": _now(),
                        "side": "仓库",
                        "action": "出库交接",
                        "seat": str(operator_seat or "").strip(),
                        "note": "提交成功后回复中断" if interrupt_reply else "",
                    }
                ],
            }
            store.write_handover(db, handover)
        if interrupt_reply:
            # 此时 commit 已完成；抛出仅用于模拟客户端收不到回复。
            raise ReplyInterrupted(handover_no)
        return handover

    def attach_work_order(self, handover_no: str, work_order_id: int) -> dict[str, Any]:
        """班组打开工单验入：把消毒工单挂到交接编号下（不改变工单原状态）。"""
        with store.edit_handover() as db:
            handover = self._require(db, handover_no)
            owner = self._find_by_work_order(db, work_order_id)
            if owner is not None and owner["handover_no"] != handover_no:
                raise DomainError(
                    f"消毒工单 {work_order_id} 已按交接编号 {owner['handover_no']} 验入，"
                    f"不能改挂 {handover_no}；实际交接按本次编号区分，箱数相同也不能替代"
                )
            if handover.get("work_order_id") == int(work_order_id):
                # 同一工单重复验入是幂等查询，不重复记录事件。
                return handover
            handover["work_order_id"] = int(work_order_id)
            handover["updated_at"] = _now()
            handover["events"].append(
                {"at": _now(), "side": "消毒班组", "action": "工单验入",
                 "seat": "", "note": f"消毒工单 {work_order_id} 按交接编号点验"}
            )
            store.write_handover(db, handover)
            return handover

    def decide(
        self,
        handover_no: str,
        action: str,
        *,
        side: str,
        operator_seat: str = "",
        work_order_id: int | None = None,
    ) -> dict[str, Any]:
        """凭交接编号继续办理：领用确认 / 退回换领 / 收回换领。

        规则：
        - 编号必须存在，箱数、录入内容不能替代编号；
        - 待验入状态只允许一个终态动作先到先得，互斥路径随即关闭；
        - 已终态后重复同一动作 -> 幂等返回原结果；重复冲突动作 -> 拒绝。
        """
        target_state = {
            "领用确认": H_RECEIVED,
            "退回换领": H_RETURNED,
            "收回换领": H_RECALL,
        }.get(action)
        if target_state is None:
            raise DomainError(f"交接动作「{action}」不在可执行范围")
        with store.edit_handover() as db:
            handover = self._require(db, handover_no)
            status = handover["status"]

            if status in TERMINAL_STATES:
                original_action = TERMINAL_ACTIONS[status]
                if original_action == action:
                    # 已办完的一边重试：只查回原结果，不产生新事件、不改状态。
                    handover["replayed"] = True
                    return handover
                raise DomainError(
                    f"交接单 {handover_no} 已由{handover.get('decided_side') or '另一方'}"
                    f"办结为「{status}」，不能再执行「{action}」，退回与领用不能都确认"
                )

            # 待验入：唯一继续路径，先办者锁定终态。
            if side == "消毒班组":
                work_order_id = self._require_work_order_binding(db, handover, work_order_id)
            handover["status"] = target_state
            handover["decided_side"] = side
            handover["operator_seat"] = str(operator_seat or "").strip() or handover.get("operator_seat", "")
            if work_order_id is not None:
                handover["work_order_id"] = int(work_order_id)
            handover["updated_at"] = _now()
            handover["events"].append(
                {
                    "at": _now(),
                    "side": side,
                    "action": action,
                    "seat": str(operator_seat or "").strip(),
                    "note": self._decision_note(action, handover),
                }
            )
            store.write_handover(db, handover)
            return handover

    @staticmethod
    def _find_by_work_order(db, work_order_id: int) -> dict[str, Any] | None:
        for handover_no, encoded in db.execute("SELECT handover_no, record FROM handovers"):
            handover = json.loads(encoded)
            if handover.get("work_order_id") == int(work_order_id):
                return handover
        return None

    @staticmethod
    def _require_work_order_binding(db, handover: dict, work_order_id: int | None) -> int:
        """班组动作必须凭已挂接到本交接编号的工单，防止拿同箱数另一笔顶替。"""
        bound = handover.get("work_order_id")
        if work_order_id is None:
            work_order_id = bound
        if work_order_id is None:
            raise DomainError(
                f"交接单 {handover['handover_no']} 尚无消毒工单验入凭据，"
                "班组需先用交接编号打开工单验入，再办理领用或退回"
            )
        owner = HandoverService._find_by_work_order(db, work_order_id)
        if owner is None or owner["handover_no"] != handover["handover_no"]:
            raise DomainError(
                f"消毒工单 {work_order_id} 不属于交接编号 {handover['handover_no']}，"
                "不能凭同箱数的另一笔交接替代原件"
            )
        return int(work_order_id)

    # ── 凭据核验：编号严格匹配，同箱数的另一笔不得顶替 ──

    def resolve_for_work_order(
        self, handover_no: str, *, box_count: int | None = None
    ) -> dict[str, Any]:
        """消毒工单经办按所获凭据（交接编号）核验并取回原件指向。"""
        with store.connect() as db:
            handover = self._require(db, handover_no)
        if box_count is not None and int(box_count) != int(handover["box_count"]):
            raise DomainError(
                f"交接编号 {handover_no} 对应箱数为 {handover['box_count']}，"
                f"与提交箱数 {box_count} 不符；实际交接按编号区分，不能拿箱数替代"
            )
        supply = store.find(SUPPLY_MODULE, handover["supply_id"])
        return {
            "handover": handover,
            "supply_record": supply,
            "work_order": (
                store.find(WORK_MODULE, handover["work_order_id"])
                if handover.get("work_order_id") is not None else None
            ),
        }

    def find_supply_record(self, handover_no: str) -> dict[str, Any] | None:
        """按备注中的交接编号从原物资工作台查回生效登记（回执丢失也可查）。"""
        handover = self.get_handover(handover_no)
        if handover is not None:
            record = store.find(SUPPLY_MODULE, handover["supply_id"])
            if record is not None:
                return record
        # 兜底：直接按备注说明包含交接编号检索原表单。
        for row in store.rows(SUPPLY_MODULE):
            if handover_no and handover_no in str(row.get(REMARK_FIELD, "")):
                return row
        return None

    # ── 内部工具 ──

    @staticmethod
    def _require(db, handover_no: str) -> dict[str, Any]:
        handover = store.read_handover(db, str(handover_no or "").strip())
        if handover is None:
            raise DomainError(
                f"交接编号 {handover_no} 无对应出库交接凭据；"
                "实际交接按本次编号区分，不能拿箱数或录入内容替代"
            )
        return handover

    @staticmethod
    def _decision_note(action: str, handover: dict[str, Any]) -> str:
        if action == "收回换领":
            return "仓库在班组正式验入前收回原箱，重发另开交接编号"
        if action == "退回换领":
            return "班组接手后办正式退回，仓库凭退回凭据换领重发"
        return "班组点验无误正式领用确认"


class ReplyInterrupted(Exception):
    """写入已提交但回复中断（模拟浏览器在收到回执前断开）。"""

    def __init__(self, handover_no: str):
        super().__init__(f"交接 {handover_no} 已写入提交，但回复中断")
        self.handover_no = handover_no


handover_service = HandoverService()
