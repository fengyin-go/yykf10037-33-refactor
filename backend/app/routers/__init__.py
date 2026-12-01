"""业务路由汇总：跨模块协同路由 + 通用资源路由。

跨模块固定路径必须先注册，否则会被 /api/{module}/{entry_id} 抢先匹配。
"""
from __future__ import annotations

from app.routers import cross_module, resource

ROUTERS = [cross_module, resource]