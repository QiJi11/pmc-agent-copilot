"""FastAPI 网关与静态演示工作台服务端入口。"""

from __future__ import annotations

import hmac
import json
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, File, Header, Query, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from pmc_agent_demo.agent_runtime import (
    LLM_PRESETS,
    TOOL_SPECS,
    parse_wechat_message,
    stream_agent_events,
)
from pmc_agent_demo.agent_service import ConflictError, PmcAgentService
from pmc_agent_demo.config import PACKAGE_DIR, Settings, load_settings
from pmc_agent_demo.data_silos import FactoryDataSilos, SandboxManager
from pmc_agent_demo.models import (
    AgentStreamRequest,
    ChatRequest,
    DecisionRequest,
    ErpOrderCreateRequest,
    ErpOrderUpdateRequest,
    ExcelQtyUpdateRequest,
    LlmConfigUpdate,
    RushOrderRequest,
    SupplierDelayRequest,
    UserRole,
    WechatParseRequest,
)
from pmc_agent_demo.mrp_engine import resolve_product_template
from pmc_agent_demo.quota_guard import QuotaGuard
from pmc_agent_demo.rbac import InvalidRoleError, PermissionDeniedError, parse_role, require_permission

STATIC_DIR = PACKAGE_DIR / "static"
DIST_DIR = STATIC_DIR / "dist"


def _role_dep(x_pmc_role: str | None = Header(default="planner_assistant", alias="X-PMC-Role")) -> UserRole:
    return parse_role(x_pmc_role)


def _extract_client_ip(request: Request, settings: Settings) -> str:
    if settings.trust_proxy_headers:
        real_ip = (request.headers.get("X-Real-IP") or "").strip()
        if real_ip:
            return real_ip[:64]
        fwd = (request.headers.get("X-Forwarded-For") or "").strip()
        if fwd:
            return fwd.split(",")[0].strip()[:64]
    if request.client and request.client.host:
        return request.client.host[:64]
    return "local"


def create_app(data_dir: Path | None = None) -> FastAPI:
    """创建隔离可测的 PMC 智能体 FastAPI 应用实例。"""
    settings = load_settings(data_dir=data_dir)
    sandbox_mgr = SandboxManager(root_data_dir=settings.data_dir, settings=settings)
    quota_guard = QuotaGuard(db_path=settings.data_dir / "quota_ledger.sqlite", settings=settings)

    fastapi_app = FastAPI(
        title="文智武能 · 工厂 PMC 缺料预警与插单智能体",
        version="1.1.0",
        description="打通 ERP SQLite + 仓库 Excel 台账 + 采购/微信异常流的人机协同 PMC 智能体系统",
    )

    fastapi_app.state.settings = settings
    fastapi_app.state.sandbox_mgr = sandbox_mgr
    fastapi_app.state.quota_guard = quota_guard
    if not settings.sandbox_isolation:
        fastapi_app.state.silos = sandbox_mgr._default_silos
        fastapi_app.state.service = sandbox_mgr._default_service

    def _get_ctx(request: Request, response: Response | None = None) -> tuple[str, FactoryDataSilos, PmcAgentService]:
        raw_sid = (request.headers.get("X-PMC-Sandbox-Id") or request.cookies.get("pmc_sandbox_id") or "").strip()
        sid, silos, service, created = sandbox_mgr.resolve(raw_sid or None)
        if settings.sandbox_isolation and response is not None and (created or raw_sid != sid):
            response.set_cookie(
                key="pmc_sandbox_id",
                value=sid,
                httponly=True,
                samesite="lax",
                max_age=settings.sandbox_ttl_sec,
                path="/",
            )
        return sid, silos, service

    @fastapi_app.exception_handler(InvalidRoleError)
    async def handle_invalid_role(_request: Any, exc: InvalidRoleError) -> JSONResponse:
        return JSONResponse(status_code=400, content={"detail": str(exc)})

    @fastapi_app.exception_handler(PermissionDeniedError)
    async def handle_perm_denied(_request: Any, exc: PermissionDeniedError) -> JSONResponse:
        return JSONResponse(status_code=403, content={"detail": str(exc)})

    @fastapi_app.exception_handler(ConflictError)
    async def handle_conflict(_request: Any, exc: ConflictError) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @fastapi_app.exception_handler(KeyError)
    async def handle_not_found(_request: Any, exc: KeyError) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": str(exc).strip("'")})

    @fastapi_app.exception_handler(ValueError)
    async def handle_value_error(_request: Any, exc: ValueError) -> JSONResponse:
        return JSONResponse(status_code=400, content={"detail": str(exc)})

    if DIST_DIR.exists() and (DIST_DIR / "assets").exists():
        fastapi_app.mount("/assets", StaticFiles(directory=str(DIST_DIR / "assets")), name="assets")

    if STATIC_DIR.exists():
        fastapi_app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @fastapi_app.get("/")
    async def serve_index(request: Request) -> FileResponse:
        dist_index = DIST_DIR / "index.html"
        target = dist_index if dist_index.is_file() else (STATIC_DIR / "index.html")
        resp = FileResponse(
            target,
            headers={
                "Cache-Control": "no-cache, no-store, must-revalidate",
                "Pragma": "no-cache",
            },
        )
        _get_ctx(request, resp)
        return resp

    @fastapi_app.get("/api/health")
    def api_health(request: Request, response: Response) -> dict[str, Any]:
        sid, _silos, service = _get_ctx(request, response)
        payload = service.get_health()
        payload["public_mode"] = settings.public_mode
        payload["sandbox_isolation"] = settings.sandbox_isolation
        payload["sandbox_id"] = sid
        return payload

    @fastapi_app.get("/api/quota/status")
    def api_quota_status(request: Request, response: Response) -> dict[str, Any]:
        sid, _silos, _service = _get_ctx(request, response)
        ip = _extract_client_ip(request, settings)
        status = quota_guard.get_status(ip)
        active_model = (
            settings.openai_model
            if settings.llm_provider == "openai_compat"
            else (settings.ollama_model if settings.llm_provider == "ollama" else "deterministic-state-graph")
        )
        status.update(
            {
                "llm_provider": settings.llm_provider,
                "llm_model": active_model,
                "public_mode": settings.public_mode,
                "sandbox_isolation": settings.sandbox_isolation,
                "sandbox_id": sid,
                "active_sandboxes": sandbox_mgr.active_count(),
            }
        )
        return status

    @fastapi_app.get("/api/inspection")
    def api_inspection(request: Request, response: Response) -> dict[str, Any]:
        _sid, _silos, service = _get_ctx(request, response)
        return service.inspect().model_dump()

    @fastapi_app.post("/api/events/supplier-delay")
    def api_supplier_delay(
        req: SupplierDelayRequest,
        request: Request,
        response: Response,
        role: UserRole = Depends(_role_dep),
    ) -> dict[str, Any]:
        _sid, _silos, service = _get_ctx(request, response)
        return service.inject_supplier_delay(req, role)

    @fastapi_app.post("/api/rush-order/simulate")
    def api_rush_simulate(
        req: RushOrderRequest,
        request: Request,
        response: Response,
        role: UserRole = Depends(_role_dep),
    ) -> dict[str, Any]:
        _sid, _silos, service = _get_ctx(request, response)
        return service.simulate_rush(req, role)

    @fastapi_app.post("/api/agent/chat")
    def api_agent_chat(
        req: ChatRequest,
        request: Request,
        response: Response,
        role: UserRole = Depends(_role_dep),
    ) -> dict[str, Any]:
        sid, _silos, service = _get_ctx(request, response)
        ip = _extract_client_ip(request, settings)
        return service.handle_chat(
            req.message,
            role,
            quota_guard=quota_guard,
            client_ip=ip,
            session_id=sid,
        ).model_dump()

    @fastapi_app.get("/api/approvals")
    def api_list_approvals(
        request: Request,
        response: Response,
        status: str | None = Query(default=None),
    ) -> dict[str, Any]:
        _sid, silos, _service = _get_ctx(request, response)
        cards = silos.list_approval_cards(status_filter=status)
        return {"cards": [c.model_dump() for c in cards]}

    @fastapi_app.post("/api/approvals/urge/{order_id}")
    def api_create_urge_card(
        order_id: str,
        request: Request,
        response: Response,
        role: UserRole = Depends(_role_dep),
    ) -> dict[str, Any]:
        _sid, _silos, service = _get_ctx(request, response)
        card = service.create_urge_card(order_id, role)
        return {"card": card.model_dump()}

    @fastapi_app.post("/api/approvals/{card_id}/decision")
    def api_decide_approval(
        card_id: str,
        req: DecisionRequest,
        request: Request,
        response: Response,
        role: UserRole = Depends(_role_dep),
    ) -> dict[str, Any]:
        _sid, _silos, service = _get_ctx(request, response)
        card = service.decide_approval(card_id, req, role)
        return {"card": card.model_dump()}

    @fastapi_app.get("/api/silos/excel")
    def api_get_excel(request: Request, response: Response) -> dict[str, Any]:
        _sid, silos, _service = _get_ctx(request, response)
        rows = silos.read_excel_inventory()
        return {
            "file": silos.excel_path.name,
            "rows": [r.model_dump() for r in rows],
        }

    @fastapi_app.put("/api/silos/excel/{material_code}")
    def api_put_excel_qty(
        material_code: str,
        req: ExcelQtyUpdateRequest,
        request: Request,
        response: Response,
        role: UserRole = Depends(_role_dep),
    ) -> dict[str, Any]:
        _sid, silos, service = _get_ctx(request, response)
        require_permission(role, "edit_excel")
        updated_row = silos.update_excel_material_qty(material_code, req.on_hand_qty, role.value)
        inspection = service.inspect()
        return {
            "row": updated_row.model_dump(),
            "inspection": inspection.model_dump(),
        }

    @fastapi_app.get("/api/silos/excel/download")
    def api_download_excel(request: Request) -> FileResponse:
        _sid, silos, _service = _get_ctx(request, None)
        resp = FileResponse(
            path=silos.excel_path,
            filename="warehouse_inventory.xlsx",
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        _get_ctx(request, resp)
        return resp

    @fastapi_app.post("/api/silos/excel/upload")
    async def api_upload_excel(
        request: Request,
        response: Response,
        file: UploadFile = File(...),
        role: UserRole = Depends(_role_dep),
    ) -> dict[str, Any]:
        _sid, silos, service = _get_ctx(request, response)
        require_permission(role, "edit_excel")
        raw = await file.read()
        if len(raw) > 2 * 1024 * 1024:
            raise ValueError("上传的 Excel 文件大小不能超过 2MB")
        rows = silos.replace_excel_bytes(raw, role.value)
        inspection = service.inspect()
        return {
            "rows": [r.model_dump() for r in rows],
            "inspection": inspection.model_dump(),
        }

    @fastapi_app.get("/api/audit-logs")
    def api_audit_logs(
        request: Request,
        response: Response,
        limit: int = Query(default=60, ge=1, le=200),
    ) -> dict[str, Any]:
        _sid, silos, _service = _get_ctx(request, response)
        logs = silos.list_audit_logs(limit=limit)
        return {"logs": [l.model_dump() for l in logs]}

    @fastapi_app.get("/api/ops/llm")
    def api_get_llm(request: Request, response: Response) -> dict[str, Any]:
        _sid, _silos, service = _get_ctx(request, response)
        return service.get_llm_config()

    @fastapi_app.post("/api/ops/llm")
    def api_post_llm(
        upd: LlmConfigUpdate,
        request: Request,
        response: Response,
        role: UserRole = Depends(_role_dep),
        authorization: str | None = Header(default=None, alias="Authorization"),
    ) -> Any:
        if settings.public_mode:
            if not settings.admin_token:
                return JSONResponse(status_code=403, content={"detail": "公网演示模式下已禁止修改大模型配置"})
            if not authorization or not authorization.startswith("Bearer "):
                return JSONResponse(
                    status_code=401,
                    content={"detail": "公网模式下修改模型配置必须携带 Authorization: Bearer <admin_token>"},
                )
            token = authorization[7:].strip()
            if not hmac.compare_digest(token, settings.admin_token):
                return JSONResponse(status_code=403, content={"detail": "管理员令牌校验失败，拒绝修改模型配置"})
        _sid, _silos, service = _get_ctx(request, response)
        return service.update_llm_config(upd, role)

    @fastapi_app.get("/api/agent/tools")
    def api_agent_tools() -> dict[str, Any]:
        return {"tools": TOOL_SPECS, "presets": LLM_PRESETS}

    @fastapi_app.post("/api/agent/stream")
    def api_agent_stream(
        req: AgentStreamRequest,
        request: Request,
        role: UserRole = Depends(_role_dep),
    ) -> StreamingResponse:
        raw_sid = (request.headers.get("X-PMC-Sandbox-Id") or request.cookies.get("pmc_sandbox_id") or "").strip()
        sid, _silos, service, created = sandbox_mgr.resolve(raw_sid or None)
        ip = _extract_client_ip(request, settings)

        def _event_gen():
            for evt in stream_agent_events(
                service,
                req.message,
                req.history,
                role,
                max_steps=req.max_steps,
                quota_guard=quota_guard,
                client_ip=ip,
                session_id=sid,
            ):
                yield f"data: {json.dumps(evt, ensure_ascii=False)}\n\n"

        stream_resp = StreamingResponse(
            _event_gen(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache, no-transform",
                "X-Accel-Buffering": "no",
                "Connection": "keep-alive",
            },
        )
        if settings.sandbox_isolation and (created or raw_sid != sid):
            stream_resp.set_cookie(
                key="pmc_sandbox_id",
                value=sid,
                httponly=True,
                samesite="lax",
                max_age=settings.sandbox_ttl_sec,
                path="/",
            )
        return stream_resp

    @fastapi_app.get("/api/erp/orders")
    def api_list_erp_orders(request: Request, response: Response) -> dict[str, Any]:
        _sid, silos, _service = _get_ctx(request, response)
        return {"orders": [o.model_dump() for o in silos.read_erp_orders()]}

    @fastapi_app.post("/api/erp/orders")
    def api_create_erp_order(
        req: ErpOrderCreateRequest,
        request: Request,
        response: Response,
        role: UserRole = Depends(_role_dep),
    ) -> dict[str, Any]:
        _sid, silos, service = _get_ctx(request, response)
        require_permission(role, "edit_excel")
        tmpl = resolve_product_template(req.product_name)
        line_id = req.line_id or tmpl.line_id
        line_hours = req.line_hours if req.line_hours is not None else round(tmpl.hours_per_set * req.quantity, 2)
        stock_map = {r.material_code: r for r in silos.read_excel_inventory()}
        if req.bom:
            bom_rows = [
                {
                    "material_code": b.material_code,
                    "material_name": b.material_name or (stock_map[b.material_code].material_name if b.material_code in stock_map else b.material_code),
                    "required_qty": float(b.required_qty),
                    "unit": b.unit or (stock_map[b.material_code].unit if b.material_code in stock_map else "件"),
                }
                for b in req.bom
            ]
        else:
            bom_rows = [
                {
                    "material_code": code,
                    "material_name": name,
                    "required_qty": round(per_set * req.quantity, 2),
                    "unit": unit,
                }
                for code, (name, per_set, unit) in tmpl.bom_per_set.items()
            ]
        created = silos.create_erp_order(
            order_id=req.order_id,
            customer_name=req.customer_name,
            product_name=req.product_name,
            quantity=req.quantity,
            due_date=req.due_date,
            priority=req.priority,
            line_id=line_id,
            line_hours=line_hours,
            bom_rows=bom_rows,
            actor_role=role.value,
        )
        return {"order": created.model_dump(), "inspection": service.inspect().model_dump()}

    @fastapi_app.put("/api/erp/orders/{order_id}")
    def api_update_erp_order(
        order_id: str,
        req: ErpOrderUpdateRequest,
        request: Request,
        response: Response,
        role: UserRole = Depends(_role_dep),
    ) -> dict[str, Any]:
        _sid, silos, service = _get_ctx(request, response)
        require_permission(role, "edit_excel")
        updates = req.model_dump(exclude_none=True, exclude={"bom"})
        bom_rows = None
        if req.bom is not None:
            stock_map = {r.material_code: r for r in silos.read_excel_inventory()}
            bom_rows = [
                {
                    "material_code": b.material_code,
                    "material_name": b.material_name or (stock_map[b.material_code].material_name if b.material_code in stock_map else b.material_code),
                    "required_qty": float(b.required_qty),
                    "unit": b.unit or (stock_map[b.material_code].unit if b.material_code in stock_map else "件"),
                }
                for b in req.bom
            ]
        updated = silos.update_erp_order(order_id, updates, bom_rows, actor_role=role.value)
        return {"order": updated.model_dump(), "inspection": service.inspect().model_dump()}

    @fastapi_app.delete("/api/erp/orders/{order_id}")
    def api_delete_erp_order(
        order_id: str,
        request: Request,
        response: Response,
        role: UserRole = Depends(_role_dep),
    ) -> dict[str, Any]:
        _sid, silos, service = _get_ctx(request, response)
        require_permission(role, "edit_excel")
        silos.delete_erp_order(order_id, actor_role=role.value)
        return {"deleted": order_id, "inspection": service.inspect().model_dump()}

    @fastapi_app.post("/api/wechat/parse")
    def api_wechat_parse(
        req: WechatParseRequest,
        request: Request,
        response: Response,
        role: UserRole = Depends(_role_dep),
    ) -> dict[str, Any]:
        _sid, silos, _service = _get_ctx(request, response)
        require_permission(role, "inspect")
        return parse_wechat_message(req.raw_text, silos, settings, req.sender)

    @fastapi_app.post("/api/sandbox/reset")
    def api_reset_sandbox(
        request: Request,
        response: Response,
        role: UserRole = Depends(_role_dep),
    ) -> dict[str, Any]:
        sid, _silos, _service = _get_ctx(request, response)
        require_permission(role, "reset_sandbox")
        silos, service = sandbox_mgr.reset(sid)
        return {
            "reset": True,
            "sandbox_id": sid,
            "inspection": service.inspect().model_dump(),
            "cards": [c.model_dump() for c in silos.list_approval_cards()],
        }

    return fastapi_app


app = create_app()
