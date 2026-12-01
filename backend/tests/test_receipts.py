"""测试办理回执：模块隔离、重复提交回放、配套装备出动核对。"""
from __future__ import annotations

import unittest

from app.services import service_for
from app.services.receipts import receipt_log
from app.store import store


def material():
    return service_for("material_alloc")


def team():
    return service_for("team_deploy")


class ReceiptTestCase(unittest.TestCase):
    def setUp(self) -> None:
        store.reset()
        receipt_log.reset()

    def tearDown(self) -> None:
        store.reset()
        receipt_log.reset()

    def approve(self, alloc_id: int, request_id: str | None = None):
        return material().execute_action(alloc_id, "审批调配", {}, request_id)

    def attach(self, deploy_id: int, alloc_id: int, request_id: str | None = None):
        return team().execute_action(
            deploy_id, "选用配套装备", {"material_alloc_id": alloc_id}, request_id)

    def confirm(self, deploy_id: int, request_id: str | None = None):
        return team().execute_action(deploy_id, "确认出动", {}, request_id)

    def withdraw(self, deploy_id: int, alloc_id: int):
        return team().execute_action(
            deploy_id, "撤回配套装备", {"material_alloc_id": alloc_id})


class TestReceiptIsolation(ReceiptTestCase):
    def test_receipts_are_scoped_by_module_and_record(self):
        """物资审批回执不能出现在队伍调度的同号记录下。"""
        self.approve(2)
        self.assertIsNotNone(material().find_receipt(2, "审批调配"))
        self.assertIsNone(team().find_receipt(2, "审批调配"))
        self.assertEqual(team().list_receipts(entry_id=2), [])

    def test_duplicate_request_id_replays_instead_of_resubmitting(self):
        """同一模块同一 request_id 只办理一次，迟到恢复时回放原回执。"""
        entry, message, first = self.approve(2, "mat-1")
        self.assertTrue(first["ok"])
        self.assertFalse(first["replayed"])

        entry, message, replay = self.approve(2, "mat-1")
        self.assertEqual(replay["receipt_id"], first["receipt_id"])
        self.assertTrue(replay["replayed"])
        self.assertEqual(len(material().list_receipts(entry_id=2, action="审批调配")), 1)

    def test_same_request_id_in_other_module_is_not_reused(self):
        """队伍页面用同号 request_id 也不会补提成物资审批。"""
        self.approve(2, "shared-1")
        entry, message, receipt = self.confirm(1, "shared-1")
        self.assertTrue(receipt["ok"])
        self.assertFalse(receipt["replayed"])
        self.assertEqual(receipt["module"], "team_deploy")

    def test_failed_confirmation_keeps_receipt(self):
        """缺配套审批回执的出动失败也要留痕，补上审批后仍可正常出动。"""
        self.attach(2, 3)  # 调配单3没有审批回执
        entry, message, failed = self.confirm(2)
        self.assertFalse(failed["ok"])
        self.assertIn("审批回执", failed["message"])

        self.approve(3)
        entry, message, receipt = self.confirm(2)
        self.assertTrue(receipt["ok"])
        self.assertEqual(entry["status"], "已出动")


class TestEquipmentApproval(ReceiptTestCase):
    def test_ordinary_deployment_unaffected(self):
        """未关联配套物资的出动照旧办理。"""
        entry, message, receipt = self.confirm(2)
        self.assertTrue(receipt["ok"])
        self.assertEqual(entry["status"], "已出动")
        self.assertEqual(receipt["details"], {})

    def test_deployment_without_approval_is_blocked(self):
        """已选配套物资但没有审批回执时不能确认出动。"""
        self.attach(2, 2)
        entry, message, receipt = self.confirm(2)
        self.assertFalse(receipt["ok"])
        self.assertIsNone(entry)
        self.assertEqual(store.find("team_deploy", 2)["status"], "待确认")
        self.assertIn("审批回执", message)

    def test_deployment_carries_approval_evidence(self):
        """有审批回执时出动带上实际办理依据。"""
        self.approve(2)
        self.attach(2, 2)
        entry, message, receipt = self.confirm(2)
        self.assertTrue(receipt["ok"])
        self.assertEqual(entry["status"], "已出动")
        evidence = receipt["details"]["出动依据"]
        self.assertTrue(evidence["可用"])
        self.assertEqual(evidence["material_alloc_id"], 2)
        self.assertEqual(evidence["物资名称"], "饮用水")
        self.assertEqual(receipt["details"]["依据来源"], "material_alloc.审批调配")

    def test_wrong_team_equipment_withdrawn_then_reassigned(self):
        """配错队时先撤回；错误配套不能被拿去确认出动，原审批仍可查看。"""
        self.approve(2)
        entry, message, attach_receipt = self.attach(2, 2)
        self.assertTrue(attach_receipt["ok"])

        # 另一队不能直接抢走同一批物资
        entry, message, blocked = self.attach(4, 2)
        self.assertFalse(blocked["ok"])
        self.assertIn("已配套给调度单 2", message)

        # 撤回后错误配套不再生效，普通出动照旧
        entry, message, withdraw_receipt = self.withdraw(2, 2)
        self.assertTrue(withdraw_receipt["ok"])
        entry, message, confirm_receipt = self.confirm(2)
        self.assertTrue(confirm_receipt["ok"])
        self.assertEqual(confirm_receipt["details"], {})

        # 正确队伍重新配套并能核对到原审批
        entry, message, reattach = self.attach(4, 2)
        self.assertTrue(reattach["ok"])
        entry, message, confirm_receipt = self.confirm(4)
        self.assertTrue(confirm_receipt["ok"])
        self.assertTrue(confirm_receipt["details"]["出动依据"]["可用"])

        # 原调配审批回执仍然可查
        approval = material().find_receipt(2, "审批调配")
        self.assertIsNotNone(approval)
        self.assertTrue(approval["ok"])

    def test_withdraw_requires_matching_allocation(self):
        """撤回目标与当前配套不一致时不改动记录。"""
        self.approve(2)
        self.attach(2, 2)
        entry, message, receipt = self.withdraw(2, 3)
        self.assertFalse(receipt["ok"])
        self.assertEqual(store.find("team_deploy", 2)["配套装备"]["material_alloc_id"], 2)

    def test_equipment_requires_own_team_receipt(self):
        """配套装备必须来自本调度单自己的选用回执。"""
        self.approve(2)
        self.attach(2, 2)
        deploy = store.find("team_deploy", 2)
        deploy["配套装备"]["配套编号"] = "伪造配套"

        entry, message, receipt = self.confirm(2)
        self.assertFalse(receipt["ok"])
        self.assertIn("有效办理回执", message)


if __name__ == "__main__":
    unittest.main()
