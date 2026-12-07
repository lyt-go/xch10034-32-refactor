# 重大动物疫病防控系统

防疫员、检疫员和兽医主管共同管理养殖场免疫接种和疫情排查，记录抗体检测结果和扑杀处置，核验免疫密度后按防控方案启动应急响应。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/views/HandoverView.vue       出库交接台（交接编号驱动两侧办理）
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/routers/handover.py  出库交接固定路径（注册在动态路由之前）
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架（DomainError 回滚边界）
│   ├── app/services/handover.py 交接台账领域（编号唯一凭据/互斥终态/幂等）
│   └── app/store.py          SQLite 仓库：模块表与交接表分表分事务
├── tests/                    端到端与全模块回归脚本（标准库，对真实服务发 HTTP）
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 养殖场登记 | `farm_register` | 场户档案 | 场户编号、场户名称、所在区域 |
| 疫苗管理 | `vaccine_manage` | 疫苗档案 | 疫苗名称、疫苗类型、生产厂家 |
| 免疫记录 | `immunity_record` | 免疫档案 | 关联场户、畜种、疫苗名称 |
| 抗体检测 | `antibody_test` | 检测报告 | 关联场户、样品编号、检测病种 |
| 疫情报告 | `outbreak_report` | 疫情档案 | 报告来源、疑似病种、发生场户 |
| 扑杀处置 | `cull_disposal` | 处置档案 | 关联疫情、扑杀畜种、扑杀数量 |
| 疫区划定 | `epidemic_zone` | 疫区档案 | 关联疫情、疫点范围、疫区范围 |
| 检疫监督 | `quarantine_check` | 检疫档案 | 检疫对象、检疫畜种、检疫数量 |
| 消毒灭源 | `disinfect_work` | 消毒记录 | 消毒对象、消毒范围、消毒药剂 |
| 流行病学调查 | `monitor_survey` | 流调档案 | 调查病种、调查区域、调查户数 |
| 应急物资 | `emergency_supply` | 物资档案 | 物资名称、物资类型、数量 |
| 人员培训 | `personnel_train` | 培训记录 | 培训主题、培训对象、培训讲师 |
| 实验室认证 | `lab_accredit` | 认证档案 | 实验室名称、认证项目、认证机构 |
| 信息报送 | `data_reporting` | 报送档案 | 报送单位、报送内容、报送时间 |
| 跨境联防 | `cross_border` | 联防档案 | 联防区域、参与单位、联防措施 |
| 扑杀补偿 | `compensation_fund` | 补偿档案 | 关联疫情、补偿对象、扑杀数量 |
| 风险评估 | `risk_assessment` | 评估报告 | 评估对象、评估病种、风险因素 |
| 年度总结 | `annual_summary` | 总结报告 | 总结年份、免疫密度、疫情次数 |

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。

## 写入事务边界

- 每次登记/动作在 `store.edit(module)` 内开启 `BEGIN IMMEDIATE` 事务；业务校验
  失败由服务层抛 `DomainError`，事务显式 `rollback`，接口仍按旧契约返回
  `ok=false` 与原因。
- 校验通过后在上下文退出时显式 `commit`，提交发生在路由组装 HTTP 回复之前。
  因此“写入成功但回复中断（客户端断连）”只丢失回执，登记仍然落库，可凭交接
  编号从原工作台查回。
- 交接台账（`handovers` 表）与各业务模块分表、分事务：工单保存失败只回滚
  工单自身，不会撤销已提交的物资出库，也不允许同箱数的另一笔顶替原件。

## 出库交接（应急物资 × 消毒灭源）

- 交接编号写在原表单的“备注说明”里，原表单字段、状态机、接口输入输出均不变；
  工作台筛选栏新增“备注说明”，可按交接编号查回原件及经办席位。
- 一张交接单只有一条办结路径：仓库“收回换领”与班组“领用确认/退回换领”
  互斥，先凭有效编号办结者锁定终态（待验入 → 已收回换领 / 已退回换领 /
  已领用确认），退回与领用不能都确认。
- 交接编号是唯一继续凭据，箱数或录入内容不能替代；同箱数的另一笔（如 J2）
  无法改挂或顶替已归属 J1 的工单。
- 已终态后重复同一动作幂等返回原结果（不新增事件），重复冲突动作直接拒绝。
- 前端入口为侧边栏“出库交接台”（`/handovers`），后端接口前缀 `/api/handovers`，
  固定路径注册在 `/api/{module}` 动态路由之前。
- 验证脚本：`tests/e2e_handover.py`（J1/J2 全场景含真实 TCP 断连）、
  `tests/regression_modules.py`（18 模块契约与回滚回归）。
