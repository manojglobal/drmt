"""
execution/mpp_monitor.py — Async MPP Limit Order Lifecycle Manager.

Manages background monitoring, dynamic LTP chasing (5s OPTIDX / 30s OPTSTK),
manual limit modification, cancellation, and SQLite/Redis fill finalization
for DRMT's Plato-style Market Protection Pricing (MPP) exits.
"""

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

from core.engine import core_engine
from core.rate_limiter import MonitorRateLimiter
from database.db import get_db
from execution.mpp_brokers import (
    _mpp_call_claimed_var,
    _mpp_monitor_limiter_var,
    cancel_mpp_limit_order,
    fetch_mpp_live_ltp,
    get_mpp_order_status,
    modify_mpp_limit_order,
)
from execution.mpp_eligible import (
    build_position_key,
    classify_instrument_type,
    get_chase_interval_seconds,
    is_mpp_eligible,
    round_tick_price,
)
from logger.logger import logger_exit, logger_monitor
from models.schemas import Credential, Position
from settings import settings

logger = logging.getLogger("DRMT.MPPMonitor")


@dataclass
class _PendingMppEntry:
    user_id: int
    position: Position
    cred: Optional[Credential]
    position_key: str
    broker_order_id: str
    limit_price: float
    instrument_type: str
    chase_interval_sec: int
    auto_chase: bool = True
    status: str = "PENDING"
    modify_failures: int = 0
    reason: str = ""
    extra: Dict[str, Any] = field(default_factory=dict)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    task: Optional[asyncio.Task] = None
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    last_chase_at: float = field(default_factory=time.monotonic)


class MppMonitorManager:
    """Singleton coordinator for active async MPP exit monitors."""

    STATUS_POLL_INTERVAL: float = 1.0
    MAX_MODIFY_FAILURES: int = 5
    MAX_EVENT_HISTORY: int = 200

    def __init__(self) -> None:
        self._entries: Dict[str, _PendingMppEntry] = {}
        self._order_id_to_pos_key: Dict[str, str] = {}
        self._events: List[dict] = []
        self._event_seq: int = 0
        self._consumer_cursors: Dict[int, int] = {}
        self._cred_loader: Optional[Callable] = None
        self._rate_limit_per_min: float = float(getattr(settings, "MPP_MONITOR_RATE_LIMIT_PER_MIN", 60))
        self._rate_limiter = MonitorRateLimiter(self._rate_limit_per_min)

    def set_rate_limit(self, requests_per_minute: float) -> None:
        """Configures the global background order monitoring rate limit (requests/min across all brokers)."""
        self._rate_limit_per_min = max(0.0, float(requests_per_minute))
        self._rate_limiter.configure(self._rate_limit_per_min)

    def get_rate_limit(self) -> float:
        """Returns the active global background monitoring limit (requests/min across all brokers)."""
        return self._rate_limit_per_min

    def reset(self) -> None:
        """Cancels running tasks and resets in-memory state cleanly (primarily for isolated tests)."""
        for entry in list(self._entries.values()):
            if entry.task and not entry.task.done():
                entry.task.cancel()
        self._entries.clear()
        self._order_id_to_pos_key.clear()
        self._events.clear()
        self._event_seq = 0
        self._consumer_cursors.clear()
        self._cred_loader = None
        self._rate_limit_per_min = float(getattr(settings, "MPP_MONITOR_RATE_LIMIT_PER_MIN", 60))
        self._rate_limiter = MonitorRateLimiter(self._rate_limit_per_min)

    def _queue_event(self, user_id: int, event: dict) -> None:
        self._event_seq += 1
        payload = {"seq": self._event_seq, "user_id": user_id, **event}
        self._events.append(payload)
        if len(self._events) > self.MAX_EVENT_HISTORY:
            self._events = self._events[-self.MAX_EVENT_HISTORY:]

    def get_latest_event_seq(self) -> int:
        return self._event_seq

    def get_events_since(self, since_seq: int, user_id: Optional[int] = None) -> Tuple[List[dict], int]:
        """Non-destructively returns queued WS events newer than since_seq."""
        matched = [
            ev for ev in self._events
            if ev.get("seq", 0) > since_seq and (user_id is None or ev.get("user_id") == user_id)
        ]
        return matched, self._event_seq

    def drain_events(self, user_id: Optional[int] = None) -> List[dict]:
        """Pops and returns queued WS notifications for user_id (or all users if None)."""
        if user_id is None:
            drained = list(self._events)
            self._events.clear()
            return drained
        drained = [ev for ev in self._events if ev.get("user_id") == user_id]
        self._events = [ev for ev in self._events if ev.get("user_id") != user_id]
        return drained

    def get_events_for_consumer(self, consumer_id: int, user_id: Optional[int] = None) -> List[dict]:
        """Tracks per-WebSocket event cursors so multiple tabs receive every MPP notification."""
        if consumer_id not in self._consumer_cursors:
            if len(self._consumer_cursors) > 500:
                oldest_key = next(iter(self._consumer_cursors))
                del self._consumer_cursors[oldest_key]
            self._consumer_cursors[consumer_id] = self._event_seq
            return []
        since_seq = self._consumer_cursors[consumer_id]
        events, latest_seq = self.get_events_since(since_seq, user_id=user_id)
        self._consumer_cursors[consumer_id] = latest_seq
        return events

    def has_active_pending(self, pos: Position) -> bool:
        """Returns True if the given position already has an active PENDING MPP exit."""
        entry = self._entries.get(build_position_key(pos))
        return bool(entry and entry.status == "PENDING")

    def _find_entry(self, position_key: str = "", broker_order_id: str = "") -> Optional[_PendingMppEntry]:
        key = str(position_key or "").strip().upper()
        if key and key in self._entries:
            return self._entries[key]
        oid = str(broker_order_id or "").strip()
        if oid:
            mapped_key = self._order_id_to_pos_key.get(oid)
            if mapped_key and mapped_key in self._entries:
                return self._entries[mapped_key]
            for entry in self._entries.values():
                if entry.broker_order_id == oid:
                    return entry
        return None

    async def _resolve_credential(self, entry: _PendingMppEntry) -> Optional[Credential]:
        """Resolves a working broker Credential lazily when an entry was restored from DB."""
        if entry.cred is not None:
            return entry.cred

        if self._cred_loader is not None:
            loaded = self._cred_loader(entry.user_id, entry.position.broker, entry.position.client_id)
            if asyncio.iscoroutine(loaded):
                loaded = await loaded
            if loaded is not None:
                entry.cred = loaded
                return loaded

        broker_up = str(entry.position.broker or "").strip().upper()
        cid_raw = str(entry.position.client_id or "").strip()
        cid_up = cid_raw.upper()

        dyn_match: Dict[str, Any] = {}
        try:
            from credentials.dynamic_loader import get_dynamic_credentials
            dyn_val = get_dynamic_credentials(cid_raw) or get_dynamic_credentials(cid_up)
            if isinstance(dyn_val, dict):
                dyn_match = dict(dyn_val)
        except Exception:
            pass

        bc_dict: Dict[str, Any] = {}
        try:
            async with get_db() as db:
                db.row_factory = None
                cur = await db.execute(
                    """
                    SELECT id, broker, client_id, api_key, api_secret, totp_secret, password,
                           static_ip, fingerprint, status, token, token_updated_at, sid, base_url,
                           sub_account_id, public_key, refresh_token, mobile_number, mpin
                    FROM credentials
                    WHERE UPPER(client_id) = ?
                      AND (UPPER(broker) = ? OR ? = '')
                    LIMIT 1
                    """,
                    (cid_up, broker_up, broker_up),
                )
                row = await cur.fetchone()
                if row and cur.description:
                    bc_dict = {col[0]: row[idx] for idx, col in enumerate(cur.description)}
        except Exception as e:
            logger.debug(f"MPP credential DB lookup error for {broker_up}:{cid_up}: {e}")
            return None

        if not bc_dict and not dyn_match:
            return None

        cred = Credential(
            id=int(bc_dict.get("id") or 0),
            broker=str(bc_dict.get("broker") or dyn_match.get("broker") or entry.position.broker),
            client_id=str(bc_dict.get("client_id") or dyn_match.get("client_id") or entry.position.client_id),
            api_key=str(bc_dict.get("api_key") or dyn_match.get("api_key") or ""),
            api_secret=str(bc_dict.get("api_secret") or dyn_match.get("api_secret") or ""),
            totp_secret=str(bc_dict.get("totp_secret") or dyn_match.get("totp_secret") or ""),
            password=str(bc_dict.get("password") or dyn_match.get("password") or ""),
            static_ip=str(bc_dict.get("static_ip") or dyn_match.get("static_ip") or ""),
            fingerprint=str(bc_dict.get("fingerprint") or f"{entry.position.broker}:{entry.position.client_id}"),
            status=str(bc_dict.get("status") or "working"),
            token=str(bc_dict.get("token") or dyn_match.get("token") or ""),
            token_updated_at=bc_dict.get("token_updated_at"),
            sid=str(bc_dict.get("sid") or dyn_match.get("sid") or ""),
            base_url=str(bc_dict.get("base_url") or dyn_match.get("base_url") or ""),
            sub_account_id=str(bc_dict.get("sub_account_id") or dyn_match.get("sub_account_id") or ""),
            public_key=str(bc_dict.get("public_key") or dyn_match.get("public_key") or ""),
            refresh_token=str(bc_dict.get("refresh_token") or dyn_match.get("refresh_token") or ""),
            mobile_number=str(bc_dict.get("mobile_number") or dyn_match.get("mobile_number") or ""),
            mpin=str(bc_dict.get("mpin") or dyn_match.get("mpin") or ""),
        )
        entry.cred = cred
        return cred

    @staticmethod
    def _compute_realized_pnl(pos: Position, exit_price: float) -> float:
        """Computes realized exit PnL using live fill price while respecting signed/unsigned qty."""
        if pos.ltp > 0 and abs(exit_price - pos.ltp) < 0.01 and pos.pnl != 0:
            return round(float(pos.pnl), 2)
        if pos.avg_price > 0 and exit_price > 0 and pos.quantity != 0:
            qty = float(pos.quantity)
            if qty > 0 and str(pos.transaction_type or "").strip().upper() == "SELL":
                qty = -abs(qty)
            return round((exit_price - float(pos.avg_price)) * qty, 2)
        return round(float(pos.pnl or 0.0), 2)

    async def _cleanup_redis_position(self, pos: Position) -> None:
        """Prunes filled position from Redis live_positions snapshot."""
        try:
            if core_engine and getattr(core_engine, "redis_pool", None):
                raw_cache = await core_engine.redis_pool.get("live_positions")
                if raw_cache:
                    cached_list = json.loads(raw_cache)
                    filtered = [
                        p for p in cached_list
                        if p.get("id") != pos.id and not (
                            p.get("broker") == pos.broker
                            and p.get("client_id") == pos.client_id
                            and p.get("symbol") == pos.symbol
                        )
                    ]
                    await core_engine.redis_pool.set("live_positions", json.dumps(filtered), ex=30)
        except Exception as e:
            logger.debug(f"MPP Redis cleanup skipped: {e}")

    def _remove_entry_from_memory(self, entry: _PendingMppEntry) -> None:
        if self._entries.get(entry.position_key) is entry:
            del self._entries[entry.position_key]
        if self._order_id_to_pos_key.get(entry.broker_order_id) == entry.position_key:
            del self._order_id_to_pos_key[entry.broker_order_id]

    async def _finalize_traded(self, entry: _PendingMppEntry, traded_price: float) -> None:
        """Records confirmed broker fill into exited_positions and triggers UI/cache cleanup."""
        if entry.status != "PENDING":
            return

        pos = entry.position
        exit_price = round(
            float(traded_price) if traded_price and traded_price > 0
            else float(pos.ltp or pos.avg_price or entry.limit_price or 0.0),
            2,
        )
        pnl_val = self._compute_realized_pnl(pos, exit_price)

        async with get_db() as db:
            await db.execute(
                """
                UPDATE pending_mpp_orders
                SET status = 'EXECUTED',
                    traded_price = ?,
                    updated_at = datetime('now', 'localtime')
                WHERE broker_order_id = ? AND position_key = ? AND status = 'PENDING'
                """,
                (exit_price, entry.broker_order_id, entry.position_key),
            )
            await db.execute(
                """
                INSERT INTO exited_positions
                (position_id, broker, client_id, symbol, token, exchange, product_type,
                 order_type, transaction_type, quantity, avg_price, exit_price, pnl, exited_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now', 'localtime'))
                """,
                (
                    pos.id, pos.broker, pos.client_id, pos.symbol, pos.token, pos.exchange,
                    pos.product_type, "LIMIT", pos.transaction_type, pos.quantity,
                    pos.avg_price, exit_price, pnl_val,
                ),
            )
            await db.commit()

        from execution.engine import mark_position_as_exited
        mark_position_as_exited(pos)
        await self._cleanup_redis_position(pos)

        self._queue_event(
            entry.user_id,
            {
                "status": "EXECUTED",
                "position_id": pos.id,
                "position_key": entry.position_key,
                "broker": pos.broker,
                "client_id": pos.client_id,
                "symbol": pos.symbol,
                "broker_order_id": entry.broker_order_id,
                "limit_price": entry.limit_price,
                "traded_price": exit_price,
                "pnl": pnl_val,
                "message": f"MPP order filled @ ₹{exit_price:.2f}",
            },
        )
        entry.updated_at = time.time()
        self._remove_entry_from_memory(entry)
        entry.status = "EXECUTED"
        await logger_exit.info(
            f"✅ [MPP EXECUTED] {pos.broker}:{pos.client_id} {pos.symbol} "
            f"order={entry.broker_order_id} @ ₹{exit_price:.2f} (PnL ₹{pnl_val:.2f})"
        )

    async def _finalize_cancelled(self, entry: _PendingMppEntry, reason: str) -> None:
        """Marks pending order cancelled so the open position becomes actionable in Running again."""
        if entry.status != "PENDING":
            return

        async with get_db() as db:
            await db.execute(
                """
                UPDATE pending_mpp_orders
                SET status = 'CANCELLED',
                    reason = ?,
                    updated_at = datetime('now', 'localtime')
                WHERE broker_order_id = ? AND position_key = ? AND status = 'PENDING'
                """,
                (reason, entry.broker_order_id, entry.position_key),
            )
            await db.commit()

        pos = entry.position
        self._queue_event(
            entry.user_id,
            {
                "status": "CANCELLED",
                "position_id": pos.id,
                "position_key": entry.position_key,
                "broker": pos.broker,
                "client_id": pos.client_id,
                "symbol": pos.symbol,
                "broker_order_id": entry.broker_order_id,
                "limit_price": entry.limit_price,
                "reason": reason,
                "message": f"MPP order cancelled: {reason}",
            },
        )
        entry.reason = reason
        entry.updated_at = time.time()
        self._remove_entry_from_memory(entry)
        entry.status = "CANCELLED"
        await logger_exit.warn(
            f"🚫 [MPP CANCELLED] {pos.broker}:{pos.client_id} {pos.symbol} "
            f"order={entry.broker_order_id} ({reason})"
        )

    async def register_and_start(
        self,
        user_id: int,
        pos: Position,
        cred: Optional[Credential],
        broker_order_id: str,
        limit_price: float,
        auto_chase: bool = True,
    ) -> _PendingMppEntry:
        """Persists a newly placed MPP limit order and launches its async monitor loop."""
        pos_key = build_position_key(pos)
        inst_type = classify_instrument_type(pos)
        chase_interval = get_chase_interval_seconds(inst_type)
        clean_limit = round_tick_price(limit_price or pos.ltp or pos.avg_price or 0.05)

        prev = self._entries.get(pos_key)
        if prev and prev.task and not prev.task.done():
            prev.task.cancel()

        entry = _PendingMppEntry(
            user_id=user_id,
            position=pos.model_copy(),
            cred=cred,
            position_key=pos_key,
            broker_order_id=str(broker_order_id),
            limit_price=clean_limit,
            instrument_type=inst_type,
            chase_interval_sec=chase_interval,
            auto_chase=bool(auto_chase),
        )

        async with get_db() as db:
            await db.execute(
                """
                UPDATE pending_mpp_orders
                SET status = 'SUPERSEDED', updated_at = datetime('now', 'localtime')
                WHERE position_key = ? AND status = 'PENDING'
                """,
                (pos_key,),
            )
            await db.execute(
                """
                INSERT INTO pending_mpp_orders
                (user_id, position_id, position_key, broker, client_id, symbol, token, exchange,
                 product_type, transaction_type, quantity, avg_price, instrument_type,
                 broker_order_id, limit_price, status, auto_chase, chase_interval_sec)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', ?, ?)
                """,
                (
                    user_id, pos.id, pos_key, pos.broker, pos.client_id, pos.symbol,
                    pos.token, pos.exchange, pos.product_type, pos.transaction_type,
                    pos.quantity, pos.avg_price, inst_type, entry.broker_order_id,
                    clean_limit, 1 if entry.auto_chase else 0, chase_interval,
                ),
            )
            await db.commit()

        self._entries[pos_key] = entry
        self._order_id_to_pos_key[entry.broker_order_id] = pos_key
        entry.task = asyncio.create_task(
            self._monitor_loop(entry),
            name=f"mpp_monitor_{pos.broker}_{pos.client_id}_{entry.broker_order_id}",
        )
        await logger_monitor.info(
            f"⏳ [MPP MONITOR STARTED] {pos.broker}:{pos.client_id} {pos.symbol} "
            f"({inst_type}, chase={chase_interval}s) limit=₹{clean_limit:.2f} order={entry.broker_order_id}"
        )
        return entry

    async def _call_with_monitor_rate_limit(self, coro_factory: Callable[[], Any]) -> Any:
        """Ensures each background status/modify step consumes a global rate-limit slot even if mocked."""
        claimed = [False]
        token = _mpp_call_claimed_var.set(claimed)
        try:
            res = await coro_factory()
        finally:
            _mpp_call_claimed_var.reset(token)
        if not claimed[0]:
            await self._rate_limiter.acquire()
        return res

    async def _monitor_loop(self, entry: _PendingMppEntry) -> None:
        """Background 1s status poll + 5s/30s live-LTP modify loop under global 60 req/min rate limit."""
        lim_token = _mpp_monitor_limiter_var.set(self._rate_limiter)
        extra_backoff_sec = 0.0
        try:
            while entry.status == "PENDING":
                sleep_dur = self.STATUS_POLL_INTERVAL + extra_backoff_sec
                extra_backoff_sec = 0.0
                await asyncio.sleep(sleep_dur)
                await self._rate_limiter.wait_ready()

                async with entry.lock:
                    if entry.status != "PENDING":
                        break

                    cred = await self._resolve_credential(entry)
                    if cred is None:
                        continue

                    status_res = await self._call_with_monitor_rate_limit(
                        lambda: get_mpp_order_status(
                            entry.position, cred, entry.broker_order_id, entry.extra
                        )
                    )
                    if status_res.get("extra"):
                        entry.extra.update(status_res["extra"])

                    if status_res.get("rate_limited"):
                        extra_backoff_sec = 2.0
                        await logger_monitor.warn(
                            f"⏳ [MPP RATE LIMIT] {entry.position.broker}:{entry.position.client_id} "
                            f"{entry.position.symbol} status throttled — backing off briefly"
                        )
                        continue

                    state = str(status_res.get("state") or "OPEN").upper()
                    if state == "TRADED":
                        await self._finalize_traded(entry, float(status_res.get("traded_price") or 0.0))
                        return
                    if state == "CANCELLED":
                        await self._finalize_cancelled(
                            entry, str(status_res.get("reason") or "Cancelled on broker")
                        )
                        return

                    if state != "OPEN" or not entry.auto_chase:
                        continue

                    now_mono = time.monotonic()
                    if (now_mono - entry.last_chase_at) < entry.chase_interval_sec:
                        continue
                    entry.last_chase_at = now_mono

                    live_ltp = await fetch_mpp_live_ltp(
                        entry.position, cred, fallback_ltp=entry.position.ltp
                    )
                    if live_ltp <= 0:
                        continue

                    target_price = round_tick_price(live_ltp)
                    if abs(target_price - entry.limit_price) < 0.01:
                        continue

                    mod_res = await self._call_with_monitor_rate_limit(
                        lambda: modify_mpp_limit_order(
                            entry.position, cred, entry.broker_order_id, target_price, entry.extra
                        )
                    )
                    if mod_res.get("success"):
                        async with get_db() as db:
                            await db.execute(
                                """
                                UPDATE pending_mpp_orders
                                SET limit_price = ?, modify_failures = 0, reason = '',
                                    updated_at = datetime('now', 'localtime')
                                WHERE broker_order_id = ? AND position_key = ? AND status = 'PENDING'
                                """,
                                (target_price, entry.broker_order_id, entry.position_key),
                            )
                            await db.commit()
                        entry.limit_price = target_price
                        entry.modify_failures = 0
                        entry.reason = ""
                        entry.updated_at = time.time()
                        await logger_monitor.info(
                            f"🔄 [MPP CHASE] {entry.position.broker}:{entry.position.client_id} "
                            f"{entry.position.symbol} limit → ₹{target_price:.2f}"
                        )
                        continue

                    if mod_res.get("rate_limited"):
                        extra_backoff_sec = 2.0
                        await logger_monitor.warn(
                            f"⏳ [MPP CHASE RATE LIMIT] {entry.position.broker}:{entry.position.client_id} "
                            f"{entry.position.symbol} modify throttled — preserving auto-chase"
                        )
                        continue

                    # Modify failed — verify whether the order filled or cancelled mid-flight
                    check_res = await self._call_with_monitor_rate_limit(
                        lambda: get_mpp_order_status(
                            entry.position, cred, entry.broker_order_id, entry.extra
                        )
                    )
                    if check_res.get("extra"):
                        entry.extra.update(check_res["extra"])
                    if check_res.get("rate_limited"):
                        extra_backoff_sec = 2.0
                        continue
                    check_state = str(check_res.get("state") or "").upper()
                    if check_state == "TRADED":
                        await self._finalize_traded(entry, float(check_res.get("traded_price") or 0.0))
                        return
                    if check_state == "CANCELLED":
                        await self._finalize_cancelled(
                            entry,
                            str(check_res.get("reason") or mod_res.get("message") or "Cancelled"),
                        )
                        return

                    entry.modify_failures += 1
                    entry.reason = str(mod_res.get("message") or "Modify failed")
                    stop_chase = entry.modify_failures >= self.MAX_MODIFY_FAILURES
                    if stop_chase:
                        entry.auto_chase = False
                    async with get_db() as db:
                        await db.execute(
                            """
                            UPDATE pending_mpp_orders
                            SET modify_failures = ?, auto_chase = ?, reason = ?,
                                updated_at = datetime('now', 'localtime')
                            WHERE broker_order_id = ? AND position_key = ? AND status = 'PENDING'
                            """,
                            (
                                entry.modify_failures,
                                1 if entry.auto_chase else 0,
                                entry.reason,
                                entry.broker_order_id,
                                entry.position_key,
                            ),
                        )
                        await db.commit()
                    if stop_chase:
                        await logger_monitor.warn(
                            f"⏸️ [MPP CHASE PAUSED] {entry.position.symbol} ({entry.broker_order_id}): "
                            f"{self.MAX_MODIFY_FAILURES} modify failures — status polling continues"
                        )
        except asyncio.CancelledError:
            return
        except Exception as e:
            await logger_monitor.error(
                f"❌ [MPP MONITOR CRASH] {entry.position.symbol} ({entry.broker_order_id}): {e}"
            )
        finally:
            _mpp_monitor_limiter_var.reset(lim_token)

    def enrich_positions(self, positions: List[Position]) -> List[Position]:
        """Attaches live MPP eligibility & pending state to Chronos positions before WS push."""
        for pos in positions:
            pos_key = build_position_key(pos)
            pos.mpp_eligible = is_mpp_eligible(pos)
            pos.order_mode = "LIMIT" if pos.mpp_eligible else "MARKET"

            entry = self._entries.get(pos_key)
            if entry and entry.status == "PENDING":
                entry.position = pos.model_copy()
                pos.mpp_status = "PENDING"
                pos.broker_order_id = entry.broker_order_id
                pos.limit_price = entry.limit_price
                pos.auto_chase = entry.auto_chase
                pos.order_mode = "LIMIT"
            else:
                pos.mpp_status = ""
                pos.broker_order_id = ""
                pos.limit_price = 0.0
        return positions

    def get_pending_orders(self, user_id: Optional[int] = None) -> List[dict]:
        """Returns active pending MPP orders formatted for UI rendering and modal editing."""
        items: List[dict] = []
        for entry in sorted(self._entries.values(), key=lambda e: e.created_at, reverse=True):
            if entry.status != "PENDING":
                continue
            if user_id is not None and entry.user_id != user_id:
                continue
            pos = entry.position
            items.append({
                "user_id": entry.user_id,
                "position_id": pos.id,
                "position_key": entry.position_key,
                "broker": pos.broker,
                "client_id": pos.client_id,
                "symbol": pos.symbol,
                "token": pos.token,
                "exchange": pos.exchange,
                "product_type": pos.product_type,
                "transaction_type": pos.transaction_type,
                "quantity": pos.quantity,
                "avg_price": pos.avg_price,
                "ltp": pos.ltp,
                "pnl": pos.pnl,
                "instrument_type": entry.instrument_type,
                "broker_order_id": entry.broker_order_id,
                "limit_price": entry.limit_price,
                "status": entry.status,
                "auto_chase": entry.auto_chase,
                "chase_interval_sec": entry.chase_interval_sec,
                "modify_failures": entry.modify_failures,
                "reason": entry.reason,
                "created_at": entry.created_at,
                "updated_at": entry.updated_at,
            })
        return items

    async def update_limit_price(
        self,
        position_key: str,
        broker_order_id: str,
        new_price: float,
        cred: Optional[Credential] = None,
        auto_chase: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """Synchronously modifies broker limit price first, then updates state & DB (Plato flow)."""
        entry = self._find_entry(position_key, broker_order_id)
        if not entry or entry.status != "PENDING":
            return {
                "success": False,
                "status": "NOT_FOUND",
                "message": "Pending MPP order not found or already closed.",
            }

        target_price = round_tick_price(new_price)
        if target_price <= 0:
            return {
                "success": False,
                "status": "INVALID",
                "message": "Limit price must be greater than zero.",
            }

        async with entry.lock:
            if entry.status != "PENDING":
                return {
                    "success": False,
                    "status": entry.status,
                    "message": "Pending MPP order already closed.",
                }

            active_cred = cred or await self._resolve_credential(entry)
            if active_cred is None:
                return {
                    "success": False,
                    "status": "PENDING",
                    "message": "No active working credential found for this broker account.",
                }
            entry.cred = active_cred

            mod_res = await modify_mpp_limit_order(
                entry.position, active_cred, entry.broker_order_id, target_price, entry.extra
            )
            if mod_res.get("success"):
                new_auto_chase = entry.auto_chase if auto_chase is None else bool(auto_chase)
                async with get_db() as db:
                    await db.execute(
                        """
                        UPDATE pending_mpp_orders
                        SET limit_price = ?, auto_chase = ?, modify_failures = 0, reason = '',
                            updated_at = datetime('now', 'localtime')
                        WHERE broker_order_id = ? AND position_key = ? AND status = 'PENDING'
                        """,
                        (
                            target_price,
                            1 if new_auto_chase else 0,
                            entry.broker_order_id,
                            entry.position_key,
                        ),
                    )
                    await db.commit()

                entry.limit_price = target_price
                entry.modify_failures = 0
                entry.reason = ""
                entry.last_chase_at = time.monotonic()
                entry.updated_at = time.time()
                entry.auto_chase = new_auto_chase

                self._queue_event(
                    entry.user_id,
                    {
                        "status": "UPDATED",
                        "position_id": entry.position.id,
                        "position_key": entry.position_key,
                        "broker": entry.position.broker,
                        "client_id": entry.position.client_id,
                        "symbol": entry.position.symbol,
                        "broker_order_id": entry.broker_order_id,
                        "limit_price": entry.limit_price,
                        "auto_chase": entry.auto_chase,
                        "message": f"Limit updated to ₹{entry.limit_price:.2f}",
                    },
                )
                return {
                    "success": True,
                    "status": "PENDING",
                    "broker_order_id": entry.broker_order_id,
                    "position_key": entry.position_key,
                    "limit_price": entry.limit_price,
                    "auto_chase": entry.auto_chase,
                    "message": f"Limit price updated to ₹{entry.limit_price:.2f}",
                }

            # Broker rejected modification — inspect actual broker order status
            status_res = await get_mpp_order_status(
                entry.position, active_cred, entry.broker_order_id, entry.extra
            )
            if status_res.get("extra"):
                entry.extra.update(status_res["extra"])
            st = str(status_res.get("state") or "").upper()
            if st == "TRADED":
                fill_price = float(status_res.get("traded_price") or entry.limit_price or 0.0)
                await self._finalize_traded(entry, fill_price)
                return {
                    "success": False,
                    "status": "EXECUTED",
                    "traded_price": fill_price,
                    "message": f"Order already executed @ ₹{fill_price:.2f}",
                }
            if st == "CANCELLED":
                reason = str(status_res.get("reason") or mod_res.get("message") or "Cancelled on broker")
                await self._finalize_cancelled(entry, reason)
                return {
                    "success": False,
                    "status": "CANCELLED",
                    "message": f"Order already cancelled: {reason}",
                }

            return {
                "success": False,
                "status": "PENDING",
                "message": str(mod_res.get("message") or "Broker rejected limit modification"),
            }

    async def cancel_order(
        self,
        position_key: str,
        broker_order_id: str,
        cred: Optional[Credential] = None,
    ) -> Dict[str, Any]:
        """Synchronously cancels an open MPP limit order on the broker and unlocks the position."""
        entry = self._find_entry(position_key, broker_order_id)
        if not entry or entry.status != "PENDING":
            return {
                "success": False,
                "status": "NOT_FOUND",
                "message": "Pending MPP order not found or already closed.",
            }

        async with entry.lock:
            if entry.status != "PENDING":
                return {
                    "success": False,
                    "status": entry.status,
                    "message": "Pending MPP order already closed.",
                }

            active_cred = cred or await self._resolve_credential(entry)
            if active_cred is None:
                return {
                    "success": False,
                    "status": "PENDING",
                    "message": "No active working credential found for this broker account.",
                }
            entry.cred = active_cred

            can_res = await cancel_mpp_limit_order(
                entry.position, active_cred, entry.broker_order_id, entry.extra
            )
            if can_res.get("success"):
                if entry.task and not entry.task.done() and entry.task is not asyncio.current_task():
                    entry.task.cancel()
                await self._finalize_cancelled(entry, "Cancelled by user")
                return {
                    "success": True,
                    "status": "CANCELLED",
                    "broker_order_id": entry.broker_order_id,
                    "position_key": entry.position_key,
                    "message": "Pending MPP order cancelled",
                }

            status_res = await get_mpp_order_status(
                entry.position, active_cred, entry.broker_order_id, entry.extra
            )
            if status_res.get("extra"):
                entry.extra.update(status_res["extra"])
            st = str(status_res.get("state") or "").upper()
            if st == "TRADED":
                fill_price = float(status_res.get("traded_price") or entry.limit_price or 0.0)
                await self._finalize_traded(entry, fill_price)
                return {
                    "success": False,
                    "status": "EXECUTED",
                    "traded_price": fill_price,
                    "message": f"Cannot cancel: order already executed @ ₹{fill_price:.2f}",
                }
            if st == "CANCELLED":
                reason = str(status_res.get("reason") or "Already cancelled")
                if entry.task and not entry.task.done() and entry.task is not asyncio.current_task():
                    entry.task.cancel()
                await self._finalize_cancelled(entry, reason)
                return {
                    "success": True,
                    "status": "CANCELLED",
                    "broker_order_id": entry.broker_order_id,
                    "position_key": entry.position_key,
                    "message": f"Order already cancelled: {reason}",
                }

            return {
                "success": False,
                "status": "PENDING",
                "message": str(can_res.get("message") or "Broker rejected cancellation"),
            }

    async def restore_pending_monitors(self, cred_loader: Optional[Callable] = None) -> int:
        """Restores any PENDING MPP orders persisted across a server restart."""
        if cred_loader is not None:
            self._cred_loader = cred_loader

        rows: List[Tuple] = []
        async with get_db() as db:
            cur = await db.execute(
                """
                SELECT user_id, position_id, position_key, broker, client_id, symbol,
                       token, exchange, product_type, transaction_type, quantity, avg_price,
                       instrument_type, broker_order_id, limit_price, auto_chase,
                       chase_interval_sec, modify_failures
                FROM pending_mpp_orders
                WHERE status = 'PENDING'
                """
            )
            rows = await cur.fetchall()

        restored = 0
        for row in rows:
            (
                user_id, position_id, position_key, broker, client_id, symbol,
                token, exchange, product_type, transaction_type, quantity, avg_price,
                inst_type, broker_order_id, limit_price, auto_chase,
                chase_interval_sec, modify_failures,
            ) = row

            if position_key in self._entries:
                continue

            pos = Position(
                id=str(position_id),
                broker=str(broker),
                client_id=str(client_id),
                symbol=str(symbol),
                token=str(token or ""),
                exchange=str(exchange or ""),
                product_type=str(product_type or ""),
                order_type="LIMIT",
                transaction_type=str(transaction_type or ""),
                quantity=int(quantity or 0),
                avg_price=float(avg_price or 0.0),
                ltp=float(limit_price or avg_price or 0.0),
                pnl=0.0,
                mpp_status="PENDING",
                broker_order_id=str(broker_order_id),
                limit_price=float(limit_price or 0.0),
                order_mode="LIMIT",
                mpp_eligible=True,
                auto_chase=bool(auto_chase),
            )
            entry = _PendingMppEntry(
                user_id=int(user_id or 1),
                position=pos,
                cred=None,
                position_key=str(position_key),
                broker_order_id=str(broker_order_id),
                limit_price=float(limit_price or 0.0),
                instrument_type=str(inst_type or classify_instrument_type(pos)),
                chase_interval_sec=int(chase_interval_sec or get_chase_interval_seconds(inst_type)),
                auto_chase=bool(auto_chase),
                modify_failures=int(modify_failures or 0),
            )
            self._entries[entry.position_key] = entry
            self._order_id_to_pos_key[entry.broker_order_id] = entry.position_key
            entry.task = asyncio.create_task(
                self._monitor_loop(entry),
                name=f"mpp_restore_{broker}_{client_id}_{broker_order_id}",
            )
            restored += 1

        if restored:
            await logger_monitor.info(f"🔄 Restored {restored} pending MPP monitor(s) from database.")
        return restored

    async def stop_all(self) -> None:
        """Cancels all active monitor loops cleanly on shutdown without altering DB state."""
        tasks = [entry.task for entry in self._entries.values() if entry.task and not entry.task.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


mpp_monitor = MppMonitorManager()
