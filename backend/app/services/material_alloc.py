"""物资调配领域服务：调配单状态流转 + 审批回执。

审批调配成功后，回执里带上本调配单的实际办理结果（物资、数量、来源站点、
目标地点），队伍调度选配套装备时只核对这份属于本调配单的回执。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService

APPROVE_ACTION = "审批调配"


class MaterialAllocService(BaseModuleService):
    MODULE = "material_alloc"
    ENTITY = "调配单"
    OPERATION_TERM = APPROVE_ACTION
    LIST_FIELDS = ["物资名称", "调配数量", "来源站点", "目标地点", "调配时间", "接收单位", "调配状态", "备注说明"]
    REQUIRED_FIELDS = ["物资名称", "调配数量", "来源站点"]
    STATUS_ORDER = ["草稿", "待审批", "运输中", "已签收"]
    ACTION_RULES = {APPROVE_ACTION: "运输中", "追加调拨": "待审批", "确认签收": "已签收"}
    NEGATIVE_ACTIONS = []

    def action_details(
        self,
        entry: dict[str, Any],
        action: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        if action != APPROVE_ACTION:
            return {}
        return {
            "物资名称": entry.get("物资名称"),
            "调配数量": entry.get("调配数量"),
            "来源站点": entry.get("来源站点"),
            "目标地点": entry.get("目标地点"),
            "接收单位": entry.get("接收单位"),
            "审批结果": entry.get("status"),
            "关联队伍调度单": entry.get("team_deploy_id"),
            "可供队伍出动核对": True,
        }
