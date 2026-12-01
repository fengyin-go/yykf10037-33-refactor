"""跨模块协同路由：查询灾害事件影响链、物资储量检查等跨模块功能。"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query

from app.services import service_for
from app.services.orchestrator import (
    check_material_stock,
    get_event_impact,
)

router = APIRouter(prefix="/api/cross-module", tags=["跨模块协同"])


@router.get("/event-impact/{event_id}")
def read_event_impact(event_id: int) -> dict:
    """查询灾害事件对所有关联模块的影响。

    返回该灾害事件在队伍调度、物资调配、搜救跟踪、
    损失评估、恢复重建、避难场所等所有模块中的关联记录。
    """
    result = get_event_impact(event_id)
    if "error" in result:
        raise HTTPException(status_code=404, detail=result["error"])
    return result


@router.get("/stock-check")
def read_stock_check(
    material_name: str = Query(..., description="物资名称"),
    quantity: int = Query(..., ge=0, description="需求数量"),
) -> dict:
    """检查物资储备站储量是否满足调配需求。

    物资调配消费物资储备数据：汇总所有已启用储备站中
    匹配物资的储量总量，判断是否满足调配需求。
    """
    return check_material_stock(material_name, quantity)


@router.get("/material-approval")
def read_material_approval(
    alloc_id: int = Query(..., ge=1, description="物资调配单编号"),
) -> dict:
    """核对某张物资调配单自己的审批办理回执。

    队伍调度选用配套物资后，用这个接口确认这批装备已经获准携带；
    回执按 material_alloc 模块和调配单编号取，不会命中其他模块的同号记录。
    """
    material_service = service_for("material_alloc")
    if material_service is None:  # pragma: no cover - 注册表固定包含该模块
        raise HTTPException(status_code=404, detail="物资调配模块未注册")
    if material_service.get_entry(alloc_id) is None:
        raise HTTPException(status_code=404, detail=f"物资调配单 {alloc_id} 不存在或已归档")

    receipts = material_service.list_receipts(entry_id=alloc_id, action="审批调配", limit=20)
    receipts = [item for item in receipts if item.get("ok")]
    if not receipts:
        return {
            "可用": False,
            "原因": "该调配单尚无审批办理回执",
            "material_alloc_id": alloc_id,
            "审批回执": None,
        }

    receipt = receipts[0]
    approved_status = (receipt.get("entry") or {}).get("status")
    if approved_status not in ("运输中", "已签收"):
        return {
            "可用": False,
            "原因": "审批回执未产生可执行的调配结果",
            "material_alloc_id": alloc_id,
            "审批回执": receipt,
        }

    details = receipt.get("details") or {}
    return {
        "可用": True,
        "material_alloc_id": alloc_id,
        "物资名称": details.get("物资名称"),
        "调配数量": details.get("调配数量"),
        "来源站点": details.get("来源站点"),
        "目标地点": details.get("目标地点"),
        "审批结果": approved_status,
        "审批回执编号": receipt.get("receipt_id"),
        "审批时间": receipt.get("created_at"),
        "审批回执": receipt,
    }
