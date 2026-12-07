"""补偿异议补件领域服务：补件函缺联系人时，补齐联系方式后恢复送达转办。

业务规则：
- 联系方式缺失的补件档案无从续办，补录本案联系方式后才能开启恢复送达转办；
- 恢复送达转办按原异议发出补件送达续办回执，只针对原异议档案和当前负责地区；
- 同一补偿对象别案的联系方式不能拿来补用；
- 转办批准后旧区保留取得客户签字的办理权限，新区可自行联系补齐资料；
- 客户实际完成补件送达只能确认一次，旧区已接收未回填的签字不作废；
- 已生效的纸质送达保留责任地区和签入时间，联系方式变更不抹去原到件；
- 信息报送按补件送达续办回执办结，或把未送达意见退给当期负责人。
"""
from __future__ import annotations

from datetime import date
from typing import Any

from app.services.base import BaseModuleService
from app.store import store

ACTION_REGISTER_CONTACT = "补录联系方式"
ACTION_RESUME_TRANSFER = "恢复送达转办"
ACTION_RECORD_DELIVERY = "登记送达"
ACTION_CONFIRM_DELIVERY = "确认送达"
ACTION_CLOSE_REPORTING = "办结报送"
ACTION_RETURN_TO_OWNER = "退回负责人"


def _today() -> str:
    return date.today().isoformat()


def _parse_params(remark: str | None) -> dict[str, str]:
    """把「键=值；键=值」格式的动作备注解析成参数；无键片段整体作为「值」。"""
    params: dict[str, str] = {}
    if not remark:
        return params
    for chunk in remark.replace("\n", "；").replace(";", "；").split("；"):
        chunk = chunk.strip()
        if not chunk:
            continue
        if "=" in chunk:
            key, value = chunk.split("=", 1)
            params[key.strip()] = value.strip()
        else:
            params.setdefault("值", chunk)
    return params


class ObjectionSupplementService(BaseModuleService):
    MODULE = "objection_supplement"
    ENTITY = "补件档案"
    OPERATION_TERM = "恢复送达转办"
    ACTION_HOLD = None
    LIST_FIELDS = ["关联补偿", "补偿对象", "负责地区", "联系方式", "补件函号", "续办回执", "办理资格", "备注说明"]
    REQUIRED_FIELDS = ["关联补偿", "补偿对象", "负责地区"]
    STATUS_ORDER = ["待补联系方式", "续办转办中", "已送达", "已退回", "已办结"]
    ACTION_RULES: dict[str, str] = {}
    NEGATIVE_ACTIONS: list[str] = []
    ACTIONS = [
        ACTION_REGISTER_CONTACT, ACTION_RESUME_TRANSFER, ACTION_RECORD_DELIVERY,
        ACTION_CONFIRM_DELIVERY, ACTION_CLOSE_REPORTING, ACTION_RETURN_TO_OWNER,
    ]

    # ── 登记 ──

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        entry, missing = super()._create_entry(values)
        if entry is not None:
            region = str(entry.get("负责地区") or "").strip()
            entry["续办回执"] = str(entry.get("续办回执") or "")
            entry["原负责地区"] = region
            entry["授权席位"] = [f"负责席({region})"] if region else []
            entry["送达记录"] = []
            entry["联系记录"] = []
            entry["确认席位"] = None
            entry["确认时间"] = None
            entry["abnormal"] = not str(entry.get("联系方式") or "").strip()
            self._refresh_qualification(entry)
        return entry, missing

    # ── 动作入口 ──

    def run_action(
        self, entry_id: int, action: str, remark: str | None = None
    ) -> tuple[dict[str, Any] | None, str]:
        with store.edit(self.MODULE):
            entry, message, followup = self._dispatch(entry_id, action, remark)
        # 信息报送的联动写在独立事务里，避免与本案同事务嵌套加锁
        if entry is not None and followup:
            self._write_reporting(followup)
        return entry, message

    def _dispatch(
        self, entry_id: int, action: str, remark: str | None
    ) -> tuple[dict[str, Any] | None, str, dict[str, Any] | None]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档", None
        handlers = {
            ACTION_REGISTER_CONTACT: self._register_contact,
            ACTION_RESUME_TRANSFER: self._resume_transfer,
            ACTION_RECORD_DELIVERY: self._record_delivery,
            ACTION_CONFIRM_DELIVERY: self._confirm_delivery,
            ACTION_CLOSE_REPORTING: self._close_reporting,
            ACTION_RETURN_TO_OWNER: self._return_to_owner,
        }
        handler = handlers.get(action)
        if handler is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围", None
        entry, message, followup = handler(entry, _parse_params(remark))
        if entry is not None:
            self._refresh_qualification(entry)
        return entry, message, followup

    # ── 席位与资格 ──

    @staticmethod
    def _match_seat(entry: dict[str, Any], region: str | None) -> str | None:
        """按地区名在授权席位里找席位；找不到返回 None。"""
        region = (region or "").strip()
        if not region:
            return None
        for seat in entry.get("授权席位") or []:
            if region in seat:
                return seat
        return None

    def _refresh_qualification(self, entry: dict[str, Any]) -> None:
        """刷新「办理资格」，供补件页面查询当前哪一席可推进到结案。"""
        status = entry.get("status")
        if status == "待补联系方式":
            if str(entry.get("联系方式") or "").strip():
                text = "联系方式已补齐，可恢复送达转办"
            else:
                text = "无办理席位（联系方式缺失，补齐后可恢复送达转办）"
        elif status == "续办转办中":
            seats = "、".join(entry.get("授权席位") or []) or "负责席"
            text = f"{seats}可登记送达或确认送达"
        elif status == "已送达":
            text = f"{entry.get('确认席位')}可办结报送"
        elif status == "已退回":
            text = f"{entry.get('负责地区')}当期负责人处理退回意见"
        else:
            text = "无（已办结）"
        entry["办理资格"] = text

    # ── 各动作 ──

    def _register_contact(self, entry, params):
        contact = (params.get("联系方式") or params.get("值") or "").strip()
        if not contact:
            return None, "补录联系方式需要在备注中给出本案联系方式", None
        if entry["status"] in ("已办结", "已退回"):
            return None, f"补件档案{entry['status']}，不能变更联系方式", None
        # 转办只针对原异议档案：同一补偿对象别案的联系方式不能拿来补用
        for row in store.rows(self.MODULE):
            if row.get("id") == entry.get("id"):
                continue
            if row.get("补偿对象") != entry.get("补偿对象"):
                continue
            known = {str(row.get("联系方式") or "").strip()}
            known.update(
                str(item.get("联系方式") or "").strip()
                for item in row.get("联系记录") or []
            )
            if contact in known:
                return None, (
                    f"联系方式与同一补偿对象别案（补件函{row.get('补件函号')}）重复，"
                    "不能借用别案联系方式补用"
                ), None
        entry["联系方式"] = contact
        entry.setdefault("联系记录", []).append(
            {"时间": _today(), "联系方式": contact, "来源": "本案登记"})
        entry["abnormal"] = False
        # 联系方式变更不抹去原到件：送达记录保持原样
        return entry, "已补录本案联系方式，原到件送达记录保留", None

    def _resume_transfer(self, entry, params):
        if entry["status"] != "待补联系方式":
            return None, f"补件档案{entry['status']}，不能重复开启恢复送达转办", None
        if not str(entry.get("联系方式") or "").strip():
            return None, "联系方式缺失，无从续办：请先补录本案联系方式", None
        target = (params.get("目标地区") or params.get("值") or "").strip() or entry.get("负责地区")
        origin = str(entry.get("负责地区") or "").strip()
        receipt = f"XB-{entry.get('补件函号')}"
        entry["续办回执"] = receipt
        entry["原负责地区"] = origin
        entry["负责地区"] = target
        seats = []
        if origin:
            seats.append(f"旧区席({origin})" if target != origin else f"负责席({origin})")
        if target and target != origin:
            seats.append(f"新区席({target})")
        # 转办批准保留旧区取得客户签字的办理权限，也准新区自行联系补齐资料
        entry["授权席位"] = seats
        entry["status"] = "续办转办中"
        entry["pending"] = True
        entry["abnormal"] = False
        return entry, f"已按原异议发出补件送达续办回执{receipt}，恢复送达转办至{target}", None

    def _record_delivery(self, entry, params):
        if entry["status"] == "待补联系方式":
            return None, "尚未恢复送达转办，不能登记送达", None
        if entry["status"] in ("已办结", "已退回"):
            return None, f"补件档案{entry['status']}，不能登记送达", None
        region = (params.get("地区") or params.get("值") or "").strip()
        seat = self._match_seat(entry, region)
        if seat is None:
            return None, f"地区「{region or '未填'}」不在授权席位内，不能登记送达", None
        method = (params.get("方式") or "").strip() or "纸质签收"
        when = (params.get("时间") or "").strip() or _today()
        summary = (params.get("摘要") or "").strip()
        # 送达记录只增不减：已生效的纸质送达保留责任地区和签入时间，
        # 旧区已接收未回填的签字回填后同样保留，不作废
        entry.setdefault("送达记录", []).append(
            {"席位": seat, "地区": region, "方式": method, "签入时间": when, "摘要": summary})
        return entry, f"已登记{seat}到件（{method}，签入{when}），历史送达记录保留", None

    def _confirm_delivery(self, entry, params):
        # 客户实际完成补件送达只能确认一次
        if entry.get("确认席位"):
            return None, (
                f"客户补件送达已由{entry['确认席位']}于{entry.get('确认时间')}确认，"
                "实际完成只能确认一次"
            ), None
        if entry["status"] != "续办转办中":
            return None, f"补件档案{entry['status']}，不能确认送达", None
        region = (params.get("地区") or params.get("值") or "").strip()
        seat = self._match_seat(entry, region)
        if seat is None:
            return None, f"地区「{region or '未填'}」不在授权席位内，不能确认送达", None
        entry["确认席位"] = seat
        entry["确认时间"] = _today()
        deliveries = entry.setdefault("送达记录", [])
        if not any(item.get("席位") == seat for item in deliveries):
            deliveries.append({
                "席位": seat, "地区": region, "方式": "当事人有效确认",
                "签入时间": _today(), "摘要": "确认送达时补记到件",
            })
        entry["status"] = "已送达"
        entry["pending"] = True
        return entry, f"{seat}已确认客户完成补件送达，其他席位不能再确认", None

    def _close_reporting(self, entry, params):
        if entry["status"] != "已送达":
            return None, "客户补件送达尚未确认，不能按续办回执办结", None
        entry["status"] = "已办结"
        entry["pending"] = False
        followup = {
            "kind": "办结",
            "报送单位": f"{entry.get('负责地区')}畜牧兽医局",
            "报送内容": f"异议补件{entry.get('补件函号')}按补件送达续办回执{entry.get('续办回执')}办结",
            "备注说明": f"补偿链路: {entry.get('补偿对象')}{entry.get('关联补偿')}续办回执办结",
        }
        return entry, f"信息报送已按补件送达续办回执{entry.get('续办回执')}办结", followup

    def _return_to_owner(self, entry, params):
        if entry["status"] != "续办转办中":
            return None, "仅续办转办中且未确认送达的补件档案可退回当期负责人", None
        entry["status"] = "已退回"
        entry["pending"] = True
        entry["abnormal"] = True
        followup = {
            "kind": "退回",
            "报送单位": f"{entry.get('负责地区')}畜牧兽医局",
            "报送内容": f"异议补件{entry.get('补件函号')}未送达意见退回{entry.get('负责地区')}当期负责人",
            "备注说明": f"补偿链路: {entry.get('补偿对象')}{entry.get('关联补偿')}未送达退回",
        }
        return entry, f"未送达意见已退给{entry.get('负责地区')}当期负责人", followup

    # ── 信息报送联动 ──

    @staticmethod
    def _write_reporting(followup: dict[str, Any]) -> None:
        """把续办回执办结/未送达退回写入信息报送模块。"""
        today = _today()
        done = followup["kind"] == "办结"
        with store.edit("data_reporting"):
            rows = store.rows("data_reporting")
            rid = max((int(row.get("id", 0)) for row in rows), default=0) + 1
            rows.append({
                "id": rid,
                "status": "已接收" if done else "退回重报",
                "pending": not done,
                "abnormal": not done,
                "报送单位": followup["报送单位"],
                "报送内容": followup["报送内容"],
                "报送时间": today,
                "接收单位": "省农业农村厅兽医处",
                "是否及时": "及时",
                "报送人": "卫报送",
                "报送日期": today,
                "备注说明": followup["备注说明"],
            })
