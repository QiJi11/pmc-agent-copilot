"""真实多步 Tool-Calling 状态图 Agent、SSE 流式执行器与非结构化微信解析器。"""

from __future__ import annotations

import json
import re
import threading
import time
import uuid
from datetime import date, timedelta
from types import SimpleNamespace
from typing import Any, Iterator

from openai import OpenAI

from pmc_agent_demo.agent_service import PmcAgentService, _parse_rush_request
from pmc_agent_demo.config import Settings
from pmc_agent_demo.data_silos import FactoryDataSilos
from pmc_agent_demo.llm_router import (
    build_openai_extra_body,
    build_openai_extra_headers,
    extract_usage_cost,
)
from pmc_agent_demo.models import (
    PurchaseOrder,
    RushOrderRequest,
    UserRole,
)
from pmc_agent_demo.mrp_engine import (
    compute_inspection_from_snapshots,
    resolve_product_template,
    run_morning_inspection,
    simulate_rush_order,
)

CN_NUM_MAP = {
    "一": 1, "两": 2, "二": 2, "三": 3, "四": 4, "五": 5,
    "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
}

LLM_PRESETS: list[dict[str, Any]] = [
    {
        "id": "deterministic",
        "label": "离线多步确定性工具链（免 Key 稳定演示）",
        "provider": "deterministic",
        "base_url": "",
        "default_model": "deterministic-state-graph",
        "requires_key": False,
    },
    {
        "id": "opencode_go",
        "label": "OpenCode Go (deepseek-v4.1-flash)",
        "provider": "openai_compat",
        "base_url": "https://opencode.ai/inference/go/openai/v1",
        "default_model": "deepseek-v4.1-flash",
        "requires_key": True,
    },
    {
        "id": "deepseek",
        "label": "DeepSeek 官方接口 (deepseek-chat)",
        "provider": "openai_compat",
        "base_url": "https://api.deepseek.com/v1",
        "default_model": "deepseek-chat",
        "requires_key": True,
    },
    {
        "id": "dashscope",
        "label": "阿里云通义千问 DashScope (qwen-plus)",
        "provider": "openai_compat",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "default_model": "qwen-plus",
        "requires_key": True,
    },
    {
        "id": "zhipu",
        "label": "智谱 GLM 开放平台 (glm-4-flash)",
        "provider": "openai_compat",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "default_model": "glm-4-flash",
        "requires_key": True,
    },
    {
        "id": "ollama",
        "label": "本地私有化 Ollama (qwen2.5:7b)",
        "provider": "ollama",
        "base_url": "http://127.0.0.1:11434",
        "default_model": "qwen2.5:7b",
        "requires_key": False,
    },
    {
        "id": "openai_compat",
        "label": "自定义 OpenAI 兼容端点",
        "provider": "openai_compat",
        "base_url": "",
        "default_model": "gpt-4o-mini",
        "requires_key": True,
    },
]

TOOL_SPECS: list[dict[str, Any]] = [
    {
        "name": "run_morning_inspection",
        "category": "只读巡检",
        "silo": "ERP + Excel + 采购流",
        "description": "跨三座工厂数据孤岛执行早班齐套巡检，输出全部批次风险等级、整体齐套率与缺料清单。",
        "example_prompt": "做一次早班全厂巡检，列出所有阻断和临期风险批次并准备催料审批单。",
        "parameters": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "list_erp_orders",
        "category": "ERP 查询",
        "silo": "erp_orders.sqlite",
        "description": "按风险状态（READY/AT_RISK_DELAY/BLOCKED_SHORTAGE）、产线或关键词检索 ERP 在制工单。",
        "example_prompt": "查一下开料A线（LINE-A）当前有哪些在制批次和风险状态？",
        "parameters": {
            "type": "object",
            "properties": {
                "risk_status": {"type": "string", "description": "可选过滤状态: READY | AT_RISK_DELAY | BLOCKED_SHORTAGE"},
                "line_id": {"type": "string", "description": "可选产线过滤: LINE-A | LINE-B"},
                "keyword": {"type": "string", "description": "客户或产品关键词"},
            },
            "required": [],
        },
    },
    {
        "name": "get_order_detail",
        "category": "ERP 溯源",
        "silo": "erp_orders.sqlite + .xlsx",
        "description": "查询指定工单批次的逐行 BOM 扣减详情、Excel 行号、在途采购单与阻断原因。",
        "example_prompt": "请逐行溯源批次 B2026-1208 的 BOM 缺口和 Excel 行号，并起草催料单。",
        "parameters": {
            "type": "object",
            "properties": {"order_id": {"type": "string", "description": "工单编号，如 B2026-1208"}},
            "required": ["order_id"],
        },
    },
    {
        "name": "query_warehouse_excel",
        "category": "Excel 台账",
        "silo": "warehouse_inventory.xlsx",
        "description": "读取物理 Excel 仓库台账的现有库存、安全水位与 Excel 行号。",
        "example_prompt": "查一下仓库 Excel 台账里哪些物料库存偏低或接近安全水位？",
        "parameters": {
            "type": "object",
            "properties": {
                "material_code": {"type": "string", "description": "可选物料编码，如 MAT-PB18"},
                "keyword": {"type": "string", "description": "可选名称关键词"},
                "below_safety_only": {"type": "boolean", "description": "是否仅返回低于或接近安全库存的物料"},
            },
            "required": [],
        },
    },
    {
        "name": "compare_production_lines",
        "category": "产能分析",
        "silo": "erp_orders.sqlite",
        "description": "对比所有产线未来多日排程工时、剩余产能及利用率，辅助插单与调产判断。",
        "example_prompt": "对比一下 LINE-A 和 LINE-B 两条产线未来3天的工时负荷和剩余产能。",
        "parameters": {
            "type": "object",
            "properties": {"horizon_days": {"type": "integer", "description": "预测天数，默认 3"}},
            "required": [],
        },
    },
    {
        "name": "simulate_rush_order",
        "category": "插单试算",
        "silo": "mrp_engine (只读试算)",
        "description": "对客户紧急插单进行 ATP 齐套与产线负荷试算，给出缺口、超载小时数及建议交期，不修改 ERP。",
        "example_prompt": "广州客户紧急插单30套衣柜，2026-12-09交货能不能排？请核算并提请审批。",
        "parameters": {
            "type": "object",
            "properties": {
                "customer_name": {"type": "string"},
                "product_name": {"type": "string"},
                "quantity": {"type": "integer"},
                "due_date": {"type": "string", "description": "YYYY-MM-DD"},
            },
            "required": ["quantity", "due_date"],
        },
    },
    {
        "name": "parse_wechat_delay",
        "category": "微信解析",
        "silo": "purchase_wechat_feed.json (预演)",
        "description": "解析非结构化供应商/车间微信消息，抽取采购单与延期天数，并在内存中预演波及批次（不直接写盘）。",
        "example_prompt": "帮我解析这段微信通知并评估影响：丰林木业李厂长刚发消息说多层板车队在高速封路，预计晚到2天。",
        "parameters": {
            "type": "object",
            "properties": {
                "raw_text": {"type": "string"},
                "sender": {"type": "string"},
            },
            "required": ["raw_text"],
        },
    },
    {
        "name": "propose_urge_approval",
        "category": "HITL 审批提案",
        "silo": "approval_cards (待审批)",
        "description": "为指定异常工单生成供应商催料 HITL 审批卡片（仅提单，必须由 PMC 主管批准后才发单）。",
        "example_prompt": "为批次 B2026-1208 生成供应商催料审批卡片。",
        "parameters": {
            "type": "object",
            "properties": {"order_id": {"type": "string"}},
            "required": ["order_id"],
        },
    },
    {
        "name": "propose_rush_schedule_approval",
        "category": "HITL 审批提案",
        "silo": "approval_cards (待审批)",
        "description": "针对插单评估结果生成排产与补料 HITL 审批卡片，等待 PMC 主管确认。",
        "example_prompt": "按建议交期生成 30 套衣柜紧急插单审批卡片。",
        "parameters": {
            "type": "object",
            "properties": {
                "customer_name": {"type": "string"},
                "product_name": {"type": "string"},
                "quantity": {"type": "integer"},
                "due_date": {"type": "string"},
            },
            "required": ["quantity", "due_date"],
        },
    },
]

OPENAI_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": spec["name"],
            "description": spec["description"],
            "parameters": spec["parameters"],
        },
    }
    for spec in TOOL_SPECS
]


def _extract_delay_days(raw_text: str, original_eta: str) -> int:
    m_digit = re.search(r"(?:晚到?|推迟|延[期迟后]|迟到|耽搁)\s*(\d{1,2})\s*[天日]", raw_text)
    if m_digit:
        return max(1, min(30, int(m_digit.group(1))))

    m_cn = re.search(r"(?:晚到?|推迟|延[期迟后]|迟到)\s*([一二两三四五六七八九十])\s*[天日]", raw_text)
    if m_cn:
        return CN_NUM_MAP.get(m_cn.group(1), 2)

    m_date = re.search(r"(20\d{2}-\d{1,2}-\d{1,2})", raw_text)
    if m_date:
        target = date.fromisoformat(m_date.group(1))
        orig = date.fromisoformat(original_eta)
        return max(1, (target - orig).days)

    m_md = re.search(r"(\d{1,2})[月\-/](\d{1,2})[日号]?", raw_text)
    if m_md:
        orig = date.fromisoformat(original_eta)
        target = date(orig.year, int(m_md.group(1)), int(m_md.group(2)))
        diff = (target - orig).days
        if diff >= 1:
            return min(30, diff)
    return 2


def parse_wechat_message(
    raw_text: str,
    silos: FactoryDataSilos,
    settings: Settings | None = None,
    sender_hint: str | None = None,
) -> dict[str, Any]:
    """解析非结构化微信群消息并在内存中无写盘预演延期对全厂工单的连锁影响。"""
    text = raw_text.strip()
    pos = silos.read_purchase_orders()

    matched_po: PurchaseOrder | None = None
    po_m = re.search(r"(PO-\d{4}-\d{3,4})", text.upper())
    if po_m:
        code = po_m.group(1)
        matched_po = next((p for p in pos if p.po_id == code), None)

    if matched_po is None:
        short_num = re.search(r"\b(882|885|888)\b", text)
        if short_num:
            code = f"PO-2026-{short_num.group(1)}"
            matched_po = next((p for p in pos if p.po_id == code), None)

    if matched_po is None:
        if any(k in text for k in ("丰林", "木业", "多层板", "实木板", "板材", "PB18")):
            matched_po = next((p for p in pos if p.po_id == "PO-2026-882"), pos[0] if pos else None)
        elif any(k in text for k in ("坚美", "铝材", "拉手", "AL24")):
            matched_po = next((p for p in pos if p.po_id == "PO-2026-885"), pos[0] if pos else None)
        elif any(k in text for k in ("欧普", "灯带", "灯控", "LED")):
            matched_po = next((p for p in pos if p.po_id == "PO-2026-888"), pos[0] if pos else None)
        else:
            matched_po = pos[0] if pos else None

    if matched_po is None:
        raise ValueError("采购异常流中暂无可关联的采购单")

    extra_days = _extract_delay_days(text, matched_po.effective_eta)

    sender = (sender_hint or "").strip()
    if not sender:
        m_sender = re.match(r"^\s*([^\s:：]{2,18})[:：]", text)
        sender = m_sender.group(1) if m_sender else f"{matched_po.supplier}·微信通知"

    # 纯内存 Dry-Run 对比
    orders = silos.read_erp_orders()
    stock_rows = silos.read_excel_inventory()
    lines = silos.read_production_lines()
    alerts = silos.read_wechat_alerts()
    notices = silos.read_outbound_notices()

    before = compute_inspection_from_snapshots(
        base_date=silos.base_date,
        orders=orders,
        stock_rows=stock_rows,
        purchase_orders=pos,
        lines=lines,
        wechat_alerts=alerts,
        outbound_notices=notices,
    )

    simulated_pos: list[PurchaseOrder] = []
    new_eta = matched_po.effective_eta
    for po in pos:
        if po.po_id == matched_po.po_id:
            new_delay = po.delay_days + extra_days
            new_eta = (date.fromisoformat(po.original_eta) + timedelta(days=new_delay)).isoformat()
            simulated_pos.append(
                po.model_copy(update={"delay_days": new_delay, "effective_eta": new_eta, "status": "DELAYED"})
            )
        else:
            simulated_pos.append(po)

    after = compute_inspection_from_snapshots(
        base_date=silos.base_date,
        orders=orders,
        stock_rows=stock_rows,
        purchase_orders=simulated_pos,
        lines=lines,
        wechat_alerts=alerts,
        outbound_notices=notices,
    )

    before_map = {o.order_id: o for o in before.orders}
    predicted_changes: list[dict[str, Any]] = []
    for o in after.orders:
        prev = before_map.get(o.order_id)
        if prev is None:
            continue
        if (
            prev.risk_status != o.risk_status
            or prev.shortage_count != o.shortage_count
            or prev.blocking_summary != o.blocking_summary
        ):
            predicted_changes.append(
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
        "parsed": {
            "po_id": matched_po.po_id,
            "supplier": matched_po.supplier,
            "material_code": matched_po.material_code,
            "material_name": matched_po.material_name,
            "extra_delay_days": extra_days,
            "current_eta": matched_po.effective_eta,
            "predicted_eta": new_eta,
            "sender": sender,
            "raw_text": text,
        },
        "before_kitting_rate": before.overall_kitting_rate,
        "after_kitting_rate": after.overall_kitting_rate,
        "predicted_changes": predicted_changes,
        "ready_to_inject": True,
    }


def _execute_registered_tool(
    name: str,
    arguments: dict[str, Any],
    service: PmcAgentService,
    role: UserRole,
) -> tuple[str, dict[str, Any]]:
    """执行已注册的 9 个工厂工具并返回简明摘要与结构化载荷。"""
    silos = service.silos

    if name == "run_morning_inspection":
        summary = run_morning_inspection(silos)
        txt = (
            f"巡检完成：{summary.total_orders}批（齐套 {summary.ready_count} / 风险 {summary.at_risk_count} / 阻断 {summary.blocked_count}），"
            f"整体齐套率 {summary.overall_kitting_rate}%"
        )
        return txt, {
            "base_date": summary.base_date,
            "total_orders": summary.total_orders,
            "ready_count": summary.ready_count,
            "at_risk_count": summary.at_risk_count,
            "blocked_count": summary.blocked_count,
            "overall_kitting_rate": summary.overall_kitting_rate,
            "orders": [
                {
                    "order_id": o.order_id,
                    "customer_name": o.customer_name,
                    "due_date": o.due_date,
                    "line_id": o.line_id,
                    "risk_status": o.risk_status.value,
                    "kitting_rate": o.kitting_rate,
                    "blocking_summary": o.blocking_summary,
                }
                for o in summary.orders
            ],
        }

    if name == "list_erp_orders":
        summary = run_morning_inspection(silos)
        risk = str(arguments.get("risk_status") or "").strip().upper()
        line_id = str(arguments.get("line_id") or "").strip().upper()
        kw = str(arguments.get("keyword") or "").strip()
        filtered = [
            o for o in summary.orders
            if (not risk or o.risk_status.value == risk)
            and (not line_id or o.line_id.upper() == line_id)
            and (not kw or kw in o.customer_name or kw in o.product_name or kw in o.order_id)
        ]
        txt = f"命中 {len(filtered)} 批 ERP 工单"
        return txt, {
            "count": len(filtered),
            "orders": [
                {
                    "order_id": o.order_id,
                    "customer_name": o.customer_name,
                    "product_name": o.product_name,
                    "quantity": o.quantity,
                    "due_date": o.due_date,
                    "line_id": o.line_id,
                    "line_hours": o.line_hours,
                    "risk_status": o.risk_status.value,
                    "blocking_summary": o.blocking_summary,
                }
                for o in filtered
            ],
        }

    if name == "get_order_detail":
        order_id = str(arguments.get("order_id") or "").strip().upper()
        summary = run_morning_inspection(silos)
        order = next((o for o in summary.orders if o.order_id == order_id), None)
        if order is None:
            return f"未找到批次 {order_id}", {"found": False, "order_id": order_id}
        return f"{order.order_id} 状态 {order.risk_status.value}（齐套率 {order.kitting_rate}%）", {
            "found": True,
            "order": order.model_dump(mode="json"),
        }

    if name == "query_warehouse_excel":
        rows = silos.read_excel_inventory()
        mat = str(arguments.get("material_code") or "").strip().upper()
        kw = str(arguments.get("keyword") or "").strip()
        below_only = bool(arguments.get("below_safety_only", False))
        filtered = []
        for r in rows:
            if mat and r.material_code.upper() != mat:
                continue
            if kw and (kw not in r.material_name and kw not in r.material_code and kw not in r.warehouse_zone):
                continue
            if below_only and r.on_hand_qty > r.safety_stock * 2.5:
                continue
            filtered.append(r.model_dump())
        return f"读取物理 Excel 共命中 {len(filtered)} 行物料记录", {"rows": filtered}

    if name == "compare_production_lines":
        horizon = int(arguments.get("horizon_days") or 3)
        horizon = max(1, min(14, horizon))
        orders = silos.read_erp_orders()
        lines = silos.read_production_lines()
        base_d = date.fromisoformat(silos.base_date)
        win_end = (base_d + timedelta(days=horizon)).isoformat()
        res_lines = []
        for l in lines:
            cap = round(l.daily_capacity_hours * horizon, 2)
            used = round(sum(o.line_hours for o in orders if o.line_id == l.line_id and o.due_date <= win_end), 2)
            rem = round(max(0.0, cap - used), 2)
            res_lines.append({
                "line_id": l.line_id,
                "line_name": l.line_name,
                "horizon_days": horizon,
                "window_end": win_end,
                "capacity_hours": cap,
                "scheduled_hours": used,
                "remaining_hours": rem,
                "utilization_pct": round((used / cap) * 100.0, 1) if cap > 0 else 0.0,
            })
        return f"已核算未来 {horizon} 天（截至 {win_end}）{len(res_lines)} 条产线产能负荷", {"lines": res_lines}

    if name == "simulate_rush_order":
        req = RushOrderRequest(
            customer_name=str(arguments.get("customer_name") or "紧急插单客户"),
            product_name=str(arguments.get("product_name") or "极简衣柜"),
            quantity=max(1, min(500, int(arguments.get("quantity") or 30))),
            due_date=str(arguments.get("due_date") or (date.fromisoformat(silos.base_date) + timedelta(days=2)).isoformat()),
            create_approval_card=False,
        )
        assessment = simulate_rush_order(silos, req)
        return (
            f"试算结果：{'可直排' if assessment.feasible else '不可直排'}，"
            f"缺口物料 {len(assessment.material_shortages)} 项，超载 {assessment.capacity_overload_hours}h，建议交期 {assessment.suggested_due_date}",
            assessment.model_dump(),
        )

    if name == "parse_wechat_delay":
        raw_text = str(arguments.get("raw_text") or "")
        sender = arguments.get("sender")
        preview = parse_wechat_message(raw_text, silos, service.settings, sender)
        p = preview["parsed"]
        return (
            f"解析出 {p['po_id']}（{p['supplier']}）延期 +{p['extra_delay_days']} 天至 {p['predicted_eta']}，预演波及 {len(preview['predicted_changes'])} 批",
            preview,
        )

    if name == "propose_urge_approval":
        order_id = str(arguments.get("order_id") or "").strip().upper()
        card = service.create_urge_card(order_id, role)
        return f"已提交 HITL 催料审批卡 {card.card_id}（等待 PMC 主管确认）", card.model_dump()

    if name == "propose_rush_schedule_approval":
        req = RushOrderRequest(
            customer_name=str(arguments.get("customer_name") or "紧急插单客户"),
            product_name=str(arguments.get("product_name") or "极简衣柜"),
            quantity=max(1, min(500, int(arguments.get("quantity") or 30))),
            due_date=str(arguments.get("due_date") or (date.fromisoformat(silos.base_date) + timedelta(days=2)).isoformat()),
            create_approval_card=True,
        )
        assessment = simulate_rush_order(silos, req)
        card = service._build_rush_approval_card(req, assessment, role)
        return f"已提交 HITL 插单审批卡 {card.card_id}（等待 PMC 主管确认）", card.model_dump()

    raise ValueError(f"未知工具名: {name}")


def _fmt_num(val: Any) -> str:
    """将数值格式化为自然口语数字，整数去掉多余的 .0。"""
    try:
        num = float(val)
    except (TypeError, ValueError):
        return str(val)
    if abs(num - round(num)) < 1e-6:
        return str(int(round(num)))
    return f"{num:.1f}".rstrip("0").rstrip(".")


def _risk_cn(status: str) -> str:
    mapping = {
        "BLOCKED_SHORTAGE": "缺料卡住了",
        "AT_RISK_DELAY": "交期比较紧",
        "READY": "料齐了能直接排",
    }
    return mapping.get(str(status), "需要注意")


_OPENAI_CLIENT_LOCK = threading.Lock()
_OPENAI_CLIENT_CACHE: dict[tuple[str, str, str, float], OpenAI] = {}


def _emit_text_deltas(text: str, chunk_size: int = 16) -> Iterator[dict[str, Any]]:
    """将完整答复按自然语义短块切分并立即逐块推送 reply_delta（无人工 sleep）。"""
    raw = str(text or "")
    if not raw:
        return
    idx = 0
    n = len(raw)
    while idx < n:
        end = min(n, idx + chunk_size)
        if end < n:
            best = end
            for sep in ("\n", "。", "；", "，", "：", "、"):
                pos = raw.rfind(sep, idx + max(4, chunk_size // 2), min(n, idx + chunk_size + 4))
                if pos != -1:
                    best = pos + 1
                    break
            end = best
        yield {"type": "reply_delta", "delta": raw[idx:end]}
        idx = end


def _card_dedupe_key(tool_name: str, arguments: dict[str, Any]) -> str:
    if tool_name == "propose_urge_approval":
        oid = str(arguments.get("order_id") or "").strip().upper()
        return f"urge:{oid}" if oid else ""
    if tool_name == "propose_rush_schedule_approval":
        cust = str(arguments.get("customer_name") or "").strip()
        prod = str(arguments.get("product_name") or "").strip()
        qty = str(arguments.get("quantity") or "").strip()
        due = str(arguments.get("due_date") or "").strip()
        return f"rush:{cust}:{prod}:{qty}:{due}"
    return ""


def _execute_tool_with_dedupe(
    name: str,
    arguments: dict[str, Any],
    service: PmcAgentService,
    role: UserRole,
    created_cards: dict[str, dict[str, Any]],
) -> tuple[str, dict[str, Any], bool]:
    """执行注册工具，并对同请求周期内的重复审批卡做幂等去重。"""
    dkey = _card_dedupe_key(name, arguments)
    if dkey and dkey in created_cards:
        existing = created_cards[dkey]
        return (
            f"本轮已备好审批单 {existing.get('card_id', '')}（不重复创建）",
            existing,
            True,
        )
    summary_txt, payload = _execute_registered_tool(name, arguments, service, role)
    if dkey and isinstance(payload, dict) and payload.get("card_id"):
        created_cards[dkey] = payload
    return summary_txt, payload, False


def _line_cn(line_id: str) -> str:
    lid = str(line_id or "").upper()
    if lid == "LINE-A":
        return "开料A线"
    if lid == "LINE-B":
        return "组装B线"
    return str(line_id or "")


def _humanize_reply_text(text: str) -> str:
    """兜底清洗真模型回复中的机械码味与伪造工具调用标签。"""
    out = str(text or "").strip()
    out = re.sub(r"(?is)<system\b[^>]*>[\s\S]*?</system\s*>", "", out)
    out = re.sub(r"(?is)<tool_call\b[^>]*>[\s\S]*?</tool_call\s*>", "", out)
    out = re.sub(r"(?im)^\s*tool_call\s*[:：].*$", "", out)
    out = re.sub(r"(?m)^\s*#{1,3}\s+", "", out)
    out = re.sub(r"(?m)^\s*-{3,}\s*$", "", out)
    out = out.replace("OrderRiskStatus.BLOCKED_SHORTAGE", "缺料卡住了")
    out = out.replace("OrderRiskStatus.AT_RISK_DELAY", "交期比较紧")
    out = out.replace("OrderRiskStatus.READY", "料齐了能直接排")
    out = out.replace("BLOCKED_SHORTAGE", "缺料卡住了")
    out = out.replace("AT_RISK_DELAY", "交期比较紧")
    out = re.sub(r"\bLINE-A\b", "开料A线", out)
    out = re.sub(r"\bLINE-B\b", "组装B线", out)
    out = re.sub(r"\bREADY\b", "料齐了能直接排", out)
    out = re.sub(r"\bHITL\b", "主管审批", out)
    out = re.sub(r"\bATP\b", "齐套库存", out)
    out = re.sub(r"(\d+)\.0(?=\D|$)", r"\1", out)
    out = re.sub(r"\n{3,}", "\n\n", out)
    return out.strip()


def _build_openai_client(settings: Settings, session_id: str | None = None) -> tuple[OpenAI, str] | None:
    timeout_val = round(float(settings.llm_timeout_sec), 3)
    if settings.llm_provider == "ollama":
        base = settings.ollama_url.rstrip("/")
        if not base.endswith("/v1"):
            base = f"{base}/v1"
        cache_key = ("ollama", base, "ollama", timeout_val)
        with _OPENAI_CLIENT_LOCK:
            client = _OPENAI_CLIENT_CACHE.get(cache_key)
            if client is None:
                if len(_OPENAI_CLIENT_CACHE) >= 32:
                    _OPENAI_CLIENT_CACHE.clear()
                client = OpenAI(api_key="ollama", base_url=base, timeout=timeout_val, max_retries=0)
                _OPENAI_CLIENT_CACHE[cache_key] = client
        return client, settings.ollama_model
    if settings.llm_provider == "openai_compat" and settings.openai_base_url and settings.openai_api_key:
        base = settings.openai_base_url.rstrip("/")
        cache_key = ("openai_compat", base, settings.openai_api_key, timeout_val)
        with _OPENAI_CLIENT_LOCK:
            client = _OPENAI_CLIENT_CACHE.get(cache_key)
            if client is None:
                if len(_OPENAI_CLIENT_CACHE) >= 32:
                    _OPENAI_CLIENT_CACHE.clear()
                client = OpenAI(
                    api_key=settings.openai_api_key,
                    base_url=base,
                    timeout=timeout_val,
                    max_retries=0,
                )
                _OPENAI_CLIENT_CACHE[cache_key] = client
        return client, settings.openai_model
    return None


def _is_param_compat_error(exc: Exception) -> bool:
    if isinstance(exc, TypeError):
        return True
    status_code = getattr(exc, "status_code", None)
    if status_code in (400, 422):
        return True
    msg = str(exc).lower()
    return any(
        tok in msg
        for tok in (
            "extra_body",
            "reasoning_effort",
            "stream_options",
            "unknown parameter",
            "unrecognized request argument",
            "additional properties",
        )
    )


class _StreamTagFilter:
    """增量过滤流式正文中的 <system>/<tool_call> 伪标签，正常文本（含 <=1天）零延迟透传。"""

    _OPEN_PREFIXES = ("<system", "<tool_call")

    def __init__(self) -> None:
        self._buf = ""
        self._in_tag: str | None = None

    def feed(self, piece: str) -> str:
        self._buf += str(piece or "")
        out: list[str] = []
        while self._buf:
            if self._in_tag is not None:
                close_m = re.search(rf"</{self._in_tag}\s*>", self._buf, flags=re.IGNORECASE)
                if close_m:
                    self._buf = self._buf[close_m.end():]
                    self._in_tag = None
                    continue
                keep_tail = len(f"</{self._in_tag} ") + 2
                if len(self._buf) > keep_tail:
                    self._buf = self._buf[-keep_tail:]
                break

            lt = self._buf.find("<")
            if lt == -1:
                out.append(self._buf)
                self._buf = ""
                break
            if lt > 0:
                out.append(self._buf[:lt])
                self._buf = self._buf[lt:]

            low = self._buf.lower()
            matched_tag: str | None = None
            need_more = False
            for pfx in self._OPEN_PREFIXES:
                tag_name = pfx[1:]
                if low.startswith(pfx):
                    if len(low) == len(pfx):
                        need_more = True
                    elif low[len(pfx)] in (">", " ", "\t", "\r", "\n"):
                        gt = self._buf.find(">", len(pfx))
                        if gt == -1:
                            need_more = True
                        else:
                            matched_tag = tag_name
                            self._buf = self._buf[gt + 1:]
                    break
                if pfx.startswith(low):
                    need_more = True
                    break

            if matched_tag is not None:
                self._in_tag = matched_tag
                continue
            if need_more:
                break
            out.append(self._buf[0])
            self._buf = self._buf[1:]
        return "".join(out)

    def flush(self) -> str:
        if self._in_tag is not None:
            self._buf = ""
            self._in_tag = None
            return ""
        rem = self._buf
        self._buf = ""
        return rem


def _stream_llm_round(
    client: Any,
    create_kwargs: dict[str, Any],
    emit_deltas: bool = True,
) -> Iterator[dict[str, Any]]:
    """调用 OpenAI 兼容真流式接口（兼容单测 mock 及上游 400 扩展参数剥离重试）。"""
    req_kwargs = dict(create_kwargs)
    req_kwargs["stream"] = True
    req_kwargs["stream_options"] = {"include_usage": True}

    try:
        resp = client.chat.completions.create(**req_kwargs)
    except Exception as exc:
        if not _is_param_compat_error(exc):
            raise
        stripped = dict(req_kwargs)
        stripped.pop("extra_body", None)
        stripped.pop("stream_options", None)
        try:
            resp = client.chat.completions.create(**stripped)
        except Exception as exc2:
            if not _is_param_compat_error(exc2):
                raise
            stripped.pop("stream", None)
            resp = client.chat.completions.create(**stripped)

    if hasattr(resp, "choices"):
        msg = resp.choices[0].message
        content = str(getattr(msg, "content", "") or "")
        tool_calls = list(getattr(msg, "tool_calls", None) or [])
        usage = getattr(resp, "usage", None)
        streamed_deltas = False
        if emit_deltas and not tool_calls and content:
            yield from _emit_text_deltas(_humanize_reply_text(content))
            streamed_deltas = True
        return {
            "content": content,
            "tool_calls": tool_calls,
            "usage": usage,
            "streamed_deltas": streamed_deltas,
        }

    parts: list[str] = []
    usage_obj: Any = None
    tc_map: dict[int, dict[str, str]] = {}
    streamed_deltas = False
    tag_filter = _StreamTagFilter()

    for chunk in resp:
        chunk_usage = getattr(chunk, "usage", None)
        if chunk_usage is not None:
            usage_obj = chunk_usage
        choices = getattr(chunk, "choices", None) or []
        if not choices:
            continue
        delta = getattr(choices[0], "delta", None)
        if delta is None:
            continue

        d_tcs = getattr(delta, "tool_calls", None) or []
        for tc in d_tcs:
            idx = int(getattr(tc, "index", 0) or 0)
            entry = tc_map.setdefault(idx, {"id": "", "name": "", "arguments": ""})
            if getattr(tc, "id", None):
                entry["id"] = str(tc.id)
            fn = getattr(tc, "function", None)
            if fn is not None:
                if getattr(fn, "name", None):
                    entry["name"] += str(fn.name)
                if getattr(fn, "arguments", None):
                    entry["arguments"] += str(fn.arguments)

        d_text = getattr(delta, "content", None)
        if d_text:
            text_piece = str(d_text)
            parts.append(text_piece)
            if emit_deltas and not tc_map:
                safe_piece = tag_filter.feed(text_piece)
                if safe_piece:
                    yield {"type": "reply_delta", "delta": safe_piece}
                    streamed_deltas = True

    if emit_deltas and not tc_map:
        tail = tag_filter.flush()
        if tail:
            yield {"type": "reply_delta", "delta": tail}
            streamed_deltas = True

    tool_calls = [
        SimpleNamespace(
            id=v["id"] or f"call_{uuid.uuid4().hex[:8]}",
            function=SimpleNamespace(name=v["name"], arguments=v["arguments"] or "{}"),
        )
        for _, v in sorted(tc_map.items())
        if v["name"]
    ]
    return {
        "content": "".join(parts),
        "tool_calls": tool_calls,
        "usage": usage_obj,
        "streamed_deltas": streamed_deltas,
    }


def _is_order_create_intent(message: str) -> bool:
    """识别明确的新建/插单建单意图，同时避开查询、删改或事后核对问句。"""
    text = (message or "").strip()
    if not text:
        return False
    negative_hints = (
        "删除",
        "删掉",
        "移除",
        "查询",
        "查一下",
        "还有",
        "有没有",
        "缺不缺",
        "刚新增",
        "刚新建",
        "刚建",
        "修改工单",
        "更新工单",
        "修改库存",
        "改库存",
    )
    if any(neg in text for neg in negative_hints) and not any(
        pos in text for pos in ("新建一张", "新增一张", "重新新建", "帮我新建", "帮我新增")
    ):
        return False
    explicit_create = bool(
        re.search(
            r"(?:帮我|请|需要|想|要)?(?:新建|新增|创建|起草|录入|生成|开立|加开)(?:一[张个笔批])?(?:生产)?(?:工单|订单|急单|插单)",
            text,
        )
        or re.search(r"(?:建|开|录|下)一[张个笔](?:新)?(?:生产)?(?:工单|订单)", text)
    )
    rush_create = any(k in text for k in ("插单", "急单", "加急订单"))
    return explicit_create or rush_create


def _build_order_draft_form(
    silos: FactoryDataSilos,
    message: str,
    is_rush: bool = False,
    assess: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """按用户自然语言预填 SQL 键值建单表单并附带齐套/产线预评估结论。"""
    orders = silos.read_erp_orders()
    existing_ids = {o.order_id for o in orders}
    missing_fields: list[str] = []

    batch_m = re.search(r"(B20\d{2}-\d{3,4})", message.upper())
    if batch_m and batch_m.group(1) not in existing_ids:
        order_id = batch_m.group(1)
    else:
        seq = max(1212, 1207 + len(orders))
        while f"B2026-{seq}" in existing_ids:
            seq += 1
        order_id = f"B2026-{seq}"

    tmpl = resolve_product_template(message)
    product_name = tmpl.product_name
    if not any(k in message for k in ("极简衣柜", "衣柜", "护墙", "橱柜", "衣帽间", "收纳柜", "玄关柜")):
        missing_fields.append("product_name")

    rush_req = _parse_rush_request(message, silos.base_date)
    cust_m = re.search(
        r"(?:^|[：:,，\s])([\u4e00-\u9fa5A-Za-z0-9]{2,12}(?:客户|公司|项目|门店|酒店|地产|公寓|集团|装饰))",
        message,
    )
    raw_cust = cust_m.group(1).strip() if cust_m else (rush_req.customer_name or "").strip()
    if "：" in raw_cust or ":" in raw_cust:
        raw_cust = re.split(r"[：:]", raw_cust)[-1].strip()
    if not raw_cust or raw_cust == "紧急插单客户" or raw_cust.upper().startswith("B20"):
        customer_name = "紧急插单客户" if is_rush else "待填客户"
        missing_fields.append("customer_name")
    else:
        customer_name = raw_cust

    qty_m = re.search(r"(\d{1,4})\s*(?:套|件|批|台|组)", message)
    if qty_m:
        quantity = max(1, min(5000, int(qty_m.group(1))))
    else:
        quantity = rush_req.quantity if is_rush else 10
        missing_fields.append("quantity")

    base_d = date.fromisoformat(silos.base_date)
    clean_for_date = re.sub(r"B20\d{2}-\d{3,4}", " ", message.upper())
    due_date: str | None = None
    full_d = re.search(r"(20\d{2})-(\d{1,2})-(\d{1,2})(?!\d)", clean_for_date)
    if full_d:
        try:
            due_date = date(int(full_d.group(1)), int(full_d.group(2)), int(full_d.group(3))).isoformat()
        except ValueError:
            due_date = None
    if due_date is None:
        md_m = re.search(r"(?<!\d)(\d{1,2})[月/-](\d{1,2})日?", clean_for_date)
        if md_m:
            try:
                due_date = date(base_d.year, int(md_m.group(1)), int(md_m.group(2))).isoformat()
            except ValueError:
                due_date = None
    if due_date is None and any(k in message for k in ("明天", "后天", "大后天")):
        due_date = rush_req.due_date
    if due_date is None:
        due_date = (base_d + timedelta(days=5)).isoformat()
        missing_fields.append("due_date")

    prio_m = re.search(r"优先级\s*([1-5])", message)
    if prio_m:
        priority = int(prio_m.group(1))
    elif is_rush or any(k in message for k in ("紧急", "加急", "特急", "高优")):
        priority = 1
    else:
        priority = 2

    line_id = tmpl.line_id
    line_m = re.search(r"(?:走|用|排|指定)\s*(LINE-[AB]|[AB]线)", message.upper())
    if line_m:
        tag = line_m.group(1)
        line_id = "LINE-A" if ("A" in tag) else "LINE-B"
    line_hours = round(tmpl.hours_per_set * quantity, 2)

    assess_dict = assess
    if assess_dict is None:
        try:
            assess_dict = simulate_rush_order(
                silos,
                RushOrderRequest(
                    customer_name=customer_name,
                    product_name=product_name,
                    quantity=quantity,
                    due_date=due_date,
                    create_approval_card=False,
                ),
            ).model_dump()
        except Exception:
            assess_dict = {}

    shortages = assess_dict.get("material_shortages") or []
    overload = float(assess_dict.get("capacity_overload_hours") or 0.0)
    rem_h = float(assess_dict.get("remaining_line_hours") or 0.0)
    feasible = bool(assess_dict.get("feasible", True))
    has_conflict = (not feasible) or overload > 0.0 or bool(shortages)
    recommended_action = "approval" if (is_rush or has_conflict) else "direct"

    if shortages or overload > 0.0:
        short_txt = "；".join(
            f"{s['material_name']}缺{_fmt_num(s['shortage_qty'])}{s['unit']}" for s in shortages
        )
        cap_txt = (
            f"{_line_cn(line_id)}超载{_fmt_num(overload)}h（余{_fmt_num(rem_h)}h）"
            if overload > 0.0
            else f"{_line_cn(line_id)}余{_fmt_num(rem_h)}h"
        )
        sug = assess_dict.get("suggested_due_date") or due_date
        conflict_hint = (
            f"试算冲突：{cap_txt}"
            + (f"，{short_txt}" if short_txt else "")
            + f"；建议改期 {sug} 或提交主管审批。"
        )
    else:
        conflict_hint = (
            f"齐套试算通过：主辅料齐套，{_line_cn(line_id)}余量 {_fmt_num(rem_h)}h（需 {_fmt_num(line_hours)}h），可直接新建落库。"
        )

    return {
        "draft_id": f"DRAFT-{uuid.uuid4().hex[:6].upper()}",
        "mode": "rush_order" if is_rush else "create_order",
        "recommended_action": recommended_action,
        "conflict_hint": conflict_hint,
        "missing_fields": missing_fields,
        "values": {
            "order_id": order_id,
            "customer_name": customer_name,
            "product_name": product_name,
            "quantity": quantity,
            "due_date": due_date,
            "priority": priority,
            "line_id": line_id,
            "line_hours": line_hours,
        },
    }


def _prefetch_factory_context(
    service: PmcAgentService,
    message: str,
    role: UserRole,
    created_cards: dict[str, dict[str, Any]],
) -> Iterator[dict[str, Any]]:
    """本地毫秒级预取当前沙箱核心事实（并在显式要求准备审批/催料时预建唯一审批卡），返回紧凑中文摘要。"""
    silos = service.silos
    summary = run_morning_inspection(silos)
    excel_rows = silos.read_excel_inventory()
    pos = silos.read_purchase_orders()
    alerts = silos.read_wechat_alerts()
    _, line_payload = _execute_registered_tool("compare_production_lines", {"horizon_days": 3}, service, role)
    lines_info = line_payload.get("lines", [])

    batch_m = re.search(r"(B20\d{2}-\d{3,4})", message.upper())
    is_create = _is_order_create_intent(message)
    is_explicit_create_only = is_create and not any(
        k in message for k in ("插单", "急单", "加单", "紧急", "加急", "能排", "能不能排", "能否排")
    )
    is_rush = any(k in message for k in ("插单", "急单", "加单", "紧急", "加急")) or (
        (not is_explicit_create_only)
        and bool(re.search(r"\d+\s*套.*(?:能排|交货|交付)", message))
    )
    is_wechat = any(k in message for k in ("微信", "晚到", "推迟", "延期", "封路", "PO-2026"))
    prefetched_assess: dict[str, Any] | None = None

    parts: list[str] = [
        "【系统刚核查的最新车间事实（信息已齐，无需重复调用只读工具）】",
        (
            f"- 整体情况：基准日 {silos.base_date}，在制 {summary.total_orders} 批，"
            f"总齐套率 {_fmt_num(summary.overall_kitting_rate)}%"
            f"（齐套可排 {summary.ready_count} 批、交期紧张 {summary.at_risk_count} 批、缺料阻断 {summary.blocked_count} 批）。"
        ),
    ]

    for o in summary.orders:
        risk_lbl = {"BLOCKED_SHORTAGE": "缺料阻断", "AT_RISK_DELAY": "交期紧张", "READY": "齐套可排"}.get(
            o.risk_status.value, o.risk_status.value
        )
        parts.append(
            f"  * {o.order_id}（{o.customer_name} · {o.product_name} {o.quantity}套，交期 {o.due_date}，{_line_cn(o.line_id)} { _fmt_num(o.line_hours) }h）："
            f"{risk_lbl}（齐套率 {_fmt_num(o.kitting_rate)}%），{o.blocking_summary}"
        )

    if batch_m:
        oid = batch_m.group(1)
        target_order = next((o for o in summary.orders if o.order_id == oid), None)
        if target_order is not None:
            parts.append(f"- 批次 {oid} 逐行物料与仓库对照：")
            for b in target_order.bom_details:
                parts.append(
                    f"  * {b.material_name}({b.material_code})：需 {_fmt_num(b.required_qty)}{b.unit}，仓库第 {b.excel_row} 行现货 {_fmt_num(b.covered_on_hand)}{b.unit}，"
                    f"按期采购 {_fmt_num(b.covered_on_time_po)}{b.unit}，缺口 {_fmt_num(b.shortage_qty)}{b.unit}（{b.reason}）"
                )
        else:
            existing_ids = "、".join(o.order_id for o in summary.orders) or "暂无"
            parts.append(
                f"- 批次 {oid} 核查结果：当前生产订单系统中 **不存在** 该批次（可能已删除或尚未建单），"
                f"目前在制共 {summary.total_orders} 批（{existing_ids}），请直接如实告知主管系统里已无此单，切勿编造或重复查询。"
            )

    if excel_rows:
        parts.append(
            "- 仓库全部台账库存："
            + "；".join(
                f"第{r.excel_row}行 {r.material_name}({r.material_code}) 现货{_fmt_num(r.on_hand_qty)}{r.unit}/安全线{_fmt_num(r.safety_stock)}{r.unit}"
                for r in excel_rows
            )
        )
    parts.append(
        "- 未来3天产线负荷："
        + "；".join(
            f"{_line_cn(l['line_id'])} 已排{_fmt_num(l['scheduled_hours'])}h/总{_fmt_num(l['capacity_hours'])}h（余{_fmt_num(l['remaining_hours'])}h，利用率{_fmt_num(l['utilization_pct'])}%）"
            for l in lines_info
        )
    )
    unit_map = {r.material_code: r.unit for r in excel_rows}
    parts.append(
        "- 在途采购单："
        + "；".join(
            f"{p.po_id}({p.supplier} {p.material_name} {_fmt_num(p.qty)}{unit_map.get(p.material_code, '')} 预计{p.effective_eta} 状态{p.status})"
            for p in pos[:4]
        )
    )
    if alerts:
        parts.append("- 最新微信群预警：" + "；".join(f"{a.sender}: {a.message}" for a in alerts[:2]))

    if is_wechat:
        _, pv = _execute_registered_tool("parse_wechat_delay", {"raw_text": message}, service, role)
        p = pv["parsed"]
        parts.append(
            f"- 微信延期预演（未落盘）：{p['supplier']} {p['material_name']}({p['po_id']}) 晚到 {_fmt_num(p['extra_delay_days'])} 天，"
            f"到货 {p['current_eta']} -> {p['predicted_eta']}，全厂齐套率 {_fmt_num(pv['before_kitting_rate'])}% -> {_fmt_num(pv['after_kitting_rate'])}%。"
        )
        for chg in pv.get("predicted_changes", []):
            parts.append(f"  * 波及 {chg['order_id']}({chg['customer_name']}): {chg['detail']}")

    if is_rush:
        rush_req = _parse_rush_request(message, silos.base_date)
        rush_args = {
            "customer_name": rush_req.customer_name,
            "product_name": rush_req.product_name,
            "quantity": rush_req.quantity,
            "due_date": rush_req.due_date,
        }
        _, assess_payload = _execute_registered_tool("simulate_rush_order", rush_args, service, role)
        prefetched_assess = assess_payload
        yield {"type": "assessment", "data": assess_payload}
        short_desc = "；".join(
            f"{s['material_name']}(第{s['excel_row']}行)需{_fmt_num(s['required_qty'])}缺{_fmt_num(s['shortage_qty'])}{s['unit']}"
            for s in assess_payload.get("material_shortages", [])
        ) or "主辅料齐套无缺口"
        parts.append(
            f"- 紧急插单试算（{assess_payload['customer_name']} {assess_payload['quantity']}套，要求 {assess_payload['requested_due_date']}）："
            f"{'可直排' if assess_payload['feasible'] else '不可直排'}，建议交期 {assess_payload['suggested_due_date']}；"
            f"产线({_line_cn(assess_payload['line_id'])})需{_fmt_num(assess_payload['required_line_hours'])}h/余{_fmt_num(assess_payload['remaining_line_hours'])}h/超载{_fmt_num(assess_payload['capacity_overload_hours'])}h；"
            f"缺料明细：{short_desc}。"
        )
        if any(k in message for k in ("审批", "提交", "排", "插单", "急单")):
            _, card_payload, deduped = _execute_tool_with_dedupe(
                "propose_rush_schedule_approval", rush_args, service, role, created_cards
            )
            if not deduped and isinstance(card_payload, dict) and card_payload.get("card_id"):
                yield {"type": "approval_card", "card": card_payload}
                parts.append(
                    f"- 审批单状态：系统已备好插单审批单 {card_payload['card_id']}（待主管确认，请勿重复调用建卡工具）。"
                )
    elif (not is_create) and any(k in message for k in ("催料", "审批", "准备")):
        target_oid: str | None = None
        if batch_m:
            matched = next((o for o in summary.orders if o.order_id == batch_m.group(1)), None)
            if matched and matched.risk_status.value != "READY":
                target_oid = matched.order_id
        if target_oid is None and ("巡检" in message or "催料" in message):
            first_bad = next((o for o in summary.orders if o.risk_status.value in ("BLOCKED_SHORTAGE", "AT_RISK_DELAY")), None)
            if first_bad is not None:
                target_oid = first_bad.order_id
        if target_oid is not None:
            _, card_payload, deduped = _execute_tool_with_dedupe(
                "propose_urge_approval", {"order_id": target_oid}, service, role, created_cards
            )
            if not deduped and isinstance(card_payload, dict) and card_payload.get("card_id"):
                yield {"type": "approval_card", "card": card_payload}
                parts.append(
                    f"- 审批单状态：系统已为 {target_oid} 备好催料审批单 {card_payload['card_id']}（待主管确认，请勿重复调用建卡工具）。"
                )

    if is_create:
        draft_form = _build_order_draft_form(silos, message, is_rush=is_rush, assess=prefetched_assess)
        yield {"type": "order_draft_form", "form": draft_form}
        vals = draft_form["values"]
        miss_txt = f"；待核实字段：{','.join(draft_form['missing_fields'])}" if draft_form["missing_fields"] else ""
        parts.insert(
            2,
            f"- 交互建单表单状态：系统已在回复下方生成可编辑的 SQL 键值建单卡片（工单 {vals['order_id']} · 客户 {vals['customer_name']} · "
            f"{vals['product_name']} {vals['quantity']}套 · 交期 {vals['due_date']} · {_line_cn(vals['line_id'])} {_fmt_num(vals['line_hours'])}h"
            f"{miss_txt}），{draft_form['conflict_hint']} 请用1-2句大白话提醒主管直接在下方表单核对并点击「直接新建工单」或「提交主管审批」（不要声称工单已经写入系统，也不要输出 XML/tool 标签）。"
        )

    return "\n".join(parts)[:3800]


def _run_deterministic_multi_step(
    service: PmcAgentService,
    message: str,
    role: UserRole,
    fallback_reason: str | None = None,
    quota_status: dict[str, Any] | None = None,
    existing_cards: dict[str, dict[str, Any]] | None = None,
    emit_status: bool = True,
) -> Iterator[dict[str, Any]]:
    """当未配置外部模型或外部模型不可达时，走多步确定性状态图工具编排。"""
    silos = service.silos
    card_cache: dict[str, dict[str, Any]] = dict(existing_cards or {})
    if emit_status:
        yield {"type": "status", "text": "正在核算订单与库存明细..."}
    yield {"type": "node_state", "node": "tool_router", "status": "running", "label": "工具路由"}

    batch_m = re.search(r"(B20\d{2}-\d{3,4})", message.upper())
    is_create = _is_order_create_intent(message)
    is_explicit_create_only = is_create and not any(
        k in message for k in ("插单", "急单", "加单", "紧急", "加急", "能排", "能不能排", "能否排")
    )
    is_rush = any(k in message for k in ("插单", "急单", "加单", "紧急", "加急")) or (
        (not is_explicit_create_only)
        and bool(re.search(r"\d+\s*套.*(?:能排|交货|交付)", message))
    )
    is_wechat = any(k in message for k in ("微信", "晚到", "推迟", "延期", "封路", "PO-2026"))
    is_line = any(k in message for k in ("产线", "产能", "负荷", "A线", "B线", "LINE-"))
    is_excel = any(k in message for k in ("库存", "EXCEL", "excel", "安全水位", "仓库", "物料"))

    plan_steps: list[tuple[str, dict[str, Any]]] = []
    if is_rush:
        rush_req = _parse_rush_request(message, silos.base_date)
        yield {"type": "thought", "text": f"识别为紧急插单评估任务：拆解为 4 步工具链（查仓库台账 → 对比产线余量 → ATP 插单试算 → 提请 HITL 审批）。"}
        plan_steps = [
            ("query_warehouse_excel", {}),
            ("compare_production_lines", {"horizon_days": 3}),
            ("simulate_rush_order", {
                "customer_name": rush_req.customer_name,
                "product_name": rush_req.product_name,
                "quantity": rush_req.quantity,
                "due_date": rush_req.due_date,
            }),
            ("propose_rush_schedule_approval", {
                "customer_name": rush_req.customer_name,
                "product_name": rush_req.product_name,
                "quantity": rush_req.quantity,
                "due_date": rush_req.due_date,
            }),
        ]
    elif is_create:
        yield {"type": "thought", "text": "识别为新建生产工单请求：核验仓库库存与产线余量后生成可编辑 SQL 键值建单卡片。"}
        plan_steps = [
            ("query_warehouse_excel", {}),
            ("compare_production_lines", {"horizon_days": 3}),
        ]
    elif is_wechat:
        yield {"type": "thought", "text": "识别为非结构化供应商/车间异常解析任务：先干跑预演延期影响，再关联全局齐套与催料建议。"}
        plan_steps = [
            ("parse_wechat_delay", {"raw_text": message}),
            ("run_morning_inspection", {}),
        ]
    elif batch_m:
        oid = batch_m.group(1)
        yield {"type": "thought", "text": f"识别为批次 {oid} 深度溯源：依次核验工单 BOM、物理 Excel 行号并在异常时起草催料审批卡。"}
        plan_steps = [
            ("get_order_detail", {"order_id": oid}),
            ("query_warehouse_excel", {}),
        ]
    elif is_line and is_excel and not ("巡检" in message):
        yield {"type": "thought", "text": "识别为库存水位与产线产能复合核查：并行读取 Excel 低库存预警与产线未来 3 日负荷。"}
        plan_steps = [
            ("query_warehouse_excel", {"below_safety_only": True}),
            ("compare_production_lines", {"horizon_days": 3}),
        ]
    elif is_line and not ("巡检" in message):
        yield {"type": "thought", "text": "识别为产线负荷对比请求：分别拉取产线工时统计与在制工单分布。"}
        plan_steps = [
            ("compare_production_lines", {"horizon_days": 3}),
            ("list_erp_orders", {}),
        ]
    elif is_excel and not ("巡检" in message):
        yield {"type": "thought", "text": "识别为仓库台账核查请求：读取真实 .xlsx 库存并核对在制风险工单。"}
        plan_steps = [
            ("query_warehouse_excel", {}),
            ("list_erp_orders", {"risk_status": "BLOCKED_SHORTAGE"}),
        ]
    else:
        yield {"type": "thought", "text": "执行全厂早班多源协同巡检：联合查验 ERP 批次、仓库 Excel、产线负荷，并为阻塞首单起草催料审批卡。"}
        plan_steps = [
            ("run_morning_inspection", {}),
            ("query_warehouse_excel", {}),
            ("compare_production_lines", {"horizon_days": 3}),
        ]

    yield {"type": "node_state", "node": "tool_router", "status": "done", "label": "工具路由"}
    yield {"type": "node_state", "node": "tool_executor", "status": "running", "label": "三源工具执行"}

    results: dict[str, dict[str, Any]] = {}
    latest_card: dict[str, Any] | None = None
    latest_assessment: dict[str, Any] | None = None

    for tool_name, tool_args in plan_steps:
        call_id = f"call_{uuid.uuid4().hex[:8]}"
        yield {"type": "tool_call", "call_id": call_id, "name": tool_name, "arguments": tool_args}
        t0 = time.perf_counter()
        summary_txt, payload, deduped = _execute_tool_with_dedupe(tool_name, tool_args, service, role, card_cache)
        lat = round((time.perf_counter() - t0) * 1000.0, 2)
        results[tool_name] = payload
        yield {
            "type": "tool_result",
            "call_id": call_id,
            "name": tool_name,
            "latency_ms": lat,
            "summary": summary_txt,
            "data": payload,
        }
        if tool_name == "simulate_rush_order":
            latest_assessment = payload
            yield {"type": "assessment", "data": payload}
        if tool_name in ("propose_urge_approval", "propose_rush_schedule_approval"):
            latest_card = payload
            yield {"type": "node_state", "node": "hitl_guard", "status": "done", "label": "HITL 安全门禁"}
            if not deduped:
                yield {"type": "approval_card", "card": payload}

    # 按需补齐 HITL 审批卡（仅针对异常批次或批次详情溯源）
    if batch_m and results.get("get_order_detail", {}).get("found"):
        order = results["get_order_detail"]["order"]
        if order["risk_status"] != "READY":
            call_id = f"call_{uuid.uuid4().hex[:8]}"
            args = {"order_id": order["order_id"]}
            yield {"type": "tool_call", "call_id": call_id, "name": "propose_urge_approval", "arguments": args}
            t0 = time.perf_counter()
            s_txt, card_payload, deduped = _execute_tool_with_dedupe("propose_urge_approval", args, service, role, card_cache)
            yield {
                "type": "tool_result",
                "call_id": call_id,
                "name": "propose_urge_approval",
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "summary": s_txt,
                "data": card_payload,
            }
            latest_card = card_payload
            yield {"type": "node_state", "node": "hitl_guard", "status": "done", "label": "HITL 安全门禁"}
            if not deduped:
                yield {"type": "approval_card", "card": card_payload}
    elif "run_morning_inspection" in results and not is_wechat:
        insp = results["run_morning_inspection"]
        first_bad = next(
            (o for o in insp["orders"] if o["risk_status"] in ("BLOCKED_SHORTAGE", "AT_RISK_DELAY")),
            None,
        )
        if first_bad:
            call_id = f"call_{uuid.uuid4().hex[:8]}"
            args = {"order_id": first_bad["order_id"]}
            yield {"type": "tool_call", "call_id": call_id, "name": "propose_urge_approval", "arguments": args}
            t0 = time.perf_counter()
            s_txt, card_payload, deduped = _execute_tool_with_dedupe("propose_urge_approval", args, service, role, card_cache)
            yield {
                "type": "tool_result",
                "call_id": call_id,
                "name": "propose_urge_approval",
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "summary": s_txt,
                "data": card_payload,
            }
            latest_card = card_payload
            yield {"type": "node_state", "node": "hitl_guard", "status": "done", "label": "HITL 安全门禁"}
            if not deduped:
                yield {"type": "approval_card", "card": card_payload}

    draft_form: dict[str, Any] | None = None
    if is_create:
        draft_form = _build_order_draft_form(silos, message, is_rush=is_rush, assess=latest_assessment)
        yield {"type": "order_draft_form", "form": draft_form}

    yield {"type": "node_state", "node": "tool_executor", "status": "done", "label": "三源工具执行"}
    yield {"type": "node_state", "node": "hitl_guard", "status": "done", "label": "HITL 安全门禁"}
    yield {"type": "node_state", "node": "responder", "status": "running", "label": "证据汇总答复"}

    # 生成像工厂资深 PMC 同事一样的自然口语汇报
    if draft_form is not None and "simulate_rush_order" not in results:
        vals = draft_form["values"]
        hint = draft_form.get("conflict_hint") or "齐套与产线负荷满足新建条件，可直接点击下方「直接新建工单」落库。"
        reply_txt = (
            f"已按您的要求整理好建单草稿（{vals['order_id']} · {vals['customer_name']} · "
            f"{vals['product_name']} {vals['quantity']} 套，交期 {vals['due_date']}，{_line_cn(vals['line_id'])} {_fmt_num(vals['line_hours'])}h）。"
            f"{hint}\n\n请在下方 SQL 键值表单中核对或修改字段，确认后点击「直接新建工单」或「提交主管审批」。"
        )
    elif "simulate_rush_order" in results:
        a = results["simulate_rush_order"]
        if a["feasible"]:
            head = (
                f"{a['customer_name']}这笔 {a['quantity']} 套{a['product_name']}急单（要 {a['requested_due_date']} 交货）"
                "目前看可以直接插进排程，料和工时都够用。"
            )
        else:
            head = (
                f"{a['customer_name']}这笔 {a['quantity']} 套{a['product_name']}急单（要 {a['requested_due_date']} 交货）"
                "现在直接排进去还差一截，主要卡在下面这两头："
            )
        short_lines = "\n".join(
            f"- 物料这块：{s['material_name']}（{s['material_code']}）需要 {_fmt_num(s['required_qty'])} {s['unit']}，"
            f"现货加在途能凑出 {_fmt_num(s['covered_on_hand'] + s['covered_on_time_po'])} {s['unit']}，"
            f"还差 **{_fmt_num(s['shortage_qty'])} {s['unit']}**（仓库台账第 {s['excel_row']} 行）。"
            for s in a["material_shortages"]
        ) or "- 物料这边主辅料都能按期凑齐，没有缺口。"
        line_note = (
            f"- 产线工时（{a['line_id']}）：这批单子要占 {_fmt_num(a['required_line_hours'])} 小时，"
            f"目前线体只剩 {_fmt_num(a['remaining_line_hours'])} 小时富余，会超出 **{_fmt_num(a['capacity_overload_hours'])} 小时**排不过来。"
            if float(a["capacity_overload_hours"]) > 0
            else f"- 产线工时（{a['line_id']}）：需要 {_fmt_num(a['required_line_hours'])} 小时，目前还剩 {_fmt_num(a['remaining_line_hours'])} 小时，能排下。"
        )
        tail = f"建议跟客户沟通顺延到 **{a['suggested_due_date']}** 交货；" + (
            "排产和补料审批单已经帮您备好了，点下面确认一下就能发下去。"
            if latest_card
            else "您可以按这个交期安排评估。"
        )
        reply_txt = f"{head}\n{short_lines}\n{line_note}\n{tail}"
    elif "parse_wechat_delay" in results:
        pv = results["parse_wechat_delay"]
        p = pv["parsed"]
        chg_lines = "\n".join(
            f"- {c['order_id']}（{c['customer_name']}）原本{_risk_cn(c['before_status'])}，延期后会变成**{_risk_cn(c['after_status'])}**（{c['detail']}）"
            for c in pv["predicted_changes"]
        ) or "- 眼下还没直接把在制批次元件拖到停线，但安全缓冲收得很紧。"
        reply_txt = (
            f"这段微信消息我先在系统里帮您预演了一遍（还没正式改动账本）："
            f"{p['supplier']}的 {p['material_name']}（采购单 `{p['po_id']}`）晚到 **{_fmt_num(p['extra_delay_days'])} 天**后，"
            f"预计到货日会从 {p['current_eta']} 推迟到 **{p['predicted_eta']}**，"
            f"全厂齐套率会从 {_fmt_num(pv['before_kitting_rate'])}% 降到 **{_fmt_num(pv['after_kitting_rate'])}%**。\n"
            f"{chg_lines}\n"
            f"如果核实消息属实，可以切到左边「微信解析 & 采购流」页点确认注入，全厂预警就会同步拉响。"
        )
    elif "get_order_detail" in results:
        od = results["get_order_detail"]
        if not od.get("found"):
            reply_txt = f"在系统里没查到工单 `{od.get('order_id')}`，请核对下批号是不是写错了。"
        else:
            o = od["order"]
            bom_txt = "\n".join(
                (
                    f"- {b['material_name']}（{b['material_code']}）：需要 {_fmt_num(b['required_qty'])}{b['unit']}，"
                    f"仓库第 {b['excel_row']} 行分了 {_fmt_num(b['covered_on_hand'])}{b['unit']}，按期采购有 {_fmt_num(b['covered_on_time_po'])}{b['unit']}，"
                    + (
                        f"目前**还差 {_fmt_num(b['shortage_qty'])}{b['unit']}**（{b['reason']}）。"
                        if float(b["shortage_qty"]) > 0
                        else f"数量够用（{b['reason']}）。"
                    )
                )
                for b in o["bom_details"]
            )
            tail = (
                "\n加急催料单已经帮您备好了，点下面按钮确认一下就能通知供应商。"
                if latest_card
                else ""
            )
            reply_txt = (
                f"帮您翻过 `{o['order_id']}`（{o['customer_name']} · {o['product_name']}，交期 {o['due_date']}）了，"
                f"这批单现在**{_risk_cn(o['risk_status'])}**（齐套率 {_fmt_num(o['kitting_rate'])}%）：\n"
                f"{bom_txt}{tail}"
            )
    elif "compare_production_lines" in results and "query_warehouse_excel" in results and "run_morning_inspection" not in results:
        rows = results["query_warehouse_excel"]["rows"]
        rows_txt = "\n".join(
            f"- 仓库表第 {r['excel_row']} 行的{r['material_name']}（`{r['material_code']}`）：账面只剩 **{_fmt_num(r['on_hand_qty'])}{r['unit']}**，安全线是 {_fmt_num(r['safety_stock'])}{r['unit']}，再接单容易见底。"
            for r in rows
        ) or "- 仓库里目前各物料库存都比较宽裕，暂时没有触及安全线。"
        lines_txt = "\n".join(
            f"- {l['line_name']}（`{l['line_id']}`）：未来 3 天已排 {_fmt_num(l['scheduled_hours'])} 小时（满产 {_fmt_num(l['capacity_hours'])} 小时），还剩 **{_fmt_num(l['remaining_hours'])} 小时**空档（利用率 {_fmt_num(l['utilization_pct'])}%）。"
            for l in results["compare_production_lines"]["lines"]
        )
        reply_txt = (
            f"帮您核对好了，仓库里眼下有 {len(rows)} 种物料库存偏低，另外几条产线的未来 3 天忙闲情况也一并理出来了：\n"
            f"{rows_txt}\n{lines_txt}"
        )
    elif "compare_production_lines" in results and "run_morning_inspection" not in results:
        lines_txt = "\n".join(
            f"- {l['line_name']}（`{l['line_id']}`）：未来 3 天已排 {_fmt_num(l['scheduled_hours'])} 小时（总产能 {_fmt_num(l['capacity_hours'])} 小时），还剩 **{_fmt_num(l['remaining_hours'])} 小时**（利用率 {_fmt_num(l['utilization_pct'])}%）。"
            for l in results["compare_production_lines"]["lines"]
        )
        reply_txt = f"两条产线未来 3 天的排班负荷刚算出来，A 线比较紧张、B 线还有不少余量：\n{lines_txt}"
    elif "query_warehouse_excel" in results and "run_morning_inspection" not in results:
        rows = results["query_warehouse_excel"]["rows"]
        rows_txt = "\n".join(
            f"- 仓库表第 {r['excel_row']} 行 {r['material_name']}（`{r['material_code']}`）：现有 **{_fmt_num(r['on_hand_qty'])}{r['unit']}**（安全线 {_fmt_num(r['safety_stock'])}{r['unit']}）。"
            for r in rows
        )
        reply_txt = f"刚查过仓库台账实时库存，明细如下：\n{rows_txt}"
    else:
        insp = results["run_morning_inspection"]
        bad_txt = "\n".join(
            f"- `{o['order_id']}`（{o['customer_name']}，{o['due_date']} 交货）**{_risk_cn(o['risk_status'])}**：{o['blocking_summary']}"
            for o in insp["orders"]
            if o["risk_status"] != "READY"
        ) or "- 目前车间 5 批在制订单材料全都齐套，可以正常往下排。"
        tail = (
            "\n首要急单的催料审批已经帮您备好了，点下面按钮确认一下就能发给供应商。"
            if latest_card
            else ""
        )
        reply_txt = (
            f"早班全厂 {insp['total_orders']} 批在制订单刚帮您摸过一遍，整体齐套率 **{_fmt_num(insp['overall_kitting_rate'])}%**："
            f"{insp['ready_count']} 批料齐了能直接排，有 {insp['at_risk_count'] + insp['blocked_count']} 批要重点盯一下。\n"
            f"{bad_txt}{tail}"
        )

    reply_txt = _humanize_reply_text(reply_txt)

    yield {"type": "node_state", "node": "responder", "status": "done", "label": "证据汇总答复"}
    llm_meta: dict[str, Any] = {
        "mode": "deterministic_fallback" if fallback_reason else "deterministic_workflow",
        "configured_provider": service.settings.llm_provider,
        "actual_provider": "deterministic",
        "model": "deterministic-state-graph",
        "fallback_triggered": bool(fallback_reason),
        "fallback_reason": fallback_reason,
    }
    if quota_status is not None:
        llm_meta["quota_status"] = quota_status
    yield from _emit_text_deltas(reply_txt)
    yield {
        "type": "reply",
        "text": reply_txt,
        "llm_meta": llm_meta,
    }
    yield {"type": "done"}


def stream_agent_events(
    service: PmcAgentService,
    message: str,
    history: list[dict[str, Any]],
    role: UserRole,
    max_steps: int = 6,
    quota_guard: Any | None = None,
    client_ip: str = "local",
    session_id: str | None = None,
) -> Iterator[dict[str, Any]]:
    """
    真实多步 Tool-Calling + 真流式 SSE Agent 生成器：
    - 强制单次输入长度、历史条数、最大步数与输出 Token 封顶；
    - 毫秒级预取沙箱最新事实 + 连接池复用 + 首轮流式推送 reply_delta；
    - 受 QuotaGuard 按请求次数限额保护，超限或调用失败时自动无缝切换离线引擎且防重卡。
    """
    yield {"type": "status", "text": "正在核查订单、库存与产线数据..."}
    yield {"type": "node_state", "node": "planner", "status": "running", "label": "意图规划"}

    effective_msg = (message or "")[: service.settings.llm_max_input_chars]
    effective_steps = max(1, min(max_steps, service.settings.llm_max_steps))
    effective_history = history[-service.settings.llm_max_history_msgs :] if service.settings.llm_max_history_msgs > 0 else []

    client_pair = _build_openai_client(service.settings, session_id=session_id)
    if client_pair is None:
        reason = None
        if service.settings.llm_provider != "deterministic":
            reason = f"未检测到可用的 {service.settings.llm_provider} 密钥或服务地址，已自动走离线多步工具链"
        yield {"type": "node_state", "node": "planner", "status": "done", "label": "意图规划"}
        q_stat = quota_guard.get_status(client_ip) if quota_guard is not None else None
        yield from _run_deterministic_multi_step(
            service,
            effective_msg,
            role,
            fallback_reason=reason,
            quota_status=q_stat,
            emit_status=False,
        )
        return

    lease = None
    if quota_guard is not None:
        lease = quota_guard.try_acquire(client_ip)
        if not lease.allowed:
            yield {"type": "node_state", "node": "planner", "status": "done", "label": "意图规划"}
            yield {"type": "thought", "text": lease.reason or "当前额度受限，已自动切换离线多步工具链..."}
            q_stat = quota_guard.get_status(client_ip)
            yield from _run_deterministic_multi_step(
                service,
                effective_msg,
                role,
                fallback_reason=lease.reason,
                quota_status=q_stat,
                emit_status=False,
            )
            return

    client, model_name = client_pair
    created_cards: dict[str, dict[str, Any]] = {}
    prefetched_facts = ""
    if getattr(service.settings, "llm_fast_stream", True):
        prefetched_facts = yield from _prefetch_factory_context(service, effective_msg, role, created_cards)
        yield {"type": "status", "text": "已核查最新车间数据，正在为您整理回复..."}

    is_explicit_mutation = any(
        k in effective_msg
        for k in ("修改库存", "改库存", "改成", "调成", "更新库存", "删除工单", "删掉工单", "改为")
    )
    use_direct_stream = bool(prefetched_facts) and not is_explicit_mutation

    if use_direct_stream:
        sys_prompt = (
            "你是这家全屋定制家具厂的资深 PMC 计划员，正在直接跟厂长或主管用大白话汇报车间进度。\n"
            "必须严格遵守：\n"
            "1. 系统已把当前最新的全部订单、库存、产线负荷与采购状态查齐并附在下方，本次处于纯文本直答模式（未挂载任何外部工具接口），"
            "请直接依据下方真实事实用大白话作答；**严禁**输出 `<system>`、`tool_call` 或任何模拟调用代码；"
            "如果用户问到的工单号下方核查明确写着不存在或列表里没有，请第一句直接说“系统里目前已经没有这张单了，当前在制一共 X 批”，不要编造或宣称要再去查；\n"
            "2. 第一句直接说结论（比如有没有这张单、一共几批、能不能排、哪批卡住了），后面用 2 到 4 条短话讲清核心数字和原因，整体控制在 160 到 240 字以内；\n"
            "3. 说话要像经验丰富的厂内老同事：**严禁**出现 `BLOCKED_SHORTAGE`、`AT_RISK_DELAY`、`READY`、`HITL`、`ATP`、`Agent` 等英文状态码或技术黑话，产线名直说 **开料A线** / **组装B线**（不输出 `LINE-A`/`LINE-B`），**严禁**使用 `#` 标题、`---` 分割线或 `【xxx】` 报表头，整数不要带 `.0`（写 75 支，不写 75.0 支）；\n"
            "4. 若系统已生成审批单，自然提醒“催料单/排产单已经帮您备好了，点下面确认一下就能发出”，不要替主管拍板。"
        )
    else:
        sys_prompt = (
            "你是这家全屋定制家具厂的资深 PMC 计划员，正在直接跟厂长或主管用大白话汇报车间进度。\n"
            "必须严格遵守：\n"
            "1. 全部库存、订单、交期、仓库表行号、采购单与工时必须严格依据系统核查出的真实数据，绝不拍脑袋编数字；"
            "若下方已附上系统核查的最新车间事实且足够回答，请直接用大白话作答，无需再重复调用只读查询工具；"
            "仅当需要补充未列出的明细或需主动提交操作时再调用对应工具；\n"
            "2. 第一句直接说结论（比如能不能排、哪批单卡住了、交期赶不赶），后面用 2 到 4 条短话讲清核心数字和原因，整体控制在 160 到 240 字以内；\n"
            "3. 说话要像经验丰富的厂内老同事：**严禁**出现 `BLOCKED_SHORTAGE`、`AT_RISK_DELAY`、`READY`、`HITL`、`ATP`、`Agent` 等英文状态码或技术黑话，产线名直说 **开料A线** / **组装B线**（不输出 `LINE-A`/`LINE-B`），**严禁**使用 `#` 标题、`---` 分割线或 `【xxx】` 报表头，整数不要带 `.0`（写 75 支，不写 75.0 支）；\n"
            "4. 若系统已生成审批单或已调用 `propose_urge_approval` / `propose_rush_schedule_approval` 拟好单子，自然提醒“催料单/排产单已经帮您备好了，点下面确认一下就能发出”，不要重复建卡或替主管拍板。"
        )
    if prefetched_facts:
        sys_prompt = f"{sys_prompt}\n\n{prefetched_facts}"

    msgs: list[dict[str, Any]] = [{"role": "system", "content": sys_prompt}]
    for h in effective_history:
        r = str(h.get("role") or "")
        c = str(h.get("content") or "")
        if r in ("user", "assistant") and c:
            msgs.append({"role": r, "content": c[:1200]})
    msgs.append({"role": "user", "content": effective_msg})

    used_tools = 0
    total_tokens_used = 0
    total_cost_usd = 0.0
    usage_recorded = False
    live_reply_generated = False

    def _commit_usage() -> None:
        nonlocal usage_recorded
        if usage_recorded or quota_guard is None or lease is None:
            return
        usage_recorded = True
        if total_tokens_used > 0 or used_tools > 0 or live_reply_generated:
            quota_guard.record_usage(lease, tokens=total_tokens_used, est_cost_usd=total_cost_usd)

    def _release_lease() -> None:
        if quota_guard is not None and lease is not None:
            quota_guard.release(lease)

    try:
        extra_headers = build_openai_extra_headers(service.settings.openai_base_url, session_id)
        extra_body = build_openai_extra_body(service.settings.openai_base_url, service.settings)

        for step_idx in range(effective_steps):
            if step_idx == 0:
                yield {"type": "thought", "text": f"正在调用大模型 `{model_name}` 进行流式答复与必要核查..."}
            enable_tools = not use_direct_stream
            create_kwargs: dict[str, Any] = {
                "model": model_name,
                "messages": msgs,
                "temperature": 0.1,
                "max_tokens": service.settings.llm_max_output_tokens,
            }
            if enable_tools:
                create_kwargs["tools"] = OPENAI_TOOLS
                create_kwargs["tool_choice"] = "auto"
            if extra_headers:
                create_kwargs["extra_headers"] = extra_headers
            if extra_body:
                create_kwargs["extra_body"] = extra_body

            round_res = yield from _stream_llm_round(client, create_kwargs, emit_deltas=not enable_tools)
            round_tokens, round_cost = extract_usage_cost(round_res.get("usage"))
            total_tokens_used += round_tokens
            total_cost_usd += round_cost

            if step_idx == 0:
                yield {"type": "node_state", "node": "planner", "status": "done", "label": "意图规划"}

            tool_calls = round_res.get("tool_calls") or []
            if not tool_calls:
                raw_content = str(round_res.get("content") or "").strip()
                final_text = _humanize_reply_text(raw_content or "帮您核查完了，没有发现额外异常。")
                if not round_res.get("streamed_deltas"):
                    yield from _emit_text_deltas(final_text)
                live_reply_generated = True
                _commit_usage()
                _release_lease()
                q_stat = quota_guard.get_status(client_ip) if quota_guard is not None else None
                yield {"type": "node_state", "node": "hitl_guard", "status": "done", "label": "HITL 安全门禁"}
                yield {"type": "node_state", "node": "responder", "status": "done", "label": "证据汇总答复"}
                live_meta: dict[str, Any] = {
                    "mode": "live_llm",
                    "configured_provider": service.settings.llm_provider,
                    "actual_provider": service.settings.llm_provider,
                    "model": model_name,
                    "fallback_triggered": False,
                    "fallback_reason": None,
                    "tool_rounds": used_tools,
                    "tokens_used": total_tokens_used,
                    "est_cost_usd": round(total_cost_usd, 6),
                }
                if q_stat is not None:
                    live_meta["quota_status"] = q_stat
                yield {
                    "type": "reply",
                    "text": final_text,
                    "llm_meta": live_meta,
                }
                yield {"type": "done"}
                return

            yield {"type": "node_state", "node": "tool_router", "status": "done", "label": "工具路由"}
            yield {"type": "node_state", "node": "tool_executor", "status": "running", "label": "三源工具执行"}
            yield {"type": "status", "text": "正在进一步调取单据明细..."}

            msgs.append(
                {
                    "role": "assistant",
                    "content": str(round_res.get("content") or ""),
                    "tool_calls": [
                        {
                            "id": tc.id,
                            "type": "function",
                            "function": {
                                "name": tc.function.name,
                                "arguments": tc.function.arguments or "{}",
                            },
                        }
                        for tc in tool_calls
                    ],
                }
            )

            for tc in tool_calls:
                used_tools += 1
                t_name = tc.function.name
                try:
                    t_args = json.loads(tc.function.arguments or "{}")
                except Exception:
                    t_args = {}
                yield {"type": "tool_call", "call_id": tc.id, "name": t_name, "arguments": t_args}

                t0 = time.perf_counter()
                summary_txt, payload, deduped = _execute_tool_with_dedupe(t_name, t_args, service, role, created_cards)
                lat = round((time.perf_counter() - t0) * 1000.0, 2)
                yield {
                    "type": "tool_result",
                    "call_id": tc.id,
                    "name": t_name,
                    "latency_ms": lat,
                    "summary": summary_txt,
                    "data": payload,
                }
                if t_name == "simulate_rush_order":
                    yield {"type": "assessment", "data": payload}
                if t_name in ("propose_urge_approval", "propose_rush_schedule_approval"):
                    yield {"type": "node_state", "node": "hitl_guard", "status": "done", "label": "HITL 安全门禁"}
                    if not deduped:
                        yield {"type": "approval_card", "card": payload}

                tool_msg_obj: Any = payload
                if deduped:
                    tool_msg_obj = {"deduped": True, "card": payload, "note": "审批卡本轮已生成，请勿重复建卡，直接给主管结论即可。"}
                msgs.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "content": json.dumps(tool_msg_obj, ensure_ascii=False),
                    }
                )
            yield {"type": "node_state", "node": "tool_executor", "status": "done", "label": "三源工具执行"}

        # 若达到步数上限仍未收口，追加一轮不带 tools 的流式汇总
        final_summary_txt = ""
        sum_streamed = False
        try:
            sum_kwargs: dict[str, Any] = {
                "model": model_name,
                "messages": msgs + [{"role": "user", "content": "请把上面查到的结果用几句工厂大白话直接汇报给我。"}],
                "temperature": 0.2,
                "max_tokens": service.settings.llm_max_output_tokens,
            }
            if extra_headers:
                sum_kwargs["extra_headers"] = extra_headers
            if extra_body:
                sum_kwargs["extra_body"] = extra_body
            sum_res = yield from _stream_llm_round(client, sum_kwargs, emit_deltas=True)
            s_tok, s_cost = extract_usage_cost(sum_res.get("usage"))
            total_tokens_used += s_tok
            total_cost_usd += s_cost
            sum_streamed = bool(sum_res.get("streamed_deltas"))
            final_summary_txt = _humanize_reply_text(str(sum_res.get("content") or ""))
        except Exception:
            final_summary_txt = ""

        resolved_summary = final_summary_txt or "车间库存和工单情况刚帮您核了一遍，涉及的单子已经按需备好审批，您可以直接看大盘明细。"
        if not sum_streamed:
            yield from _emit_text_deltas(resolved_summary)
        live_reply_generated = True
        _commit_usage()
        _release_lease()
        q_stat = quota_guard.get_status(client_ip) if quota_guard is not None else None
        yield {"type": "node_state", "node": "responder", "status": "done", "label": "证据汇总答复"}
        cap_meta: dict[str, Any] = {
            "mode": "live_llm",
            "configured_provider": service.settings.llm_provider,
            "actual_provider": service.settings.llm_provider,
            "model": model_name,
            "fallback_triggered": False,
            "fallback_reason": None,
            "tool_rounds": used_tools,
            "tokens_used": total_tokens_used,
            "est_cost_usd": round(total_cost_usd, 6),
        }
        if q_stat is not None:
            cap_meta["quota_status"] = q_stat
        yield {
            "type": "reply",
            "text": resolved_summary,
            "llm_meta": cap_meta,
        }
        yield {"type": "done"}
    except Exception as exc:
        _commit_usage()
        _release_lease()
        q_stat = quota_guard.get_status(client_ip) if quota_guard is not None else None
        yield {"type": "node_state", "node": "planner", "status": "done", "label": "意图规划"}
        yield {
            "type": "thought",
            "text": f"实时大模型调用失败（{type(exc).__name__}），无缝降级为多步确定性工具编排引擎继续核查...",
        }
        yield {"type": "status", "text": "正在快速整理核查结果..."}
        yield from _run_deterministic_multi_step(
            service,
            effective_msg,
            role,
            fallback_reason=f"{type(exc).__name__}: {exc}",
            quota_status=q_stat,
            existing_cards=created_cards,
            emit_status=False,
        )
    finally:
        _release_lease()
