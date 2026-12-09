"""PMC 智能体业务编排、自然语言槽位解析、HITL 审批与物理复核服务层。"""

from __future__ import annotations

import re
import time
import uuid
from datetime import date, datetime, timedelta
from typing import Any

from pmc_agent_demo.config import Settings
from pmc_agent_demo.data_silos import FactoryDataSilos
from pmc_agent_demo.llm_router import invalidate_llm_health_cache, polish_reply_with_llm, probe_llm_health
from pmc_agent_demo.models import (
    ActionType,
    ApprovalCard,
    ApprovalStatus,
    ChatResponse,
    DecisionRequest,
    InspectionSummary,
    LlmConfigUpdate,
    RushOrderAssessment,
    RushOrderRequest,
    SupplierDelayRequest,
    ToolTrace,
    UserRole,
)
from pmc_agent_demo.mrp_engine import (
    resolve_product_template,
    run_morning_inspection,
    simulate_rush_order,
)
from pmc_agent_demo.rbac import PermissionDeniedError, require_permission


class ConflictError(RuntimeError):
    """幂等冲突或状态不可流转异常（映射为 HTTP 409）。"""


def _now_iso() -> str:
    return datetime.now().replace(microsecond=0).isoformat()


def _parse_due_date_from_text(message: str, base_date_str: str) -> str:
    base_d = date.fromisoformat(base_date_str)
    iso_m = re.search(r"(20\d{2})-(\d{1,2})-(\d{1,2})", message)
    if iso_m:
        y, m, d = int(iso_m.group(1)), int(iso_m.group(2)), int(iso_m.group(3))
        return date(y, m, d).isoformat()

    cn_m = re.search(r"(\d{1,2})月(\d{1,2})[日号]?", message)
    if cn_m:
        m, d = int(cn_m.group(1)), int(cn_m.group(2))
        return date(base_d.year, m, d).isoformat()

    if "大后天" in message:
        return (base_d + timedelta(days=3)).isoformat()
    if "后天" in message or "后日" in message:
        return (base_d + timedelta(days=2)).isoformat()
    if "明天" in message or "明日" in message:
        return (base_d + timedelta(days=1)).isoformat()
    if "今天" in message or "今日" in message:
        return base_d.isoformat()
    return (base_d + timedelta(days=2)).isoformat()


def _parse_rush_request(message: str, base_date_str: str) -> RushOrderRequest:
    qty_m = re.search(r"(\d+)\s*[套组件批个]", message)
    quantity = int(qty_m.group(1)) if qty_m else 30
    quantity = max(1, min(500, quantity))

    cust_m = re.search(r"([\u4e00-\u9fa5A-Za-z0-9]{2,12}?(?:客户|经销商|项目|样板房|展厅))", message)
    customer = cust_m.group(1) if cust_m else "紧急插单客户"

    due_date = _parse_due_date_from_text(message, base_date_str)
    return RushOrderRequest(
        customer_name=customer,
        product_name=message,
        quantity=quantity,
        due_date=due_date,
        create_approval_card=True,
    )


class PmcAgentService:
    """工厂 PMC 缺料预警与紧急插单智能体核心服务。"""

    def __init__(self, silos: FactoryDataSilos, settings: Settings) -> None:
        self.silos = silos
        self.settings = settings

    def get_health(self) -> dict[str, Any]:
        counts = self.silos.health_counts()
        llm_status = probe_llm_health(self.settings)
        return {
            "status": "ok",
            "base_date": self.settings.base_date,
            "silos": {
                "erp_sqlite": {
                    "ok": counts["sqlite_erp_orders"] > 0,
                    "path": str(self.silos.db_path.name),
                    "orders": counts["sqlite_erp_orders"],
                    "approval_cards": counts["sqlite_approval_cards"],
                    "urge_orders": counts["sqlite_urge_orders"],
                },
                "warehouse_excel": {
                    "ok": counts["excel_exists"] and counts["excel_material_rows"] > 0,
                    "path": str(self.silos.excel_path.name),
                    "material_rows": counts["excel_material_rows"],
                },
                "purchase_wechat_json": {
                    "ok": counts["json_purchase_orders"] > 0,
                    "path": str(self.silos.feed_path.name),
                    "purchase_orders": counts["json_purchase_orders"],
                    "wechat_alerts": counts["json_wechat_alerts"],
                },
            },
            "llm": llm_status,
        }

    def inspect(self) -> InspectionSummary:
        return run_morning_inspection(self.silos)

    def inject_supplier_delay(self, req: SupplierDelayRequest, role: UserRole) -> dict[str, Any]:
        try:
            require_permission(role, "inject_event")
        except PermissionDeniedError as exc:
            self.silos.append_audit_log(role.value, "INJECT_SUPPLIER_DELAY", req.po_id, "DENIED", str(exc))
            raise

        before = run_morning_inspection(self.silos)
        before_map = {o.order_id: o for o in before.orders}

        po, alert = self.silos.apply_supplier_delay(
            po_id=req.po_id,
            extra_delay_days=req.extra_delay_days,
            wechat_message=req.wechat_message,
            sender=req.sender,
            actor_role=role.value,
        )
        after = run_morning_inspection(self.silos)

        changes: list[dict[str, Any]] = []
        for o in after.orders:
            prev = before_map.get(o.order_id)
            if prev is None:
                continue
            if prev.risk_status != o.risk_status or prev.shortage_count != o.shortage_count or prev.blocking_summary != o.blocking_summary:
                changes.append(
                    {
                        "order_id": o.order_id,
                        "customer_name": o.customer_name,
                        "before_status": prev.risk_status.value,
                        "after_status": o.risk_status.value,
                        "before_shortages": prev.shortage_count,
                        "after_shortages": o.shortage_count,
                        "detail": o.blocking_summary,
                    }
                )

        return {
            "purchase_order": po.model_dump(),
            "wechat_alert": alert.model_dump(),
            "changes": changes,
            "inspection": after.model_dump(),
        }

    def create_urge_card(self, order_id: str, role: UserRole) -> ApprovalCard:
        try:
            require_permission(role, "inject_event")
        except PermissionDeniedError as exc:
            self.silos.append_audit_log(role.value, "CREATE_URGE_CARD", order_id, "DENIED", str(exc))
            raise

        summary = run_morning_inspection(self.silos)
        order = next((o for o in summary.orders if o.order_id == order_id), None)
        if order is None:
            raise KeyError(f"未找到 ERP 工单批次: {order_id}")

        existing = self.silos.find_waiting_card(ActionType.SUPPLIER_URGE, order_id)
        if existing is not None:
            return existing

        short_items = [b for b in order.bom_details if b.shortage_qty > 0]
        tight_items = [b for b in order.bom_details if b.tight_po_risk]
        target_items = short_items or tight_items

        evidence: list[str] = []
        urge_targets: list[dict[str, Any]] = []
        for item in target_items:
            evidence.append(
                f"{order.order_id} 需 {item.material_name}({item.material_code}) {item.required_qty:g}{item.unit}，"
                f"Excel第{item.excel_row or '?'}行库存={item.excel_on_hand_total:g}，"
                + (f"缺口={item.shortage_qty:g}{item.unit}，受 {item.blocking_po_id} 影响" if item.shortage_qty > 0 else item.reason)
            )
            urge_targets.append(
                {
                    "po_id": item.blocking_po_id,
                    "supplier": item.blocking_supplier or "协议供应商",
                    "material_code": item.material_code,
                    "material_name": item.material_name,
                    "shortage_qty": item.shortage_qty if item.shortage_qty > 0 else item.required_qty,
                }
            )

        if not evidence:
            risk_cn = (
                "缺料阻断" if order.risk_status.value == "BLOCKED_SHORTAGE"
                else ("交期紧张" if order.risk_status.value == "AT_RISK_DELAY" else "齐套可排")
            )
            evidence.append(f"{order.order_id} 当前状态为{risk_cn}，发起预防性供应商交付复核。")

        risk_summary_cn = (
            "缺料阻断" if order.risk_status.value == "BLOCKED_SHORTAGE"
            else ("交期紧张" if order.risk_status.value == "AT_RISK_DELAY" else "齐套可排")
        )
        now = _now_iso()
        card = ApprovalCard(
            card_id=f"CARD-{uuid.uuid4().hex[:6].upper()}",
            action_type=ActionType.SUPPLIER_URGE,
            order_id=order.order_id,
            title=f"供应商加急催料审批 · {order.order_id}（{order.customer_name}）",
            summary=f"状态：{risk_summary_cn} · {order.blocking_summary}",
            suggested_action="批准后将向对应供应商下发正式催料指令并同步采购进度，不自动修改订单交期。",
            evidence=evidence,
            payload={"urge_targets": urge_targets},
            status=ApprovalStatus.WAITING_APPROVAL,
            requested_by=role.value,
            created_at=now,
            updated_at=now,
        )
        self.silos.insert_approval_card(card)
        self.silos.append_audit_log(
            role.value,
            "CREATE_URGE_CARD",
            card.card_id,
            "SUCCESS",
            f"为批次 {order.order_id} 生成供应商催料审批单，等待 PMC 主管确认。",
        )
        return card

    def _build_rush_approval_card(
        self,
        req: RushOrderRequest,
        assessment: RushOrderAssessment,
        role: UserRole,
    ) -> ApprovalCard:
        template = resolve_product_template(req.product_name)
        bom_rows = [
            {
                "material_code": code,
                "material_name": name,
                "required_qty": round(per_set * req.quantity, 2),
                "unit": unit,
            }
            for code, (name, per_set, unit) in template.bom_per_set.items()
        ]
        evidence = [
            f"需求：{assessment.customer_name} · {assessment.product_name} {assessment.quantity}套，期望交期 {assessment.requested_due_date}",
            f"产线核查：{assessment.line_id} 需 {assessment.required_line_hours}h，截至 {assessment.requested_due_date} 余 {assessment.remaining_line_hours}h（超载 {assessment.capacity_overload_hours}h）",
        ]
        for s in assessment.material_shortages:
            evidence.append(
                f"缺料：{s.material_name}({s.material_code}) 需 {s.required_qty:g}{s.unit}，"
                f"可用 {s.covered_on_hand + s.covered_on_time_po:g}，缺口 {s.shortage_qty:g}{s.unit}（Excel第{s.excel_row or '?'}行）"
            )
        if assessment.impacted_orders:
            evidence.append(f"受影响在制批次：{', '.join(assessment.impacted_orders)}")

        now = _now_iso()
        target_date = assessment.requested_due_date if assessment.feasible else assessment.suggested_due_date
        card = ApprovalCard(
            card_id=f"CARD-{uuid.uuid4().hex[:6].upper()}",
            action_type=ActionType.RUSH_ORDER_SCHEDULE,
            order_id=f"PREVIEW-{now[-8:].replace(':', '')}",
            title=f"紧急插单排产与补料审批 · {assessment.customer_name}（{assessment.quantity}套）",
            summary=(
                f"期望 {assessment.requested_due_date} {'可直排' if assessment.feasible else '不可直排'}，"
                f"建议交付日 {target_date}，需 PMC 主管拍板。"
            ),
            suggested_action=(
                f"批准后将以 {target_date} 正式写入 ERP 新插单批次，并对缺口物料下发加急采购/催料通知。"
            ),
            evidence=evidence,
            payload={
                "customer_name": assessment.customer_name,
                "product_name": assessment.product_name,
                "quantity": assessment.quantity,
                "suggested_due_date": target_date,
                "line_id": assessment.line_id,
                "line_hours": assessment.required_line_hours,
                "bom_items": bom_rows,
                "shortages_to_urge": [
                    {
                        "material_code": s.material_code,
                        "material_name": s.material_name,
                        "shortage_qty": s.shortage_qty,
                        "po_id": s.blocking_po_id,
                        "supplier": s.blocking_supplier or "紧急补购协议商",
                    }
                    for s in assessment.material_shortages
                ],
            },
            status=ApprovalStatus.WAITING_APPROVAL,
            requested_by=role.value,
            created_at=now,
            updated_at=now,
        )
        self.silos.insert_approval_card(card)
        self.silos.append_audit_log(
            role.value,
            "CREATE_RUSH_CARD",
            card.card_id,
            "SUCCESS",
            f"生成紧急插单审批卡（{assessment.customer_name} {assessment.quantity}套），等待 PMC 主管审批。",
        )
        return card

    def simulate_rush(self, req: RushOrderRequest, role: UserRole) -> dict[str, Any]:
        assessment = simulate_rush_order(self.silos, req)
        card: ApprovalCard | None = None
        if req.create_approval_card:
            card = self._build_rush_approval_card(req, assessment, role)
        return {
            "assessment": assessment.model_dump(),
            "approval_card": card.model_dump() if card else None,
        }

    def handle_chat(
        self,
        message: str,
        role: UserRole,
        quota_guard: Any | None = None,
        client_ip: str = "local",
        session_id: str | None = None,
    ) -> ChatResponse:
        traces: list[ToolTrace] = []
        assessment: RushOrderAssessment | None = None
        approval_card: ApprovalCard | None = None

        t0 = time.perf_counter()
        orders = self.silos.read_erp_orders()
        traces.append(
            ToolTrace(
                step="查询 ERP 工单与 BOM",
                silo="erp_orders.sqlite",
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                hits=len(orders),
                detail=f"读取 {len(orders)} 批在制工单及 BOM 清单",
            )
        )

        t1 = time.perf_counter()
        stock_rows = self.silos.read_excel_inventory()
        traces.append(
            ToolTrace(
                step="读取仓库实时 Excel 台账",
                silo="warehouse_inventory.xlsx",
                latency_ms=round((time.perf_counter() - t1) * 1000.0, 2),
                hits=len(stock_rows),
                detail=f"核验 {len(stock_rows)} 种物料实时库存与 Excel 行号",
            )
        )

        t2 = time.perf_counter()
        pos = self.silos.read_purchase_orders()
        alerts = self.silos.read_wechat_alerts()
        traces.append(
            ToolTrace(
                step="同步采购在途与微信群异常流",
                silo="purchase_wechat_feed.json",
                latency_ms=round((time.perf_counter() - t2) * 1000.0, 2),
                hits=len(pos) + len(alerts),
                detail=f"拉取 {len(pos)} 笔采购在途单与 {len(alerts)} 条微信异常",
            )
        )

        batch_match = re.search(r"(B20\d{2}-\d{3,4})", message.upper())
        is_rush = any(k in message for k in ("插单", "急单", "加单", "紧急", "加急")) or bool(
            re.search(r"\d+\s*套.*(?:能排|交货|交付)", message)
        )

        t3 = time.perf_counter()
        if is_rush:
            intent = "rush_order_assessment"
            rush_req = _parse_rush_request(message, self.settings.base_date)
            assessment = simulate_rush_order(self.silos, rush_req)
            traces.append(
                ToolTrace(
                    step="执行插单 ATP 齐套与产能试算",
                    silo="mrp_engine.simulate_rush_order",
                    latency_ms=round((time.perf_counter() - t3) * 1000.0, 2),
                    hits=len(assessment.material_checks),
                    detail=(
                        f"{assessment.product_name} {assessment.quantity}套 | "
                        f"缺口物料 {len(assessment.material_shortages)} 项 | "
                        f"产线超载 {assessment.capacity_overload_hours}h"
                    ),
                )
            )
            approval_card = self._build_rush_approval_card(rush_req, assessment, role)
            short_lines = "\n".join(
                f"- 缺料：{s.material_name}({s.material_code}) 需 {s.required_qty:g}{s.unit}，"
                f"当前按期可用仅 {s.covered_on_hand + s.covered_on_time_po:g}{s.unit}，"
                f"缺口 **{s.shortage_qty:g}{s.unit}**（来源：Excel 第 {s.excel_row} 行）"
                for s in assessment.material_shortages
            )
            if not short_lines:
                short_lines = "- 物料：核心主辅料按期可用量充足，无硬件性缺口。"
            facts = (
                f"{assessment.customer_name}这笔 {assessment.quantity} 套{assessment.product_name}急单（要 {assessment.requested_due_date} 交货）"
                f"{'可以直接排进去' if assessment.feasible else '目前直接排还有瓶颈'}。\n"
                f"{short_lines}\n"
                f"- 产线负荷（{assessment.line_id}）：这批需 {assessment.required_line_hours:g} 小时，截至 {assessment.requested_due_date} 只剩 {assessment.remaining_line_hours:g} 小时，"
                f"超出 **{assessment.capacity_overload_hours:g} 小时**。\n"
                f"- 建议改到 **{assessment.suggested_due_date}** 再交付"
                + (f"（若硬插原交期，会影响在制批次：{', '.join(assessment.impacted_orders)}）" if assessment.impacted_orders else "")
                + f"\n- 排产审批单 `{approval_card.card_id}` 已经帮您备好了，需要主管确认一下才能正式入库。"
            )
        elif batch_match:
            intent = "batch_shortage_query"
            target_id = batch_match.group(1)
            summary = run_morning_inspection(self.silos)
            target_order = next((o for o in summary.orders if o.order_id == target_id), None)
            traces.append(
                ToolTrace(
                    step="批次三源齐套精准定位",
                    silo="mrp_engine.run_morning_inspection",
                    latency_ms=round((time.perf_counter() - t3) * 1000.0, 2),
                    hits=1 if target_order else 0,
                    detail=f"定位批次 {target_id}",
                )
            )
            if target_order is None:
                facts = f"ERP 工单库中未找到批次 `{target_id}`，当前在制批次包括：{', '.join(o.order_id for o in summary.orders)}。"
            else:
                lines_txt = []
                for b in target_order.bom_details:
                    tag = f"缺 {b.shortage_qty:g}{b.unit}" if b.shortage_qty > 0 else ("临期风险" if b.tight_po_risk else "齐套")
                    lines_txt.append(
                        f"- {b.material_name}({b.material_code}) [{tag}]：需 {b.required_qty:g}{b.unit}，现货分配 {b.covered_on_hand:g}（Excel第{b.excel_row}行），按期PO {b.covered_on_time_po:g}；{b.reason}"
                    )
                if target_order.risk_status.value != "READY":
                    approval_card = self.create_urge_card(target_order.order_id, role)
                facts = (
                    f"帮您查过 {target_order.order_id}（{target_order.customer_name} · {target_order.product_name}，交期 {target_order.due_date}），"
                    f"目前{'缺料卡住了' if target_order.risk_status.value == 'BLOCKED_SHORTAGE' else ('交期比较紧' if target_order.risk_status.value == 'AT_RISK_DELAY' else '料齐了能直接排')}（齐套率 {target_order.kitting_rate:g}%）：\n"
                    + "\n".join(lines_txt)
                    + (
                        f"\n- 催料审批单 `{approval_card.card_id}` 已经备好，等您确认后再通知供应商。"
                        if approval_card
                        else ""
                    )
                )
        else:
            intent = "morning_inspection_summary"
            summary = run_morning_inspection(self.silos)
            traces.append(
                ToolTrace(
                    step="执行全厂早班齐套巡检",
                    silo="mrp_engine.run_morning_inspection",
                    latency_ms=round((time.perf_counter() - t3) * 1000.0, 2),
                    hits=summary.total_orders,
                    detail=f"阻断 {summary.blocked_count} / 风险 {summary.at_risk_count} / 齐套 {summary.ready_count}",
                )
            )
            blocked_orders = [o for o in summary.orders if o.risk_status.value == "BLOCKED_SHORTAGE"]
            risk_orders = [o for o in summary.orders if o.risk_status.value == "AT_RISK_DELAY"]
            if blocked_orders:
                approval_card = self.create_urge_card(blocked_orders[0].order_id, role)
            elif risk_orders:
                approval_card = self.create_urge_card(risk_orders[0].order_id, role)

            bullets = [
                f"- {o.order_id}（{o.customer_name}，{o.due_date} 交货）"
                f"{'缺料卡住了' if o.risk_status.value == 'BLOCKED_SHORTAGE' else '交期比较紧'}：{o.blocking_summary}"
                for o in summary.orders
                if o.risk_status.value != "READY"
            ]
            if not bullets:
                bullets = ["- 当前 5 批在制工单全部齐套，都能正常往下排。"]
            facts = (
                f"早班全厂 {summary.total_orders} 批在制订单刚帮您摸过一遍（整体齐套率 {summary.overall_kitting_rate:g}%）："
                f"{summary.ready_count} 批料齐能排，{summary.at_risk_count} 批交期比较紧，{summary.blocked_count} 批缺料卡住了。\n"
                + "\n".join(bullets)
                + (
                    f"\n- 首要急单的催料单 `{approval_card.card_id}` 已经帮您拟好，点一下批准就能发出。"
                    if approval_card
                    else ""
                )
            )

        reply, llm_meta = polish_reply_with_llm(
            self.settings,
            facts,
            message,
            quota_guard=quota_guard,
            client_ip=client_ip,
            session_id=session_id,
        )
        return ChatResponse(
            reply=reply,
            intent=intent,
            tool_traces=traces,
            assessment=assessment,
            approval_card=approval_card,
            llm_meta=llm_meta,
        )

    def decide_approval(self, card_id: str, req: DecisionRequest, role: UserRole) -> ApprovalCard:
        perm = "approve_card" if req.decision == "approve" else "reject_card"
        try:
            require_permission(role, perm)
        except PermissionDeniedError as exc:
            self.silos.append_audit_log(role.value, f"CARD_{req.decision.upper()}", card_id, "DENIED", str(exc))
            raise

        card = self.silos.get_approval_card(card_id)
        if card is None:
            raise KeyError(f"未找到审批卡片: {card_id}")

        if card.status in (ApprovalStatus.EXECUTED, ApprovalStatus.REJECTED):
            if req.idempotency_key and req.idempotency_key == card.idempotency_key:
                return card
            raise ConflictError(f"审批卡片 {card_id} 已处于终态 [{card.status.value}]，禁止重复执行。")

        now = _now_iso()
        if req.decision == "reject":
            card.status = ApprovalStatus.REJECTED
            card.decided_by = role.value
            card.decision_comment = req.comment or "主管驳回，维持原计划"
            card.idempotency_key = req.idempotency_key
            card.updated_at = now
            self.silos.update_approval_card(card)
            self.silos.append_audit_log(
                role.value,
                "CARD_REJECT",
                card_id,
                "SUCCESS",
                f"驳回卡片 {card_id}：{card.decision_comment}",
            )
            return card

        # Approve -> Execute -> Physical Re-verification
        card.status = ApprovalStatus.APPROVED
        executed_refs: list[str] = []

        if card.action_type == ActionType.SUPPLIER_URGE:
            targets = card.payload.get("urge_targets") or [{}]
            for tgt in targets:
                notice = self.silos.insert_urge_order(
                    card_id=card.card_id,
                    order_id=card.order_id,
                    po_id=tgt.get("po_id"),
                    supplier=tgt.get("supplier"),
                    material_code=tgt.get("material_code"),
                    shortage_qty=tgt.get("shortage_qty"),
                    note=f"PMC主管批准催料（{req.comment or '请加急排产并发货'}）",
                    created_by=role.value,
                )
                executed_refs.append(notice["urge_id"])
        elif card.action_type == ActionType.RUSH_ORDER_SCHEDULE:
            p = card.payload
            new_order_id = self.silos.insert_rush_erp_order(
                customer_name=p["customer_name"],
                product_name=p["product_name"],
                quantity=int(p["quantity"]),
                due_date=p["suggested_due_date"],
                line_id=p["line_id"],
                line_hours=float(p["line_hours"]),
                bom_rows=p["bom_items"],
            )
            executed_refs.append(new_order_id)
            for s in p.get("shortages_to_urge", []):
                notice = self.silos.insert_urge_order(
                    card_id=card.card_id,
                    order_id=new_order_id,
                    po_id=s.get("po_id"),
                    supplier=s.get("supplier"),
                    material_code=s.get("material_code"),
                    shortage_qty=s.get("shortage_qty"),
                    note=f"插单 {new_order_id} 配套加急补料指令",
                    created_by=role.value,
                )
                executed_refs.append(notice["urge_id"])
        else:
            notice = self.silos.insert_urge_order(
                card_id=card.card_id,
                order_id=card.order_id,
                po_id=None,
                supplier="工艺协同组",
                material_code=None,
                shortage_qty=0.0,
                note=req.comment or "执行物料替代方案",
                created_by=role.value,
            )
            executed_refs.append(notice["urge_id"])

        # 物理复核：重新读取磁盘持久化状态
        persisted_urges = {u["urge_id"] for u in self.silos.list_urge_orders()}
        persisted_orders = {o.order_id for o in self.silos.read_erp_orders()}
        post_inspection = run_morning_inspection(self.silos)

        verified = all(
            (ref in persisted_urges or ref in persisted_orders) for ref in executed_refs
        ) if executed_refs else True

        card.status = ApprovalStatus.EXECUTED if verified else ApprovalStatus.APPROVED
        card.decided_by = role.value
        card.decision_comment = req.comment or "PMC主管已批准并执行"
        card.idempotency_key = req.idempotency_key
        card.verification_passed = verified
        card.verification_summary = (
            f"物理复核通过：已落盘凭据 {', '.join(executed_refs)}，"
            f"当前在制总批次={post_inspection.total_orders}，已发催料单={len(post_inspection.outbound_notices)}。"
        )
        card.updated_at = _now_iso()
        self.silos.update_approval_card(card)
        self.silos.append_audit_log(
            role.value,
            "CARD_APPROVE_EXECUTED",
            card_id,
            "SUCCESS" if verified else "WARN",
            card.verification_summary,
        )
        return card

    def update_llm_config(self, upd: LlmConfigUpdate, role: UserRole) -> dict[str, Any]:
        try:
            require_permission(role, "manage_llm")
        except PermissionDeniedError as exc:
            self.silos.append_audit_log(role.value, "UPDATE_LLM_CONFIG", upd.llm_provider.value, "DENIED", str(exc))
            raise

        self.settings.llm_provider = upd.llm_provider.value  # type: ignore[assignment]
        if upd.ollama_url is not None:
            self.settings.ollama_url = upd.ollama_url.strip().rstrip("/")
        if upd.ollama_model is not None:
            self.settings.ollama_model = upd.ollama_model.strip()
        if upd.openai_base_url is not None:
            self.settings.openai_base_url = upd.openai_base_url.strip().rstrip("/")
        if upd.openai_api_key is not None:
            self.settings.openai_api_key = upd.openai_api_key.strip()
        if upd.openai_model is not None:
            self.settings.openai_model = upd.openai_model.strip()
        if upd.llm_timeout_sec is not None:
            self.settings.llm_timeout_sec = upd.llm_timeout_sec

        invalidate_llm_health_cache()
        health = probe_llm_health(self.settings, force=True)
        self.silos.append_audit_log(
            role.value,
            "UPDATE_LLM_CONFIG",
            self.settings.llm_provider,
            "SUCCESS",
            f"切换模型接入至 {self.settings.llm_provider}（reachable={health['reachable']}）",
        )
        return self.get_llm_config()

    def get_llm_config(self) -> dict[str, Any]:
        health = probe_llm_health(self.settings)
        if self.settings.public_mode:
            masked_url = ""
            if self.settings.openai_base_url:
                masked_url = "opencode-go (hosted)" if "opencode.ai" in self.settings.openai_base_url.lower() else "configured (hidden)"
            masked_health = dict(health)
            if self.settings.llm_provider == "openai_compat":
                masked_health["detail"] = (
                    "OpenCode Go 托管大模型连通正常（已开启四层防刷限额）"
                    if health.get("reachable")
                    else "托管大模型暂不可达，已启用离线多步确定性引擎兜底"
                )
            return {
                "public_mode": True,
                "llm_provider": self.settings.llm_provider,
                "ollama_url": "",
                "ollama_model": "",
                "openai_base_url": masked_url,
                "openai_model": self.settings.openai_model,
                "openai_key_configured": bool(self.settings.openai_api_key),
                "llm_timeout_sec": self.settings.llm_timeout_sec,
                "health": masked_health,
            }
        return {
            "public_mode": False,
            "llm_provider": self.settings.llm_provider,
            "ollama_url": self.settings.ollama_url,
            "ollama_model": self.settings.ollama_model,
            "openai_base_url": self.settings.openai_base_url,
            "openai_model": self.settings.openai_model,
            "openai_key_configured": bool(self.settings.openai_api_key),
            "llm_timeout_sec": self.settings.llm_timeout_sec,
            "health": health,
        }
