"""三座工厂数据孤岛持久化与原子读写层（ERP SQLite + 真实 Excel .xlsx + 采购微信流 JSON）。"""

from __future__ import annotations

import io
import json
import os
import re
import secrets
import shutil
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterator

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill

if TYPE_CHECKING:
    from pmc_agent_demo.agent_service import PmcAgentService
    from pmc_agent_demo.config import Settings

from pmc_agent_demo.models import (
    ActionType,
    ApprovalCard,
    ApprovalStatus,
    AuditLogEntry,
    BomLine,
    ErpOrder,
    MaterialStockRow,
    ProductionLine,
    PurchaseOrder,
    WechatAlert,
)

EXCEL_SHEET_NAME = "仓库物料台账"
EXCEL_HEADERS = [
    "material_code",
    "material_name",
    "spec",
    "unit",
    "on_hand_qty",
    "safety_stock",
    "warehouse_zone",
    "updated_at",
]


def _add_days(iso_date: str, days: int) -> str:
    return (date.fromisoformat(iso_date) + timedelta(days=days)).isoformat()


def _now_iso() -> str:
    return datetime.now().replace(microsecond=0).isoformat()


class FactoryDataSilos:
    """统一管理三座工厂数据源的线程安全与原子写盘操作。"""

    def __init__(self, data_dir: Path, base_date: str = "2026-12-07") -> None:
        self.data_dir = Path(data_dir)
        self.base_date = base_date
        self.db_path = self.data_dir / "erp_orders.sqlite"
        self.excel_path = self.data_dir / "warehouse_inventory.xlsx"
        self.feed_path = self.data_dir / "purchase_wechat_feed.json"
        self._lock = threading.RLock()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.seed_or_reset(force=False)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=15.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA foreign_keys=ON;")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self, conn: sqlite3.Connection) -> None:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS production_lines (
                line_id TEXT PRIMARY KEY,
                line_name TEXT NOT NULL,
                daily_capacity_hours REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS erp_orders (
                order_id TEXT PRIMARY KEY,
                customer_name TEXT NOT NULL,
                product_name TEXT NOT NULL,
                quantity INTEGER NOT NULL,
                due_date TEXT NOT NULL,
                priority INTEGER NOT NULL,
                line_id TEXT NOT NULL,
                line_hours REAL NOT NULL,
                status TEXT NOT NULL DEFAULT 'PLANNED',
                FOREIGN KEY (line_id) REFERENCES production_lines(line_id)
            );

            CREATE TABLE IF NOT EXISTS bom_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_id TEXT NOT NULL,
                material_code TEXT NOT NULL,
                material_name TEXT NOT NULL,
                required_qty REAL NOT NULL,
                unit TEXT NOT NULL,
                FOREIGN KEY (order_id) REFERENCES erp_orders(order_id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS approval_cards (
                card_id TEXT PRIMARY KEY,
                action_type TEXT NOT NULL,
                order_id TEXT NOT NULL,
                title TEXT NOT NULL,
                summary TEXT NOT NULL,
                suggested_action TEXT NOT NULL,
                evidence_json TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                status TEXT NOT NULL,
                requested_by TEXT NOT NULL,
                decided_by TEXT,
                decision_comment TEXT,
                idempotency_key TEXT,
                verification_passed INTEGER NOT NULL DEFAULT 0,
                verification_summary TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS urge_orders (
                urge_id TEXT PRIMARY KEY,
                card_id TEXT NOT NULL,
                order_id TEXT NOT NULL,
                po_id TEXT,
                supplier TEXT,
                material_code TEXT,
                shortage_qty REAL,
                note TEXT NOT NULL,
                created_by TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS audit_logs (
                log_id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                actor_role TEXT NOT NULL,
                action TEXT NOT NULL,
                target_id TEXT NOT NULL,
                outcome TEXT NOT NULL,
                detail TEXT NOT NULL
            );
            """
        )

    def _atomic_write_json(self, target: Path, data: dict[str, Any]) -> None:
        tmp = target.parent / f".{target.name}.{uuid.uuid4().hex[:8]}.tmp.json"
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=2)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, target)
        finally:
            if tmp.exists():
                tmp.unlink(missing_ok=True)

    def _atomic_write_excel(self, rows: list[dict[str, Any]]) -> None:
        wb = Workbook()
        ws = wb.active
        ws.title = EXCEL_SHEET_NAME
        ws.append(EXCEL_HEADERS)

        header_fill = PatternFill(start_color="0F172A", end_color="0F172A", fill_type="solid")
        header_font = Font(color="FFFFFF", bold=True)
        for col_idx in range(1, len(EXCEL_HEADERS) + 1):
            cell = ws.cell(row=1, column=col_idx)
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = Alignment(horizontal="center", vertical="center")

        for item in rows:
            ws.append(
                [
                    str(item["material_code"]),
                    str(item["material_name"]),
                    str(item.get("spec", "")),
                    str(item.get("unit", "件")),
                    float(item["on_hand_qty"]),
                    float(item.get("safety_stock", 0)),
                    str(item.get("warehouse_zone", "主仓库")),
                    str(item.get("updated_at", f"{self.base_date}T08:00:00")),
                ]
            )

        widths = [14, 28, 18, 8, 14, 14, 14, 22]
        for idx, width in enumerate(widths, start=1):
            col_letter = chr(64 + idx)
            ws.column_dimensions[col_letter].width = width

        tmp = self.excel_path.parent / f".warehouse.{uuid.uuid4().hex[:8]}.tmp.xlsx"
        try:
            wb.save(tmp)
        finally:
            wb.close()
        try:
            os.replace(tmp, self.excel_path)
        finally:
            if tmp.exists():
                tmp.unlink(missing_ok=True)

    def seed_or_reset(self, force: bool = False) -> None:
        """初始化或重置三源演示沙箱到确定性初始状态。"""
        with self._lock:
            with self._connect() as conn:
                self._init_schema(conn)
                existing_orders = conn.execute("SELECT COUNT(*) FROM erp_orders").fetchone()[0]
                need_db_seed = force or existing_orders == 0
                if need_db_seed:
                    conn.execute("DELETE FROM bom_items")
                    conn.execute("DELETE FROM urge_orders")
                    conn.execute("DELETE FROM approval_cards")
                    conn.execute("DELETE FROM erp_orders")
                    conn.execute("DELETE FROM production_lines")
                    conn.execute("DELETE FROM audit_logs")
                    try:
                        conn.execute("DELETE FROM sqlite_sequence")
                    except sqlite3.OperationalError:
                        pass

                    lines = [
                        ("LINE-A", "板式开料A线", 18.0),
                        ("LINE-B", "精工组装B线", 16.0),
                    ]
                    conn.executemany(
                        "INSERT INTO production_lines (line_id, line_name, daily_capacity_hours) VALUES (?, ?, ?)",
                        lines,
                    )

                    orders = [
                        ("B2026-1207", "广州碧桂园精装样板房", "全屋极简衣柜套餐", 45, "2026-12-09", 1, "LINE-A", 28.0, "PLANNED"),
                        ("B2026-1208", "佛山顺德星河湾经销商", "门墙柜一体化护墙系统", 30, "2026-12-10", 1, "LINE-A", 20.0, "PLANNED"),
                        ("B2026-1209", "成都艾瑞卡合作展厅样柜", "高定开放式衣帽间", 18, "2026-12-11", 2, "LINE-B", 18.0, "PLANNED"),
                        ("B2026-1210", "无锡太湖新城全屋定制户", "轻奢橱柜组合", 25, "2026-12-12", 2, "LINE-A", 16.0, "PLANNED"),
                        ("B2026-1211", "东莞松山湖批量公寓柜", "标准化玄关收纳柜", 40, "2026-12-14", 3, "LINE-B", 14.0, "PLANNED"),
                    ]
                    conn.executemany(
                        """
                        INSERT INTO erp_orders (
                            order_id, customer_name, product_name, quantity,
                            due_date, priority, line_id, line_hours, status
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        orders,
                    )

                    boms = [
                        ("B2026-1207", "MAT-PB18", "E0级18mm环保多层实木板·暖白", 180.0, "张"),
                        ("B2026-1207", "MAT-EB22", "22mm同色PUR封边带", 45.0, "卷"),
                        ("B2026-1207", "MAT-HG110", "304阻尼缓冲铰链110°", 540.0, "只"),
                        ("B2026-1208", "MAT-PB18", "E0级18mm环保多层实木板·暖白", 90.0, "张"),
                        ("B2026-1208", "MAT-AL24", "极窄隐形铝合金拉手", 120.0, "支"),
                        ("B2026-1208", "MAT-GL05", "5mm茶色钢化铝框玻璃门", 60.0, "扇"),
                        ("B2026-1209", "MAT-PB18", "E0级18mm环保多层实木板·暖白", 54.0, "张"),
                        ("B2026-1209", "MAT-SL45", "三节静音隐藏托底滑轨450mm", 144.0, "副"),
                        ("B2026-1209", "MAT-LED12", "12V感应嵌入式灯带套装", 36.0, "套"),
                        ("B2026-1210", "MAT-PB18", "E0级18mm环保多层实木板·暖白", 50.0, "张"),
                        ("B2026-1210", "MAT-HG110", "304阻尼缓冲铰链110°", 250.0, "只"),
                        ("B2026-1210", "MAT-EB22", "22mm同色PUR封边带", 25.0, "卷"),
                        ("B2026-1211", "MAT-EB22", "22mm同色PUR封边带", 40.0, "卷"),
                        ("B2026-1211", "MAT-HG110", "304阻尼缓冲铰链110°", 240.0, "只"),
                    ]
                    conn.executemany(
                        """
                        INSERT INTO bom_items (order_id, material_code, material_name, required_qty, unit)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        boms,
                    )

                    conn.execute(
                        """
                        INSERT INTO audit_logs (timestamp, actor_role, action, target_id, outcome, detail)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (
                            f"{self.base_date}T08:00:00",
                            "system",
                            "SANDBOX_RESET" if force else "SANDBOX_INIT",
                            "ALL_SILOS",
                            "SUCCESS",
                            "已初始化 ERP SQLite（5批工单）、仓库 Excel 台账（7种物料）与采购/微信异常流。",
                        ),
                    )

            if force or not self.excel_path.exists():
                ts = f"{self.base_date}T08:00:00"
                excel_rows = [
                    {
                        "material_code": "MAT-PB18",
                        "material_name": "E0级18mm环保多层实木板·暖白",
                        "spec": "1220x2440x18mm",
                        "unit": "张",
                        "on_hand_qty": 230.0,
                        "safety_stock": 40.0,
                        "warehouse_zone": "A区-板材库",
                        "updated_at": ts,
                    },
                    {
                        "material_code": "MAT-EB22",
                        "material_name": "22mm同色PUR封边带",
                        "spec": "22mmx100m/卷",
                        "unit": "卷",
                        "on_hand_qty": 150.0,
                        "safety_stock": 30.0,
                        "warehouse_zone": "B区-辅料库",
                        "updated_at": ts,
                    },
                    {
                        "material_code": "MAT-HG110",
                        "material_name": "304阻尼缓冲铰链110°",
                        "spec": "快装液压阻尼",
                        "unit": "只",
                        "on_hand_qty": 1200.0,
                        "safety_stock": 200.0,
                        "warehouse_zone": "C区-五金库",
                        "updated_at": ts,
                    },
                    {
                        "material_code": "MAT-AL24",
                        "material_name": "极窄隐形铝合金拉手",
                        "spec": "2.4m哑光黑",
                        "unit": "支",
                        "on_hand_qty": 75.0,
                        "safety_stock": 30.0,
                        "warehouse_zone": "C区-五金库",
                        "updated_at": ts,
                    },
                    {
                        "material_code": "MAT-GL05",
                        "material_name": "5mm茶色钢化铝框玻璃门",
                        "spec": "定制铝框",
                        "unit": "扇",
                        "on_hand_qty": 80.0,
                        "safety_stock": 15.0,
                        "warehouse_zone": "D区-玻璃区",
                        "updated_at": ts,
                    },
                    {
                        "material_code": "MAT-SL45",
                        "material_name": "三节静音隐藏托底滑轨450mm",
                        "spec": "承重35kg",
                        "unit": "副",
                        "on_hand_qty": 200.0,
                        "safety_stock": 40.0,
                        "warehouse_zone": "C区-五金库",
                        "updated_at": ts,
                    },
                    {
                        "material_code": "MAT-LED12",
                        "material_name": "12V感应嵌入式灯带套装",
                        "spec": "3000K暖光",
                        "unit": "套",
                        "on_hand_qty": 20.0,
                        "safety_stock": 10.0,
                        "warehouse_zone": "C区-电器五金",
                        "updated_at": ts,
                    },
                ]
                self._atomic_write_excel(excel_rows)

            if force or not self.feed_path.exists():
                feed = {
                    "purchase_orders": [
                        {
                            "po_id": "PO-2026-882",
                            "supplier": "广东丰林木业",
                            "material_code": "MAT-PB18",
                            "material_name": "E0级18mm环保多层实木板·暖白",
                            "qty": 160.0,
                            "original_eta": "2026-12-09",
                            "delay_days": 0,
                            "effective_eta": "2026-12-09",
                            "status": "IN_TRANSIT",
                        },
                        {
                            "po_id": "PO-2026-885",
                            "supplier": "佛山坚美铝材",
                            "material_code": "MAT-AL24",
                            "material_name": "极窄隐形铝合金拉手",
                            "qty": 80.0,
                            "original_eta": "2026-12-11",
                            "delay_days": 1,
                            "effective_eta": "2026-12-12",
                            "status": "DELAYED",
                        },
                        {
                            "po_id": "PO-2026-888",
                            "supplier": "深圳欧普灯控",
                            "material_code": "MAT-LED12",
                            "material_name": "12V感应嵌入式灯带套装",
                            "qty": 50.0,
                            "original_eta": "2026-12-10",
                            "delay_days": 0,
                            "effective_eta": "2026-12-10",
                            "status": "IN_TRANSIT",
                        },
                    ],
                    "wechat_alerts": [
                        {
                            "alert_id": "WX-INIT-01",
                            "timestamp": f"{self.base_date}T07:55:00",
                            "source_group": "供应商交付协同群",
                            "sender": "佛山坚美铝材·张工",
                            "message": "表面阳极氧化排产拥堵，PO-2026-885 极窄铝拉手预计推迟1天至 12-12 发出。",
                            "po_id": "PO-2026-885",
                            "severity": "critical",
                        },
                        {
                            "alert_id": "WX-INIT-02",
                            "timestamp": f"{self.base_date}T08:10:00",
                            "source_group": "花都车间PMC协调群",
                            "sender": "开料A线班长·陈师傅",
                            "message": "12-09 前开料A线排产已接近满负荷（28h/36h），如接急单需提前审批加班或调整优先级。",
                            "po_id": None,
                            "severity": "warning",
                        },
                    ],
                    "outbound_notices": [],
                }
                self._atomic_write_json(self.feed_path, feed)

    def read_production_lines(self) -> list[ProductionLine]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT line_id, line_name, daily_capacity_hours FROM production_lines ORDER BY line_id"
            ).fetchall()
            return [ProductionLine(**dict(r)) for r in rows]

    def read_erp_orders(self) -> list[ErpOrder]:
        with self._lock, self._connect() as conn:
            order_rows = conn.execute(
                """
                SELECT order_id, customer_name, product_name, quantity, due_date, priority, line_id, line_hours, status
                FROM erp_orders
                ORDER BY due_date ASC, priority ASC, order_id ASC
                """
            ).fetchall()
            bom_rows = conn.execute(
                "SELECT order_id, material_code, material_name, required_qty, unit FROM bom_items ORDER BY id ASC"
            ).fetchall()

        bom_map: dict[str, list[BomLine]] = {}
        for br in bom_rows:
            bom_map.setdefault(br["order_id"], []).append(BomLine(**dict(br)))

        return [
            ErpOrder(**dict(r), bom=bom_map.get(r["order_id"], []))
            for r in order_rows
        ]

    def read_excel_inventory(self) -> list[MaterialStockRow]:
        """直接读取物理 .xlsx 仓库台账，返回每条记录在 Excel 中的真实行号。"""
        with self._lock:
            wb = load_workbook(self.excel_path, data_only=True)
            try:
                ws = wb[EXCEL_SHEET_NAME] if EXCEL_SHEET_NAME in wb.sheetnames else wb.active
                headers = [str(c.value).strip() if c.value is not None else "" for c in ws[1]]
                col_idx = {name: i for i, name in enumerate(headers)}
                if "material_code" not in col_idx or "on_hand_qty" not in col_idx:
                    raise ValueError("Excel 台账缺少必需列: material_code 或 on_hand_qty")

                rows: list[MaterialStockRow] = []
                for row_num in range(2, ws.max_row + 1):
                    vals = [ws.cell(row=row_num, column=c + 1).value for c in range(len(headers))]
                    code_val = vals[col_idx["material_code"]]
                    if code_val is None or str(code_val).strip() == "":
                        continue
                    code = str(code_val).strip()
                    name = str(vals[col_idx["material_name"]] or code).strip() if "material_name" in col_idx else code
                    spec = str(vals[col_idx["spec"]] or "").strip() if "spec" in col_idx else ""
                    unit = str(vals[col_idx["unit"]] or "件").strip() if "unit" in col_idx else "件"
                    on_hand = float(vals[col_idx["on_hand_qty"]] or 0.0)
                    safety = float(vals[col_idx["safety_stock"]] or 0.0) if "safety_stock" in col_idx else 0.0
                    zone = str(vals[col_idx["warehouse_zone"]] or "主仓库").strip() if "warehouse_zone" in col_idx else "主仓库"
                    updated_at = (
                        str(vals[col_idx["updated_at"]] or f"{self.base_date}T08:00:00").strip()
                        if "updated_at" in col_idx
                        else f"{self.base_date}T08:00:00"
                    )
                    rows.append(
                        MaterialStockRow(
                            excel_row=row_num,
                            material_code=code,
                            material_name=name,
                            spec=spec,
                            unit=unit,
                            on_hand_qty=on_hand,
                            safety_stock=safety,
                            warehouse_zone=zone,
                            updated_at=updated_at,
                        )
                    )
                return rows
            finally:
                wb.close()

    def update_excel_material_qty(self, material_code: str, on_hand_qty: float, actor_role: str) -> MaterialStockRow:
        """修改单个物料在库数并原子写回真实 .xlsx 文件。"""
        if on_hand_qty < 0:
            raise ValueError("库存数量不能为负数")
        with self._lock:
            rows = self.read_excel_inventory()
            found = False
            ts = _now_iso()
            serialized: list[dict[str, Any]] = []
            for r in rows:
                item = r.model_dump()
                if r.material_code == material_code:
                    item["on_hand_qty"] = float(on_hand_qty)
                    item["updated_at"] = ts
                    found = True
                serialized.append(item)
            if not found:
                raise KeyError(f"仓库台账未找到物料编码: {material_code}")
            self._atomic_write_excel(serialized)
            self.append_audit_log(
                actor_role=actor_role,
                action="EXCEL_UPDATE_QTY",
                target_id=material_code,
                outcome="SUCCESS",
                detail=f"更新仓库台账 {material_code} 现有库存为 {on_hand_qty}",
            )
            updated = [r for r in self.read_excel_inventory() if r.material_code == material_code]
            return updated[0]

    def replace_excel_bytes(self, raw_bytes: bytes, actor_role: str) -> list[MaterialStockRow]:
        """校验上传的 .xlsx 二进制内容并原子替换仓库台账文件。"""
        if not raw_bytes:
            raise ValueError("上传的 Excel 文件为空")
        try:
            wb = load_workbook(io.BytesIO(raw_bytes), data_only=True)
        except Exception as exc:
            raise ValueError(f"无法解析为有效的 .xlsx 工作簿: {exc}") from exc

        parsed_rows: list[dict[str, Any]] = []
        try:
            ws = wb[EXCEL_SHEET_NAME] if EXCEL_SHEET_NAME in wb.sheetnames else wb.active
            if ws.max_row < 2:
                raise ValueError("Excel 文件不包含任何物料数据行")
            headers = [str(c.value).strip() if c.value is not None else "" for c in ws[1]]
            col_idx = {name: i for i, name in enumerate(headers)}
            required_cols = {"material_code", "material_name", "on_hand_qty"}
            missing = required_cols - set(col_idx.keys())
            if missing:
                raise ValueError(f"Excel 缺少必需表头列: {', '.join(sorted(missing))}")

            ts = _now_iso()
            for row_num in range(2, ws.max_row + 1):
                vals = [ws.cell(row=row_num, column=c + 1).value for c in range(len(headers))]
                raw_code = vals[col_idx["material_code"]]
                if raw_code is None or str(raw_code).strip() == "":
                    continue
                code = str(raw_code).strip()
                name = str(vals[col_idx["material_name"]] or code).strip()
                raw_qty = vals[col_idx["on_hand_qty"]]
                try:
                    qty = float(raw_qty)
                except (TypeError, ValueError) as exc:
                    raise ValueError(f"第 {row_num} 行 ({code}) 库存数量无效: {raw_qty}") from exc
                if qty < 0:
                    raise ValueError(f"第 {row_num} 行 ({code}) 库存数量不能为负数: {qty}")

                safety_raw = vals[col_idx["safety_stock"]] if "safety_stock" in col_idx else 0.0
                safety = float(safety_raw) if safety_raw is not None else 0.0
                parsed_rows.append(
                    {
                        "material_code": code,
                        "material_name": name,
                        "spec": str(vals[col_idx["spec"]] or "").strip() if "spec" in col_idx else "",
                        "unit": str(vals[col_idx["unit"]] or "件").strip() if "unit" in col_idx else "件",
                        "on_hand_qty": qty,
                        "safety_stock": safety,
                        "warehouse_zone": (
                            str(vals[col_idx["warehouse_zone"]] or "主仓库").strip()
                            if "warehouse_zone" in col_idx
                            else "主仓库"
                        ),
                        "updated_at": ts,
                    }
                )
        finally:
            wb.close()

        if not parsed_rows:
            raise ValueError("Excel 文件中未解析到有效物料行")

        with self._lock:
            self._atomic_write_excel(parsed_rows)
            self.append_audit_log(
                actor_role=actor_role,
                action="EXCEL_UPLOAD_REPLACE",
                target_id="warehouse_inventory.xlsx",
                outcome="SUCCESS",
                detail=f"通过上传替换仓库 Excel 台账，共校验写入 {len(parsed_rows)} 行物料。",
            )
            return self.read_excel_inventory()

    def read_feed(self) -> dict[str, Any]:
        with self._lock:
            with open(self.feed_path, "r", encoding="utf-8") as fh:
                return json.load(fh)

    def read_purchase_orders(self) -> list[PurchaseOrder]:
        feed = self.read_feed()
        result: list[PurchaseOrder] = []
        for raw in feed.get("purchase_orders", []):
            eff = _add_days(raw["original_eta"], int(raw.get("delay_days", 0)))
            result.append(
                PurchaseOrder(
                    po_id=raw["po_id"],
                    supplier=raw["supplier"],
                    material_code=raw["material_code"],
                    material_name=raw["material_name"],
                    qty=float(raw["qty"]),
                    original_eta=raw["original_eta"],
                    delay_days=int(raw.get("delay_days", 0)),
                    effective_eta=eff,
                    status=raw.get("status", "IN_TRANSIT"),
                )
            )
        return result

    def read_wechat_alerts(self) -> list[WechatAlert]:
        feed = self.read_feed()
        return [WechatAlert(**item) for item in feed.get("wechat_alerts", [])]

    def read_outbound_notices(self) -> list[dict[str, Any]]:
        feed = self.read_feed()
        return list(feed.get("outbound_notices", []))

    def apply_supplier_delay(
        self,
        po_id: str,
        extra_delay_days: int,
        wechat_message: str,
        sender: str,
        actor_role: str,
    ) -> tuple[PurchaseOrder, WechatAlert]:
        """将采购延期与微信群异常消息原子写入采购异常流。"""
        with self._lock:
            feed = self.read_feed()
            target_po: dict[str, Any] | None = None
            for po in feed.get("purchase_orders", []):
                if po["po_id"] == po_id:
                    po["delay_days"] = int(po.get("delay_days", 0)) + int(extra_delay_days)
                    po["effective_eta"] = _add_days(po["original_eta"], po["delay_days"])
                    po["status"] = "DELAYED"
                    target_po = po
                    break
            if target_po is None:
                raise KeyError(f"未找到采购单号: {po_id}")

            alert = {
                "alert_id": f"WX-{uuid.uuid4().hex[:6].upper()}",
                "timestamp": _now_iso(),
                "source_group": "供应商交付协同群",
                "sender": sender,
                "message": wechat_message,
                "po_id": po_id,
                "severity": "critical",
            }
            feed.setdefault("wechat_alerts", []).insert(0, alert)
            self._atomic_write_json(self.feed_path, feed)
            self.append_audit_log(
                actor_role=actor_role,
                action="INJECT_SUPPLIER_DELAY",
                target_id=po_id,
                outcome="SUCCESS",
                detail=f"{po_id} 延期 +{extra_delay_days} 天，最新预计到货 {target_po['effective_eta']}。",
            )
            return PurchaseOrder(**target_po), WechatAlert(**alert)

    def append_outbound_notice(self, notice: dict[str, Any]) -> None:
        with self._lock:
            feed = self.read_feed()
            feed.setdefault("outbound_notices", []).insert(0, notice)
            self._atomic_write_json(self.feed_path, feed)

    def _row_to_card(self, row: sqlite3.Row) -> ApprovalCard:
        return ApprovalCard(
            card_id=row["card_id"],
            action_type=ActionType(row["action_type"]),
            order_id=row["order_id"],
            title=row["title"],
            summary=row["summary"],
            suggested_action=row["suggested_action"],
            evidence=json.loads(row["evidence_json"]),
            payload=json.loads(row["payload_json"]),
            status=ApprovalStatus(row["status"]),
            requested_by=row["requested_by"],
            decided_by=row["decided_by"],
            decision_comment=row["decision_comment"],
            idempotency_key=row["idempotency_key"],
            verification_passed=bool(row["verification_passed"]),
            verification_summary=row["verification_summary"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def list_approval_cards(self, status_filter: str | None = None) -> list[ApprovalCard]:
        with self._lock, self._connect() as conn:
            if status_filter:
                rows = conn.execute(
                    "SELECT * FROM approval_cards WHERE status = ? ORDER BY created_at DESC",
                    (status_filter,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM approval_cards ORDER BY created_at DESC"
                ).fetchall()
            return [self._row_to_card(r) for r in rows]

    def get_approval_card(self, card_id: str) -> ApprovalCard | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM approval_cards WHERE card_id = ?",
                (card_id,),
            ).fetchone()
            return self._row_to_card(row) if row else None

    def find_waiting_card(self, action_type: ActionType, order_id: str) -> ApprovalCard | None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM approval_cards
                WHERE action_type = ? AND order_id = ? AND status = ?
                ORDER BY created_at DESC LIMIT 1
                """,
                (action_type.value, order_id, ApprovalStatus.WAITING_APPROVAL.value),
            ).fetchone()
            return self._row_to_card(row) if row else None

    def insert_approval_card(self, card: ApprovalCard) -> ApprovalCard:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO approval_cards (
                    card_id, action_type, order_id, title, summary, suggested_action,
                    evidence_json, payload_json, status, requested_by, decided_by,
                    decision_comment, idempotency_key, verification_passed, verification_summary,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    card.card_id,
                    card.action_type.value,
                    card.order_id,
                    card.title,
                    card.summary,
                    card.suggested_action,
                    json.dumps(card.evidence, ensure_ascii=False),
                    json.dumps(card.payload, ensure_ascii=False),
                    card.status.value,
                    card.requested_by,
                    card.decided_by,
                    card.decision_comment,
                    card.idempotency_key,
                    1 if card.verification_passed else 0,
                    card.verification_summary,
                    card.created_at,
                    card.updated_at,
                ),
            )
            return card

    def update_approval_card(self, card: ApprovalCard) -> ApprovalCard:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                UPDATE approval_cards SET
                    status = ?,
                    decided_by = ?,
                    decision_comment = ?,
                    idempotency_key = ?,
                    verification_passed = ?,
                    verification_summary = ?,
                    updated_at = ?
                WHERE card_id = ?
                """,
                (
                    card.status.value,
                    card.decided_by,
                    card.decision_comment,
                    card.idempotency_key,
                    1 if card.verification_passed else 0,
                    card.verification_summary,
                    card.updated_at,
                    card.card_id,
                ),
            )
            return card

    def insert_urge_order(
        self,
        card_id: str,
        order_id: str,
        po_id: str | None,
        supplier: str | None,
        material_code: str | None,
        shortage_qty: float | None,
        note: str,
        created_by: str,
    ) -> dict[str, Any]:
        urge_id = f"URGE-{uuid.uuid4().hex[:6].upper()}"
        ts = _now_iso()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO urge_orders (
                    urge_id, card_id, order_id, po_id, supplier,
                    material_code, shortage_qty, note, created_by, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (urge_id, card_id, order_id, po_id, supplier, material_code, shortage_qty, note, created_by, ts),
            )
        notice = {
            "urge_id": urge_id,
            "card_id": card_id,
            "order_id": order_id,
            "po_id": po_id or "加急新单",
            "supplier": supplier or "协议供应商",
            "material_code": material_code or "",
            "shortage_qty": shortage_qty or 0.0,
            "note": note,
            "created_by": created_by,
            "created_at": ts,
        }
        self.append_outbound_notice(notice)
        return notice

    def insert_rush_erp_order(
        self,
        customer_name: str,
        product_name: str,
        quantity: int,
        due_date: str,
        line_id: str,
        line_hours: float,
        bom_rows: list[dict[str, Any]],
    ) -> str:
        """主管批准插单后，真实写入 ERP 工单与 BOM 表。"""
        with self._lock, self._connect() as conn:
            count_rush = conn.execute(
                "SELECT COUNT(*) FROM erp_orders WHERE order_id LIKE 'B2026-RUSH-%'"
            ).fetchone()[0]
            order_id = f"B2026-RUSH-{count_rush + 1:03d}"
            conn.execute(
                """
                INSERT INTO erp_orders (
                    order_id, customer_name, product_name, quantity,
                    due_date, priority, line_id, line_hours, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (order_id, customer_name, product_name, quantity, due_date, 1, line_id, line_hours, "APPROVED_RUSH"),
            )
            for item in bom_rows:
                conn.execute(
                    """
                    INSERT INTO bom_items (order_id, material_code, material_name, required_qty, unit)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        order_id,
                        item["material_code"],
                        item["material_name"],
                        float(item["required_qty"]),
                        item["unit"],
                    ),
                )
            return order_id

    def create_erp_order(
        self,
        order_id: str | None,
        customer_name: str,
        product_name: str,
        quantity: int,
        due_date: str,
        priority: int,
        line_id: str,
        line_hours: float,
        bom_rows: list[dict[str, Any]],
        actor_role: str,
    ) -> ErpOrder:
        """新建 ERP 生产工单与 BOM 明细并记录审计日志。"""
        date.fromisoformat(due_date)
        with self._lock, self._connect() as conn:
            if order_id and order_id.strip():
                oid = order_id.strip().upper()
            else:
                seq = conn.execute("SELECT COUNT(*) FROM erp_orders").fetchone()[0] + 1207
                oid = f"B2026-{seq}"
                while conn.execute("SELECT 1 FROM erp_orders WHERE order_id = ?", (oid,)).fetchone():
                    seq += 1
                    oid = f"B2026-{seq}"
            if conn.execute("SELECT 1 FROM erp_orders WHERE order_id = ?", (oid,)).fetchone():
                raise ValueError(f"工单号 {oid} 已存在")
            conn.execute(
                """
                INSERT INTO erp_orders (
                    order_id, customer_name, product_name, quantity,
                    due_date, priority, line_id, line_hours, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (oid, customer_name, product_name, quantity, due_date, priority, line_id, line_hours, "PLANNED"),
            )
            for item in bom_rows:
                conn.execute(
                    """
                    INSERT INTO bom_items (order_id, material_code, material_name, required_qty, unit)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (oid, item["material_code"], item["material_name"], float(item["required_qty"]), item["unit"]),
                )
        self.append_audit_log(
            actor_role=actor_role,
            action="ERP_CREATE_ORDER",
            target_id=oid,
            outcome="SUCCESS",
            detail=f"新建工单 {oid}（{customer_name} · {product_name} × {quantity}，交期 {due_date}）",
        )
        return next(o for o in self.read_erp_orders() if o.order_id == oid)

    def update_erp_order(
        self,
        order_id: str,
        updates: dict[str, Any],
        bom_rows: list[dict[str, Any]] | None,
        actor_role: str,
    ) -> ErpOrder:
        """修改指定 ERP 工单属性或 BOM 并记录审计日志。"""
        if "due_date" in updates and updates["due_date"] is not None:
            date.fromisoformat(updates["due_date"])
        with self._lock, self._connect() as conn:
            existing = conn.execute("SELECT * FROM erp_orders WHERE order_id = ?", (order_id,)).fetchone()
            if existing is None:
                raise KeyError(f"未找到 ERP 工单: {order_id}")
            merged = dict(existing)
            for k in ("customer_name", "product_name", "quantity", "due_date", "priority", "line_id", "line_hours"):
                if k in updates and updates[k] is not None:
                    merged[k] = updates[k]
            conn.execute(
                """
                UPDATE erp_orders SET
                    customer_name = ?, product_name = ?, quantity = ?,
                    due_date = ?, priority = ?, line_id = ?, line_hours = ?
                WHERE order_id = ?
                """,
                (
                    merged["customer_name"],
                    merged["product_name"],
                    int(merged["quantity"]),
                    merged["due_date"],
                    int(merged["priority"]),
                    merged["line_id"],
                    float(merged["line_hours"]),
                    order_id,
                ),
            )
            if bom_rows is not None:
                conn.execute("DELETE FROM bom_items WHERE order_id = ?", (order_id,))
                for item in bom_rows:
                    conn.execute(
                        """
                        INSERT INTO bom_items (order_id, material_code, material_name, required_qty, unit)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (
                            order_id,
                            item["material_code"],
                            item["material_name"],
                            float(item["required_qty"]),
                            item["unit"],
                        ),
                    )
        self.append_audit_log(
            actor_role=actor_role,
            action="ERP_UPDATE_ORDER",
            target_id=order_id,
            outcome="SUCCESS",
            detail=f"更新工单 {order_id}（交期 {merged['due_date']}，数量 {merged['quantity']}，产线 {merged['line_id']}）",
        )
        return next(o for o in self.read_erp_orders() if o.order_id == order_id)

    def delete_erp_order(self, order_id: str, actor_role: str) -> None:
        """删除指定 ERP 工单及其 BOM，并写入审计日志。"""
        with self._lock, self._connect() as conn:
            existing = conn.execute("SELECT order_id FROM erp_orders WHERE order_id = ?", (order_id,)).fetchone()
            if existing is None:
                raise KeyError(f"未找到 ERP 工单: {order_id}")
            conn.execute("DELETE FROM erp_orders WHERE order_id = ?", (order_id,))
        self.append_audit_log(
            actor_role=actor_role,
            action="ERP_DELETE_ORDER",
            target_id=order_id,
            outcome="SUCCESS",
            detail=f"删除工单 {order_id}",
        )

    def list_urge_orders(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM urge_orders ORDER BY created_at DESC").fetchall()
            return [dict(r) for r in rows]

    def append_audit_log(
        self,
        actor_role: str,
        action: str,
        target_id: str,
        outcome: str,
        detail: str,
    ) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO audit_logs (timestamp, actor_role, action, target_id, outcome, detail)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (_now_iso(), actor_role, action, target_id, outcome, detail),
            )

    def list_audit_logs(self, limit: int = 80) -> list[AuditLogEntry]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT log_id, timestamp, actor_role, action, target_id, outcome, detail FROM audit_logs ORDER BY log_id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [AuditLogEntry(**dict(r)) for r in rows]

    def health_counts(self) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            orders_cnt = conn.execute("SELECT COUNT(*) FROM erp_orders").fetchone()[0]
            cards_cnt = conn.execute("SELECT COUNT(*) FROM approval_cards").fetchone()[0]
            urges_cnt = conn.execute("SELECT COUNT(*) FROM urge_orders").fetchone()[0]
        excel_rows = self.read_excel_inventory()
        pos = self.read_purchase_orders()
        alerts = self.read_wechat_alerts()
        return {
            "sqlite_erp_orders": orders_cnt,
            "sqlite_approval_cards": cards_cnt,
            "sqlite_urge_orders": urges_cnt,
            "excel_exists": self.excel_path.exists(),
            "excel_material_rows": len(excel_rows),
            "json_purchase_orders": len(pos),
            "json_wechat_alerts": len(alerts),
        }


_SANDBOX_ID_RE = re.compile(r"^[a-f0-9]{16,32}$")
_SILO_FILENAMES = (
    "erp_orders.sqlite",
    "warehouse_inventory.xlsx",
    "purchase_wechat_feed.json",
)


class SandboxManager:
    """管理访客级 3-Silo 沙箱目录、TTL 过期回收与最大活跃数 LRU 淘汰。"""

    def __init__(self, root_data_dir: Path, settings: Settings) -> None:
        from pmc_agent_demo.agent_service import PmcAgentService

        self.root_data_dir = Path(root_data_dir)
        self.settings = settings
        self._lock = threading.RLock()
        self._service_cls = PmcAgentService
        self._default_silos: FactoryDataSilos | None = None
        self._default_service: PmcAgentService | None = None
        self._entries: dict[str, tuple[FactoryDataSilos, PmcAgentService, float]] = {}

        if not settings.sandbox_isolation:
            silos = FactoryDataSilos(self.root_data_dir, settings.base_date)
            self._default_silos = silos
            self._default_service = PmcAgentService(silos=silos, settings=settings)
        else:
            self.seed_dir = self.root_data_dir / "seed"
            self.sessions_dir = self.root_data_dir / "sessions"
            self.sessions_dir.mkdir(parents=True, exist_ok=True)
            seed_silos = FactoryDataSilos(self.seed_dir, settings.base_date)
            # 刷平 WAL 日志确保种子库单文件拷贝完整
            with seed_silos._lock, seed_silos._connect() as conn:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")

    def _copy_seed_to(self, target_dir: Path) -> None:
        target_dir.mkdir(parents=True, exist_ok=True)
        for fname in _SILO_FILENAMES:
            src = self.seed_dir / fname
            dst = target_dir / fname
            if src.is_file():
                tmp = target_dir / f".{fname}.{uuid.uuid4().hex[:6]}.tmp"
                shutil.copy2(src, tmp)
                os.replace(tmp, dst)

    def _cleanup_locked(self, now: float) -> None:
        ttl = max(30, int(self.settings.sandbox_ttl_sec))
        max_active = max(1, int(self.settings.sandbox_max_active))

        expired = [sid for sid, (_si, _sv, seen) in self._entries.items() if now - seen > ttl]
        for sid in expired:
            self._entries.pop(sid, None)
            shutil.rmtree(self.sessions_dir / sid, ignore_errors=True)

        # 清理磁盘上可能残留的过期历史沙箱目录
        if self.sessions_dir.exists():
            disk_dirs = [p for p in self.sessions_dir.iterdir() if p.is_dir() and p.name not in self._entries]
            for d in disk_dirs:
                try:
                    age = time.time() - d.stat().st_mtime
                    if age > ttl:
                        shutil.rmtree(d, ignore_errors=True)
                except OSError:
                    pass

        while len(self._entries) > max_active:
            oldest_sid = min(self._entries.items(), key=lambda kv: kv[1][2])[0]
            self._entries.pop(oldest_sid, None)
            shutil.rmtree(self.sessions_dir / oldest_sid, ignore_errors=True)

    def resolve(self, raw_sid: str | None) -> tuple[str, FactoryDataSilos, PmcAgentService, bool]:
        """解析或创建访客独立沙箱，返回 (sid, silos, service, created_new)。"""
        with self._lock:
            if not self.settings.sandbox_isolation:
                assert self._default_silos is not None and self._default_service is not None
                return "default", self._default_silos, self._default_service, False

            now = time.monotonic()
            candidate = (raw_sid or "").strip().lower()
            valid_sid = candidate if _SANDBOX_ID_RE.fullmatch(candidate) else None

            if valid_sid and valid_sid in self._entries:
                silos, service, _ = self._entries[valid_sid]
                self._entries[valid_sid] = (silos, service, now)
                return valid_sid, silos, service, False

            if valid_sid:
                existing_dir = self.sessions_dir / valid_sid
                if (existing_dir / "erp_orders.sqlite").is_file() and (existing_dir / "warehouse_inventory.xlsx").is_file():
                    silos = FactoryDataSilos(existing_dir, self.settings.base_date)
                    service = self._service_cls(silos=silos, settings=self.settings)
                    self._entries[valid_sid] = (silos, service, now)
                    self._cleanup_locked(now)
                    return valid_sid, silos, service, False

            new_sid = secrets.token_hex(12)
            sess_dir = self.sessions_dir / new_sid
            self._copy_seed_to(sess_dir)
            silos = FactoryDataSilos(sess_dir, self.settings.base_date)
            service = self._service_cls(silos=silos, settings=self.settings)
            self._entries[new_sid] = (silos, service, now)
            self._cleanup_locked(now)
            return new_sid, silos, service, True

    def reset(self, sid: str) -> tuple[FactoryDataSilos, PmcAgentService]:
        """重置指定沙箱至只读种子初始态。"""
        with self._lock:
            resolved_sid, silos, service, _ = self.resolve(sid)
            silos.seed_or_reset(force=True)
            if self.settings.sandbox_isolation:
                self._entries[resolved_sid] = (silos, service, time.monotonic())
            return silos, service

    def active_count(self) -> int:
        with self._lock:
            return len(self._entries) if self.settings.sandbox_isolation else 1
