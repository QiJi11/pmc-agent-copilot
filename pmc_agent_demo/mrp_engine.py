"""纯确定性三源齐套（ATP）核算与紧急插单评估引擎。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from pmc_agent_demo.data_silos import FactoryDataSilos
from pmc_agent_demo.models import (
    InspectionSummary,
    LineLoadSummary,
    MaterialStockRow,
    OrderInspectionResult,
    OrderRiskStatus,
    PurchaseOrder,
    RushOrderAssessment,
    RushOrderRequest,
    ShortageItem,
)


@dataclass(frozen=True)
class ProductTemplate:
    """定制家居产品标准工艺工时与单套 BOM 模板。"""

    product_name: str
    line_id: str
    hours_per_set: float
    bom_per_set: dict[str, tuple[str, float, str]]


PRODUCT_TEMPLATES: dict[str, ProductTemplate] = {
    "极简衣柜": ProductTemplate(
        product_name="全屋极简衣柜套餐",
        line_id="LINE-A",
        hours_per_set=0.6,
        bom_per_set={
            "MAT-PB18": ("E0级18mm环保多层实木板·暖白", 4.0, "张"),
            "MAT-EB22": ("22mm同色PUR封边带", 1.0, "卷"),
            "MAT-HG110": ("304阻尼缓冲铰链110°", 12.0, "只"),
        },
    ),
    "护墙系统": ProductTemplate(
        product_name="门墙柜一体化护墙系统",
        line_id="LINE-A",
        hours_per_set=0.65,
        bom_per_set={
            "MAT-PB18": ("E0级18mm环保多层实木板·暖白", 3.0, "张"),
            "MAT-AL24": ("极窄隐形铝合金拉手", 4.0, "支"),
            "MAT-GL05": ("5mm茶色钢化铝框玻璃门", 2.0, "扇"),
        },
    ),
    "轻奢橱柜": ProductTemplate(
        product_name="轻奢橱柜组合",
        line_id="LINE-A",
        hours_per_set=0.65,
        bom_per_set={
            "MAT-PB18": ("E0级18mm环保多层实木板·暖白", 2.0, "张"),
            "MAT-HG110": ("304阻尼缓冲铰链110°", 10.0, "只"),
            "MAT-EB22": ("22mm同色PUR封边带", 1.0, "卷"),
        },
    ),
    "衣帽间": ProductTemplate(
        product_name="高定开放式衣帽间",
        line_id="LINE-B",
        hours_per_set=1.0,
        bom_per_set={
            "MAT-PB18": ("E0级18mm环保多层实木板·暖白", 3.0, "张"),
            "MAT-SL45": ("三节静音隐藏托底滑轨450mm", 8.0, "副"),
            "MAT-LED12": ("12V感应嵌入式灯带套装", 2.0, "套"),
        },
    ),
    "收纳柜": ProductTemplate(
        product_name="标准化玄关收纳柜",
        line_id="LINE-B",
        hours_per_set=0.35,
        bom_per_set={
            "MAT-EB22": ("22mm同色PUR封边带", 1.0, "卷"),
            "MAT-HG110": ("304阻尼缓冲铰链110°", 6.0, "只"),
        },
    ),
}


def resolve_product_template(raw_name: str) -> ProductTemplate:
    """将用户输入产品词映射到标准工艺与 BOM 模板。"""
    text = raw_name.strip()
    if any(k in text for k in ("护墙", "门墙柜")):
        return PRODUCT_TEMPLATES["护墙系统"]
    if any(k in text for k in ("橱柜", "厨房")):
        return PRODUCT_TEMPLATES["轻奢橱柜"]
    if "衣帽间" in text:
        return PRODUCT_TEMPLATES["衣帽间"]
    if any(k in text for k in ("玄关", "收纳", "鞋柜")):
        return PRODUCT_TEMPLATES["收纳柜"]
    return PRODUCT_TEMPLATES["极简衣柜"]


def _allocate_bom_line(
    order_id: str,
    order_due: date,
    material_code: str,
    material_name: str,
    unit: str,
    required_qty: float,
    stock_by_code: dict[str, MaterialStockRow],
    rem_on_hand: dict[str, float],
    rem_pos: dict[str, list[dict]],
    strict_po_before_due: bool = False,
) -> ShortageItem:
    """按现货优先、其次在途采购单顺序扣减 ATP，返回带三源溯源的物料核算结果。"""
    stock_row = stock_by_code.get(material_code)
    excel_row = stock_row.excel_row if stock_row else None
    excel_total = stock_row.on_hand_qty if stock_row else 0.0

    hand_avail = rem_on_hand.get(material_code, 0.0)
    covered_hand = min(required_qty, hand_avail)
    rem_on_hand[material_code] = hand_avail - covered_hand
    need = required_qty - covered_hand

    covered_po = 0.0
    tight_po_risk = False
    tight_refs: list[str] = []

    po_entries = rem_pos.get(material_code, [])
    for entry in po_entries:
        if need <= 1e-6:
            break
        po: PurchaseOrder = entry["po"]
        eta_date = date.fromisoformat(po.effective_eta)
        in_time = eta_date < order_due if strict_po_before_due else eta_date <= order_due
        if in_time and entry["remaining"] > 1e-6:
            take = min(need, entry["remaining"])
            entry["remaining"] -= take
            covered_po += take
            need -= take
            buffer_days = (order_due - eta_date).days
            if 0 <= buffer_days <= 1:
                tight_po_risk = True
                tight_refs.append(f"{po.po_id}({po.effective_eta}到货)")

    shortage_qty = round(max(0.0, need), 2)
    blocking_po_id: str | None = None
    blocking_supplier: str | None = None
    effective_eta: str | None = None

    if shortage_qty > 0:
        late_pos = [
            e["po"]
            for e in po_entries
            if date.fromisoformat(e["po"].effective_eta) > order_due
            or (strict_po_before_due and date.fromisoformat(e["po"].effective_eta) >= order_due)
        ]
        if late_pos:
            blk = late_pos[0]
            blocking_po_id = blk.po_id
            blocking_supplier = blk.supplier
            effective_eta = blk.effective_eta
            reason = (
                f"Excel第{excel_row or '?'}行现货不足，且在途 {blk.po_id}（{blk.supplier}）"
                f"预计 {blk.effective_eta} 到货，晚于或赶不上交期 {order_due.isoformat()}"
            )
        else:
            reason = f"Excel第{excel_row or '?'}行现有库存不足，且暂无可用在途采购单补足缺口"
    elif tight_po_risk:
        reason = f"强依赖临期采购到货 {', '.join(tight_refs)}，缓冲时间 ≤1 天"
    else:
        reason = "现货与按期在途库存充足"

    return ShortageItem(
        erp_order_id=order_id,
        material_code=material_code,
        material_name=material_name,
        unit=unit,
        required_qty=round(required_qty, 2),
        covered_on_hand=round(covered_hand, 2),
        covered_on_time_po=round(covered_po, 2),
        shortage_qty=shortage_qty,
        excel_row=excel_row,
        excel_on_hand_total=round(excel_total, 2),
        blocking_po_id=blocking_po_id,
        blocking_supplier=blocking_supplier,
        effective_eta=effective_eta,
        tight_po_risk=tight_po_risk,
        reason=reason,
    )


def _build_pools(
    stock_rows: list[MaterialStockRow],
    purchase_orders: list[PurchaseOrder],
) -> tuple[dict[str, MaterialStockRow], dict[str, float], dict[str, list[dict]]]:
    stock_by_code = {r.material_code: r for r in stock_rows}
    rem_on_hand = {r.material_code: float(r.on_hand_qty) for r in stock_rows}
    rem_pos: dict[str, list[dict]] = {}
    for po in sorted(purchase_orders, key=lambda p: (p.effective_eta, p.po_id)):
        rem_pos.setdefault(po.material_code, []).append({"po": po, "remaining": float(po.qty)})
    return stock_by_code, rem_on_hand, rem_pos


def compute_inspection_from_snapshots(
    base_date: str,
    orders: list,
    stock_rows: list[MaterialStockRow],
    purchase_orders: list[PurchaseOrder],
    lines: list,
    wechat_alerts: list,
    outbound_notices: list[dict],
) -> InspectionSummary:
    """基于给定三源快照纯内存执行齐套核算（支持真实巡检与无写盘预演）。"""
    stock_by_code, rem_on_hand, rem_pos = _build_pools(stock_rows, purchase_orders)

    order_results: list[OrderInspectionResult] = []
    ready_count = 0
    at_risk_count = 0
    blocked_count = 0
    total_req_all = 0.0
    total_cov_all = 0.0

    for order in orders:
        order_due = date.fromisoformat(order.due_date)
        details: list[ShortageItem] = []
        for bom in order.bom:
            item = _allocate_bom_line(
                order_id=order.order_id,
                order_due=order_due,
                material_code=bom.material_code,
                material_name=bom.material_name,
                unit=bom.unit,
                required_qty=bom.required_qty,
                stock_by_code=stock_by_code,
                rem_on_hand=rem_on_hand,
                rem_pos=rem_pos,
                strict_po_before_due=False,
            )
            details.append(item)

        shortages = [d for d in details if d.shortage_qty > 0]
        tights = [d for d in details if d.tight_po_risk]

        if shortages:
            risk_status = OrderRiskStatus.BLOCKED_SHORTAGE
            blocked_count += 1
            summary_parts = [
                f"{s.material_name} 缺 {s.shortage_qty:g}{s.unit}"
                + (f"（{s.blocking_po_id} 预计 {s.effective_eta}）" if s.blocking_po_id else "")
                for s in shortages
            ]
            blocking_summary = "；".join(summary_parts)
        elif tights:
            risk_status = OrderRiskStatus.AT_RISK_DELAY
            at_risk_count += 1
            blocking_summary = "；".join(f"{t.material_name}：{t.reason}" for t in tights)
        else:
            risk_status = OrderRiskStatus.READY
            ready_count += 1
            blocking_summary = "全部物料齐套，可正常排产"

        req_sum = sum(d.required_qty for d in details)
        cov_sum = sum(d.covered_on_hand + d.covered_on_time_po for d in details)
        total_req_all += req_sum
        total_cov_all += cov_sum
        kitting_rate = round((cov_sum / req_sum) * 100.0, 1) if req_sum > 0 else 100.0

        order_results.append(
            OrderInspectionResult(
                order_id=order.order_id,
                customer_name=order.customer_name,
                product_name=order.product_name,
                quantity=order.quantity,
                due_date=order.due_date,
                priority=order.priority,
                line_id=order.line_id,
                line_hours=order.line_hours,
                risk_status=risk_status,
                kitting_rate=kitting_rate,
                bom_details=details,
                shortage_count=len(shortages),
                blocking_summary=blocking_summary,
            )
        )

    base_d = date.fromisoformat(base_date)
    window_end = (base_d + timedelta(days=3)).isoformat()
    line_loads: list[LineLoadSummary] = []
    for line in lines:
        cap_3d = round(line.daily_capacity_hours * 3.0, 2)
        sched_3d = round(
            sum(o.line_hours for o in orders if o.line_id == line.line_id and o.due_date <= window_end),
            2,
        )
        util = round((sched_3d / cap_3d) * 100.0, 1) if cap_3d > 0 else 0.0
        line_loads.append(
            LineLoadSummary(
                line_id=line.line_id,
                line_name=line.line_name,
                daily_capacity_hours=line.daily_capacity_hours,
                scheduled_hours_3d=sched_3d,
                capacity_3d=cap_3d,
                utilization_pct=util,
            )
        )

    overall_rate = round((total_cov_all / total_req_all) * 100.0, 1) if total_req_all > 0 else 100.0

    return InspectionSummary(
        base_date=base_date,
        inspected_at=datetime.now().replace(microsecond=0).isoformat(),
        total_orders=len(order_results),
        ready_count=ready_count,
        at_risk_count=at_risk_count,
        blocked_count=blocked_count,
        overall_kitting_rate=overall_rate,
        orders=order_results,
        line_loads=line_loads,
        purchase_orders=purchase_orders,
        wechat_alerts=wechat_alerts,
        outbound_notices=outbound_notices,
    )


def run_morning_inspection(silos: FactoryDataSilos) -> InspectionSummary:
    """执行跨 ERP + Excel + 采购流 的早班齐套自动巡检。"""
    return compute_inspection_from_snapshots(
        base_date=silos.base_date,
        orders=silos.read_erp_orders(),
        stock_rows=silos.read_excel_inventory(),
        purchase_orders=silos.read_purchase_orders(),
        lines=silos.read_production_lines(),
        wechat_alerts=silos.read_wechat_alerts(),
        outbound_notices=silos.read_outbound_notices(),
    )


def _evaluate_rush_on_date(
    target_date_str: str,
    base_date_str: str,
    template: ProductTemplate,
    quantity: int,
    orders: list,
    stock_rows: list[MaterialStockRow],
    purchase_orders: list[PurchaseOrder],
    line_daily_cap: float,
) -> tuple[bool, float, float, list[ShortageItem]]:
    """在指定交付日评估剩余 ATP（已排 <= target_date 扣减后）与产线工时余量。"""
    target_d = date.fromisoformat(target_date_str)
    base_d = date.fromisoformat(base_date_str)
    stock_by_code, rem_on_hand, rem_pos = _build_pools(stock_rows, purchase_orders)

    for order in orders:
        o_due = date.fromisoformat(order.due_date)
        if o_due <= target_d:
            for bom in order.bom:
                _allocate_bom_line(
                    order_id=order.order_id,
                    order_due=o_due,
                    material_code=bom.material_code,
                    material_name=bom.material_name,
                    unit=bom.unit,
                    required_qty=bom.required_qty,
                    stock_by_code=stock_by_code,
                    rem_on_hand=rem_on_hand,
                    rem_pos=rem_pos,
                    strict_po_before_due=False,
                )

    checks: list[ShortageItem] = []
    for mat_code, (mat_name, per_set, unit) in template.bom_per_set.items():
        checks.append(
            _allocate_bom_line(
                order_id="RUSH-PREVIEW",
                order_due=target_d,
                material_code=mat_code,
                material_name=mat_name,
                unit=unit,
                required_qty=per_set * quantity,
                stock_by_code=stock_by_code,
                rem_on_hand=rem_on_hand,
                rem_pos=rem_pos,
                strict_po_before_due=True,
            )
        )

    days_window = max(1, (target_d - base_d).days)
    total_cap = round(days_window * line_daily_cap, 2)
    used_hours = sum(
        o.line_hours for o in orders if o.line_id == template.line_id and date.fromisoformat(o.due_date) <= target_d
    )
    remaining_hours = round(max(0.0, total_cap - used_hours), 2)
    req_hours = round(template.hours_per_set * quantity, 2)
    overload = round(max(0.0, req_hours - remaining_hours), 2)
    has_shortage = any(c.shortage_qty > 0 for c in checks)
    feasible = (not has_shortage) and overload <= 0.0
    return feasible, remaining_hours, overload, checks


def simulate_rush_order(silos: FactoryDataSilos, req: RushOrderRequest) -> RushOrderAssessment:
    """核算紧急插单的物料缺口、产线超载、受影响下游批次与建议安全交期。"""
    template = resolve_product_template(req.product_name)
    orders = silos.read_erp_orders()
    stock_rows = silos.read_excel_inventory()
    purchase_orders = silos.read_purchase_orders()
    lines = {line.line_id: line for line in silos.read_production_lines()}
    line_cap = lines[template.line_id].daily_capacity_hours if template.line_id in lines else 18.0

    req_hours = round(template.hours_per_set * req.quantity, 2)
    feasible, remaining_hours, overload, checks = _evaluate_rush_on_date(
        target_date_str=req.due_date,
        base_date_str=silos.base_date,
        template=template,
        quantity=req.quantity,
        orders=orders,
        stock_rows=stock_rows,
        purchase_orders=purchase_orders,
        line_daily_cap=line_cap,
    )
    shortages = [c for c in checks if c.shortage_qty > 0]

    # 识别后续交期批次中共享缺口物料的受影响工单
    short_codes = {s.material_code for s in shortages}
    impacted_orders = [
        o.order_id
        for o in orders
        if o.due_date > req.due_date and any(b.material_code in short_codes for b in o.bom)
    ]

    # 遍历未来 1..14 天寻找首批可齐套 + 产能达标日；若仅缺新购物料，则取首个产能充足日并附采购建议
    start_d = max(date.fromisoformat(req.due_date), date.fromisoformat(silos.base_date) + timedelta(days=1))
    suggested_date = req.due_date
    first_cap_ok_date: str | None = None
    found_both_ok = False
    for offset in range(1, 15):
        cand_str = (start_d + timedelta(days=offset - 1)).isoformat()
        cand_feasible, _, cand_overload, _ = _evaluate_rush_on_date(
            target_date_str=cand_str,
            base_date_str=silos.base_date,
            template=template,
            quantity=req.quantity,
            orders=orders,
            stock_rows=stock_rows,
            purchase_orders=purchase_orders,
            line_daily_cap=line_cap,
        )
        if cand_overload <= 0.0 and first_cap_ok_date is None:
            first_cap_ok_date = cand_str
        if cand_feasible:
            suggested_date = cand_str
            found_both_ok = True
            break

    if not found_both_ok:
        suggested_date = first_cap_ok_date or (start_d + timedelta(days=2)).isoformat()

    recommendations: list[str] = []
    if feasible:
        recommendations.append(
            f"物料与 {template.line_id} 产能均可满足，建议发起插单审批并按 {req.due_date} 排入生产。"
        )
    else:
        if shortages:
            short_txt = "；".join(
                f"{s.material_name}({s.material_code}) 缺 {s.shortage_qty:g}{s.unit}"
                for s in shortages
            )
            recommendations.append(f"物料预警：{short_txt}，需向供应商加急催料或下达紧急补购单。")
        if overload > 0:
            recommendations.append(
                f"产能预警：{template.line_id} 截至 {req.due_date} 仅余 {remaining_hours}h，"
                f"本次需 {req_hours}h，超载 {overload}h，不建议强行挤压既有紧急批次。"
            )
        if found_both_ok:
            recommendations.append(f"建议与客户协商将交付日期调整至 {suggested_date}（可齐套且产能达标）。")
        else:
            recommendations.append(
                f"产线最早具备余量日期为 {suggested_date}，需同步发起缺口物料紧急采购并经 PMC 主管批准后排产。"
            )

    return RushOrderAssessment(
        customer_name=req.customer_name,
        product_name=template.product_name,
        quantity=req.quantity,
        requested_due_date=req.due_date,
        line_id=template.line_id,
        required_line_hours=req_hours,
        remaining_line_hours=remaining_hours,
        capacity_overload_hours=overload,
        feasible=feasible,
        suggested_due_date=suggested_date,
        material_checks=checks,
        material_shortages=shortages,
        impacted_orders=impacted_orders,
        recommendations=recommendations,
    )
