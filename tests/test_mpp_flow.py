"""
tests/test_mpp_flow.py — Unit and integration tests for async MPP flow & edit controls.
"""

import asyncio
import base64
from datetime import datetime
import json
from pathlib import Path
from unittest.mock import AsyncMock, patch
import unittest
import zlib

from aiohttp import web
from aiohttp.test_utils import AioHTTPTestCase

from api.routes import routes as api_routes
from database.db import get_db
import execution.engine as exec_engine
from execution.mpp_eligible import (
    build_position_key,
    classify_instrument_type,
    get_chase_interval_seconds,
    is_mpp_eligible,
    round_tick_price,
)
from execution.mpp_monitor import mpp_monitor
from execution.payload_master import PayloadMaster
from models.schemas import Credential, Position, User
from tests.helpers import isolated_log_dir, isolated_test_db, suppress_email_notifications


def _pos(**overrides) -> Position:
    defaults = dict(
        id="pos-1",
        broker="AXIS DIRECT",
        client_id="AX100",
        symbol="NIFTY26NOV24500CE",
        token="12345",
        exchange="NFO",
        product_type="NRML",
        order_type="MARKET",
        transaction_type="BUY",
        quantity=75,
        avg_price=100.0,
        ltp=125.0,
        pnl=1875.0,
    )
    defaults.update(overrides)
    return Position(**defaults)


def _cred(**overrides) -> Credential:
    defaults = dict(
        id=1,
        broker="AXIS DIRECT",
        client_id="AX100",
        api_key="k",
        api_secret="s",
        totp_secret="TOTP",
        password="p",
        static_ip="",
        fingerprint="AXIS DIRECT:AX100",
        status="working",
        token="tok123",
    )
    defaults.update(overrides)
    return Credential(**defaults)


class TestMppEligibilityAndPayloads(unittest.TestCase):
    """Covers Rule A2 eligibility classification, tick rounding, and all 6 LIMIT payloads."""

    def test_tick_rounding_and_chase_intervals(self):
        self.assertEqual(round_tick_price(123.42), 123.4)
        self.assertEqual(round_tick_price(123.43), 123.45)
        self.assertEqual(round_tick_price(0.01), 0.05)
        self.assertEqual(round_tick_price(0), 0.0)
        self.assertEqual(get_chase_interval_seconds("OPTIDX"), 5)
        self.assertEqual(get_chase_interval_seconds("OPTSTK"), 30)

    def test_rule_a2_eligibility_matrix(self):
        # Index options eligible only on Axis Direct & Kotak Neo
        for broker in ("AXIS DIRECT", "KOTAK NEO"):
            self.assertTrue(
                is_mpp_eligible(_pos(broker=broker, symbol="NIFTY26NOV24500CE")),
                f"OPTIDX should be MPP-eligible on {broker}",
            )
            self.assertTrue(
                is_mpp_eligible(_pos(broker=broker, symbol="BANKNIFTY26D0352000PE")),
                f"Weekly OPTIDX should be MPP-eligible on {broker}",
            )

        for broker in ("FLATTRADE", "ALICE BLUE", "FYERS", "MSTOCK"):
            self.assertFalse(
                is_mpp_eligible(_pos(broker=broker, symbol="NIFTY26NOV24500CE")),
                f"OPTIDX must stay standard Market exit on {broker}",
            )

        # Stock options eligible across ALL 6 brokers
        for broker in ("AXIS DIRECT", "KOTAK NEO", "FLATTRADE", "ALICE BLUE", "FYERS", "MSTOCK"):
            self.assertTrue(
                is_mpp_eligible(_pos(broker=broker, symbol="RELIANCE26DEC1400CE")),
                f"OPTSTK should be MPP-eligible on {broker}",
            )

        # Equity and Futures never use MPP
        self.assertEqual(classify_instrument_type(_pos(symbol="WIPRO-EQ", exchange="NSE")), "EQUITY")
        self.assertFalse(is_mpp_eligible(_pos(broker="AXIS DIRECT", symbol="WIPRO-EQ", exchange="NSE")))
        self.assertEqual(classify_instrument_type(_pos(symbol="NIFTY26NOVFUT")), "FUTIDX")
        self.assertFalse(is_mpp_eligible(_pos(broker="AXIS DIRECT", symbol="NIFTY26NOVFUT")))

    def test_payload_master_limit_vs_market(self):
        pos = _pos(broker="AXIS DIRECT", symbol="RELIANCE26DEC1400CE", exchange="NFO", product_type="NRML")
        cred = _cred(broker="AXIS DIRECT")

        # Default EQ Market sends orderPrice=0.0 while MPP FO Limit sets exact rounded orderPrice
        eq_axis = PayloadMaster.build_axis_payload(
            _pos(broker="AXIS DIRECT", symbol="WIPRO-EQ", exchange="NSE", product_type="CNC"),
            cred,
        )
        self.assertEqual(eq_axis["orderType"], "RL")
        self.assertEqual(float(eq_axis["orderPrice"]), 0.0)

        # MPP Limit payloads across all 6 brokers
        lim_axis = PayloadMaster.build_axis_payload(pos, cred, limit_price=145.65)
        self.assertEqual(lim_axis["orderType"], "RL")
        self.assertEqual(float(lim_axis["orderPrice"]), 145.65)

        mkt_kotak = json.loads(PayloadMaster.build_kotak_payload(
            _pos(broker="KOTAK NEO", symbol="NIFTY26NOV24500CE"),
        )["jData"])
        self.assertEqual(mkt_kotak["pt"], "MKT")

        lim_kotak = json.loads(PayloadMaster.build_kotak_payload(
            _pos(broker="KOTAK NEO", symbol="NIFTY26NOV24500CE"),
            limit_price=145.65,
            force_limit=True,
        )["jData"])
        self.assertEqual(lim_kotak["pt"], "L")
        self.assertEqual(float(lim_kotak["pr"]), 145.65)

        lim_ft = PayloadMaster.build_flattrade_payload(
            _pos(broker="FLATTRADE", symbol="RELIANCE26DEC1400CE"),
            _cred(broker="FLATTRADE"),
            limit_price=145.65,
            force_limit=True,
        )
        self.assertEqual(lim_ft["prctyp"], "LMT")
        self.assertEqual(float(lim_ft["prc"]), 145.65)

        lim_ab_web = PayloadMaster.build_alice_web_payload(
            _pos(broker="ALICE BLUE", symbol="RELIANCE26DEC1400CE"),
            _cred(broker="ALICE BLUE"),
            limit_price=145.65,
            force_limit=True,
        )
        self.assertEqual(float(lim_ab_web[0]["price"]), 145.65)
        self.assertEqual(lim_ab_web[0]["priceType"], "LMT")

        lim_ab_sdk = PayloadMaster.build_alice_sdk_payload(
            _pos(broker="ALICE BLUE", symbol="RELIANCE26DEC1400CE"),
            _cred(broker="ALICE BLUE"),
            limit_price=145.65,
        )
        self.assertEqual(lim_ab_sdk[0]["orderType"], "LIMIT")
        self.assertEqual(float(lim_ab_sdk[0]["price"]), 145.65)

        lim_fyers = PayloadMaster.build_fyers_payload(
            _pos(broker="FYERS", symbol="NSE:RELIANCE26DEC1400CE"),
            limit_price=145.65,
            force_limit=True,
        )
        self.assertEqual(lim_fyers["type"], 1)
        self.assertEqual(lim_fyers["limitPrice"], 145.65)

        lim_mstock = PayloadMaster.build_mstock_payload(
            _pos(broker="MSTOCK", symbol="RELIANCE26DEC1400CE"),
            "RELIANCE26DEC1400CE",
            limit_price=145.65,
            force_limit=True,
        )
        self.assertEqual(lim_mstock["ordertype"], "LIMIT")
        self.assertEqual(float(lim_mstock["price"]), 145.65)


class TestMppMonitorAndEngine(unittest.IsolatedAsyncioTestCase):
    """Covers monitor lifecycle, auto-chase, manual edit/cancel, and mass_exit routing."""

    async def asyncSetUp(self):
        mpp_monitor.reset()
        mpp_monitor.STATUS_POLL_INTERVAL = 0.01
        mpp_monitor.set_rate_limit(0)
        if hasattr(exec_engine, "_recent_exits"):
            exec_engine._recent_exits.clear()

    async def asyncTearDown(self):
        mpp_monitor.reset()
        mpp_monitor.STATUS_POLL_INTERVAL = 1.0

    async def test_monitor_polls_and_finalizes_traded_fill(self):
        pos = _pos(id="p-fill", client_id="AX_FILL", symbol="NIFTY26NOV24500CE", ltp=125.0)
        cred = _cred(client_id="AX_FILL")
        calls = 0

        async def fake_status(p, c, oid, extra=None):
            nonlocal calls
            calls += 1
            if calls == 1:
                return {"state": "OPEN", "traded_price": 0.0, "reason": "", "extra": {"omsOrderSerialNumber": "1"}}
            return {"state": "TRADED", "traded_price": 128.4, "reason": "", "extra": {}}

        async with isolated_log_dir(), suppress_email_notifications(), isolated_test_db():
            with patch("execution.mpp_monitor.get_mpp_order_status", side_effect=fake_status):
                entry = await mpp_monitor.register_and_start(
                    user_id=1,
                    pos=pos,
                    cred=cred,
                    broker_order_id="AX_ORD_1",
                    limit_price=125.0,
                    auto_chase=False,
                )
                for _ in range(50):
                    if entry.status != "PENDING":
                        break
                    await asyncio.sleep(0.015)

                self.assertEqual(entry.status, "EXECUTED")
                self.assertFalse(mpp_monitor.has_active_pending(pos))
                self.assertTrue(exec_engine.is_recently_exited(pos))

                events = mpp_monitor.drain_events(user_id=1)
                self.assertTrue(any(ev["status"] == "EXECUTED" and ev["traded_price"] == 128.4 for ev in events))

                async with get_db() as db:
                    cur = await db.execute(
                        "SELECT status, traded_price FROM pending_mpp_orders WHERE broker_order_id = ?",
                        ("AX_ORD_1",),
                    )
                    row = await cur.fetchone()
                    self.assertEqual(row[0], "EXECUTED")
                    self.assertEqual(row[1], 128.4)

                    cur2 = await db.execute(
                        "SELECT order_type, exit_price FROM exited_positions WHERE position_id = ?",
                        ("p-fill",),
                    )
                    ex_row = await cur2.fetchone()
                    self.assertEqual(ex_row[0], "LIMIT")
                    self.assertEqual(ex_row[1], 128.4)

    async def test_manual_update_limit_pin_and_cancel(self):
        pos = _pos(id="p-edit", client_id="AX_EDIT", symbol="NIFTY26NOV24500PE", ltp=140.0)
        cred = _cred(client_id="AX_EDIT")

        async def stay_open(p, c, oid, extra=None):
            return {"state": "OPEN", "traded_price": 0.0, "reason": "", "extra": {}}

        async with isolated_log_dir(), suppress_email_notifications(), isolated_test_db():
            with (
                patch("execution.mpp_monitor.get_mpp_order_status", side_effect=stay_open),
                patch("execution.mpp_monitor.modify_mpp_limit_order", new_callable=AsyncMock, return_value={"success": True, "message": "OK"}) as mock_mod,
                patch("execution.mpp_monitor.cancel_mpp_limit_order", new_callable=AsyncMock, return_value={"success": True, "message": "OK"}) as mock_can,
            ):
                entry = await mpp_monitor.register_and_start(
                    user_id=1,
                    pos=pos,
                    cred=cred,
                    broker_order_id="AX_ORD_2",
                    limit_price=140.0,
                    auto_chase=True,
                )
                key = build_position_key(pos)

                enriched = mpp_monitor.enrich_positions([pos.model_copy()])
                self.assertEqual(enriched[0].mpp_status, "PENDING")
                self.assertEqual(enriched[0].limit_price, 140.0)

                upd = await mpp_monitor.update_limit_price(
                    position_key=key,
                    broker_order_id="AX_ORD_2",
                    new_price=144.73,
                    cred=cred,
                    auto_chase=False,
                )
                self.assertTrue(upd["success"])
                self.assertEqual(upd["limit_price"], 144.75)
                self.assertFalse(upd["auto_chase"])
                mock_mod.assert_awaited_once()

                can = await mpp_monitor.cancel_order(
                    position_key=key,
                    broker_order_id="AX_ORD_2",
                    cred=cred,
                )
                self.assertTrue(can["success"])
                self.assertEqual(can["status"], "CANCELLED")
                mock_can.assert_awaited_once()
                self.assertEqual(entry.status, "CANCELLED")
                self.assertFalse(mpp_monitor.has_active_pending(pos))
                self.assertFalse(exec_engine.is_recently_exited(pos))

    async def test_update_limit_handles_fill_during_modify(self):
        pos = _pos(id="p-race", client_id="KT_RACE", broker="KOTAK NEO", symbol="NIFTY26NOV24500CE", ltp=110.0)
        cred = _cred(broker="KOTAK NEO", client_id="KT_RACE")

        async with isolated_log_dir(), suppress_email_notifications(), isolated_test_db():
            with (
                patch("execution.mpp_monitor.get_mpp_order_status", new_callable=AsyncMock, return_value={"state": "TRADED", "traded_price": 111.5, "reason": "", "extra": {}}),
                patch("execution.mpp_monitor.modify_mpp_limit_order", new_callable=AsyncMock, return_value={"success": False, "message": "Order already executed"}),
            ):
                entry = await mpp_monitor.register_and_start(
                    user_id=1,
                    pos=pos,
                    cred=cred,
                    broker_order_id="KT_ORD_9",
                    limit_price=110.0,
                    auto_chase=False,
                )
                if entry.task:
                    entry.task.cancel()
                res = await mpp_monitor.update_limit_price(
                    position_key=build_position_key(pos),
                    broker_order_id="KT_ORD_9",
                    new_price=112.0,
                    cred=cred,
                )
                self.assertFalse(res["success"])
                self.assertEqual(res["status"], "EXECUTED")
                self.assertEqual(res["traded_price"], 111.5)
                self.assertFalse(mpp_monitor.has_active_pending(pos))

    async def test_auto_chase_and_restore_pending_monitors(self):
        pos = _pos(id="p-chase", client_id="AX_CHASE", symbol="NIFTY26NOV24500CE", ltp=100.0)
        cred = _cred(client_id="AX_CHASE")

        async with isolated_log_dir(), suppress_email_notifications(), isolated_test_db():
            with (
                patch("execution.mpp_monitor.get_mpp_order_status", new_callable=AsyncMock, return_value={"state": "OPEN", "traded_price": 0.0, "reason": "", "extra": {}}),
                patch("execution.mpp_monitor.fetch_mpp_live_ltp", new_callable=AsyncMock, return_value=103.55),
                patch("execution.mpp_monitor.modify_mpp_limit_order", new_callable=AsyncMock, return_value={"success": True, "message": "Modified"}) as mock_mod,
            ):
                entry = await mpp_monitor.register_and_start(
                    user_id=1,
                    pos=pos,
                    cred=cred,
                    broker_order_id="AX_CHASE_1",
                    limit_price=100.0,
                    auto_chase=True,
                )
                entry.chase_interval_sec = 0
                entry.last_chase_at = 0.0
                for _ in range(40):
                    if entry.limit_price == 103.55:
                        break
                    await asyncio.sleep(0.015)

                mock_mod.assert_awaited()
                self.assertEqual(entry.limit_price, 103.55)

                # Simulate process restart & crash recovery from SQLite
                mpp_monitor.reset()
                self.assertFalse(mpp_monitor.has_active_pending(pos))
                restored = await mpp_monitor.restore_pending_monitors()
                self.assertEqual(restored, 1)
                self.assertTrue(mpp_monitor.has_active_pending(pos))
                pending = mpp_monitor.get_pending_orders()
                self.assertEqual(len(pending), 1)
                self.assertEqual(pending[0]["limit_price"], 103.55)

    async def test_mass_exit_routes_mpp_vs_legacy_market(self):
        opt_pos = _pos(id="p-opt", broker="FLATTRADE", client_id="FT01", symbol="RELIANCE26DEC1400CE", ltp=55.0)
        eq_pos = _pos(id="p-eq", broker="FLATTRADE", client_id="FT01", symbol="WIPRO-EQ", exchange="NSE", ltp=450.0)
        cred = _cred(broker="FLATTRADE", client_id="FT01")

        async with isolated_log_dir(), suppress_email_notifications(), isolated_test_db():
            with (
                patch("execution.mpp_brokers.fetch_mpp_live_ltp", new_callable=AsyncMock, return_value=55.0),
                patch("execution.mpp_brokers.place_mpp_exit_order", new_callable=AsyncMock, return_value={"success": True, "broker_order_id": "FT_MPP_1", "immediate_price": 0.0, "message": "Placed"}) as mock_place,
                patch("execution.mpp_monitor.get_mpp_order_status", new_callable=AsyncMock, return_value={"state": "OPEN", "traded_price": 0.0, "reason": "", "extra": {}}),
                patch("execution.engine.execute_exit_order", new_callable=AsyncMock, return_value=True) as mock_legacy,
            ):
                ok_count, results = await exec_engine.mass_exit([opt_pos, eq_pos], [cred], user_id=1)
                self.assertEqual(ok_count, 2)
                mock_place.assert_awaited_once()
                mock_legacy.assert_awaited_once()

                by_sym = {r["symbol"]: r for r in results}
                self.assertEqual(by_sym["RELIANCE26DEC1400CE"]["status"], "PENDING")
                self.assertEqual(by_sym["RELIANCE26DEC1400CE"]["broker_order_id"], "FT_MPP_1")
                self.assertFalse(exec_engine.is_recently_exited(opt_pos))
                self.assertTrue(exec_engine.is_recently_exited(eq_pos))


class TestMppApiRoutesAndUiBundle(AioHTTPTestCase):
    """Covers /api/exit pending guard, /api/mpp/pending, /api/mpp/update-limit, /api/mpp/cancel, and SPA assets."""

    async def get_application(self):
        app = web.Application()
        app.add_routes(api_routes)
        return app

    async def test_mpp_endpoints_and_spa_assets(self):
        mpp_monitor.reset()
        mpp_monitor.STATUS_POLL_INTERVAL = 5.0
        pos_opt = _pos(id="api-opt", broker="AXIS DIRECT", client_id="AX_API", symbol="NIFTY26NOV24500CE", ltp=92.0)

        try:
            async with isolated_log_dir(), suppress_email_notifications(), isolated_test_db():
                async with get_db() as db:
                    await db.execute(
                        """
                        INSERT INTO credentials (broker, client_id, api_key, api_secret, totp_secret, password, static_ip, fingerprint, status, token)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'working', ?)
                        """,
                        ("AXIS DIRECT", "AX_API", "k", "s", "t", "p", "", "AXIS DIRECT:AX_API", "tok"),
                    )
                    await db.commit()

                # Unauthenticated access must be rejected with 401
                unauth_resp = await self.client.get("/api/mpp/pending")
                self.assertEqual(unauth_resp.status, 401)

                auth_user = User(id=1, username="admin", password_hash="h", created_at=datetime.now())
                with (
                    patch("api.routes.require_auth", new_callable=AsyncMock, return_value=auth_user),
                    patch("api.routes.get_configured_client_ids", return_value={"AX_API"}),
                    patch("api.routes.get_dynamic_credentials", return_value=None),
                    patch("execution.mpp_brokers.fetch_mpp_live_ltp", new_callable=AsyncMock, return_value=92.0),
                    patch("execution.mpp_brokers.place_mpp_exit_order", new_callable=AsyncMock, return_value={"success": True, "broker_order_id": "API_ORD_1", "immediate_price": 0.0, "message": "Placed"}),
                    patch("execution.mpp_monitor.get_mpp_order_status", new_callable=AsyncMock, return_value={"state": "OPEN", "traded_price": 0.0, "reason": "", "extra": {}}),
                    patch("execution.mpp_monitor.modify_mpp_limit_order", new_callable=AsyncMock, return_value={"success": True, "message": "Modified"}),
                    patch("execution.mpp_monitor.cancel_mpp_limit_order", new_callable=AsyncMock, return_value={"success": True, "message": "Cancelled"}),
                ):
                    exit_resp = await self.client.post("/api/exit", json={"positions": [pos_opt.model_dump()]})
                    self.assertEqual(exit_resp.status, 200)
                    exit_data = await exit_resp.json()
                    self.assertEqual(
                        exit_data["results"][0]["status"],
                        "PENDING",
                        f"Unexpected exit_data: {exit_data}",
                    )

                    # Confirm PENDING exit did not prematurely write into exited_positions
                    async with get_db() as db:
                        cur = await db.execute("SELECT COUNT(*) FROM exited_positions WHERE position_id = 'api-opt'")
                        self.assertEqual((await cur.fetchone())[0], 0)

                    # GET /api/mpp/pending
                    pend_resp = await self.client.get("/api/mpp/pending")
                    self.assertEqual(pend_resp.status, 200)
                    pend_data = await pend_resp.json()
                    self.assertEqual(len(pend_data["orders"]), 1)
                    self.assertEqual(pend_data["orders"][0]["broker_order_id"], "API_ORD_1")

                    # POST /api/mpp/update-limit
                    upd_resp = await self.client.post(
                        "/api/mpp/update-limit",
                        json={
                            "position_key": pend_data["orders"][0]["position_key"],
                            "broker_order_id": "API_ORD_1",
                            "broker": "AXIS DIRECT",
                            "client_id": "AX_API",
                            "limit_price": 96.42,
                            "auto_chase": False,
                        },
                    )
                    self.assertEqual(upd_resp.status, 200)
                    upd_data = await upd_resp.json()
                    self.assertTrue(upd_data["success"])
                    self.assertEqual(upd_data["limit_price"], 96.4)
                    self.assertFalse(upd_data["auto_chase"])

                    # POST /api/mpp/cancel
                    can_resp = await self.client.post(
                        "/api/mpp/cancel",
                        json={
                            "position_key": pend_data["orders"][0]["position_key"],
                            "broker_order_id": "API_ORD_1",
                            "broker": "AXIS DIRECT",
                            "client_id": "AX_API",
                        },
                    )
                    self.assertEqual(can_resp.status, 200)
                    can_data = await can_resp.json()
                    self.assertTrue(can_data["success"])
                    self.assertEqual(can_data["status"], "CANCELLED")

            # Verify UI assets & compressed embedded bundle contain MPP edit/cancel UI
            app_jsx = Path("/opt/drmt/drmt/web/app.jsx").read_text(encoding="utf-8")
            for needle in ("DraggableEditMppModal", "/api/mpp/pending", "/api/mpp/update-limit", "/api/mpp/cancel", "mpp_event", "Pending Orders:"):
                self.assertIn(needle, app_jsx)
            self.assertNotIn("activeTab === 'pending'", app_jsx)

            import web.embedded as emb
            emb_jsx = zlib.decompress(base64.b64decode(emb._EMBEDDED_APP_JSX)).decode("utf-8")
            self.assertEqual(emb_jsx, app_jsx)
        finally:
            mpp_monitor.reset()
            mpp_monitor.STATUS_POLL_INTERVAL = 1.0


class TestMppGlobalMonitorRateLimiter(unittest.IsolatedAsyncioTestCase):
    """Covers strict 60 req/min global rate limiting (no burst) across all 6 brokers."""

    async def asyncSetUp(self):
        mpp_monitor.reset()

    async def asyncTearDown(self):
        mpp_monitor.reset()
        mpp_monitor.STATUS_POLL_INTERVAL = 1.0

    async def test_default_60_per_min_and_strict_global_fifo_across_all_6_brokers(self):
        import time
        from execution.mpp_brokers import _mpp_monitor_limiter_var, get_mpp_order_status
        from settings import settings

        self.assertEqual(settings.MPP_MONITOR_RATE_LIMIT_PER_MIN, 60)
        self.assertEqual(mpp_monitor.get_rate_limit(), 60.0)

        # Configure to 600 req/min (0.10s spacing, 0 burst) so 6 concurrent broker polls take >= ~0.50s
        mpp_monitor.set_rate_limit(600.0)
        call_times = []

        async def fake_proxy(method, url, source_ip, headers=None, json_data=None, data=None):
            call_times.append((url, time.monotonic()))
            if "kotak" in url or "/quick/user/orders" in url:
                return {"data": [{"nOrdNo": "OID1", "ordSt": "open"}]}
            if "fyers" in url:
                return {"orderBook": [{"status": 6, "tradedPrice": 0}]}
            if "flattrade" in url:
                return [{"norenordno": "OID1", "status": "OPEN"}]
            if "aliceblue" in url:
                return {"result": [{"status": "OPEN"}]}
            if "mstock" in url:
                return {"status": True, "data": [{"orderid": "OID1", "status": "open"}]}
            return {}

        async def fake_axis(**kwargs):
            call_times.append((kwargs["url"], time.monotonic()))
            return 200, {"data": {"orderBook": [{"omsOrderId": "OID1", "orderStatus": "PENDING"}]}}

        brokers = ["AXIS DIRECT", "KOTAK NEO", "FYERS", "FLATTRADE", "ALICE BLUE", "MSTOCK"]
        token = _mpp_monitor_limiter_var.set(mpp_monitor._rate_limiter)
        try:
            with (
                patch("execution.mpp_brokers.proxy_request", side_effect=fake_proxy),
                patch("execution.mpp_brokers.send_axis_api_request", side_effect=fake_axis),
            ):
                t0 = time.monotonic()
                results = await asyncio.gather(*[
                    get_mpp_order_status(
                        _pos(id=f"p-{idx}", broker=brk, client_id=f"C{idx}", symbol="RELIANCE26DEC1400CE"),
                        _cred(broker=brk, client_id=f"C{idx}", static_ip="1.2.3.4", public_key="PUBKEY"),
                        "OID1",
                    )
                    for idx, brk in enumerate(brokers)
                ])
                elapsed = time.monotonic() - t0
        finally:
            _mpp_monitor_limiter_var.reset(token)

        self.assertTrue(all(r["state"] == "OPEN" for r in results))
        self.assertEqual(len(call_times), 6)
        self.assertEqual(mpp_monitor._rate_limiter.total_acquired, 6)
        # Strict FIFO 0-burst spacing across all 6 brokers: 5 gaps * 0.1s >= 0.45s
        self.assertGreaterEqual(elapsed, 0.45)

    async def test_manual_edit_cancel_unthrottled_and_429_preserves_auto_chase(self):
        import time

        pos = _pos(id="p-429", client_id="AX_429", symbol="NIFTY26NOV24500CE", ltp=120.0)
        cred = _cred(client_id="AX_429")

        async with isolated_log_dir(), suppress_email_notifications(), isolated_test_db():
            # Keep strict 60 req/min (1 req/sec) while manual edit & cancel stay immediate
            mpp_monitor.STATUS_POLL_INTERVAL = 5.0
            mpp_monitor.set_rate_limit(60.0)
            await mpp_monitor._rate_limiter.acquire()  # pre-consume current 1s slot

            with (
                patch("execution.mpp_monitor.get_mpp_order_status", new_callable=AsyncMock, return_value={"state": "OPEN", "traded_price": 0.0, "reason": "", "extra": {}}),
                patch("execution.mpp_monitor.modify_mpp_limit_order", new_callable=AsyncMock, return_value={"success": True, "message": "OK"}),
                patch("execution.mpp_monitor.cancel_mpp_limit_order", new_callable=AsyncMock, return_value={"success": True, "message": "OK"}),
            ):
                await mpp_monitor.register_and_start(
                    user_id=1, pos=pos, cred=cred, broker_order_id="AX_429_1", limit_price=120.0, auto_chase=True
                )
                t0 = time.monotonic()
                upd = await mpp_monitor.update_limit_price(
                    position_key=build_position_key(pos), broker_order_id="AX_429_1", new_price=122.5, cred=cred
                )
                can = await mpp_monitor.cancel_order(
                    position_key=build_position_key(pos), broker_order_id="AX_429_1", cred=cred
                )
                self.assertTrue(upd["success"])
                self.assertTrue(can["success"])
                self.assertLess(time.monotonic() - t0, 0.35)

            # Verify HTTP 429 during auto-chase backoff preserves auto_chase=True and modify_failures=0
            mpp_monitor.reset()
            mpp_monitor.STATUS_POLL_INTERVAL = 0.01
            mpp_monitor.set_rate_limit(0)
            pos2 = _pos(id="p-429b", client_id="AX_429B", symbol="NIFTY26NOV24500PE", ltp=130.0)
            cred2 = _cred(client_id="AX_429B")
            with (
                patch("execution.mpp_monitor.get_mpp_order_status", new_callable=AsyncMock, return_value={"state": "OPEN", "traded_price": 0.0, "reason": "", "extra": {}}),
                patch("execution.mpp_monitor.fetch_mpp_live_ltp", new_callable=AsyncMock, return_value=132.0),
                patch("execution.mpp_monitor.modify_mpp_limit_order", new_callable=AsyncMock, return_value={"success": False, "rate_limited": True, "message": "429 Too many requests"}) as mock_mod,
            ):
                entry = await mpp_monitor.register_and_start(
                    user_id=1, pos=pos2, cred=cred2, broker_order_id="AX_429_2", limit_price=130.0, auto_chase=True
                )
                entry.chase_interval_sec = 0
                entry.last_chase_at = 0.0
                for _ in range(40):
                    if mock_mod.await_count >= 1:
                        break
                    await asyncio.sleep(0.015)
                await asyncio.sleep(0.03)
                self.assertGreaterEqual(mock_mod.await_count, 1)
                self.assertEqual(entry.modify_failures, 0)
                self.assertTrue(entry.auto_chase)


if __name__ == "__main__":
    unittest.main()
