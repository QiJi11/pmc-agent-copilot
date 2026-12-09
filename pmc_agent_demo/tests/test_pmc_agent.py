"""pmc_agent_demo 真实组件集成验收测试（tmp_path 影子目录隔离，零数据层 Mock）。"""

from __future__ import annotations

import io
from pathlib import Path

from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook

from pmc_agent_demo.server import PACKAGE_DIR, create_app


def _make_client(tmp_path: Path) -> TestClient:
    app = create_app(data_dir=tmp_path)
    return TestClient(app)


def test_01_initial_morning_inspection(tmp_path: Path) -> None:
    client = _make_client(tmp_path)
    resp = client.get("/api/inspection")
    assert resp.status_code == 200
    data = resp.json()

    assert data["total_orders"] == 5
    assert data["ready_count"] == 3
    assert data["at_risk_count"] == 1
    assert data["blocked_count"] == 1

    by_id = {o["order_id"]: o for o in data["orders"]}
    assert by_id["B2026-1207"]["risk_status"] == "READY"
    assert by_id["B2026-1208"]["risk_status"] == "BLOCKED_SHORTAGE"
    assert by_id["B2026-1209"]["risk_status"] == "AT_RISK_DELAY"
    assert by_id["B2026-1210"]["risk_status"] == "READY"
    assert by_id["B2026-1211"]["risk_status"] == "READY"

    b1208_bom = {b["material_code"]: b for b in by_id["B2026-1208"]["bom_details"]}
    al24 = b1208_bom["MAT-AL24"]
    assert al24["shortage_qty"] == 45.0
    assert al24["excel_row"] == 5
    assert al24["blocking_po_id"] == "PO-2026-885"


def test_02_wechat_supplier_delay_cascade(tmp_path: Path) -> None:
    client = _make_client(tmp_path)
    resp = client.post(
        "/api/events/supplier-delay",
        headers={"X-PMC-Role": "planner_assistant"},
        json={
            "po_id": "PO-2026-882",
            "extra_delay_days": 2,
            "wechat_message": "广东丰林木业李厂长：板材车队晚点2天到货。",
            "sender": "广东丰林木业·李厂长",
        },
    )
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["purchase_order"]["effective_eta"] == "2026-12-11"

    by_id = {o["order_id"]: o for o in payload["inspection"]["orders"]}
    b1208_bom = {b["material_code"]: b for b in by_id["B2026-1208"]["bom_details"]}
    assert b1208_bom["MAT-PB18"]["shortage_qty"] == 40.0
    assert b1208_bom["MAT-PB18"]["blocking_po_id"] == "PO-2026-882"
    assert by_id["B2026-1210"]["risk_status"] == "AT_RISK_DELAY"


def test_03_excel_real_read_write_and_upload(tmp_path: Path) -> None:
    client = _make_client(tmp_path)

    # 1. 行内修改 MAT-AL24 库存为 150 并验证物理 .xlsx 磁盘落盘
    put_resp = client.put(
        "/api/silos/excel/MAT-AL24",
        headers={"X-PMC-Role": "planner_assistant"},
        json={"on_hand_qty": 150},
    )
    assert put_resp.status_code == 200
    assert put_resp.json()["row"]["on_hand_qty"] == 150.0

    xlsx_path = tmp_path / "warehouse_inventory.xlsx"
    wb = load_workbook(xlsx_path, data_only=True)
    try:
        ws = wb.active
        assert ws.cell(row=5, column=1).value == "MAT-AL24"
        assert float(ws.cell(row=5, column=5).value) == 150.0
    finally:
        wb.close()

    by_id = {o["order_id"]: o for o in put_resp.json()["inspection"]["orders"]}
    b1208_bom = {b["material_code"]: b for b in by_id["B2026-1208"]["bom_details"]}
    assert b1208_bom["MAT-AL24"]["shortage_qty"] == 0.0
    assert by_id["B2026-1208"]["risk_status"] != "BLOCKED_SHORTAGE"

    # 2. 构造新 .xlsx 并测试上传覆盖 + 坏文件拦截
    new_wb = Workbook()
    new_ws = new_wb.active
    new_ws.append(["material_code", "material_name", "spec", "unit", "on_hand_qty", "safety_stock", "warehouse_zone"])
    new_ws.append(["MAT-PB18", "E0级18mm环保多层实木板·暖白", "1220x2440x18mm", "张", 500, 40, "A区"])
    new_ws.append(["MAT-EB22", "22mm同色PUR封边带", "22mmx100m/卷", "卷", 200, 30, "B区"])
    new_ws.append(["MAT-HG110", "304阻尼缓冲铰链110°", "快装", "只", 1500, 200, "C区"])
    new_ws.append(["MAT-AL24", "极窄隐形铝合金拉手", "2.4m", "支", 180, 30, "C区"])
    new_ws.append(["MAT-GL05", "5mm茶色钢化铝框玻璃门", "定制", "扇", 100, 15, "D区"])
    new_ws.append(["MAT-SL45", "三节静音隐藏托底滑轨450mm", "35kg", "副", 220, 40, "C区"])
    new_ws.append(["MAT-LED12", "12V感应嵌入式灯带套装", "3000K", "套", 60, 10, "C区"])
    buf = io.BytesIO()
    new_wb.save(buf)
    new_wb.close()

    up_ok = client.post(
        "/api/silos/excel/upload",
        headers={"X-PMC-Role": "planner_assistant"},
        files={"file": ("upload.xlsx", buf.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert up_ok.status_code == 200
    assert up_ok.json()["inspection"]["blocked_count"] == 0
    assert up_ok.json()["inspection"]["ready_count"] == 5

    # 上传损坏字节返回 400 且原文件未遭破坏
    up_bad = client.post(
        "/api/silos/excel/upload",
        headers={"X-PMC-Role": "planner_assistant"},
        files={"file": ("broken.xlsx", b"NOT_AN_XLSX_ARCHIVE", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert up_bad.status_code == 400
    dl = client.get("/api/silos/excel/download")
    assert dl.status_code == 200
    assert dl.content[:2] == b"PK"


def test_04_conversational_rush_order_assessment(tmp_path: Path) -> None:
    client = _make_client(tmp_path)
    chat_resp = client.post(
        "/api/agent/chat",
        headers={"X-PMC-Role": "planner_assistant"},
        json={"message": "广州客户紧急插单30套衣柜，2026-12-09交货能不能排？"},
    )
    assert chat_resp.status_code == 200
    data = chat_resp.json()
    assert data["intent"] == "rush_order_assessment"
    assert len(data["tool_traces"]) >= 4

    a = data["assessment"]
    assert a["feasible"] is False
    assert a["capacity_overload_hours"] == 10.0
    pb18 = next(s for s in a["material_shortages"] if s["material_code"] == "MAT-PB18")
    assert pb18["shortage_qty"] == 70.0

    card = data["approval_card"]
    assert card is not None
    assert card["status"] == "WAITING_APPROVAL"
    assert card["action_type"] == "RUSH_ORDER_SCHEDULE"

    # 未审批前 ERP 工单表绝不擅自新增记录
    ins = client.get("/api/inspection").json()
    assert ins["total_orders"] == 5


def test_05_rbac_blocks_assistant_from_approving(tmp_path: Path) -> None:
    client = _make_client(tmp_path)
    card_resp = client.post(
        "/api/approvals/urge/B2026-1208",
        headers={"X-PMC-Role": "planner_assistant"},
    )
    assert card_resp.status_code == 200
    card_id = card_resp.json()["card"]["card_id"]

    deny_resp = client.post(
        f"/api/approvals/{card_id}/decision",
        headers={"X-PMC-Role": "planner_assistant"},
        json={"decision": "approve", "comment": "越权测试"},
    )
    assert deny_resp.status_code == 403

    cards = client.get("/api/approvals").json()["cards"]
    target = next(c for c in cards if c["card_id"] == card_id)
    assert target["status"] == "WAITING_APPROVAL"

    logs = client.get("/api/audit-logs").json()["logs"]
    assert any(l["action"] == "CARD_APPROVE" and l["outcome"] == "DENIED" and l["target_id"] == card_id for l in logs)


def test_06_manager_approval_idempotency_and_reverification(tmp_path: Path) -> None:
    client = _make_client(tmp_path)

    # A. 催料卡片审批
    urge_card = client.post(
        "/api/approvals/urge/B2026-1208",
        headers={"X-PMC-Role": "planner_assistant"},
    ).json()["card"]

    app_resp = client.post(
        f"/api/approvals/{urge_card['card_id']}/decision",
        headers={"X-PMC-Role": "pmc_manager"},
        json={"decision": "approve", "comment": "立即通知坚美铝材加急发货", "idempotency_key": "idem-urge-1"},
    )
    assert app_resp.status_code == 200
    decided = app_resp.json()["card"]
    assert decided["status"] == "EXECUTED"
    assert decided["verification_passed"] is True

    # 同 idempotency_key 重放不重复写入
    replay = client.post(
        f"/api/approvals/{urge_card['card_id']}/decision",
        headers={"X-PMC-Role": "pmc_manager"},
        json={"decision": "approve", "comment": "重放", "idempotency_key": "idem-urge-1"},
    )
    assert replay.status_code == 200
    ins_after = client.get("/api/inspection").json()
    assert len(ins_after["outbound_notices"]) == 1

    # 不同 key 重打终态卡片返回 409
    conflict = client.post(
        f"/api/approvals/{urge_card['card_id']}/decision",
        headers={"X-PMC-Role": "pmc_manager"},
        json={"decision": "approve", "comment": "不同key", "idempotency_key": "idem-urge-2"},
    )
    assert conflict.status_code == 409

    # B. 插单卡片审批后真实写入 ERP 工单表
    rush_chat = client.post(
        "/api/agent/chat",
        headers={"X-PMC-Role": "planner_assistant"},
        json={"message": "广州客户紧急插单30套衣柜，2026-12-09交货能不能排？"},
    ).json()
    rush_card_id = rush_chat["approval_card"]["card_id"]
    rush_ok = client.post(
        f"/api/approvals/{rush_card_id}/decision",
        headers={"X-PMC-Role": "pmc_manager"},
        json={"decision": "approve", "comment": "按建议交期排入", "idempotency_key": "idem-rush-1"},
    )
    assert rush_ok.status_code == 200
    assert rush_ok.json()["card"]["verification_passed"] is True

    ins_final = client.get("/api/inspection").json()
    assert ins_final["total_orders"] == 6
    assert any(o["order_id"].startswith("B2026-RUSH-") for o in ins_final["orders"])


def test_07_llm_unreachable_automatic_fallback(tmp_path: Path) -> None:
    client = _make_client(tmp_path)

    # 切为不可达的 Ollama 端口（短超时）
    cfg_resp = client.post(
        "/api/ops/llm",
        headers={"X-PMC-Role": "pmc_manager"},
        json={
            "llm_provider": "ollama",
            "ollama_url": "http://127.0.0.1:19999",
            "ollama_model": "qwen2.5:7b",
            "llm_timeout_sec": 0.6,
        },
    )
    assert cfg_resp.status_code == 200
    assert cfg_resp.json()["health"]["reachable"] is False

    chat_resp = client.post(
        "/api/agent/chat",
        headers={"X-PMC-Role": "planner_assistant"},
        json={"message": "广州客户紧急插单30套衣柜，2026-12-09交货能不能排？"},
    )
    assert chat_resp.status_code == 200
    body = chat_resp.json()
    assert body["llm_meta"]["configured_provider"] == "ollama"
    assert body["llm_meta"]["actual_provider"] == "deterministic"
    assert body["llm_meta"]["fallback_triggered"] is True

    pb18 = next(s for s in body["assessment"]["material_shortages"] if s["material_code"] == "MAT-PB18")
    assert pb18["shortage_qty"] == 70.0
    assert body["assessment"]["capacity_overload_hours"] == 10.0


def test_08_sandbox_reset_and_static_assets(tmp_path: Path) -> None:
    client = _make_client(tmp_path)

    # 先注入变更与修改库存
    client.post(
        "/api/events/supplier-delay",
        headers={"X-PMC-Role": "planner_assistant"},
        json={"po_id": "PO-2026-882", "extra_delay_days": 3, "wechat_message": "延期", "sender": "厂长"},
    )
    client.put(
        "/api/silos/excel/MAT-AL24",
        headers={"X-PMC-Role": "planner_assistant"},
        json={"on_hand_qty": 999},
    )

    reset_resp = client.post("/api/sandbox/reset", headers={"X-PMC-Role": "planner_assistant"})
    assert reset_resp.status_code == 200
    ins = reset_resp.json()["inspection"]
    assert ins["total_orders"] == 5
    by_id = {o["order_id"]: o for o in ins["orders"]}
    assert by_id["B2026-1208"]["risk_status"] == "BLOCKED_SHORTAGE"
    assert by_id["B2026-1210"]["risk_status"] == "READY"

    assert client.get("/").status_code == 200
    assert client.get("/static/styles.css").status_code == 200
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/api/health").status_code == 200


def test_09_deployment_assets_integrity() -> None:
    deploy_root = PACKAGE_DIR.parent if (PACKAGE_DIR.parent / "Dockerfile").is_file() else PACKAGE_DIR
    for fname in ("Dockerfile", "docker-compose.yml", ".env.example", "requirements.txt", "README.md"):
        fpath = deploy_root / fname
        assert fpath.is_file(), f"缺少部署资产文件: {fpath}"

    dockerfile_txt = (deploy_root / "Dockerfile").read_text(encoding="utf-8")
    assert "8088" in dockerfile_txt
    assert "HEALTHCHECK" in dockerfile_txt
    assert "/api/health" in dockerfile_txt

    compose_txt = (deploy_root / "docker-compose.yml").read_text(encoding="utf-8")
    assert "8088" in compose_txt
    assert "ollama" in compose_txt


def test_10_erp_orders_crud_and_rbac(tmp_path: Path) -> None:
    client = _make_client(tmp_path)

    # 1. 只读访客创建工单被 403 拦截
    deny = client.post(
        "/api/erp/orders",
        headers={"X-PMC-Role": "viewer"},
        json={
            "order_id": "B2026-1299",
            "customer_name": "测试客户",
            "product_name": "全屋极简衣柜套餐",
            "quantity": 10,
            "due_date": "2026-12-13",
        },
    )
    assert deny.status_code == 403

    # 2. 新建工单
    create_resp = client.post(
        "/api/erp/orders",
        headers={"X-PMC-Role": "planner_assistant"},
        json={
            "order_id": "B2026-1299",
            "customer_name": "佛山顺德样板间",
            "product_name": "全屋极简衣柜套餐",
            "quantity": 12,
            "due_date": "2026-12-13",
            "priority": 2,
        },
    )
    assert create_resp.status_code == 200
    assert create_resp.json()["order"]["order_id"] == "B2026-1299"
    assert create_resp.json()["inspection"]["total_orders"] == 6

    # 3. 更新工单
    upd_resp = client.put(
        "/api/erp/orders/B2026-1299",
        headers={"X-PMC-Role": "planner_assistant"},
        json={"quantity": 8, "due_date": "2026-12-15"},
    )
    assert upd_resp.status_code == 200
    assert upd_resp.json()["order"]["quantity"] == 8
    assert upd_resp.json()["order"]["due_date"] == "2026-12-15"

    # 4. 删除工单
    del_resp = client.delete(
        "/api/erp/orders/B2026-1299",
        headers={"X-PMC-Role": "planner_assistant"},
    )
    assert del_resp.status_code == 200
    assert del_resp.json()["inspection"]["total_orders"] == 5


def test_11_wechat_unstructured_parse_dry_run(tmp_path: Path) -> None:
    client = _make_client(tmp_path)

    # 无单号口语文本关联坚美铝材并验证不写盘（dry-run）
    p1 = client.post(
        "/api/wechat/parse",
        headers={"X-PMC-Role": "planner_assistant"},
        json={"raw_text": "各位老师抱歉，坚美铝材阳极氧化槽检修，极窄铝合金拉手那批货要推迟两天发出。"},
    )
    assert p1.status_code == 200
    d1 = p1.json()
    assert d1["parsed"]["po_id"] == "PO-2026-885"
    assert d1["parsed"]["extra_delay_days"] == 2

    # 确认磁盘采购流文件未被提前修改
    ins = client.get("/api/inspection").json()
    po885 = next(p for p in ins["purchase_orders"] if p["po_id"] == "PO-2026-885")
    assert po885["delay_days"] == 1

    # 丰林板材晚到2天预演影响 B2026-1210 -> AT_RISK_DELAY
    p2 = client.post(
        "/api/wechat/parse",
        headers={"X-PMC-Role": "planner_assistant"},
        json={"raw_text": "广东丰林木业李厂长：高速封路，18mm多层实木板预计晚到2天。"},
    )
    assert p2.status_code == 200
    d2 = p2.json()
    assert d2["parsed"]["po_id"] == "PO-2026-882"
    assert any(c["order_id"] == "B2026-1210" and c["after_status"] == "AT_RISK_DELAY" for c in d2["predicted_changes"])


def test_12_agent_tools_registry_and_sse_multi_step_stream(tmp_path: Path) -> None:
    import json

    client = _make_client(tmp_path)
    tools_resp = client.get("/api/agent/tools")
    assert tools_resp.status_code == 200
    tools_data = tools_resp.json()
    assert len(tools_data["tools"]) == 9
    assert len(tools_data["presets"]) >= 5

    stream_resp = client.post(
        "/api/agent/stream",
        headers={"X-PMC-Role": "planner_assistant"},
        json={"message": "广州客户紧急插单30套衣柜，2026-12-09交货能不能排？", "history": []},
    )
    assert stream_resp.status_code == 200
    assert "text/event-stream" in stream_resp.headers["content-type"]

    events = []
    for line in stream_resp.text.splitlines():
        if line.startswith("data: "):
            events.append(json.loads(line[6:]))

    event_types = [e["type"] for e in events]
    assert "node_state" in event_types
    assert "tool_call" in event_types
    assert "tool_result" in event_types
    assert "assessment" in event_types
    assert "approval_card" in event_types
    assert "reply" in event_types
    assert "done" in event_types

    tool_names = [e["name"] for e in events if e["type"] == "tool_call"]
    assert "query_warehouse_excel" in tool_names
    assert "compare_production_lines" in tool_names
    assert "simulate_rush_order" in tool_names
    assert "propose_rush_schedule_approval" in tool_names


def test_13_live_openai_tool_calling_loop_and_fallback(tmp_path: Path) -> None:
    import json
    from types import SimpleNamespace
    from unittest.mock import patch

    client = _make_client(tmp_path)

    # A. 真实多轮 tool_calls 循环验证（第1轮调 get_order_detail，第2轮基于真实数据作答）
    call_counter = {"n": 0}

    class _FakeCompletions:
        def create(self, **kwargs):
            call_counter["n"] += 1
            if call_counter["n"] == 1:
                tc = SimpleNamespace(
                    id="call_live_1",
                    function=SimpleNamespace(name="get_order_detail", arguments=json.dumps({"order_id": "B2026-1208"})),
                )
                return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="", tool_calls=[tc]))])
            # 第2轮确认真实工具返回值已注入 messages
            assert any(m.get("role") == "tool" and "MAT-AL24" in m.get("content", "") for m in kwargs["messages"])
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content="已通过工具核实 B2026-1208 缺少 MAT-AL24 45支。", tool_calls=[]))]
            )

    fake_client = SimpleNamespace(chat=SimpleNamespace(completions=_FakeCompletions()))
    with patch("pmc_agent_demo.agent_runtime._build_openai_client", return_value=(fake_client, "deepseek-chat")):
        r = client.post(
            "/api/agent/stream",
            headers={"X-PMC-Role": "planner_assistant"},
            json={"message": "帮我查 B2026-1208", "history": []},
        )
    assert r.status_code == 200
    evts = [json.loads(ln[6:]) for ln in r.text.splitlines() if ln.startswith("data: ")]
    reply_evt = next(e for e in evts if e["type"] == "reply")
    assert reply_evt["llm_meta"]["mode"] == "live_llm"
    assert "MAT-AL24" in reply_evt["text"]

    # B. 不可达 Ollama 在 SSE 流中自动降级为多步确定性工具链
    client.post(
        "/api/ops/llm",
        headers={"X-PMC-Role": "pmc_manager"},
        json={"llm_provider": "ollama", "ollama_url": "http://127.0.0.1:19999", "ollama_model": "qwen2.5:7b", "llm_timeout_sec": 0.6},
    )
    r_fb = client.post(
        "/api/agent/stream",
        headers={"X-PMC-Role": "planner_assistant"},
        json={"message": "对比产线未来3天产能", "history": []},
    )
    assert r_fb.status_code == 200
    fb_evts = [json.loads(ln[6:]) for ln in r_fb.text.splitlines() if ln.startswith("data: ")]
    fb_reply = next(e for e in fb_evts if e["type"] == "reply")
    assert fb_reply["llm_meta"]["fallback_triggered"] is True
    assert any(e["type"] == "tool_call" and e["name"] == "compare_production_lines" for e in fb_evts)


def test_14_vite_dist_static_serving(tmp_path: Path) -> None:
    import re

    client = _make_client(tmp_path)
    root_resp = client.get("/")
    assert root_resp.status_code == 200
    html = root_resp.text
    assert '<div id="root"></div>' in html

    asset_matches = re.findall(r'(?:src|href)="(\.?/assets/[^"]+)"', html)
    assert asset_matches, "Vite 打包产物 index.html 缺少 ./assets 资源引用"
    for asset_url in asset_matches:
        res = client.get(asset_url.lstrip("."))
        assert res.status_code == 200


def test_15_sandbox_isolation_and_reset(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("PMC_SANDBOX_ISOLATION", "true")
    monkeypatch.setenv("PMC_SANDBOX_MAX_ACTIVE", "10")
    app = create_app(data_dir=tmp_path)

    client_a = TestClient(app)
    client_b = TestClient(app)

    # A 初始化沙箱并修改库存 + 新建工单
    r_a0 = client_a.get("/api/health")
    assert r_a0.status_code == 200
    sid_a = r_a0.json()["sandbox_id"]

    client_a.put(
        "/api/silos/excel/MAT-AL24",
        headers={"X-PMC-Role": "planner_assistant"},
        json={"on_hand_qty": 777},
    )
    client_a.post(
        "/api/erp/orders",
        headers={"X-PMC-Role": "planner_assistant"},
        json={
            "order_id": "B2026-9901",
            "customer_name": "隔离客户A",
            "product_name": "全屋极简衣柜套餐",
            "quantity": 5,
            "due_date": "2026-12-12",
        },
    )

    # B 拥有独立沙箱，完全看不到 A 的修改
    r_b0 = client_b.get("/api/health")
    sid_b = r_b0.json()["sandbox_id"]
    assert sid_a != sid_b

    b_ins = client_b.get("/api/inspection").json()
    assert b_ins["total_orders"] == 5
    b_xl = {r["material_code"]: r["on_hand_qty"] for r in client_b.get("/api/silos/excel").json()["rows"]}
    assert b_xl["MAT-AL24"] == 75.0

    # A 确实存在变更，且重置后恢复初始 5 批 / 75 支
    assert client_a.get("/api/inspection").json()["total_orders"] == 6
    reset_resp = client_a.post("/api/sandbox/reset", headers={"X-PMC-Role": "planner_assistant"})
    assert reset_resp.status_code == 200
    assert reset_resp.json()["inspection"]["total_orders"] == 5
    a_xl = {r["material_code"]: r["on_hand_qty"] for r in client_a.get("/api/silos/excel").json()["rows"]}
    assert a_xl["MAT-AL24"] == 75.0


def test_16_public_mode_locks_llm_ops(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("PMC_PUBLIC_MODE", "true")
    monkeypatch.setenv("PMC_ADMIN_TOKEN", "sec-admin-123")
    monkeypatch.setenv("LLM_PROVIDER", "openai_compat")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://opencode.ai/inference/go/openai/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "oc_secret_should_never_leak_999")
    monkeypatch.setenv("OPENAI_MODEL", "deepseek-v4.1-flash")

    client = TestClient(create_app(data_dir=tmp_path))

    # GET /api/ops/llm 脱敏返回，绝不泄漏明文 Key 或真实内部配置
    g = client.get("/api/ops/llm")
    assert g.status_code == 200
    assert "oc_secret_should_never_leak_999" not in g.text
    assert g.json()["public_mode"] is True
    assert g.json()["openai_key_configured"] is True

    # 仅带 X-PMC-Role: pmc_manager 没有 Bearer Token -> 401
    r_no_tok = client.post(
        "/api/ops/llm",
        headers={"X-PMC-Role": "pmc_manager"},
        json={"llm_provider": "deterministic"},
    )
    assert r_no_tok.status_code == 401

    # 错误 Bearer Token -> 403
    r_bad_tok = client.post(
        "/api/ops/llm",
        headers={"X-PMC-Role": "pmc_manager", "Authorization": "Bearer wrong-token"},
        json={"llm_provider": "deterministic"},
    )
    assert r_bad_tok.status_code == 403

    # 正确 Bearer + pmc_manager -> 200
    r_ok = client.post(
        "/api/ops/llm",
        headers={"X-PMC-Role": "pmc_manager", "Authorization": "Bearer sec-admin-123"},
        json={"llm_provider": "deterministic"},
    )
    assert r_ok.status_code == 200
    assert r_ok.json()["llm_provider"] == "deterministic"


def test_17_quota_guard_caps_and_graceful_fallback(tmp_path: Path, monkeypatch) -> None:
    import json
    from types import SimpleNamespace
    from unittest.mock import patch

    monkeypatch.setenv("PMC_PUBLIC_MODE", "true")
    monkeypatch.setenv("LLM_PROVIDER", "openai_compat")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://opencode.ai/inference/go/openai/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "oc_test_dummy")
    monkeypatch.setenv("OPENAI_MODEL", "deepseek-v4.1-flash")
    monkeypatch.setenv("PMC_QUOTA_GLOBAL_DAILY_CALLS", "2")
    monkeypatch.setenv("PMC_QUOTA_IP_DAILY_CALLS", "1")
    monkeypatch.setenv("PMC_QUOTA_IP_PER_MINUTE", "3")

    client = TestClient(create_app(data_dir=tmp_path))

    class _FakeCompletions:
        def create(self, **_kwargs):
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content="实时大模型回复：已完成核查。", tool_calls=[]))],
                usage=SimpleNamespace(total_tokens=320, opencode={"list_cost": 0.0002}),
            )

    fake_client = SimpleNamespace(chat=SimpleNamespace(completions=_FakeCompletions()))

    with patch("pmc_agent_demo.agent_runtime._build_openai_client", return_value=(fake_client, "deepseek-v4.1-flash")):
        # 第 1 次 SSE 流正常走 live_llm 并记入 tokens=320
        r1 = client.post(
            "/api/agent/stream",
            headers={"X-PMC-Role": "planner_assistant"},
            json={"message": "早班巡检一下", "history": []},
        )
        assert r1.status_code == 200
        evts1 = [json.loads(ln[6:]) for ln in r1.text.splitlines() if ln.startswith("data: ")]
        rep1 = next(e for e in evts1 if e["type"] == "reply")
        assert rep1["llm_meta"]["mode"] == "live_llm"
        assert rep1["llm_meta"]["tokens_used"] == 320

        q1 = client.get("/api/quota/status").json()
        assert q1["global_calls_used"] == 1
        assert q1["global_tokens_used"] == 320
        assert q1["visitor_calls_remaining"] == 0
        assert q1["degraded_mode"] is True

        # 第 2 次同一 IP 超限：HTTP 仍 200，且无感降级到离线确定性引擎（blocked_calls 递增）
        r2 = client.post(
            "/api/agent/stream",
            headers={"X-PMC-Role": "planner_assistant"},
            json={"message": "帮我查 B2026-1208", "history": []},
        )
        assert r2.status_code == 200
        evts2 = [json.loads(ln[6:]) for ln in r2.text.splitlines() if ln.startswith("data: ")]
        rep2 = next(e for e in evts2 if e["type"] == "reply")
        assert rep2["llm_meta"]["actual_provider"] == "deterministic"
        assert rep2["llm_meta"]["fallback_triggered"] is True
        assert any(e["type"] == "tool_call" and e["name"] == "get_order_detail" for e in evts2)

    # /api/agent/chat 同步受限额保护，不越权绕过
    r3 = client.post(
        "/api/agent/chat",
        headers={"X-PMC-Role": "planner_assistant"},
        json={"message": "做早班巡检"},
    )
    assert r3.status_code == 200
    b3 = r3.json()
    assert b3["llm_meta"]["actual_provider"] == "deterministic"
    assert b3["llm_meta"]["fallback_triggered"] is True


def test_18_request_count_only_and_no_invite_endpoint(tmp_path: Path, monkeypatch) -> None:
    import json
    from types import SimpleNamespace
    from unittest.mock import patch

    monkeypatch.setenv("PMC_PUBLIC_MODE", "true")
    monkeypatch.setenv("LLM_PROVIDER", "openai_compat")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://opencode.ai/inference/go/openai/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "oc_test_dummy")
    monkeypatch.setenv("OPENAI_MODEL", "deepseek-v4.1-flash")
    monkeypatch.setenv("PMC_QUOTA_GLOBAL_DAILY_CALLS", "20")
    monkeypatch.setenv("PMC_QUOTA_IP_DAILY_CALLS", "10")
    monkeypatch.setenv("PMC_QUOTA_IP_PER_MINUTE", "2")
    monkeypatch.delenv("PMC_QUOTA_GLOBAL_DAILY_TOKENS", raising=False)

    client = TestClient(create_app(data_dir=tmp_path))

    # 1. 彻底移除邀请码兑换接口，应返回 404；首页返回 no-cache 头
    assert client.post("/api/quota/redeem", json={"code": "ANY"}).status_code == 404
    idx_resp = client.get("/")
    assert idx_resp.status_code == 200
    assert "no-cache" in idx_resp.headers.get("cache-control", "")

    st0 = client.get("/api/quota/status").json()
    assert "invite_active" not in st0
    assert st0["global_tokens_limit"] == 0
    assert st0["visitor_calls_limit"] == 10
    assert st0["ip_per_minute_limit"] == 2

    # 2. 按请求次数扣减；每分钟滑窗超限无感降级且不扣减日次数
    class _FakeCompletions:
        def create(self, **_kwargs):
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content="已核查，无异常。", tool_calls=[]))],
                usage=SimpleNamespace(total_tokens=9000),
            )

    fake_client = SimpleNamespace(chat=SimpleNamespace(completions=_FakeCompletions()))
    with patch("pmc_agent_demo.agent_runtime._build_openai_client", return_value=(fake_client, "deepseek-v4.1-flash")):
        for _ in range(2):
            r = client.post(
                "/api/agent/stream",
                headers={"X-PMC-Role": "planner_assistant"},
                json={"message": "早班巡检一下", "history": []},
            )
            assert r.status_code == 200
            rep = next(json.loads(ln[6:]) for ln in r.text.splitlines() if ln.startswith("data: ") and json.loads(ln[6:]).get("type") == "reply")
            assert rep["llm_meta"]["mode"] == "live_llm"

        # 第 3 次在同一分钟内触发滑窗限流 -> 自动切换离线确定性引擎，且不扣减真实请求次数
        r_rl = client.post(
            "/api/agent/stream",
            headers={"X-PMC-Role": "planner_assistant"},
            json={"message": "早班巡检一下", "history": []},
        )
        assert r_rl.status_code == 200
        rep_rl = next(json.loads(ln[6:]) for ln in r_rl.text.splitlines() if ln.startswith("data: ") and json.loads(ln[6:]).get("type") == "reply")
        assert rep_rl["llm_meta"]["actual_provider"] == "deterministic"
        assert rep_rl["llm_meta"]["fallback_triggered"] is True

    st1 = client.get("/api/quota/status").json()
    assert st1["visitor_calls_used"] == 2
    assert st1["visitor_calls_remaining"] == 8
    assert st1["global_tokens_used"] == 18000
    assert st1["degraded_mode"] is False


def test_19_opencode_go_headers_and_output_cap(tmp_path: Path, monkeypatch) -> None:
    from types import SimpleNamespace
    from unittest.mock import patch

    from pmc_agent_demo.agent_runtime import stream_agent_events
    from pmc_agent_demo.llm_router import build_openai_extra_headers

    hdrs = build_openai_extra_headers("https://opencode.ai/inference/go/openai/v1", "sid1")
    assert hdrs.get("x-opencode-session") == "ses_pmc_sid1"
    assert str(hdrs.get("x-opencode-request", "")).startswith("req_pmc_")
    assert build_openai_extra_headers("https://api.deepseek.com/v1", "sid1") == {}

    monkeypatch.setenv("LLM_PROVIDER", "openai_compat")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://opencode.ai/inference/go/openai/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "oc_test_dummy")
    monkeypatch.setenv("OPENAI_MODEL", "deepseek-v4.1-flash")
    monkeypatch.setenv("PMC_LLM_MAX_OUTPUT_TOKENS", "555")
    monkeypatch.setenv("PMC_LLM_MAX_STEPS", "2")

    app = create_app(data_dir=tmp_path)
    _, _, svc, _ = app.state.sandbox_mgr.resolve(None)
    captured_kwargs = {}

    class _FakeCompletions:
        def create(self, **kwargs):
            captured_kwargs.update(kwargs)
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content="OK", tool_calls=[]))],
                usage=SimpleNamespace(total_tokens=42),
            )

    fake_client = SimpleNamespace(chat=SimpleNamespace(completions=_FakeCompletions()))
    with patch("pmc_agent_demo.agent_runtime._build_openai_client", return_value=(fake_client, "deepseek-v4.1-flash")):
        list(stream_agent_events(svc, "测试", [], app.state.sandbox_mgr._default_service and app.state.settings and __import__("pmc_agent_demo.models", fromlist=["UserRole"]).UserRole.planner_assistant, max_steps=10, session_id="sid1"))

    assert captured_kwargs["max_tokens"] <= 555
    assert captured_kwargs["extra_headers"]["x-opencode-session"] == "ses_pmc_sid1"


def test_20_dist_uses_relative_assets() -> None:
    index_file = PACKAGE_DIR / "static" / "dist" / "index.html"
    assert index_file.is_file(), "缺少构建产物 static/dist/index.html"
    html = index_file.read_text(encoding="utf-8")
    assert "./assets/" in html
    assert 'src="/assets/' not in html
    assert 'href="/assets/' not in html


def test_21_natural_human_tone_no_robot_jargon(tmp_path: Path) -> None:
    import json
    import re
    from pmc_agent_demo.agent_runtime import _humanize_reply_text

    client = _make_client(tmp_path)
    prompts = [
        "做一次早班全厂巡检，列出所有阻断和临期风险批次并准备催料审批单。",
        "逐行溯源批次 B2026-1208 缺什么料、对应 Excel 第几行？",
        "查一下仓库 Excel 台账里哪些物料库存偏低，再对比 LINE-A 和 LINE-B 未来3天产能。",
        "帮我解析这段微信通知并评估影响：丰林木业李厂长说18mm多层板高速封路预计晚到2天。",
        "广州客户紧急插单30套衣柜，2026-12-09交货能不能排？请试算并提交审批。",
        "对比 LINE-A 和 LINE-B 未来 3 天产能负荷。",
    ]
    robot_pat = re.compile(
        r"(BLOCKED_SHORTAGE|AT_RISK_DELAY|\bREADY\b|\bHITL\b|\bATP\b|OrderRiskStatus|【多步|【早班|【批次|【物理|【产线|【微信|\d+\.0(?=\D|$))",
        re.M,
    )
    heading_pat = re.compile(r"(?m)^\s*(?:#{1,3}\s+|-{3,}\s*$)")

    for p in prompts:
        r = client.post(
            "/api/agent/stream",
            headers={"X-PMC-Role": "planner_assistant"},
            json={"message": p, "history": []},
        )
        assert r.status_code == 200
        evts = [json.loads(ln[6:]) for ln in r.text.splitlines() if ln.startswith("data: ")]
        rep = next(e for e in evts if e["type"] == "reply")["text"]
        assert not robot_pat.search(rep), f"检测到机械码味输出: {rep}"
        assert not heading_pat.search(rep), f"检测到 Markdown 标题或分割线: {rep}"

    cleaned = _humanize_reply_text("### 情况汇报\n---\n- B2026-1208 状态 BLOCKED_SHORTAGE，缺口 45.0 支（HITL 门禁）。")
    assert not robot_pat.search(cleaned)
    assert not heading_pat.search(cleaned)
    assert "45 支" in cleaned


def test_22_sse_headers_status_and_reply_delta_stream(tmp_path: Path, monkeypatch) -> None:
    import json
    from types import SimpleNamespace
    from unittest.mock import patch

    # A. 离线模式也推送 status -> 多个 reply_delta -> reply -> done 及防缓冲响应头
    det_client = _make_client(tmp_path / "det")
    r_det = det_client.post(
        "/api/agent/stream",
        headers={"X-PMC-Role": "planner_assistant"},
        json={"message": "对比 LINE-A 和 LINE-B 未来3天产能", "history": []},
    )
    assert r_det.status_code == 200
    cc = r_det.headers.get("cache-control", "")
    assert "no-cache" in cc and "no-transform" in cc
    assert r_det.headers.get("x-accel-buffering") == "no"
    det_evts = [json.loads(ln[6:]) for ln in r_det.text.splitlines() if ln.startswith("data: ")]
    det_types = [e["type"] for e in det_evts]
    assert "status" in det_types
    assert det_types.count("reply_delta") >= 2
    assert det_types.index("status") < det_types.index("reply_delta") < det_types.index("reply") < det_types.index("done")
    det_rep = next(e for e in det_evts if e["type"] == "reply")
    assert "".join(e["delta"] for e in det_evts if e["type"] == "reply_delta") == det_rep["text"]

    # B. 真流式 OpenAI chunk 迭代器 + 并发槽连续两次不泄漏
    monkeypatch.setenv("LLM_PROVIDER", "openai_compat")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://opencode.ai/inference/go/openai/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "oc_test_dummy")
    monkeypatch.setenv("OPENAI_MODEL", "deepseek-v4.1-flash")
    monkeypatch.setenv("PMC_QUOTA_IP_DAILY_CALLS", "5")
    monkeypatch.setenv("PMC_QUOTA_IP_PER_MINUTE", "5")
    client = TestClient(create_app(data_dir=tmp_path / "live"))

    class _FakeStreamCompletions:
        def create(self, **kwargs):
            assert kwargs.get("stream") is True
            return iter([
                SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="早班巡检完成：", tool_calls=None))], usage=None),
                SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="开料A线缺45支拉手，", tool_calls=None))], usage=None),
                SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="催料单已备好。", tool_calls=None))], usage=None),
                SimpleNamespace(choices=[], usage=SimpleNamespace(total_tokens=180, opencode={"list_cost": 0.0001})),
            ])

    fake_client = SimpleNamespace(chat=SimpleNamespace(completions=_FakeStreamCompletions()))
    with patch("pmc_agent_demo.agent_runtime._build_openai_client", return_value=(fake_client, "deepseek-v4.1-flash")):
        r1 = client.post("/api/agent/stream", headers={"X-PMC-Role": "planner_assistant"}, json={"message": "早班巡检一下", "history": []})
        r2 = client.post("/api/agent/stream", headers={"X-PMC-Role": "planner_assistant"}, json={"message": "再看看B线情况", "history": []})

    assert r1.status_code == 200 and r2.status_code == 200
    evts1 = [json.loads(ln[6:]) for ln in r1.text.splitlines() if ln.startswith("data: ")]
    types1 = [e["type"] for e in evts1]
    assert "status" in types1
    assert types1.count("reply_delta") == 3
    assert types1.index("status") < types1.index("reply_delta") < types1.index("reply") < types1.index("done")
    rep1 = next(e for e in evts1 if e["type"] == "reply")
    assert rep1["llm_meta"]["mode"] == "live_llm"
    assert rep1["llm_meta"]["tokens_used"] == 180
    assert rep1["text"] == "早班巡检完成：开料A线缺45支拉手，催料单已备好。"

    evts2 = [json.loads(ln[6:]) for ln in r2.text.splitlines() if ln.startswith("data: ")]
    rep2 = next(e for e in evts2 if e["type"] == "reply")
    assert rep2["llm_meta"]["mode"] == "live_llm"  # 第1次正常结束已正确释放并发槽
    st = client.get("/api/quota/status").json()
    assert st["visitor_calls_used"] == 2


def test_23_fallback_no_duplicate_approval_card_and_health_cache(tmp_path: Path, monkeypatch) -> None:
    import json
    from types import SimpleNamespace
    from unittest.mock import patch

    import httpx

    from pmc_agent_demo.config import Settings
    from pmc_agent_demo.llm_router import invalidate_llm_health_cache, probe_llm_health

    # A. 预取生成审批卡后抛异常降级，绝不生成重复审批卡
    monkeypatch.setenv("LLM_PROVIDER", "openai_compat")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://opencode.ai/inference/go/openai/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "oc_test_dummy")
    monkeypatch.setenv("OPENAI_MODEL", "deepseek-v4.1-flash")
    client = TestClient(create_app(data_dir=tmp_path / "dedupe"))

    class _BoomCompletions:
        def create(self, **_kwargs):
            raise TimeoutError("simulated upstream timeout")

    fake_client = SimpleNamespace(chat=SimpleNamespace(completions=_BoomCompletions()))
    with patch("pmc_agent_demo.agent_runtime._build_openai_client", return_value=(fake_client, "deepseek-v4.1-flash")):
        r = client.post(
            "/api/agent/stream",
            headers={"X-PMC-Role": "planner_assistant"},
            json={"message": "做一次早班全厂巡检，列出所有阻断和临期风险批次并准备催料审批单。", "history": []},
        )
    assert r.status_code == 200
    evts = [json.loads(ln[6:]) for ln in r.text.splitlines() if ln.startswith("data: ")]
    card_evts = [e for e in evts if e["type"] == "approval_card"]
    assert len(card_evts) == 1
    rep = next(e for e in evts if e["type"] == "reply")
    assert rep["llm_meta"]["fallback_triggered"] is True
    cards = client.get("/api/approvals").json()["cards"]
    assert len(cards) == 1

    # B. probe_llm_health 60s 缓存与强制失效
    invalidate_llm_health_cache()
    hits = {"n": 0}

    def _fake_get(self, url, **_kwargs):
        hits["n"] += 1
        return httpx.Response(200, request=httpx.Request("GET", url), json={"data": []})

    monkeypatch.setattr(httpx.Client, "get", _fake_get)
    s = Settings(
        data_dir=tmp_path / "cache",
        llm_provider="openai_compat",
        openai_base_url="https://opencode.ai/inference/go/openai/v1",
        openai_api_key="oc_dummy",
        openai_model="deepseek-v4.1-flash",
    )
    h1 = probe_llm_health(s)
    h2 = probe_llm_health(s)
    assert h1["reachable"] is True and h2["reachable"] is True
    assert hits["n"] == 1
    probe_llm_health(s, force=True)
    assert hits["n"] == 2
    invalidate_llm_health_cache()
    probe_llm_health(s)
    assert hits["n"] == 3


def test_24_opencode_reasoning_effort_and_400_strip_fallback(tmp_path: Path, monkeypatch) -> None:
    import json
    from types import SimpleNamespace
    from unittest.mock import patch

    from pmc_agent_demo.config import Settings
    from pmc_agent_demo.llm_router import build_openai_extra_body

    s = Settings(
        data_dir=tmp_path / "eb",
        llm_provider="openai_compat",
        openai_base_url="https://opencode.ai/inference/go/openai/v1",
        openai_api_key="oc_dummy",
        openai_model="deepseek-v4.1-flash",
        llm_reasoning_effort="none",
    )
    assert build_openai_extra_body(s.openai_base_url, s) == {"reasoning_effort": "none"}

    monkeypatch.setenv("LLM_PROVIDER", "openai_compat")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://opencode.ai/inference/go/openai/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "oc_dummy")
    monkeypatch.setenv("OPENAI_MODEL", "deepseek-v4.1-flash")
    client = TestClient(create_app(data_dir=tmp_path / "strip"))

    calls: list[dict] = []

    class _StrictCompletions:
        def create(self, **kwargs):
            calls.append(dict(kwargs))
            if "extra_body" in kwargs or "stream_options" in kwargs:
                err = RuntimeError("Error code: 400 - unknown parameter: reasoning_effort")
                err.status_code = 400
                raise err
            return iter([
                SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="剥离扩展参数后", tool_calls=None))], usage=None),
                SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="流式返回正常。", tool_calls=None))], usage=None),
            ])

    fake_client = SimpleNamespace(chat=SimpleNamespace(completions=_StrictCompletions()))
    with patch("pmc_agent_demo.agent_runtime._build_openai_client", return_value=(fake_client, "deepseek-v4.1-flash")):
        r = client.post("/api/agent/stream", headers={"X-PMC-Role": "planner_assistant"}, json={"message": "早班巡检一下", "history": []})

    assert r.status_code == 200
    assert len(calls) == 2
    assert "extra_body" in calls[0]
    assert "extra_body" not in calls[1] and "stream_options" not in calls[1]
    evts = [json.loads(ln[6:]) for ln in r.text.splitlines() if ln.startswith("data: ")]
    rep = next(e for e in evts if e["type"] == "reply")
    assert rep["llm_meta"]["mode"] == "live_llm"
    assert rep["llm_meta"]["fallback_triggered"] is False
    assert rep["text"] == "剥离扩展参数后流式返回正常。"


def test_25_direct_stream_omits_tools_and_mutation_keeps_tools(tmp_path: Path, monkeypatch) -> None:
    import json
    from types import SimpleNamespace
    from unittest.mock import patch

    monkeypatch.setenv("LLM_PROVIDER", "openai_compat")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://opencode.ai/inference/go/openai/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "oc_dummy")
    monkeypatch.setenv("OPENAI_MODEL", "deepseek-v4.1-flash")
    client = TestClient(create_app(data_dir=tmp_path / "direct"))

    captured: list[dict] = []

    class _InspectCompletions:
        def create(self, **kwargs):
            captured.append(dict(kwargs))
            return iter([
                SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="巡检完成，", tool_calls=None))], usage=None),
                SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="一切正常。", tool_calls=None))], usage=SimpleNamespace(total_tokens=90)),
            ])

    fake_client = SimpleNamespace(chat=SimpleNamespace(completions=_InspectCompletions()))
    with patch("pmc_agent_demo.agent_runtime._build_openai_client", return_value=(fake_client, "deepseek-v4.1-flash")):
        r_read = client.post(
            "/api/agent/stream",
            headers={"X-PMC-Role": "planner_assistant"},
            json={"message": "做一次早班全厂巡检，列出所有阻断批次", "history": []},
        )
        r_mut = client.post(
            "/api/agent/stream",
            headers={"X-PMC-Role": "planner_assistant"},
            json={"message": "帮我把 MAT-AL24 库存改成 200", "history": []},
        )

    assert r_read.status_code == 200 and r_mut.status_code == 200
    assert len(captured) == 2
    assert "tools" not in captured[0] and "tool_choice" not in captured[0]
    assert "tools" in captured[1] and captured[1].get("tool_choice") == "auto"
    read_evts = [json.loads(ln[6:]) for ln in r_read.text.splitlines() if ln.startswith("data: ")]
    assert sum(1 for e in read_evts if e["type"] == "reply_delta") == 2
    assert next(e for e in read_evts if e["type"] == "reply")["text"] == "巡检完成，一切正常。"


def test_26_deleted_order_prefetch_and_strip_system_tool_call_tags(tmp_path: Path, monkeypatch) -> None:
    import json
    from types import SimpleNamespace
    from unittest.mock import patch

    from pmc_agent_demo.agent_runtime import _humanize_reply_text

    # 1. 验证 _humanize_reply_text 彻底清理伪造的 <system>tool_call 标签
    dirty = '我查一下。\n<system>tool_call: query_work_orders({"keyword": "B2026-1299"})</system>\n目前共有 5 批。'
    cleaned = _humanize_reply_text(dirty)
    assert "<system" not in cleaned and "</system>" not in cleaned
    assert "tool_call" not in cleaned
    assert "目前共有 5 批" in cleaned

    # 2. 验证查询不存在批次 B2026-1299 时，system prompt 显式告知不存在且共 5 批，并剥离响应标签
    monkeypatch.setenv("LLM_PROVIDER", "openai_compat")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://opencode.ai/inference/go/openai/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "oc_dummy")
    monkeypatch.setenv("OPENAI_MODEL", "deepseek-v4.1-flash")
    client = TestClient(create_app(data_dir=tmp_path / "missing"))

    seen_kwargs: dict = {}

    class _FakeMissingCompletions:
        def create(self, **kwargs):
            seen_kwargs.update(kwargs)
            return iter([
                SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="系统里目前已经没有 B2026-1299 了，\n", tool_calls=None))], usage=None),
                SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="<sys", tool_calls=None))], usage=None),
                SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content='tem>tool_call: query_work_orders({"keyword":"B2026-1299"})</sys', tool_calls=None))], usage=None),
                SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="tem>\n当前在制一共有 5 批（缓冲<=1天的盯紧点）。", tool_calls=None))], usage=SimpleNamespace(total_tokens=77)),
            ])

    fake_client = SimpleNamespace(chat=SimpleNamespace(completions=_FakeMissingCompletions()))
    with patch("pmc_agent_demo.agent_runtime._build_openai_client", return_value=(fake_client, "deepseek-v4.1-flash")):
        r = client.post(
            "/api/agent/stream",
            headers={"X-PMC-Role": "planner_assistant"},
            json={"message": "现在系统里还有 B2026-1299 吗？目前一共有几批在制工单？", "history": []},
        )

    assert r.status_code == 200
    assert "tools" not in seen_kwargs
    sys_msg = seen_kwargs["messages"][0]["content"]
    assert "B2026-1299" in sys_msg and "不存在" in sys_msg and "5 批" in sys_msg
    evts = [json.loads(ln[6:]) for ln in r.text.splitlines() if ln.startswith("data: ")]
    delta_txt = "".join(e["delta"] for e in evts if e["type"] == "reply_delta")
    assert "<system" not in delta_txt and "</system>" not in delta_txt and "tool_call" not in delta_txt
    assert "缓冲<=1天" in delta_txt
    rep = next(e for e in evts if e["type"] == "reply")
    assert "<system" not in rep["text"] and "tool_call" not in rep["text"]
    assert "没有 B2026-1299" in rep["text"] and "5 批" in rep["text"] and "缓冲<=1天" in rep["text"]


def test_27_chat_order_draft_form_event_and_direct_create(tmp_path: Path, monkeypatch) -> None:
    import json
    from types import SimpleNamespace
    from unittest.mock import patch

    create_prompt = "帮我新建一张生产工单：南京河西客户，10套标准化玄关收纳柜，2026-12-13交货"

    # 1. 确定性路径下触发 order_draft_form 事件且不误发 approval_card
    monkeypatch.setenv("LLM_PROVIDER", "none")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    det_client = TestClient(create_app(data_dir=tmp_path / "det_form"))
    det_resp = det_client.post(
        "/api/agent/stream",
        headers={"X-PMC-Role": "planner_assistant"},
        json={"message": create_prompt, "history": []},
    )
    assert det_resp.status_code == 200
    det_evts = [json.loads(ln[6:]) for ln in det_resp.text.splitlines() if ln.startswith("data: ")]
    form_evts = [e for e in det_evts if e["type"] == "order_draft_form"]
    assert len(form_evts) == 1
    assert not any(e["type"] == "approval_card" for e in det_evts)
    f = form_evts[0]["form"]
    assert f["mode"] == "create_order"
    assert f["recommended_action"] == "direct"
    vals = f["values"]
    assert vals["customer_name"] == "南京河西客户"
    assert vals["product_name"] == "标准化玄关收纳柜"
    assert vals["quantity"] == 10
    assert vals["due_date"] == "2026-12-13"
    assert vals["line_id"] == "LINE-B"
    assert vals["line_hours"] == 3.5

    # 2. 联网直连流路径同样推送 order_draft_form，且不误入催料审批
    monkeypatch.setenv("LLM_PROVIDER", "openai_compat")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://opencode.ai/inference/go/openai/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "oc_dummy")
    monkeypatch.setenv("OPENAI_MODEL", "deepseek-v4.1-flash")
    live_client = TestClient(create_app(data_dir=tmp_path / "live_form"))
    seen_kwargs: dict = {}

    class _FakeCreateCompletions:
        def create(self, **kwargs):
            seen_kwargs.update(kwargs)
            return iter([
                SimpleNamespace(
                    choices=[SimpleNamespace(delta=SimpleNamespace(content="已为您按标准工艺预填建单表单，请核对后直接点新建。", tool_calls=None))],
                    usage=SimpleNamespace(total_tokens=42),
                ),
            ])

    fake_client = SimpleNamespace(chat=SimpleNamespace(completions=_FakeCreateCompletions()))
    with patch("pmc_agent_demo.agent_runtime._build_openai_client", return_value=(fake_client, "deepseek-v4.1-flash")):
        live_resp = live_client.post(
            "/api/agent/stream",
            headers={"X-PMC-Role": "planner_assistant"},
            json={"message": create_prompt, "history": []},
        )
    assert live_resp.status_code == 200
    assert "tools" not in seen_kwargs
    assert "交互建单表单状态" in seen_kwargs["messages"][0]["content"]
    live_evts = [json.loads(ln[6:]) for ln in live_resp.text.splitlines() if ln.startswith("data: ")]
    assert sum(1 for e in live_evts if e["type"] == "order_draft_form") == 1
    assert not any(e["type"] == "approval_card" for e in live_evts)

    # 3. 访客提交被中文 403 拦截；计划员提交编辑后表单成功建单并自动展开 BOM
    edit_payload = {
        "order_id": "B2026-1301",
        "customer_name": "南京河西客户",
        "product_name": "标准化玄关收纳柜",
        "quantity": 12,
        "due_date": "2026-12-13",
        "priority": 2,
        "line_id": "LINE-B",
        "line_hours": 4.2,
    }
    r_denied = live_client.post("/api/erp/orders", headers={"X-PMC-Role": "viewer"}, json=edit_payload)
    assert r_denied.status_code == 403
    detail_denied = r_denied.json()["detail"]
    assert "[" not in detail_denied and "edit_excel" not in detail_denied

    r_ok = live_client.post("/api/erp/orders", headers={"X-PMC-Role": "planner_assistant"}, json=edit_payload)
    assert r_ok.status_code == 200
    body_ok = r_ok.json()
    assert body_ok["order"]["order_id"] == "B2026-1301"
    assert len(body_ok["order"]["bom"]) >= 2
    assert body_ok["inspection"]["total_orders"] == 6

    # 4. 负向防误触：后续查询“还有 B2026-1301 吗”不再弹出新建表单
    q_resp = det_client.post(
        "/api/agent/stream",
        headers={"X-PMC-Role": "planner_assistant"},
        json={"message": "现在系统里还有 B2026-1301 吗？", "history": []},
    )
    assert q_resp.status_code == 200
    q_evts = [json.loads(ln[6:]) for ln in q_resp.text.splitlines() if ln.startswith("data: ")]
    assert not any(e["type"] == "order_draft_form" for e in q_evts)




