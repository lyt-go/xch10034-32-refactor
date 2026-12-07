"""Durable module records; a write transaction holds its snapshot through validation.

写入边界约定：
- ``edit`` 打开一个 ``BEGIN IMMEDIATE`` 事务，业务校验失败由服务层抛
  ``DomainError`` 并显式 ``rollback``，只有顺利离开 ``yield`` 才会 ``commit``。
- 提交（commit）发生在 HTTP 回复组装之前；即使随后回复中断（客户端断连），
  已提交的登记仍然落库，可按交接编号从原工作台查回。
- 交接台账（handovers）与各业务模块使用各自独立的事务，工单保存失败只回滚
  工单自身，不会撤销已经提交的物资出库登记。
"""

from contextlib import closing, contextmanager
from contextvars import ContextVar
import json
import os
from pathlib import Path
import sqlite3

from app.seed import SEED_ROWS


class Store:
    def __init__(self):
        self.path = Path(os.environ.get("WORKBENCH_DB", "runtime/workbench.sqlite3"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.active = ContextVar("workbench_transaction", default=None)
        with closing(self.connect()) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS modules (name TEXT PRIMARY KEY, records TEXT NOT NULL)"
            )
            db.executemany(
                "INSERT OR IGNORE INTO modules VALUES (?,?)",
                [
                    (name, json.dumps(rows, ensure_ascii=False))
                    for name, rows in SEED_ROWS.items()
                ],
            )
            # 独立交接台账：交接编号是唯一继续凭据，与业务模块记录分表分事务。
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS handovers (
                    handover_no TEXT PRIMARY KEY,
                    record TEXT NOT NULL
                )
                """
            )

    def connect(self):
        return sqlite3.connect(self.path, timeout=10)

    @contextmanager
    def edit(self, module):
        """单模块写事务：校验异常 -> 显式回滚；正常退出 -> 显式提交。

        提交在上下文退出时完成，早于路由层构造 HTTP 回复，因此“写入成功后
        浏览器断开”不会撤销已落库的登记。
        """
        db = self.connect()
        try:
            db.execute("BEGIN IMMEDIATE")
            records = self.read(db, module)
            token = self.active.set((db, module, records))
            try:
                yield records
            except BaseException:
                # 业务拒绝（DomainError）或任何异常：明确回滚，不留半成品。
                db.rollback()
                raise
            else:
                db.execute(
                    "UPDATE modules SET records=? WHERE name=?",
                    (json.dumps(records, ensure_ascii=False), module),
                )
                # 先落库提交，之后才允许对外回复。
                db.commit()
            finally:
                self.active.reset(token)
        finally:
            db.close()

    @contextmanager
    def edit_handover(self):
        """交接台账写事务：与业务模块事务互不嵌套、各自独立提交/回滚。"""
        db = self.connect()
        try:
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
            except BaseException:
                db.rollback()
                raise
            else:
                db.commit()
        finally:
            db.close()

    @staticmethod
    def read(db, module):
        row = db.execute(
            "SELECT records FROM modules WHERE name=?", (module,)
        ).fetchone()
        return json.loads(row[0]) if row else []

    def module_names(self):
        return sorted(SEED_ROWS)

    def rows(self, module):
        active = self.active.get()
        if active:
            db, current, records = active
            return records if module == current else self.read(db, module)
        with closing(self.connect()) as db:
            return self.read(db, module)

    def find(self, module, entry_id):
        return next((row for row in self.rows(module) if row["id"] == entry_id), None)

    def overview(self):
        with closing(self.connect()) as db:
            modules = []
            for key, encoded in db.execute(
                "SELECT name, records FROM modules ORDER BY name"
            ):
                rows = json.loads(encoded)
                modules.append(
                    dict(
                        name=key,
                        created=len(rows),
                        pending=sum(bool(r.get("pending")) for r in rows),
                        abnormal=sum(bool(r.get("abnormal")) for r in rows),
                    )
                )
        cards = [{"label": "业务模块", "value": len(modules)}]
        for field, label in [
            ("created", "记录总数"),
            ("pending", "待处理"),
            ("abnormal", "异常量"),
        ]:
            cards.append({"label": label, "value": sum(row[field] for row in modules)})
        return {"cards": cards, "modules": modules}

    def cross_module_query(self, chain: str) -> dict:
        """跨模块数据链路聚合查询，返回指定业务链路的关联数据。"""
        chain_definitions = {
            "immunity": {
                "name": "免疫链路",
                "desc": "养殖场登记→疫苗管理→免疫记录→抗体检测",
                "modules": ["farm_register", "vaccine_manage", "immunity_record", "antibody_test"],
            },
            "outbreak": {
                "name": "疫情链路",
                "desc": "疫情报告→疫区划定→扑杀处置→消毒灭源",
                "modules": ["outbreak_report", "epidemic_zone", "cull_disposal", "disinfect_work"],
            },
            "epidemiology": {
                "name": "流行病学链路",
                "desc": "流行病学调查→疫情报告→风险评估",
                "modules": ["monitor_survey", "outbreak_report", "risk_assessment"],
            },
            "quarantine": {
                "name": "检疫链路",
                "desc": "检疫监督→养殖场登记→疫情报告",
                "modules": ["quarantine_check", "farm_register", "outbreak_report"],
            },
            "supply": {
                "name": "物资链路",
                "desc": "应急物资→扑杀处置→消毒灭源",
                "modules": ["emergency_supply", "cull_disposal", "disinfect_work"],
            },
            "compensation": {
                "name": "补偿链路",
                "desc": "扑杀处置→扑杀补偿→信息报送",
                "modules": ["cull_disposal", "compensation_fund", "data_reporting"],
            },
            "management": {
                "name": "管理链路",
                "desc": "人员培训+实验室认证+跨境联防+年度总结",
                "modules": ["personnel_train", "lab_accredit", "cross_border", "annual_summary"],
            },
        }
        definition = chain_definitions.get(chain)
        if not definition:
            return {"error": f"未知链路: {chain}", "available": list(chain_definitions)}

        with closing(self.connect()) as db:
            modules_data = []
            total_records = 0
            total_pending = 0
            total_abnormal = 0
            for module in definition["modules"]:
                rows = self.read(db, module)
                by_status = {}
                for r in rows:
                    s = r.get("status", "未知")
                    by_status[s] = by_status.get(s, 0) + 1
                created = len(rows)
                pending = sum(bool(r.get("pending")) for r in rows)
                abnormal = sum(bool(r.get("abnormal")) for r in rows)
                total_records += created
                total_pending += pending
                total_abnormal += abnormal
                modules_data.append({
                    "module": module,
                    "created": created,
                    "pending": pending,
                    "abnormal": abnormal,
                    "by_status": by_status,
                    "items": rows,
                })
        return {
            "chain": chain,
            "name": definition["name"],
            "desc": definition["desc"],
            "modules": definition["modules"],
            "summary": {
                "total_records": total_records,
                "total_pending": total_pending,
                "total_abnormal": total_abnormal,
            },
            "modules_data": modules_data,
        }

    def cross_module_overview(self) -> dict:
        """返回所有业务链路的概览摘要（不含明细数据）。"""
        chains = [
            {"id": "immunity", "name": "免疫链路",
             "modules": ["farm_register", "vaccine_manage", "immunity_record", "antibody_test"]},
            {"id": "outbreak", "name": "疫情链路",
             "modules": ["outbreak_report", "epidemic_zone", "cull_disposal", "disinfect_work"]},
            {"id": "epidemiology", "name": "流行病学链路",
             "modules": ["monitor_survey", "outbreak_report", "risk_assessment"]},
            {"id": "quarantine", "name": "检疫链路",
             "modules": ["quarantine_check", "farm_register", "outbreak_report"]},
            {"id": "supply", "name": "物资链路",
             "modules": ["emergency_supply", "cull_disposal", "disinfect_work"]},
            {"id": "compensation", "name": "补偿链路",
             "modules": ["cull_disposal", "compensation_fund", "data_reporting"]},
            {"id": "management", "name": "管理链路",
             "modules": ["personnel_train", "lab_accredit", "cross_border", "annual_summary"]},
        ]
        with closing(self.connect()) as db:
            results = []
            for chain in chains:
                total_records = 0
                total_pending = 0
                total_abnormal = 0
                for module in chain["modules"]:
                    rows = self.read(db, module)
                    total_records += len(rows)
                    total_pending += sum(bool(r.get("pending")) for r in rows)
                    total_abnormal += sum(bool(r.get("abnormal")) for r in rows)
                results.append({
                    "id": chain["id"],
                    "name": chain["name"],
                    "modules": chain["modules"],
                    "total_records": total_records,
                    "total_pending": total_pending,
                    "total_abnormal": total_abnormal,
                })
        return {"chains": results}

    # ── 交接台账（独立于业务模块表，独立事务）──

    def read_handover(self, db, handover_no: str):
        row = db.execute(
            "SELECT record FROM handovers WHERE handover_no=?", (handover_no,)
        ).fetchone()
        return json.loads(row[0]) if row else None

    def write_handover(self, db, handover: dict):
        db.execute(
            "INSERT INTO handovers (handover_no, record) VALUES (?,?)\n"
            "ON CONFLICT(handover_no) DO UPDATE SET record=excluded.record",
            (handover["handover_no"], json.dumps(handover, ensure_ascii=False)),
        )

    def list_handovers(self) -> list[dict]:
        with closing(self.connect()) as db:
            return [
                json.loads(encoded)
                for _, encoded in db.execute(
                    "SELECT handover_no, record FROM handovers ORDER BY rowid"
                )
            ]


store = Store()
