"""异议补件恢复送达转办验收场景（直接跑服务层，不依赖 HTTP）。

运行：cd backend && .venv/bin/python tests/test_objection_supplement.py
覆盖：
- 丙案：联系方式缺失无从续办 → 补录本案联系方式 → 恢复送达转办发出续办回执；
- 同一补偿对象别案的联系方式不能拿来补用；
- 甲案：旧区纸签到物业代收、签回迟到，新区电话联系并确认，确认只能一次，
  旧区已接收未回填的签字不作废，联系方式变更不抹去原到件；
- 乙案：新区先收到当事人有效确认，乙案保持原转办；
- 信息报送按续办回执办结，未送达意见退给当期负责人；
- 两个原补件页面可查询办理资格，确认哪一席有下一步办理资格。
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ["WORKBENCH_DB"] = str(
    Path(tempfile.mkdtemp(prefix="objection_sup_")) / "test.sqlite3"
)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.services import service_for  # noqa: E402
from app.store import store  # noqa: E402


def reset_store() -> None:
    path = store.path
    if path.exists():
        path.unlink()
    store.__init__()


class ObjectionSupplementTest(unittest.TestCase):
    def setUp(self) -> None:
        reset_store()
        self.service = service_for("objection_supplement")
        assert self.service is not None

    @staticmethod
    def find(entry_id: int) -> dict:
        row = store.find("objection_supplement", entry_id)
        assert row is not None
        return row

    # ── 丙案：缺联系人无从续办，补齐后开启恢复送达转办 ──

    def test_resume_entry_requires_contact(self) -> None:
        entry, message = self.service.run_action(3, "恢复送达转办", "目标地区=华北区D县")
        self.assertIsNone(entry)
        self.assertIn("联系方式缺失", message)

        entry, message = self.service.run_action(3, "补录联系方式", "13601110003")
        self.assertIsNotNone(entry, message)
        # 补录本身不转办，仍待开启恢复送达转办
        self.assertEqual(entry["status"], "待补联系方式")
        self.assertEqual(entry["联系方式"], "13601110003")

        entry, message = self.service.run_action(3, "恢复送达转办", "目标地区=华北区D县")
        self.assertIsNotNone(entry, message)
        self.assertEqual(entry["status"], "续办转办中")
        self.assertEqual(entry["续办回执"], "XB-BJ-2026-1103")
        self.assertEqual(entry["负责地区"], "华北区D县")
        self.assertEqual(entry["原负责地区"], "华北区C县")
        # 转办批准保留旧区办理权限，也准新区自行联系补齐资料
        self.assertIn("旧区席(华北区C县)", entry["授权席位"])
        self.assertIn("新区席(华北区D县)", entry["授权席位"])

    def test_resume_only_once(self) -> None:
        entry, message = self.service.run_action(1, "恢复送达转办")
        self.assertIsNone(entry)
        self.assertIn("不能重复开启", message)

    # ── 同一补偿对象别案的联系方式不能补用 ──

    def test_contact_from_other_case_rejected(self) -> None:
        # 乙案与甲案同一补偿对象（张福旺），甲案的电话不能补用到乙案
        entry, message = self.service.run_action(2, "补录联系方式", "13901110001")
        self.assertIsNone(entry)
        self.assertIn("别案", message)
        # 丙案是另一补偿对象，不受别案限制
        entry, message = self.service.run_action(3, "补录联系方式", "13901110001")
        self.assertIsNotNone(entry, message)

    # ── 甲案：纸签迟到、新区电话确认、确认唯一、回填不作废 ──

    def test_case_jia_paper_sign_late_new_region_confirms(self) -> None:
        # 已生效的纸质送达保留责任地区和签入时间
        case = self.find(1)
        self.assertEqual(case["送达记录"][0]["地区"], "华东区A县")
        self.assertEqual(case["送达记录"][0]["签入时间"], "2026-11-20")

        # 联系方式变更不抹去原到件
        entry, message = self.service.run_action(1, "补录联系方式", "13901110009")
        self.assertIsNotNone(entry, message)
        self.assertEqual(entry["联系方式"], "13901110009")
        self.assertEqual(len(entry["送达记录"]), 1)
        self.assertEqual(entry["送达记录"][0]["签入时间"], "2026-11-20")

        # 旧区回填已接收但尚未回填的客户签字（迟到），不能作废
        entry, message = self.service.run_action(
            1, "登记送达", "地区=华东区A县；方式=纸质签收；时间=2026-11-24；摘要=客户签回迟到回填")
        self.assertIsNotNone(entry, message)
        self.assertEqual(len(entry["送达记录"]), 2)

        # 纸签已送到但回执未落库，新区执行电话联系并继续提交
        entry, message = self.service.run_action(1, "登记送达", "地区=华东区B县；方式=电话联系")
        self.assertIsNotNone(entry, message)
        entry, message = self.service.run_action(1, "确认送达", "地区=华东区B县")
        self.assertIsNotNone(entry, message)
        self.assertEqual(entry["status"], "已送达")
        self.assertEqual(entry["确认席位"], "新区席(华东区B县)")

        # 客户实际完成补件送达只能确认一次
        entry, message = self.service.run_action(1, "确认送达", "地区=华东区A县")
        self.assertIsNone(entry)
        self.assertIn("只能确认一次", message)

        # 旧区迟到的签字回填仍接收，不作废
        entry, message = self.service.run_action(
            1, "登记送达", "地区=华东区A县；方式=纸质签收；时间=2026-11-25；摘要=签回原件补登")
        self.assertIsNotNone(entry, message)
        self.assertEqual(len(entry["送达记录"]), 4)
        self.assertEqual(entry["送达记录"][0]["签入时间"], "2026-11-20")

        # 办理资格：确认席位拥有下一步办理资格
        self.assertIn("新区席(华东区B县)可办结报送", self.find(1)["办理资格"])

        # 信息报送按补件送达续办回执办结
        entry, message = self.service.run_action(1, "办结报送")
        self.assertIsNotNone(entry, message)
        self.assertEqual(entry["status"], "已办结")
        reports = [
            row for row in store.rows("data_reporting")
            if "XB-BJ-2026-1101" in str(row.get("报送内容"))
        ]
        self.assertEqual(len(reports), 1)
        self.assertEqual(reports[0]["status"], "已接收")

    # ── 乙案：新区先收到当事人有效确认，保持原转办 ──

    def test_case_yi_new_region_confirms_first(self) -> None:
        entry, message = self.service.run_action(2, "确认送达", "地区=华东区C县")
        self.assertIsNotNone(entry, message)
        self.assertEqual(entry["status"], "已送达")
        self.assertEqual(entry["确认席位"], "新区席(华东区C县)")
        # 确认时补记当事人有效确认到件
        self.assertTrue(any(r["方式"] == "当事人有效确认" for r in entry["送达记录"]))

        # 旧区再确认被拒
        entry, message = self.service.run_action(2, "确认送达", "地区=华东区B县")
        self.assertIsNone(entry)
        self.assertIn("只能确认一次", message)

        # 乙案保持原转办：负责地区和续办回执不因确认改变
        case = self.find(2)
        self.assertEqual(case["负责地区"], "华东区C县")
        self.assertEqual(case["续办回执"], "XB-BJ-2026-1102")

    # ── 两个原补件页面查询办理资格 ──

    def test_qualification_query_across_two_cases(self) -> None:
        # 甲案：纸签先到、回执未落库，新区电话联系后继续提交
        self.service.run_action(1, "登记送达", "地区=华东区B县；方式=电话联系")
        self.service.run_action(1, "确认送达", "地区=华东区B县")
        # 乙案：新区先收到当事人有效确认
        self.service.run_action(2, "确认送达", "地区=华东区C县")

        case_jia = self.find(1)
        case_yi = self.find(2)
        self.assertIn("新区席(华东区B县)可办结报送", case_jia["办理资格"])
        self.assertIn("新区席(华东区C县)可办结报送", case_yi["办理资格"])
        # 乙案保持原转办
        self.assertEqual(case_yi["负责地区"], "华东区C县")
        # 旧区席在两案都不再具备下一步办理资格
        self.assertNotIn("旧区席(华东区A县)可办结", case_jia["办理资格"])
        self.assertNotIn("旧区席(华东区B县)可办结", case_yi["办理资格"])

    # ── 未送达意见退给当期负责人 ──

    def test_return_undelivered_to_owner(self) -> None:
        self.service.run_action(3, "补录联系方式", "13601110003")
        self.service.run_action(3, "恢复送达转办", "目标地区=华北区D县")
        entry, message = self.service.run_action(3, "退回负责人")
        self.assertIsNotNone(entry, message)
        self.assertEqual(entry["status"], "已退回")
        self.assertIn("华北区D县", entry["办理资格"])
        reports = [
            row for row in store.rows("data_reporting")
            if "BJ-2026-1103" in str(row.get("报送内容"))
        ]
        self.assertEqual(len(reports), 1)
        self.assertEqual(reports[0]["status"], "退回重报")
        self.assertIn("华北区D县", reports[0]["报送内容"])
        self.assertIn("当期负责人", reports[0]["报送内容"])

    # ── 越权与前置校验 ──

    def test_unauthorized_seat_and_close_guard(self) -> None:
        entry, message = self.service.run_action(1, "登记送达", "地区=华东区Z县")
        self.assertIsNone(entry)
        self.assertIn("授权席位", message)
        entry, message = self.service.run_action(1, "确认送达", "地区=华东区Z县")
        self.assertIsNone(entry)
        self.assertIn("授权席位", message)
        # 未确认送达不能按续办回执办结
        entry, message = self.service.run_action(1, "办结报送")
        self.assertIsNone(entry)
        self.assertIn("尚未确认", message)
        # 未恢复送达转办不能登记送达
        entry, message = self.service.run_action(3, "登记送达", "地区=华北区C县")
        self.assertIsNone(entry)
        self.assertIn("尚未恢复送达转办", message)

    # ── 登记新补件档案 ──

    def test_create_entry_defaults(self) -> None:
        entry, missing = self.service.create_entry({
            "关联补偿": "补偿档案#2-异议(兴农口蹄疫)",
            "补偿对象": "李兴农(兴农生猪养殖场)",
            "负责地区": "华东区B县",
            "补件函号": "BJ-2026-1104",
        })
        self.assertEqual(missing, [])
        assert entry is not None
        self.assertEqual(entry["status"], "待补联系方式")
        self.assertTrue(entry["abnormal"])
        self.assertEqual(entry["送达记录"], [])
        self.assertIn("联系方式缺失", entry["办理资格"])

    # ── 补偿链路聚合 ──

    def test_compensation_chain_includes_module(self) -> None:
        result = store.cross_module_query("compensation")
        self.assertIn("objection_supplement", result["modules"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
