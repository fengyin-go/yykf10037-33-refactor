"""办理回执日志：按“模块 + 记录 + 动作”隔离每次办理的实际结果。

页面只认自己模块的回执，跨模块核对（例如队伍出动核对物资审批）也通过
同一份回执条目完成，避免不同模块编号相同的记录互相串用。

办理请求带 `request_id` 时，同一模块下重复的请求直接回放已有回执，
既不会把物资审批补提成队伍调度，也不会因为换页面而重复提交。
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from itertools import count
from typing import Any


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class ReceiptLog:
    """轻量内存回执表；重启后回执清空，业务记录仍由 Store 持有。"""

    def __init__(self) -> None:
        self._items: list[dict[str, Any]] = []
        self._pending: dict[tuple[str, str], dict[str, Any]] = {}
        self._sequence = count(1)

    def reset(self) -> None:
        """清空回执；只用于测试把场景恢复到未办理状态。"""
        self._items.clear()
        self._pending.clear()
        self._sequence = count(1)

    # ------------------------------------------------------------------
    # 在途待办：请求已到达后端、但办理回执还没写入时先登记
    # ------------------------------------------------------------------
    def mark_pending(self, module: str, request_id: str, entry_id: int, action: str) -> None:
        self._pending[(module, request_id)] = {
            "module": module,
            "request_id": request_id,
            "entry_id": int(entry_id),
            "action": action,
            "created_at": _now(),
        }

    def clear_pending(self, module: str, request_id: str | None) -> None:
        if request_id:
            self._pending.pop((module, request_id), None)

    def list_pending(
        self,
        module: str,
        request_id: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        items = [
            deepcopy(item) for (item_module, _), item in self._pending.items()
            if item_module == module and (request_id is None or item["request_id"] == request_id)
        ]
        return items[-limit:]

    def record(
        self,
        *,
        module: str,
        entry_id: int | None,
        action: str,
        ok: bool,
        message: str,
        entry: dict[str, Any] | None = None,
        details: dict[str, Any] | None = None,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        item = {
            "receipt_id": next(self._sequence),
            "module": module,
            "entry_id": int(entry_id) if entry_id is not None else None,
            "action": action,
            "ok": bool(ok),
            "message": message,
            "entry": deepcopy(entry) if entry is not None else None,
            "details": deepcopy(details) if details else {},
            "request_id": request_id or None,
            "created_at": _now(),
        }
        self._items.append(item)
        if request_id:
            self._pending.pop((module, request_id), None)
        return deepcopy(item)

    def list(
        self,
        *,
        module: str | None = None,
        entry_id: int | None = None,
        action: str | None = None,
        request_id: str | None = None,
        ok: bool | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        matched = [
            item for item in self._items
            if (module is None or item["module"] == module)
            and (entry_id is None or item["entry_id"] == int(entry_id))
            and (action is None or item["action"] == action)
            and (request_id is None or item["request_id"] == request_id)
            and (ok is None or item["ok"] is ok)
        ]
        if limit > 0:
            matched = matched[-limit:]
        return [deepcopy(item) for item in reversed(matched)]

    def latest(
        self,
        module: str,
        entry_id: int,
        action: str | None = None,
    ) -> dict[str, Any] | None:
        for item in reversed(self._items):
            if item["module"] != module or item["entry_id"] != int(entry_id):
                continue
            if action is not None and item["action"] != action:
                continue
            return deepcopy(item)
        return None

    def find_by_request(self, module: str, request_id: str) -> dict[str, Any] | None:
        """同一模块内的办理请求回执；不同模块的同号单不会互相命中。"""
        for item in reversed(self._items):
            if item["module"] == module and item["request_id"] == request_id:
                return deepcopy(item)
        return None

    def latest_ok(
        self,
        module: str,
        entry_id: int,
        action: str | None = None,
        *,
        details_match: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """最近的、实际办理成功的回执；失败回执不会盖住之前的结果。"""
        for item in reversed(self._items):
            if item["module"] != module or item["entry_id"] != int(entry_id):
                continue
            if not item.get("ok"):
                continue
            if action is not None and item["action"] != action:
                continue
            if details_match:
                details = item.get("details") or {}
                if any(details.get(key) != value for key, value in details_match.items()):
                    continue
            return deepcopy(item)
        return None


receipt_log = ReceiptLog()
