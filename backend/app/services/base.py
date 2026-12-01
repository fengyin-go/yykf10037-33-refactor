"""模块服务基类：共享查询、登记、动作和统计骨架，业务差异留在各模块文件。"""
from __future__ import annotations

from typing import Any

from app.services.receipts import receipt_log
from app.store import store

ActionOutcome = tuple[dict[str, Any] | None, str, bool, dict[str, Any]]


class BaseModuleService:
    MODULE = ""
    ENTITY = ""
    LIST_FIELDS: list[str] = []
    REQUIRED_FIELDS: list[str] = []
    STATUS_ORDER: list[str] = []
    ACTION_RULES: dict[str, str] = {}
    NEGATIVE_ACTIONS: list[str] = []
    OPERATION_TERM = ""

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

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        missing = [
            field for field in self.REQUIRED_FIELDS
            if not str(values.get(field) or "").strip()
        ]
        if missing:
            return None, missing
        rows = store.rows(self.MODULE)
        entry = {"id": max((int(row.get("id", 0)) for row in rows), default=0) + 1}
        entry.update({field: values.get(field) for field in self.LIST_FIELDS})
        entry["status"] = self.STATUS_ORDER[0]
        entry["pending"] = True
        entry["abnormal"] = False
        rows.append(entry)
        self.record_receipt(
            entry["id"], "登记", ok=True,
            message=f"{self.ENTITY}已登记", entry=entry,
        )
        return entry, []

    # ------------------------------------------------------------------
    # 动作执行：子类通过 before_action / after_action / handle_extra_action
    # 注入业务差异，实际状态流转和回执写入仍只有这一套骨架。
    # ------------------------------------------------------------------
    def run_action(
        self,
        entry_id: int,
        action: str,
        payload: dict[str, Any] | None = None,
        request_id: str | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        entry, message, receipt = self.execute_action(entry_id, action, payload, request_id)
        return entry, message

    def execute_action(
        self,
        entry_id: int,
        action: str,
        payload: dict[str, Any] | None = None,
        request_id: str | None = None,
    ) -> tuple[dict[str, Any] | None, str, dict[str, Any]]:
        """执行动作并返回本次办理的回执条目，供接口原样回给页面。

        同一模块内带相同 request_id 的重复请求直接回放已有回执：
        回执中断后恢复、换页面后再进原页，都能找回已经发出的办理动作。
        """
        if request_id:
            seen = receipt_log.find_by_request(self.MODULE, request_id)
            if seen is not None:
                replay = dict(seen)
                replay["replayed"] = True
                current = self.get_entry(entry_id) if seen.get("entry_id") == entry_id else None
                return current or seen.get("entry"), seen["message"], replay
            # 请求已到达后端，先登记在途待办；办理回执写入后自动出清。
            receipt_log.mark_pending(self.MODULE, request_id, entry_id, action)

        entry, message, ok, details = self._perform(entry_id, action, payload)
        receipt = self.record_receipt(
            entry_id, action, ok=ok, message=message, entry=entry,
            details=details, request_id=request_id,
        )
        receipt["replayed"] = False
        return entry, message, receipt

    def _perform(
        self,
        entry_id: int,
        action: str,
        payload: dict[str, Any] | None = None,
    ) -> ActionOutcome:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档", False, {}

        blocked = self.before_action(entry, action, payload or {})
        if blocked:
            return None, blocked, False, {}

        extra = self.handle_extra_action(entry, action, payload or {})
        if extra is not None:
            extra_entry, extra_message, extra_ok, extra_details = extra
            return extra_entry, extra_message, bool(extra_ok), extra_details

        target = self.ACTION_RULES.get(action)
        if target is None:
            return (
                None,
                f"动作「{action}」不属于{self.MODULE}可执行范围",
                False,
                {},
            )

        entry["status"] = target
        entry["pending"] = target != self.STATUS_ORDER[-1]
        entry["abnormal"] = action in self.NEGATIVE_ACTIONS
        message = self.after_action(entry, action, f"{self.ENTITY}已{action}", payload or {})
        details = self.action_details(entry, action, payload or {})
        return entry, message, True, details

    def before_action(
        self,
        entry: dict[str, Any],
        action: str,
        payload: dict[str, Any],
    ) -> str | None:
        """返回非空字符串表示拒绝本次动作，且不改变业务记录。"""
        return None

    def after_action(
        self,
        entry: dict[str, Any],
        action: str,
        message: str,
        payload: dict[str, Any],
    ) -> str:
        return message

    def action_details(
        self,
        entry: dict[str, Any],
        action: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        """随成功动作写入回执的实际办理依据，供跨模块核对。"""
        return {}

    def handle_extra_action(
        self,
        entry: dict[str, Any],
        action: str,
        payload: dict[str, Any],
    ) -> ActionOutcome | None:
        """处理不改变主状态、但需要留下办理回执的附加动作。"""
        return None

    def record_receipt(
        self,
        entry_id: int | None,
        action: str,
        *,
        ok: bool,
        message: str,
        entry: dict[str, Any] | None = None,
        details: dict[str, Any] | None = None,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        """把一次办理的实际结果写入本模块的回执条目。"""
        return receipt_log.record(
            module=self.MODULE,
            entry_id=entry_id,
            action=action,
            ok=ok,
            message=message,
            entry=entry,
            details=details,
            request_id=request_id,
        )

    def find_receipt(self, entry_id: int, action: str | None = None) -> dict[str, Any] | None:
        """按本模块 + 记录编号找回办理回执，绝不跨模块匹配同号记录。"""
        return receipt_log.latest(self.MODULE, entry_id, action)

    def find_successful_receipt(
        self,
        entry_id: int,
        action: str | None = None,
        *,
        details_match: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """找回本模块实际办理成功的回执，忽略后来的失败尝试。"""
        return receipt_log.latest_ok(
            self.MODULE, entry_id, action, details_match=details_match)

    def list_receipts(
        self,
        entry_id: int | None = None,
        action: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        return receipt_log.list(
            module=self.MODULE,
            entry_id=entry_id,
            action=action,
            limit=limit,
        )

    def list_pending(
        self,
        request_id: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """本模块已发出、但回执尚未写入的办理请求。"""
        return receipt_log.list_pending(self.MODULE, request_id=request_id, limit=limit)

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
