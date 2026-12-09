"""Pydantic v2 数据契约与状态枚举定义。"""

from __future__ import annotations

from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field


class OrderRiskStatus(str, Enum):
    """工单齐套风险状态。"""

    READY = "READY"
    AT_RISK_DELAY = "AT_RISK_DELAY"
    BLOCKED_SHORTAGE = "BLOCKED_SHORTAGE"


class ApprovalStatus(str, Enum):
    """人机协同审批卡片状态机。"""

    WAITING_APPROVAL = "WAITING_APPROVAL"
    APPROVED = "APPROVED"
    EXECUTED = "EXECUTED"
    REJECTED = "REJECTED"


class UserRole(str, Enum):
    """基于角色的访问控制角色枚举。"""

    pmc_manager = "pmc_manager"
    planner_assistant = "planner_assistant"
    viewer = "viewer"


class ActionType(str, Enum):
    """受控写动作类型。"""

    SUPPLIER_URGE = "SUPPLIER_URGE"
    RUSH_ORDER_SCHEDULE = "RUSH_ORDER_SCHEDULE"
    MATERIAL_SUBSTITUTE = "MATERIAL_SUBSTITUTE"


class LlmProvider(str, Enum):
    """大模型接入模式枚举。"""

    deterministic = "deterministic"
    ollama = "ollama"
    openai_compat = "openai_compat"


class MaterialStockRow(BaseModel):
    """仓库 Excel 台账单行物料记录（含真实行号溯源）。"""

    excel_row: int
    material_code: str
    material_name: str
    spec: str
    unit: str
    on_hand_qty: float
    safety_stock: float
    warehouse_zone: str
    updated_at: str


class BomLine(BaseModel):
    """ERP 工单 BOM 用料明细。"""

    order_id: str
    material_code: str
    material_name: str
    required_qty: float
    unit: str


class ErpOrder(BaseModel):
    """ERP 生产批次工单。"""

    order_id: str
    customer_name: str
    product_name: str
    quantity: int
    due_date: str
    priority: int
    line_id: str
    line_hours: float
    status: str = "PLANNED"
    bom: list[BomLine] = Field(default_factory=list)


class ProductionLine(BaseModel):
    """产线产能配置。"""

    line_id: str
    line_name: str
    daily_capacity_hours: float


class PurchaseOrder(BaseModel):
    """采购在途订单。"""

    po_id: str
    supplier: str
    material_code: str
    material_name: str
    qty: float
    original_eta: str
    delay_days: int = 0
    effective_eta: str
    status: str = "IN_TRANSIT"


class WechatAlert(BaseModel):
    """微信群/采购协同异常流消息。"""

    alert_id: str
    timestamp: str
    source_group: str
    sender: str
    message: str
    po_id: str | None = None
    severity: Literal["info", "warning", "critical"] = "info"


class ShortageItem(BaseModel):
    """单物料齐套核算与三源溯源结果。"""

    erp_order_id: str
    material_code: str
    material_name: str
    unit: str = "件"
    required_qty: float
    covered_on_hand: float
    covered_on_time_po: float
    shortage_qty: float
    excel_row: int | None = None
    excel_on_hand_total: float = 0.0
    blocking_po_id: str | None = None
    blocking_supplier: str | None = None
    effective_eta: str | None = None
    tight_po_risk: bool = False
    reason: str


class OrderInspectionResult(BaseModel):
    """单批次工单齐套巡检结果。"""

    order_id: str
    customer_name: str
    product_name: str
    quantity: int
    due_date: str
    priority: int
    line_id: str
    line_hours: float
    risk_status: OrderRiskStatus
    kitting_rate: float
    bom_details: list[ShortageItem]
    shortage_count: int
    blocking_summary: str


class LineLoadSummary(BaseModel):
    """产线未来窗口负载情况。"""

    line_id: str
    line_name: str
    daily_capacity_hours: float
    scheduled_hours_3d: float
    capacity_3d: float
    utilization_pct: float


class InspectionSummary(BaseModel):
    """早班三源齐套巡检完整输出。"""

    base_date: str
    inspected_at: str
    total_orders: int
    ready_count: int
    at_risk_count: int
    blocked_count: int
    overall_kitting_rate: float
    orders: list[OrderInspectionResult]
    line_loads: list[LineLoadSummary]
    purchase_orders: list[PurchaseOrder]
    wechat_alerts: list[WechatAlert]
    outbound_notices: list[dict[str, Any]] = Field(default_factory=list)


class RushOrderRequest(BaseModel):
    """紧急插单评估请求。"""

    customer_name: str = "广州紧急客户"
    product_name: str = "极简衣柜"
    quantity: int = Field(gt=0, le=500)
    due_date: str
    create_approval_card: bool = True


class RushOrderAssessment(BaseModel):
    """紧急插单齐套与产能评估结果。"""

    customer_name: str
    product_name: str
    quantity: int
    requested_due_date: str
    line_id: str
    required_line_hours: float
    remaining_line_hours: float
    capacity_overload_hours: float
    feasible: bool
    suggested_due_date: str
    material_checks: list[ShortageItem]
    material_shortages: list[ShortageItem]
    impacted_orders: list[str]
    recommendations: list[str]


class ApprovalCard(BaseModel):
    """人机协同（HITL）审批卡片。"""

    card_id: str
    action_type: ActionType
    order_id: str
    title: str
    summary: str
    suggested_action: str
    evidence: list[str] = Field(default_factory=list)
    payload: dict[str, Any] = Field(default_factory=dict)
    status: ApprovalStatus = ApprovalStatus.WAITING_APPROVAL
    requested_by: str = "planner_assistant"
    decided_by: str | None = None
    decision_comment: str | None = None
    idempotency_key: str | None = None
    verification_passed: bool = False
    verification_summary: str | None = None
    created_at: str
    updated_at: str


class DecisionRequest(BaseModel):
    """主管审批决策请求体。"""

    decision: Literal["approve", "reject"]
    comment: str = ""
    idempotency_key: str | None = None


class ToolTrace(BaseModel):
    """智能体调用各数据孤岛的真实工具链路耗时追踪。"""

    step: str
    silo: str
    latency_ms: float
    hits: int
    detail: str


class LlmMeta(BaseModel):
    """大模型实际路由与降级元数据。"""

    configured_provider: LlmProvider
    actual_provider: LlmProvider
    model: str
    fallback_triggered: bool = False
    fallback_reason: str | None = None
    latency_ms: float = 0.0


class ChatRequest(BaseModel):
    """对话式 PMC 智能体请求。"""

    message: str = Field(min_length=1, max_length=1000)


class ChatResponse(BaseModel):
    """对话式 PMC 智能体响应。"""

    reply: str
    intent: str
    tool_traces: list[ToolTrace]
    assessment: RushOrderAssessment | None = None
    approval_card: ApprovalCard | None = None
    llm_meta: LlmMeta


class SupplierDelayRequest(BaseModel):
    """模拟供应商微信群通知延期请求。"""

    po_id: str = "PO-2026-882"
    extra_delay_days: int = Field(ge=1, le=30, default=2)
    wechat_message: str = "广东丰林木业李厂长：华南主干道限行，PO-2026-882 的18mm多层板预计晚到2天。"
    sender: str = "广东丰林木业·李厂长"


class ExcelQtyUpdateRequest(BaseModel):
    """修改 Excel 单个物料在库库存。"""

    on_hand_qty: float = Field(ge=0)


class LlmConfigUpdate(BaseModel):
    """动态切换 LLM 部署模式请求。"""

    llm_provider: LlmProvider
    ollama_url: str | None = None
    ollama_model: str | None = None
    openai_base_url: str | None = None
    openai_api_key: str | None = None
    openai_model: str | None = None
    llm_timeout_sec: float | None = Field(default=None, ge=0.5, le=60.0)


class AuditLogEntry(BaseModel):
    """审计日志条目。"""

    log_id: int
    timestamp: str
    actor_role: str
    action: str
    target_id: str
    outcome: str
    detail: str


class BomInputItem(BaseModel):
    """新建/更新工单时的 BOM 明细行。"""

    material_code: str
    material_name: str | None = None
    required_qty: float = Field(gt=0)
    unit: str | None = None


class ErpOrderCreateRequest(BaseModel):
    """人工新建 ERP 工单请求。"""

    order_id: str | None = None
    customer_name: str = Field(min_length=1, max_length=80)
    product_name: str = Field(min_length=1, max_length=80)
    quantity: int = Field(gt=0, le=5000)
    due_date: str
    priority: int = Field(default=2, ge=1, le=5)
    line_id: str | None = None
    line_hours: float | None = Field(default=None, gt=0, le=500)
    bom: list[BomInputItem] | None = None


class ErpOrderUpdateRequest(BaseModel):
    """人工更新 ERP 工单请求。"""

    customer_name: str | None = Field(default=None, min_length=1, max_length=80)
    product_name: str | None = Field(default=None, min_length=1, max_length=80)
    quantity: int | None = Field(default=None, gt=0, le=5000)
    due_date: str | None = None
    priority: int | None = Field(default=None, ge=1, le=5)
    line_id: str | None = None
    line_hours: float | None = Field(default=None, gt=0, le=500)
    bom: list[BomInputItem] | None = None


class WechatParseRequest(BaseModel):
    """非结构化微信群消息解析与影响预演请求。"""

    raw_text: str = Field(min_length=2, max_length=2000)
    sender: str | None = None


class AgentStreamRequest(BaseModel):
    """SSE 流式多步 Agent 请求。"""

    message: str = Field(min_length=1, max_length=1500)
    history: list[dict[str, Any]] = Field(default_factory=list)
    max_steps: int = Field(default=6, ge=1, le=10)
