"""队伍调度领域服务：调度单状态流转 + 配套装备核验。

配套装备的办理结果统一落在“办理回执”里：
- 选用/撤回配套装备会为当前调度单写一条回执；
- 确认出动时只认本调度单自己的配套回执，再去物资调配模块的审批回执里
  核对这批装备是否获准携带，绝不拿另一模块同号记录顶替。
"""
from __future__ import annotations

import uuid
from typing import Any

from app.services.base import BaseModuleService
from app.services.receipts import receipt_log
from app.store import store

ATTACH_ACTIONS = ("选用配套装备", "配套装备", "选用配套")
WITHDRAW_ACTIONS = ("撤回配套装备", "撤回配套", "解除配套")
CONFIRM_ACTION = "确认出动"

ALLOC_ID_KEYS = (
    "material_alloc_id",
    "alloc_id",
    "调配单编号",
    "调配单id",
    "调配单ID",
    "物资调配单",
    "allocation_id",
)


def _read_alloc_id(payload: dict[str, Any]) -> int | None:
    for key in ALLOC_ID_KEYS:
        value = payload.get(key)
        if value in (None, ""):
            continue
        try:
            return int(value)
        except (TypeError, ValueError):
            continue
    material = payload.get("material_alloc") or payload.get("配套物资")
    if isinstance(material, dict):
        return _read_alloc_id(material)
    return None


def _approval_evidence(alloc_id: int) -> dict[str, Any]:
    """取出物资调配模块里这张调配单自己的审批回执。"""
    receipt = receipt_log.latest_ok("material_alloc", alloc_id, "审批调配")
    if receipt is None:
        return {
            "可用": False,
            "原因": "所选配套物资尚未取得调配审批回执",
            "material_alloc_id": alloc_id,
        }

    alloc = store.find("material_alloc", alloc_id)
    approved_status = (receipt.get("entry") or {}).get("status")
    if alloc is None:
        return {
            "可用": False,
            "原因": f"物资调配单 {alloc_id} 不存在或已归档",
            "material_alloc_id": alloc_id,
            "审批回执编号": receipt["receipt_id"],
        }
    if approved_status not in ("运输中", "已签收"):
        return {
            "可用": False,
            "原因": f"调配单 {alloc_id} 的审批结果未生效（{approved_status or '未知'}）",
            "material_alloc_id": alloc_id,
            "审批回执编号": receipt["receipt_id"],
        }

    return {
        "可用": True,
        "material_alloc_id": alloc_id,
        "调配单编号": alloc_id,
        "物资名称": alloc.get("物资名称"),
        "调配数量": alloc.get("调配数量"),
        "来源站点": alloc.get("来源站点"),
        "目标地点": alloc.get("目标地点"),
        "审批回执编号": receipt["receipt_id"],
        "审批动作": receipt.get("action"),
        "审批结果": approved_status,
        "审批说明": receipt.get("message"),
        "审批时间": receipt.get("created_at"),
        "审批请求编号": receipt.get("request_id"),
    }


def _active_kit_holder(alloc_id: int) -> dict[str, Any] | None:
    """找出当前真正持有这批配套物资的队伍；已撤回的不算。"""
    for deploy in store.rows("team_deploy"):
        kit = deploy.get("配套装备")
        if (
            kit
            and kit.get("状态") == "已配套"
            and int(kit.get("material_alloc_id", 0)) == alloc_id
        ):
            return deploy
    return None


class TeamDeployService(BaseModuleService):
    MODULE = "team_deploy"
    ENTITY = "调度单"
    OPERATION_TERM = "确认出动"
    LIST_FIELDS = ["队伍名称", "出动人数", "装备清单", "出动时间", "目标区域", "负责人", "调度状态", "备注说明"]
    REQUIRED_FIELDS = ["队伍名称", "出动人数", "装备清单"]
    STATUS_ORDER = ["草稿", "待确认", "已出动", "已归建"]
    ACTION_RULES = {"确认出动": "已出动", "调整部署": "草稿", "执行归建": "已归建"}
    NEGATIVE_ACTIONS = []

    # ------------------------------------------------------------------
    # 配套装备：选用 / 撤回 都写入本调度单的办理回执
    # ------------------------------------------------------------------
    def before_action(
        self,
        entry: dict[str, Any],
        action: str,
        payload: dict[str, Any],
    ) -> str | None:
        if action != CONFIRM_ACTION:
            return None
        kit = entry.get("配套装备")
        if not kit or kit.get("状态") != "已配套":
            return None  # 未关联配套物资的普通出动照旧办理

        # 必须消费本调度单自己的选用回执，避免另一队或另一模块的同号单。
        owner_receipt = receipt_log.latest_ok(
            self.MODULE,
            int(entry["id"]),
            kit.get("选用动作"),
            details_match={"配套编号": kit.get("配套编号")},
        )
        if owner_receipt is None:
            return "本调度单的配套装备缺少有效办理回执，不能确认出动"

        evidence = _approval_evidence(int(kit["material_alloc_id"]))
        if not evidence["可用"]:
            return f"所选配套装备不可用于出动：{evidence['原因']}"
        if kit.get("物资名称") and evidence.get("物资名称") != kit.get("物资名称"):
            return (
                "所选配套装备与审批回执不一致："
                f"配套为「{kit.get('物资名称')}」，审批为「{evidence.get('物资名称')}」"
            )
        return None

    def action_details(
        self,
        entry: dict[str, Any],
        action: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        if action != CONFIRM_ACTION:
            return {}
        kit = entry.get("配套装备")
        if not kit or kit.get("状态") != "已配套":
            return {}
        evidence = _approval_evidence(int(kit["material_alloc_id"]))
        return {
            "配套装备": dict(kit),
            "出动依据": evidence,
            "依据来源": "material_alloc.审批调配",
        }

    def handle_extra_action(
        self,
        entry: dict[str, Any],
        action: str,
        payload: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, str, bool, dict[str, Any]] | None:
        if action in ATTACH_ACTIONS:
            return self._attach_kit(entry, action, payload)
        if action in WITHDRAW_ACTIONS:
            return self._withdraw_kit(entry, action, payload)
        return None

    def _attach_kit(
        self,
        entry: dict[str, Any],
        action: str,
        payload: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, str, bool, dict[str, Any]]:
        alloc_id = _read_alloc_id(payload)
        if alloc_id is None:
            return None, "选用配套装备需要指定物资调配单编号", False, {}

        alloc = store.find("material_alloc", alloc_id)
        if alloc is None:
            return None, f"物资调配单 {alloc_id} 不存在或已归档", False, {}

        current = entry.get("配套装备")
        if current and current.get("状态") == "已配套":
            return (
                None,
                f"调度单已配套「{current.get('物资名称', '')}」，请先撤回原配套",
                False,
                {},
            )

        # 同一批调配物资只能配套给一支队伍；配错队时先撤回再给正确队伍。
        holder = _active_kit_holder(alloc_id)
        if holder is not None and int(holder.get("id", 0)) != int(entry.get("id", 0)):
            return (
                None,
                f"物资调配单 {alloc_id} 已配套给调度单 {holder.get('id')}，请先撤回原配套",
                False,
                {},
            )

        kit = {
            "配套编号": uuid.uuid4().hex,
            "material_alloc_id": alloc_id,
            "调配单编号": alloc_id,
            "物资名称": alloc.get("物资名称"),
            "调配数量": alloc.get("调配数量"),
            "来源站点": alloc.get("来源站点"),
            "目标地点": alloc.get("目标地点"),
            "状态": "已配套",
            "选用动作": action,
        }
        entry["配套装备"] = kit
        entry.setdefault("配套装备记录", []).append(dict(kit, 操作="选用"))
        evidence = _approval_evidence(alloc_id)
        message = f"调度单已选用配套装备「{kit['物资名称']}」"
        message += "，审批回执已就绪" if evidence["可用"] else "，等待物资调配审批回执"
        return entry, message, True, {
            "配套编号": kit["配套编号"],
            "配套装备": dict(kit),
            "审批核对": evidence,
        }

    def _withdraw_kit(
        self,
        entry: dict[str, Any],
        action: str,
        payload: dict[str, Any],
    ) -> tuple[dict[str, Any] | None, str, bool, dict[str, Any]]:
        kit = entry.get("配套装备")
        if not kit or kit.get("状态") != "已配套":
            return None, "调度单当前没有可撤回的配套装备", False, {}

        requested = _read_alloc_id(payload)
        if requested is not None and requested != int(kit["material_alloc_id"]):
            return (
                None,
                f"调度单配套的是物资调配单 {kit['material_alloc_id']}，与撤回目标 {requested} 不一致",
                False,
                {},
            )

        kit["状态"] = "已撤回"
        entry.setdefault("配套装备记录", []).append(dict(kit, 操作="撤回"))
        evidence = _approval_evidence(int(kit["material_alloc_id"]))
        return entry, f"已撤回配套装备「{kit.get('物资名称', '')}」，原物资调配审批仍可查看", True, {
            "配套编号": kit["配套编号"],
            "配套装备": dict(kit),
            "审批核对": evidence,
        }
