"""业务路由汇总：交接固定路径在前，通用动态资源路由在后。"""
from __future__ import annotations

from app.routers import handover, resource

ROUTERS = [handover, resource]
