"""按请求次数控量的 LLM 防刷爆限额守卫（SQLite WAL 持久化账本 + 滑窗 + 并发锁 + 优雅降级）。"""

from __future__ import annotations

import sqlite3
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Iterator

from pmc_agent_demo.config import Settings


@dataclass
class QuotaLease:
    """单次 LLM 请求获取到的并发与次数租约。"""

    allowed: bool
    ip: str
    reason: str | None = None
    day: str = ""
    acquired_global: bool = False
    acquired_ip: bool = False
    released: bool = False


class QuotaGuard:
    """严格按请求次数管理全站日上限、单 IP 日次数/每分钟滑窗与并发锁。"""

    def __init__(self, db_path: Path, settings: Settings) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.settings = settings
        self._db_lock = threading.RLock()
        self._global_sem = threading.Semaphore(max(1, settings.quota_global_concurrency))
        self._ip_sems: dict[str, threading.Semaphore] = {}
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=15.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._db_lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS quota_daily (
                    day TEXT NOT NULL,
                    scope_type TEXT NOT NULL,
                    scope_key TEXT NOT NULL,
                    calls INTEGER NOT NULL DEFAULT 0,
                    tokens INTEGER NOT NULL DEFAULT 0,
                    est_cost_usd REAL NOT NULL DEFAULT 0.0,
                    blocked_calls INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (day, scope_type, scope_key)
                );

                CREATE TABLE IF NOT EXISTS quota_minute_hits (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    scope_key TEXT NOT NULL,
                    ts_epoch REAL NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_quota_minute_scope_ts
                ON quota_minute_hits(scope_key, ts_epoch);
                """
            )

    @staticmethod
    def _today() -> str:
        return date.today().isoformat()

    def _get_daily_row(
        self,
        conn: sqlite3.Connection,
        day: str,
        scope_type: str,
        scope_key: str,
    ) -> dict[str, Any]:
        row = conn.execute(
            """
            SELECT calls, tokens, est_cost_usd, blocked_calls
            FROM quota_daily
            WHERE day = ? AND scope_type = ? AND scope_key = ?
            """,
            (day, scope_type, scope_key),
        ).fetchone()
        if row is None:
            return {"calls": 0, "tokens": 0, "est_cost_usd": 0.0, "blocked_calls": 0}
        return dict(row)

    def _inc_blocked(
        self,
        conn: sqlite3.Connection,
        day: str,
        scope_type: str,
        scope_key: str,
    ) -> None:
        conn.execute(
            """
            INSERT INTO quota_daily (day, scope_type, scope_key, calls, tokens, est_cost_usd, blocked_calls)
            VALUES (?, ?, ?, 0, 0, 0.0, 1)
            ON CONFLICT(day, scope_type, scope_key) DO UPDATE SET
                blocked_calls = blocked_calls + 1
            """,
            (day, scope_type, scope_key),
        )

    def _get_ip_sem(self, ip: str) -> threading.Semaphore:
        sem = self._ip_sems.get(ip)
        if sem is None:
            if len(self._ip_sems) > 512:
                self._ip_sems.clear()
            sem = threading.Semaphore(1)
            self._ip_sems[ip] = sem
        return sem

    def try_acquire(self, ip: str) -> QuotaLease:
        """按全站日次数 + 单 IP 日次数/每分钟滑窗 + 并发锁校验，超限仅降级不扣真次数。"""
        clean_ip = (ip or "unknown").strip()[:64] or "unknown"
        today = self._today()
        now = time.time()

        with self._db_lock, self._connect() as conn:
            conn.execute("DELETE FROM quota_minute_hits WHERE ts_epoch < ?", (now - 120.0,))

            g_row = self._get_daily_row(conn, today, "global", "global")
            token_cap = int(self.settings.quota_global_daily_tokens or 0)
            if g_row["calls"] >= self.settings.quota_global_daily_calls or (
                token_cap > 0 and g_row["tokens"] >= token_cap
            ):
                self._inc_blocked(conn, today, "global", "global")
                return QuotaLease(
                    allowed=False,
                    ip=clean_ip,
                    day=today,
                    reason="今日全站实时大模型请求次数已达上限，已自动切换离线多步确定性引擎",
                )

            ip_row = self._get_daily_row(conn, today, "ip", clean_ip)
            if ip_row["calls"] >= self.settings.quota_ip_daily_calls:
                self._inc_blocked(conn, today, "ip", clean_ip)
                return QuotaLease(
                    allowed=False,
                    ip=clean_ip,
                    day=today,
                    reason="当前访客今日实时大模型请求次数已满，已自动切换离线多步确定性引擎",
                )

            minute_hits = conn.execute(
                "SELECT COUNT(*) FROM quota_minute_hits WHERE scope_key = ? AND ts_epoch >= ?",
                (clean_ip, now - 60.0),
            ).fetchone()[0]
            if minute_hits >= self.settings.quota_ip_per_minute:
                self._inc_blocked(conn, today, "ip", clean_ip)
                return QuotaLease(
                    allowed=False,
                    ip=clean_ip,
                    day=today,
                    reason="请求频率过快（每分钟限流保护），已自动使用离线多步引擎响应",
                )

            if not self._global_sem.acquire(blocking=False):
                self._inc_blocked(conn, today, "global", "global")
                return QuotaLease(
                    allowed=False,
                    ip=clean_ip,
                    day=today,
                    reason="当前并发对话较多，已自动使用离线多步确定性引擎快速响应",
                )

            ip_sem = self._get_ip_sem(clean_ip)
            if not ip_sem.acquire(blocking=False):
                self._global_sem.release()
                self._inc_blocked(conn, today, "ip", clean_ip)
                return QuotaLease(
                    allowed=False,
                    ip=clean_ip,
                    day=today,
                    reason="您上一条对话仍在执行中，本条已自动走离线多步引擎防并发超载",
                )

            conn.execute(
                "INSERT INTO quota_minute_hits (scope_key, ts_epoch) VALUES (?, ?)",
                (clean_ip, now),
            )
            return QuotaLease(
                allowed=True,
                ip=clean_ip,
                day=today,
                acquired_global=True,
                acquired_ip=True,
            )

    def record_usage(self, lease: QuotaLease, tokens: int = 0, est_cost_usd: float = 0.0) -> None:
        """真实调用成功后记入全局与访客 IP 请求次数及参考 Token 消耗。"""
        if not lease.allowed:
            return
        safe_tokens = max(0, int(tokens))
        safe_cost = max(0.0, float(est_cost_usd))
        day = lease.day or self._today()

        with self._db_lock, self._connect() as conn:
            for s_type, s_key in (("global", "global"), ("ip", lease.ip)):
                conn.execute(
                    """
                    INSERT INTO quota_daily (day, scope_type, scope_key, calls, tokens, est_cost_usd, blocked_calls)
                    VALUES (?, ?, ?, 1, ?, ?, 0)
                    ON CONFLICT(day, scope_type, scope_key) DO UPDATE SET
                        calls = calls + 1,
                        tokens = tokens + excluded.tokens,
                        est_cost_usd = est_cost_usd + excluded.est_cost_usd
                    """,
                    (day, s_type, s_key, safe_tokens, safe_cost),
                )

    def release(self, lease: QuotaLease | None) -> None:
        """幂等释放并发信号量，确保永不泄漏并发槽。"""
        if lease is None or lease.released:
            return
        with self._db_lock:
            if lease.released:
                return
            lease.released = True
            if lease.acquired_ip:
                ip_sem = self._ip_sems.get(lease.ip)
                if ip_sem is not None:
                    try:
                        ip_sem.release()
                    except ValueError:
                        pass
            if lease.acquired_global:
                try:
                    self._global_sem.release()
                except ValueError:
                    pass

    def get_status(self, ip: str) -> dict[str, Any]:
        """查询当前全站与访客按请求次数计算的剩余额度及降级状态。"""
        clean_ip = (ip or "unknown").strip()[:64] or "unknown"
        today = self._today()

        with self._db_lock, self._connect() as conn:
            g_row = self._get_daily_row(conn, today, "global", "global")
            ip_row = self._get_daily_row(conn, today, "ip", clean_ip)

        global_calls_rem = max(0, self.settings.quota_global_daily_calls - int(g_row["calls"]))
        token_cap = int(self.settings.quota_global_daily_tokens or 0)
        global_tokens_rem = max(0, token_cap - int(g_row["tokens"])) if token_cap > 0 else None
        visitor_rem = max(0, self.settings.quota_ip_daily_calls - int(ip_row["calls"]))

        degraded_reason: str | None = None
        if self.settings.llm_provider != "deterministic":
            if global_calls_rem <= 0 or (token_cap > 0 and (global_tokens_rem or 0) <= 0):
                degraded_reason = "今日全站实时大模型请求次数已达上限，当前已自动切换离线多步确定性引擎"
            elif visitor_rem <= 0:
                degraded_reason = "当前访客今日实时大模型请求次数已满，已自动切换离线多步确定性引擎"

        return {
            "day": today,
            "global_calls_used": int(g_row["calls"]),
            "global_calls_limit": self.settings.quota_global_daily_calls,
            "global_calls_remaining": global_calls_rem,
            "global_tokens_used": int(g_row["tokens"]),
            "global_tokens_limit": token_cap,
            "global_tokens_remaining": global_tokens_rem,
            "global_blocked_calls": int(g_row["blocked_calls"]),
            "est_cost_usd": round(float(g_row["est_cost_usd"]), 6),
            "visitor_calls_used": int(ip_row["calls"]),
            "visitor_calls_limit": self.settings.quota_ip_daily_calls,
            "visitor_calls_remaining": visitor_rem,
            "ip_per_minute_limit": self.settings.quota_ip_per_minute,
            "degraded_mode": degraded_reason is not None,
            "degraded_reason": degraded_reason,
            "limits": {
                "max_steps": self.settings.llm_max_steps,
                "max_output_tokens": self.settings.llm_max_output_tokens,
                "max_input_chars": self.settings.llm_max_input_chars,
                "global_concurrency": self.settings.quota_global_concurrency,
            },
        }
