#!/usr/bin/env python3
"""全 18 模块回归：原表单、状态、动作接口契约在事务骨架重构后保持不变。"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.parse
import urllib.request

BASE = "http://127.0.0.1:8000/api"
FAIL = 0


def call(method: str, path: str, body=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode())


MODULES = [
    "farm_register", "vaccine_manage", "immunity_record", "antibody_test",
    "outbreak_report", "cull_disposal", "epidemic_zone", "quarantine_check",
    "disinfect_work", "monitor_survey", "emergency_supply", "personnel_train",
    "lab_accredit", "data_reporting", "cross_border", "compensation_fund",
    "risk_assessment", "annual_summary",
]

# 每个模块一组可通过必填校验的登记值（取前三必填字段）
SAMPLE = {
    "farm_register": {"场户编号": "T-F1", "场户名称": "回归场", "所在区域": "测试区"},
    "vaccine_manage": {"疫苗名称": "回归苗", "疫苗类型": "灭活苗", "生产厂家": "回归厂"},
    "immunity_record": {"关联场户": "回归场", "畜种": "肉鸡", "疫苗名称": "回归苗"},
    "antibody_test": {"关联场户": "回归场", "样品编号": "T-S1", "检测病种": "禽流感"},
    "outbreak_report": {"报告来源": "回归来源", "疑似病种": "回归病", "发生场户": "回归场"},
    "cull_disposal": {"关联疫情": "T-E1", "扑杀畜种": "肉鸡", "扑杀数量": 10},
    "epidemic_zone": {"关联疫情": "T-E1", "疫点范围": "1km", "疫区范围": "3km"},
    "quarantine_check": {"检疫对象": "回归对象", "检疫畜种": "肉鸡", "检疫数量": 10},
    "disinfect_work": {"消毒对象": "回归对象", "消毒范围": "通道", "消毒药剂": "过氧乙酸"},
    "monitor_survey": {"调查病种": "回归病", "调查区域": "回归区", "调查户数": "5户"},
    "emergency_supply": {"物资名称": "回归物资", "物资类型": "消毒类", "数量": 10},
    "personnel_train": {"培训主题": "回归主题", "培训对象": "防疫员", "培训讲师": "回归讲师"},
    "lab_accredit": {"实验室名称": "回归实验室", "认证项目": "核酸", "认证机构": "认可委"},
    "data_reporting": {"报送单位": "回归单位", "报送内容": "回归内容", "报送时间": "2026-12-07"},
    "cross_border": {"联防区域": "回归区", "参与单位": "回归单位", "联防措施": "联合监测"},
    "compensation_fund": {"关联疫情": "T-E1", "补偿对象": "回归户", "扑杀数量": 10},
    "risk_assessment": {"评估对象": "回归对象", "评估病种": "回归病", "风险因素": "流通"},
    "annual_summary": {"总结年份": "2026", "免疫密度": "90%", "疫情次数": "0次"},
}


def check(name, condition, detail=""):
    global FAIL
    print(("  [PASS] " if condition else "  [FAIL] ") + name + ("" if condition else f"  {detail}"))
    if not condition:
        FAIL += 1


for module in MODULES:
    print(f"== {module} ==")
    status, page = call("GET", f"/{module}?page=1&size=5")
    check("列表契约 {items,total,page,size}",
          status == 200 and set(["items", "total", "page", "size"]).issubset(page), str(page)[:120])
    before = page["total"]

    # 缺必填 -> ok=False，且回滚不落库
    status, bad = call("POST", f"/{module}", {"values": {}})
    check("缺字段登记被拒 ok=False", status == 200 and bad["ok"] is False and "缺少必填字段" in bad["message"], str(bad)[:120])
    status, page2 = call("GET", f"/{module}?size=1")
    check("拒绝后总数不变（事务回滚）", page2["total"] == before, f"{page2['total']} != {before}")

    # 正常登记 -> ok=True，落库且为初始状态、pending=True
    status, created = call("POST", f"/{module}", {"values": SAMPLE[module]})
    entry = created.get("entry") or {}
    check("正常登记 ok=True 并返回 entry", created["ok"] and entry.get("id"), str(created)[:120])
    check("新登记 pending=True 且 abnormal=False", entry.get("pending") is True and entry.get("abnormal") is False)

    # 非法动作 -> ok=False 回滚，状态不变
    original_status = entry.get("status")
    status, rejected = call("POST", f"/{module}/{entry['id']}/actions", {"action": "不存在的动作"})
    check("非法动作被拒", rejected["ok"] is False, str(rejected)[:120])
    status, fetched = call("GET", f"/{module}/{entry['id']}")
    check("拒绝后原状态保持", fetched["status"] == original_status, f"{fetched['status']} != {original_status}")

    # 单条详情接口契约不变
    check("详情接口返回完整记录", fetched["id"] == entry["id"])

# 导出接口仍可用
status, headers = None, None
req = urllib.request.Request(BASE + "/emergency_supply/export")
with urllib.request.urlopen(req, timeout=10) as resp:
    status = resp.status
    ctype = resp.headers.get("Content-Type", "")
check("CSV 导出接口保持可用", status == 200 and "text/csv" in ctype, ctype)

print(f"\n回归失败数：{FAIL}")
sys.exit(1 if FAIL else 0)
