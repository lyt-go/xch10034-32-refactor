"""模块服务基类：共享查询、登记、动作和统计骨架，业务差异留在各模块文件。

写入生命周期（共用事务骨架）：
1. 进入 ``store.edit`` 即开启 ``BEGIN IMMEDIATE`` 事务；
2. 业务校验不通过时抛 :class:`DomainError`，事务显式回滚，接口仍按旧契约
   返回 ``ok=False`` 与原因，不留半成品；
3. 校验通过并写完内存快照后，退出上下文即 ``commit`` —— 提交在服务方法
   返回、路由组装 HTTP 回复之前完成；
4. 因此“写入成功但回复中断（客户端断连）”只影响回执，不影响已落库数据，
   原件始终能按交接编号从原工作台查回。
"""
from __future__ import annotations

from typing import Any

from app.store import store


class DomainError(Exception):
    """业务规则拒绝：触发事务回滚，但不属于系统故障。"""


class BaseModuleService:
    MODULE = ""
    ENTITY = ""
    LIST_FIELDS: list[str] = []
    REQUIRED_FIELDS: list[str] = []
    STATUS_ORDER: list[str] = []
    ACTION_RULES: dict[str, str] = {}
    NEGATIVE_ACTIONS: list[str] = []
    ACTION_HOLD = None

    def list_entries(
        self,
        *,
        filters: dict[str, str] | None = None,
        keyword: str | None = None,
        status: str | None = None,
        page: int = 1,
        size: int = 20,
    ) -> tuple[list[dict[str, Any]], int]:
        rows = list(store.rows(self.MODULE))
        for field, expected in (filters or {}).items():
            if field in self.LIST_FIELDS:
                rows = [
                    row for row in rows
                    if expected.casefold() in str(row.get(field, "")).casefold()
                ]
        if keyword and self.LIST_FIELDS:
            field = self.LIST_FIELDS[0]
            rows = [row for row in rows if keyword.casefold() in str(row.get(field, "")).casefold()]
        if status:
            rows = [row for row in rows if row.get("status") == status]
        total = len(rows)
        start = (page - 1) * size
        return rows[start:start + size], total

    def get_entry(self, entry_id: int) -> dict[str, Any] | None:
        return store.find(self.MODULE, entry_id)

    # ── 登记：校验失败回滚；成功先提交再返回，回复中断不撤销提交 ──

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        try:
            with store.edit(self.MODULE) as records:
                entry = self._create_entry(values, records)
        except DomainError as exc:
            # 事务已回滚；保持路由层惯用的 (None, 缺失字段列表) 契约。
            return None, list(exc.args[0] or [])
        # 走到这里 commit 已完成；之后即便 HTTP 回复中断，登记仍然有效。
        return entry, []

    def _create_entry(
        self, values: dict[str, Any], records: list[dict[str, Any]]
    ) -> dict[str, Any]:
        missing = [
            field for field in self.REQUIRED_FIELDS
            if not str(values.get(field) or "").strip()
        ]
        if missing:
            raise DomainError(missing)
        entry = {"id": max((int(row.get("id", 0)) for row in records), default=0) + 1}
        entry.update({field: values.get(field) for field in self.LIST_FIELDS})
        entry["status"] = self.STATUS_ORDER[0]
        entry["pending"] = True
        entry["abnormal"] = False
        records.append(entry)
        return entry

    # ── 动作：同样先过校验（失败回滚），提交后才进入回复阶段 ──

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        try:
            with store.edit(self.MODULE):
                entry = self._run_action(entry_id, action)
        except DomainError as exc:
            return None, str(exc.args[0])
        return entry, f"{self.ENTITY}已{action}"

    def _run_action(self, entry_id: int, action: str) -> dict[str, Any]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            raise DomainError(f"{self.ENTITY} {entry_id} 不存在或已归档")
        target = self.ACTION_RULES.get(action)
        if target is None:
            raise DomainError(f"动作「{action}」不属于{self.MODULE}可执行范围")
        hold = self.ACTION_HOLD
        if hold and action == hold['action']:
            field = hold['match_field']
            if not entry.get(field):
                raise DomainError(f"缺少{field}，无法核验")
            if any(row.get(field) == entry[field] and row['status'] == hold['source_status']
                   for row in store.rows(hold['source'])):
                raise DomainError(hold['message'])
        entry["status"] = target
        entry["pending"] = target not in ("已确认", self.STATUS_ORDER[-1])
        entry["abnormal"] = action in self.NEGATIVE_ACTIONS
        return entry

    def domain_snapshot(self) -> dict[str, Any]:
        """返回本模块的状态统计与业务对象，供其他模块读取。"""
        rows = store.rows(self.MODULE)
        by_status = {
            status: sum(1 for row in rows if row.get("status") == status)
            for status in self.STATUS_ORDER
        }
        return {
            "module": self.MODULE,
            "entity": self.ENTITY,
            "artifact": f"{self.ENTITY}状态记录",
            "count": len(rows),
            "by_status": by_status,
            "abnormal": sum(1 for row in rows if row.get("abnormal")),
        }
