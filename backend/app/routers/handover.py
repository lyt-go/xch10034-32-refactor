"""出库交接接口：独立于通用资源路由，承载交接编号驱动的两侧办理。

路径统一挂在 /api/handovers 前缀下，注册顺序先于 /api/{module} 动态路由，
原物资/消毒表单的接口输入输出保持不变。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.services.base import DomainError
from app.services.handover import (
    REMARK_FIELD,
    SUPPLY_MODULE,
    WORK_MODULE,
    ReplyInterrupted,
    handover_service,
)
from app.services import service_for
from app.store import store

router = APIRouter(prefix="/api/handovers", tags=["出库交接"])


class OpenPayload(BaseModel):
    handover_no: str
    box_count: int = Field(ge=0)
    supply_id: int
    operator_seat: str = ""
    # 模拟“写入成功后浏览器断开”：提交照常完成，仅不返回正常回执。
    interrupt_reply: bool = False


class WorkOrderPayload(BaseModel):
    handover_no: str
    work_order_id: int


class DecidePayload(BaseModel):
    handover_no: str
    action: str  # 领用确认 | 退回换领 | 收回换领
    side: str = ""
    operator_seat: str = ""
    work_order_id: int | None = None


class ResolvePayload(BaseModel):
    handover_no: str
    box_count: int | None = None


def _fail(message: str) -> dict[str, Any]:
    return {"ok": False, "message": message}


@router.get("")
def list_handovers() -> dict[str, Any]:
    return {"ok": True, "items": handover_service.list_handovers()}


@router.get("/{handover_no}")
def get_handover(handover_no: str) -> dict[str, Any]:
    handover = handover_service.get_handover(handover_no)
    if handover is None:
        return _fail(f"交接编号 {handover_no} 无对应出库交接凭据")
    return {"ok": True, "item": handover}


@router.post("/open")
def open_handover(payload: OpenPayload) -> dict[str, Any]:
    """提交出库交接：先核验原物资登记存在且备注承载同一交接编号，再独立建台账。"""
    supply = store.find(SUPPLY_MODULE, payload.supply_id)
    if supply is None:
        return _fail(f"物资登记 {payload.supply_id} 不存在，无法发起交接")
    if payload.handover_no not in str(supply.get(REMARK_FIELD, "")):
        return _fail(
            f"物资登记 {payload.supply_id} 的备注说明未承载交接编号 {payload.handover_no}，"
            "交接编号是本次交接的唯一凭据"
        )
    try:
        handover = handover_service.open_handover(
            payload.handover_no,
            box_count=payload.box_count,
            supply_id=payload.supply_id,
            operator_seat=payload.operator_seat,
            interrupt_reply=payload.interrupt_reply,
        )
    except ReplyInterrupted as exc:
        # 事务已 commit，仅模拟回复中断：回执缺失但登记生效，可凭编号查回。
        return {
            "ok": False,
            "interrupted": True,
            "committed": True,
            "message": f"{exc}（写入已提交，回执中断，请凭交接编号查回）",
            "handover_no": exc.handover_no,
        }
    except DomainError as exc:
        return _fail(str(exc.args[0]))
    return {"ok": True, "message": f"出库交接 {payload.handover_no} 已提交", "item": handover}


@router.post("/work-order")
def attach_work_order(payload: WorkOrderPayload) -> dict[str, Any]:
    """消毒领班打开工单验入：核验工单真实存在后挂接交接编号。"""
    if store.find(WORK_MODULE, payload.work_order_id) is None:
        return _fail(f"消毒工单 {payload.work_order_id} 不存在")
    try:
        handover = handover_service.attach_work_order(
            payload.handover_no, payload.work_order_id
        )
    except DomainError as exc:
        return _fail(str(exc.args[0]))
    return {"ok": True, "message": "工单已按交接编号进入验入", "item": handover}


@router.post("/decide")
def decide(payload: DecidePayload) -> dict[str, Any]:
    """两侧按原交接号继续操作：唯一终态路径，冲突动作拒绝，同动作重试幂等。"""
    try:
        handover = handover_service.decide(
            payload.handover_no,
            payload.action.strip(),
            side=payload.side or ("消毒班组" if payload.action in ("领用确认", "退回换领") else "仓库"),
            operator_seat=payload.operator_seat,
            work_order_id=payload.work_order_id,
        )
    except DomainError as exc:
        return _fail(str(exc.args[0]))
    replayed = handover.get("replayed")
    message = (
        f"交接单 {payload.handover_no} 已办结，查回原结果：{handover['status']}"
        if replayed else f"交接单 {payload.handover_no} 已{payload.action}"
    )
    return {"ok": True, "message": message, "item": handover, "replayed": bool(replayed)}


@router.post("/resolve")
def resolve_for_work_order(payload: ResolvePayload) -> dict[str, Any]:
    """消毒工单经办按所获凭据核验：编号严格匹配，箱数不符只做提示不得替代。"""
    try:
        result = handover_service.resolve_for_work_order(
            payload.handover_no, box_count=payload.box_count
        )
    except DomainError as exc:
        return _fail(str(exc.args[0]))
    return {"ok": True, **result}


@router.get("/trace/{handover_no}")
def trace_record(handover_no: str) -> dict[str, Any]:
    """回执丢失时按交接编号从原工作台查回原件及经办席位。"""
    supply = handover_service.find_supply_record(handover_no)
    if supply is None:
        return _fail(f"未查到承载交接编号 {handover_no} 的生效物资登记")
    handover = handover_service.get_handover(handover_no)
    return {
        "ok": True,
        "supply_record": supply,
        "handover": handover,
        "service": service_for(SUPPLY_MODULE).ENTITY,
    }
