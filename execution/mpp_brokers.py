"""
execution/mpp_brokers.py — Broker Adapters for Async MPP Limit Exit Flow.

Provides structured Limit placement, order-status lookup, modify-limit, cancel-limit,
and live LTP fetch across all 6 DRMT brokers without altering legacy non-MPP exit flows.
"""

import asyncio
import contextvars
import json
import logging
import urllib.parse
from typing import Any, Dict, Optional, Tuple

from core.engine import core_engine
from credentials.axisdirect import (
    AXIS_INVEST_BASE_URL,
    get_axis_public_key,
    refresh_user_axis_direct_access_token,
    send_axis_api_request,
)
from credentials.flattrade import login_flattrade
from credentials.fyers import get_fyers_auth_header
from credentials.httpclient import proxy_request
from credentials.kotakneo import get_kotak_base_url, get_kotak_headers, login_kotakneo
from execution.aliceblue import (
    ALICE_SDK_ORDER_URL,
    ALICE_WEB_HEADERS,
    ALICE_WEB_ORDER_URL,
    _check_order_success,
    _is_alice_auth_error,
)
from execution.axis_instruments import fetch_axis_quotes, get_axis_close_price
from execution.flattrade import _parse_flattrade_response
from execution.kotak_instruments import get_kotak_exchange_token
from execution.kotakneo import _parse_kotak_order_response
from execution.mpp_eligible import round_tick_price
from execution.mstock_instruments import get_mstock_trading_symbol
from execution.payload_master import PayloadMaster
from logger.logger import logger_api, logger_exit
from models.schemas import Credential, Position
from settings import settings

logger = logging.getLogger("DRMT.MPP")

_mpp_monitor_limiter_var: contextvars.ContextVar[Optional[Any]] = contextvars.ContextVar(
    "_mpp_monitor_limiter", default=None
)
_mpp_call_claimed_var: contextvars.ContextVar[Optional[list]] = contextvars.ContextVar(
    "_mpp_call_claimed", default=None
)


async def _acquire_monitor_rate_limit() -> None:
    """Enforces the shared 60 req/min global rate limit when running inside background MPP monitoring."""
    limiter = _mpp_monitor_limiter_var.get()
    if limiter is not None:
        claimed = _mpp_call_claimed_var.get()
        if claimed is not None:
            claimed[0] = True
        await limiter.acquire()


def _is_rate_limit_error(status_code: int = 200, resp: Any = None) -> bool:
    """Detects broker HTTP 429 or textual rate-limit throttling responses."""
    if status_code == 429:
        return True
    if resp is None:
        return False
    txt = resp if isinstance(resp, str) else json.dumps(resp, default=str)
    low = txt.lower()
    return (
        "too many requests" in low
        or "rate limit" in low
        or "rate_limit" in low
        or "ratelimit" in low
        or "throttl" in low
        or ("exceeded" in low and "limit" in low)
    )

ALICE_SDK_HISTORY_URL = "https://ant.aliceblueonline.com/open-api/od/v1/orders/history"
ALICE_SDK_MODIFY_URL = "https://ant.aliceblueonline.com/open-api/od/v1/orders/modify"
ALICE_SDK_CANCEL_URL = "https://ant.aliceblueonline.com/open-api/od/v1/orders/cancel"
ALICE_WEB_HISTORY_URL = "https://antdrn.aliceblueonline.com/omk/od-rest/info/history"

FYERS_ORDERS_URL = "https://api-t1.fyers.in/api/v3/orders"
FYERS_ORDERS_SYNC_URL = "https://api-t1.fyers.in/api/v3/orders/sync"

MSTOCK_ORDERS_URL = "https://api.mstock.trade/openapi/typeb/orders"
MSTOCK_REGULAR_URL = "https://api.mstock.trade/openapi/typeb/orders/regular"
MSTOCK_QUOTE_URL = "https://api.mstock.trade/openapi/typeb/instruments/quote"


def _normalize_broker_key(broker: str) -> str:
    """Normalizes broker names to canonical handler keys."""
    b = str(broker or "").strip().upper()
    if b in ("AXIS", "AXIS DIRECT", "AXISDIRECT"):
        return "AXIS DIRECT"
    if b in ("KOTAK", "KOTAK NEO", "KOTAKNEO"):
        return "KOTAK NEO"
    if b in ("ALICE BLUE", "ALICEBLUE"):
        return "ALICE BLUE"
    return b


def _parse_json_safe(raw: Any) -> Any:
    """Safely decodes JSON strings while leaving dicts/lists untouched."""
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except Exception:
            return raw
    return raw


def _parse_float(val: Any) -> float:
    """Parses broker price strings that may contain commas or blanks."""
    if val is None or val == "":
        return 0.0
    try:
        return float(str(val).replace(",", "").strip())
    except (TypeError, ValueError):
        return 0.0


async def _broker_http_request(
    method: str,
    url: str,
    static_ip: str,
    headers: Optional[Dict[str, str]] = None,
    json_data: Any = None,
    data: Any = None,
) -> Tuple[int, Any]:
    """Dispatches HTTP call via DRMT static-IP proxy or direct aiohttp session."""
    await _acquire_monitor_rate_limit()
    if static_ip:
        resp_body = await proxy_request(
            method.upper(),
            url,
            str(static_ip),
            headers=headers,
            json_data=json_data,
            data=data,
        )
        return 200, _parse_json_safe(resp_body)

    session = core_engine.http_session
    if not session:
        raise RuntimeError("Core Engine HTTP session not initialized")

    req_kwargs: Dict[str, Any] = {"headers": headers or {}}
    if json_data is not None:
        req_kwargs["json"] = json_data
    if data is not None:
        req_kwargs["data"] = data

    async with session.request(method.upper(), url, **req_kwargs) as resp:
        if resp.status in (401, 403):
            err_text = await resp.text()
            raise PermissionError(f"HTTP {resp.status}: {err_text}")
        try:
            parsed = await resp.json(content_type=None)
        except Exception:
            parsed = await resp.text()
        return resp.status, _parse_json_safe(parsed)


# ─────────────────────────────────────────────────────────────────────────────
# AXIS DIRECT
# ─────────────────────────────────────────────────────────────────────────────

def _is_axis_session_err(status_code: int, resp: Any) -> bool:
    err_dict = resp.get("error", {}) if isinstance(resp, dict) else {}
    err_code = str(err_dict.get("code") or "")
    return status_code in (401, 403) or err_code in ("1081", "1082", "1200", "1002", "1003")


async def _axis_api_call(
    *,
    method: str,
    url: str,
    static_ip: str,
    authorization_key: str,
    api_client_id: str,
    sub_account_id: str,
    access_token: str,
    public_key: str,
    body: Any,
) -> Tuple[int, Any]:
    """Dispatches an Axis Direct encrypted request guarded by the global monitor limiter when active."""
    await _acquire_monitor_rate_limit()
    return await send_axis_api_request(
        method=method,
        url=url,
        static_ip=static_ip,
        authorization_key=authorization_key,
        api_client_id=api_client_id,
        sub_account_id=sub_account_id,
        access_token=access_token,
        public_key=public_key,
        body=body,
    )


async def _ensure_axis_keys(cred: Credential) -> str:
    pub_key = getattr(cred, "public_key", "") or ""
    if not pub_key:
        await _acquire_monitor_rate_limit()
        pub_key = await get_axis_public_key(cred.api_key or "", cred.api_secret or "", str(cred.static_ip or ""))
        if pub_key:
            cred.public_key = pub_key
    return pub_key


async def _axis_place_mpp(pos: Position, cred: Credential, limit_price: float) -> Dict[str, Any]:
    if not cred.token:
        return {"success": False, "message": f"Missing access_token for {cred.client_id}"}
    pub_key = await _ensure_axis_keys(cred)
    sub_acc = getattr(cred, "sub_account_id", "") or cred.client_id or ""
    body = PayloadMaster.build_axis_payload(pos, cred, limit_price=limit_price)
    url = f"{AXIS_INVEST_BASE_URL.rstrip('/')}/trading/orders/place-order"

    await logger_api.info(f"📤 [Axis MPP Exit Payload] ({cred.client_id}) {pos.symbol}: {json.dumps(body)}")
    sc, resp = await send_axis_api_request(
        method="POST", url=url, static_ip=str(cred.static_ip or ""),
        authorization_key=cred.api_secret or "", api_client_id=cred.api_key or "",
        sub_account_id=sub_acc, access_token=cred.token, public_key=pub_key, body=body,
    )
    if _is_axis_session_err(sc, resp) and await refresh_user_axis_direct_access_token(cred):
        sc, resp = await send_axis_api_request(
            method="POST", url=url, static_ip=str(cred.static_ip or ""),
            authorization_key=cred.api_secret or "", api_client_id=cred.api_key or "",
            sub_account_id=sub_acc, access_token=cred.token, public_key=cred.public_key or pub_key, body=body,
        )

    data = resp.get("data", {}) if isinstance(resp, dict) else resp
    oms_id = data.get("omsOrderId") if isinstance(data, dict) else None
    if oms_id:
        await logger_exit.info(f"⏳ [AXIS MPP PLACED] {pos.symbol} @ ₹{body['orderPrice']} (omsOrderId={oms_id})")
        return {"success": True, "broker_order_id": str(oms_id), "immediate_price": 0.0, "message": "MPP Limit order placed"}

    err_dict = resp.get("error", {}) if isinstance(resp, dict) else {}
    msg = str(err_dict.get("message") or resp)
    return {"success": False, "broker_order_id": "", "immediate_price": 0.0, "message": msg}


async def _axis_get_status(pos: Position, cred: Credential, broker_order_id: str, extra: Optional[dict] = None) -> Dict[str, Any]:
    pub_key = await _ensure_axis_keys(cred)
    sub_acc = getattr(cred, "sub_account_id", "") or cred.client_id or ""
    primary_seg = PayloadMaster.build_axis_payload(pos, cred, limit_price=pos.ltp or pos.avg_price or 1.0)["segment"]
    segments = [primary_seg] if primary_seg == "FO" else [primary_seg, "FO"]

    async def _axis_seg_post(req_url: str, req_body: dict) -> Tuple[int, Any]:
        nonlocal pub_key
        sc, resp = await _axis_api_call(
            method="POST", url=req_url, static_ip=str(cred.static_ip or ""),
            authorization_key=cred.api_secret or "", api_client_id=cred.api_key or "",
            sub_account_id=sub_acc, access_token=cred.token or "", public_key=pub_key, body=req_body,
        )
        if _is_axis_session_err(sc, resp) and await refresh_user_axis_direct_access_token(cred):
            pub_key = cred.public_key or pub_key
            sc, resp = await _axis_api_call(
                method="POST", url=req_url, static_ip=str(cred.static_ip or ""),
                authorization_key=cred.api_secret or "", api_client_id=cred.api_key or "",
                sub_account_id=sub_acc, access_token=cred.token or "", public_key=pub_key, body=req_body,
            )
        return sc, resp

    tb_url = f"{AXIS_INVEST_BASE_URL.rstrip('/')}/trading/orders/{broker_order_id}/oms-order-id"
    ob_url = f"{AXIS_INVEST_BASE_URL.rstrip('/')}/trading/orders/get-order-book"

    async def _lookup_tradebook_vwap(seg: str) -> float:
        sc, resp = await _axis_seg_post(tb_url, {"segment": seg})
        if _is_rate_limit_error(sc, resp):
            return -1.0
        data = resp.get("data", {}) if isinstance(resp, dict) else {}
        trade_book = data.get("tradeBook") if isinstance(data, dict) else None
        if isinstance(trade_book, list) and trade_book:
            total_qty = sum(_parse_float(t.get("tradeQty") or t.get("tradedQty") or t.get("qty")) for t in trade_book if isinstance(t, dict))
            total_val = sum(
                _parse_float(t.get("tradeQty") or t.get("tradedQty") or t.get("qty"))
                * _parse_float(t.get("tradePrice") or t.get("tradedPrice") or t.get("price"))
                for t in trade_book if isinstance(t, dict)
            )
            if total_qty > 0 and total_val > 0:
                return round(total_val / total_qty, 2)
        return 0.0

    # 1. OrderBook first (single HTTP call while OPEN; queries TradeBook VWAP only on execution or missing order)
    for seg in segments:
        sc, resp = await _axis_seg_post(ob_url, {"segment": seg, "omsOrderId": "", "orderStatus": "-1"})
        if _is_rate_limit_error(sc, resp):
            return {"state": "ERROR", "traded_price": 0.0, "reason": "Rate limited (429)", "rate_limited": True, "extra": extra or {}}
        data = resp.get("data", {}) if isinstance(resp, dict) else {}
        orders = data.get("orderBook") or data.get("orders") or (data if isinstance(data, list) else [])
        if isinstance(orders, list):
            for o in orders:
                if not isinstance(o, dict):
                    continue
                if str(o.get("omsOrderId") or "").strip() != str(broker_order_id).strip():
                    continue
                meta = {
                    "omsOrderSerialNumber": str(o.get("omsOrderSerialNumber") or "1"),
                    "tradedQty": int(_parse_float(o.get("tradedQty"))),
                    "openQty": int(_parse_float(o.get("openQty")) or abs(pos.quantity)),
                }
                ord_status = str(o.get("orderStatus") or "").upper().strip()
                if ord_status in ("REJECTED", "CANCELLED", "CANCELED"):
                    rej_reason = str(o.get("rejRsn") or o.get("reason") or ord_status)
                    return {"state": "CANCELLED", "traded_price": 0.0, "reason": rej_reason, "extra": meta}
                tp = _parse_float(o.get("tradedPrice") or o.get("tradePrice") or o.get("avgPrice"))
                if tp > 0:
                    return {"state": "TRADED", "traded_price": round(tp, 2), "reason": "", "extra": meta}
                if ord_status == "EXECUTED":
                    vwap = await _lookup_tradebook_vwap(seg)
                    if vwap < 0:
                        return {"state": "ERROR", "traded_price": 0.0, "reason": "Rate limited (429)", "rate_limited": True, "extra": meta}
                    fp = vwap if vwap > 0 else _parse_float(o.get("orderPrice") or o.get("price") or o.get("limitPrice"))
                    return {"state": "TRADED", "traded_price": round(fp, 2), "reason": "", "extra": meta}
                return {"state": "OPEN", "traded_price": 0.0, "reason": "", "extra": meta}

    # 2. Fallback TradeBook lookup if order moved out of active OrderBook
    for seg in segments:
        vwap = await _lookup_tradebook_vwap(seg)
        if vwap < 0:
            return {"state": "ERROR", "traded_price": 0.0, "reason": "Rate limited (429)", "rate_limited": True, "extra": extra or {}}
        if vwap > 0:
            return {"state": "TRADED", "traded_price": vwap, "reason": "", "extra": extra or {}}

    return {"state": "OPEN", "traded_price": 0.0, "reason": "", "extra": extra or {}}


async def _axis_modify(pos: Position, cred: Credential, broker_order_id: str, new_price: float, extra: Optional[dict] = None) -> Dict[str, Any]:
    pub_key = await _ensure_axis_keys(cred)
    sub_acc = getattr(cred, "sub_account_id", "") or cred.client_id or ""
    base = PayloadMaster.build_axis_payload(pos, cred, limit_price=new_price)
    meta = extra or {}
    body = {
        "omsOrderId": str(broker_order_id),
        "segment": base["segment"],
        "exchange": base["exchange"],
        "orderType": "RL",
        "openQty": int(meta.get("openQty") or base["totalQty"]),
        "disclosedQty": 0,
        "tradedQty": int(meta.get("tradedQty") or 0),
        "orderPrice": base["orderPrice"],
        "triggerPrice": 0.0,
        "validityType": "DAY",
        "validityDays": 1,
        "omsOrderSerialNumber": str(meta.get("omsOrderSerialNumber") or "1"),
        "productType": base["productType"],
        "scriptId": base["scriptId"],
        "transactionType": base["transactionType"],
    }
    url = f"{AXIS_INVEST_BASE_URL.rstrip('/')}/trading/orders/modify-order"
    sc, resp = await _axis_api_call(
        method="POST", url=url, static_ip=str(cred.static_ip or ""),
        authorization_key=cred.api_secret or "", api_client_id=cred.api_key or "",
        sub_account_id=sub_acc, access_token=cred.token or "", public_key=pub_key, body=body,
    )
    if _is_axis_session_err(sc, resp) and await refresh_user_axis_direct_access_token(cred):
        sc, resp = await _axis_api_call(
            method="POST", url=url, static_ip=str(cred.static_ip or ""),
            authorization_key=cred.api_secret or "", api_client_id=cred.api_key or "",
            sub_account_id=sub_acc, access_token=cred.token or "", public_key=cred.public_key or pub_key, body=body,
        )
    err_dict = resp.get("error", {}) if isinstance(resp, dict) else {}
    ok = (sc == 200) and not bool(err_dict)
    return {
        "success": ok,
        "rate_limited": (not ok) and _is_rate_limit_error(sc, resp),
        "message": "Modified" if ok else str(err_dict.get("message") or resp),
    }


async def _axis_cancel(pos: Position, cred: Credential, broker_order_id: str, extra: Optional[dict] = None) -> Dict[str, Any]:
    pub_key = await _ensure_axis_keys(cred)
    sub_acc = getattr(cred, "sub_account_id", "") or cred.client_id or ""
    base = PayloadMaster.build_axis_payload(pos, cred, limit_price=pos.limit_price or pos.ltp or pos.avg_price or 1.0)
    meta = extra or {}
    body = {
        "omsOrderId": str(broker_order_id),
        "exchange": base["exchange"],
        "omsOrderSerialNumber": str(meta.get("omsOrderSerialNumber") or "1"),
        "orderType": "RL",
        "validityType": "DAY",
        "orderPrice": base["orderPrice"],
        "openQty": int(meta.get("openQty") or base["totalQty"]),
        "productType": base["productType"],
        "scriptId": base["scriptId"],
        "transactionType": base["transactionType"],
        "segment": base["segment"],
    }
    url = f"{AXIS_INVEST_BASE_URL.rstrip('/')}/trading/orders/cancel-order"
    sc, resp = await _axis_api_call(
        method="POST", url=url, static_ip=str(cred.static_ip or ""),
        authorization_key=cred.api_secret or "", api_client_id=cred.api_key or "",
        sub_account_id=sub_acc, access_token=cred.token or "", public_key=pub_key, body=body,
    )
    if _is_axis_session_err(sc, resp) and await refresh_user_axis_direct_access_token(cred):
        sc, resp = await _axis_api_call(
            method="POST", url=url, static_ip=str(cred.static_ip or ""),
            authorization_key=cred.api_secret or "", api_client_id=cred.api_key or "",
            sub_account_id=sub_acc, access_token=cred.token or "", public_key=cred.public_key or pub_key, body=body,
        )
    err_dict = resp.get("error", {}) if isinstance(resp, dict) else {}
    ok = (sc == 200) and not bool(err_dict)
    return {"success": ok, "message": "Cancelled" if ok else str(err_dict.get("message") or resp)}


async def _axis_fetch_ltp(pos: Position, cred: Credential) -> float:
    base = PayloadMaster.build_axis_payload(pos, cred, limit_price=pos.ltp or pos.avg_price or 1.0)
    sid = base["scriptId"]
    if sid and sid.isdigit():
        try:
            await _acquire_monitor_rate_limit()
            q_map = await asyncio.wait_for(fetch_axis_quotes([sid], cred), timeout=2.0)
            ltp = float(q_map.get(sid) or 0.0)
            if ltp > 0:
                return ltp
            cp = float(get_axis_close_price(sid) or 0.0)
            if cp > 0:
                return cp
        except Exception:
            pass
    return 0.0


# ─────────────────────────────────────────────────────────────────────────────
# KOTAK NEO
# ─────────────────────────────────────────────────────────────────────────────

def _is_kotak_session_err(resp: Any, status_code: int = 200) -> bool:
    if status_code in (401, 403):
        return True
    if not isinstance(resp, dict):
        return False
    st_code = resp.get("stCode")
    err_msg = str(resp.get("errMsg") or resp.get("message") or "").lower()
    return st_code in (100010, 401, 100008, 403, 1037) or "unauthorized" in err_msg


async def _ensure_kotak_token(pos: Position) -> None:
    if not str(pos.token or "").strip().isdigit():
        try:
            resolved = await get_kotak_exchange_token(pos.symbol, pos.exchange)
            if resolved and str(resolved).isdigit():
                pos.token = str(resolved)
        except Exception:
            pass


async def _kotak_place_mpp(pos: Position, cred: Credential, limit_price: float) -> Dict[str, Any]:
    headers = get_kotak_headers(cred)
    if not headers.get("Auth"):
        return {"success": False, "message": f"No access_token for {cred.client_id}"}
    await _ensure_kotak_token(pos)
    form_data = PayloadMaster.build_kotak_payload(pos, limit_price=limit_price, force_limit=True)
    url = f"{get_kotak_base_url(cred)}/quick/order/rule/ms/place"
    post_headers = dict(headers)
    post_headers["Content-Type"] = "application/x-www-form-urlencoded"

    try:
        sc, resp = await _broker_http_request("POST", url, str(cred.static_ip or ""), headers=post_headers, data=form_data)
    except PermissionError:
        sc, resp = 401, {"stat": "Not_Ok", "stCode": 401, "errMsg": "Unauthorized"}

    if _is_kotak_session_err(resp, sc):
        new_tok = await login_kotakneo(cred)
        if new_tok:
            post_headers = get_kotak_headers(cred)
            post_headers["Content-Type"] = "application/x-www-form-urlencoded"
            sc, resp = await _broker_http_request("POST", url, str(cred.static_ip or ""), headers=post_headers, data=form_data)

    ok, ord_id, err_msg, _ = _parse_kotak_order_response(resp)
    if ok:
        await logger_exit.info(f"⏳ [KOTAK MPP PLACED] {pos.symbol} @ ₹{limit_price} (nOrdNo={ord_id})")
        return {"success": True, "broker_order_id": ord_id, "immediate_price": 0.0, "message": "MPP Limit order placed"}
    return {"success": False, "broker_order_id": "", "immediate_price": 0.0, "message": err_msg}


async def _kotak_get_status(pos: Position, cred: Credential, broker_order_id: str, extra: Optional[dict] = None) -> Dict[str, Any]:
    base_url = get_kotak_base_url(cred)
    headers = get_kotak_headers(cred)
    headers["accept"] = "application/json"

    async def _fetch_json(u: str) -> Tuple[int, Any]:
        try:
            sc, body = await _broker_http_request("GET", u, str(cred.static_ip or ""), headers=headers)
            return sc, body
        except PermissionError:
            if await login_kotakneo(cred):
                new_h = get_kotak_headers(cred)
                new_h["accept"] = "application/json"
                sc, body = await _broker_http_request("GET", u, str(cred.static_ip or ""), headers=new_h)
                return sc, body
            return 401, None

    found = None
    sc_id, resp_id = await _fetch_json(f"{base_url}/quick/user/orders/{broker_order_id}")
    if _is_rate_limit_error(sc_id, resp_id):
        return {"state": "ERROR", "traded_price": 0.0, "reason": "Rate limited (429)", "rate_limited": True, "extra": extra or {}}
    if isinstance(resp_id, list) and resp_id:
        found = resp_id[0]
    elif isinstance(resp_id, dict):
        d = resp_id.get("data")
        if isinstance(d, list) and d:
            found = d[0]
        elif isinstance(d, dict):
            found = d
        elif any(k in resp_id for k in ("ordSt", "sts", "nOrdNo")):
            found = resp_id

    if not found:
        sc_all, resp_all = await _fetch_json(f"{base_url}/quick/user/orders")
        if _is_rate_limit_error(sc_all, resp_all):
            return {"state": "ERROR", "traded_price": 0.0, "reason": "Rate limited (429)", "rate_limited": True, "extra": extra or {}}
        items = resp_all if isinstance(resp_all, list) else (resp_all.get("data") if isinstance(resp_all, dict) else [])
        if isinstance(items, list):
            target_id = str(broker_order_id).strip()
            for o in items:
                if not isinstance(o, dict):
                    continue
                oid = str(o.get("nOrdNo") or o.get("ordNo") or o.get("nno") or o.get("orderId") or o.get("exOrdId") or "").strip()
                if oid == target_id:
                    found = o
                    break

    if isinstance(found, dict):
        meta = {
            "ts": str(found.get("trdSym") or found.get("ts") or ""),
            "es": str(found.get("exSeg") or found.get("es") or ""),
        }
        ord_st = str(found.get("ordSt") or found.get("sts") or found.get("status") or "").strip().lower()
        if ord_st in ("rejected", "cancelled", "canceled"):
            rej = str(found.get("rejRsn") or found.get("errMsg") or ord_st)
            return {"state": "CANCELLED", "traded_price": 0.0, "reason": rej, "extra": meta}
        if ord_st in ("traded", "complete", "executed", "filled"):
            price = _parse_float(found.get("avgPrc") or found.get("prc") or found.get("trdprc") or found.get("avgPrice"))
            if price > 0:
                return {"state": "TRADED", "traded_price": round(price, 2), "reason": "", "extra": meta}
        return {"state": "OPEN", "traded_price": 0.0, "reason": "", "extra": meta}

    return {"state": "OPEN", "traded_price": 0.0, "reason": "", "extra": extra or {}}


async def _kotak_modify(pos: Position, cred: Credential, broker_order_id: str, new_price: float, extra: Optional[dict] = None) -> Dict[str, Any]:
    await _ensure_kotak_token(pos)
    base_j = json.loads(PayloadMaster.build_kotak_payload(pos, limit_price=new_price, force_limit=True)["jData"])
    meta = extra or {}
    mod_body = {
        "nOrdNo": str(broker_order_id),
        "es": meta.get("es") or base_j["es"],
        "ts": meta.get("ts") or base_j["ts"],
        "pc": base_j["pc"],
        "pr": str(round_tick_price(new_price)),
        "pt": "L",
        "qt": base_j["qt"],
        "tp": "0",
        "rt": "DAY",
        "dq": "0",
        "am": "NO",
    }
    url = f"{get_kotak_base_url(cred)}/quick/order/vr/modify"
    headers = get_kotak_headers(cred)
    headers["Content-Type"] = "application/x-www-form-urlencoded"
    form_data = {"jData": json.dumps(mod_body)}
    try:
        sc, resp = await _broker_http_request("POST", url, str(cred.static_ip or ""), headers=headers, data=form_data)
    except PermissionError:
        sc, resp = 401, {"stat": "Not_Ok", "stCode": 401}

    if _is_kotak_session_err(resp, sc) and await login_kotakneo(cred):
        headers = get_kotak_headers(cred)
        headers["Content-Type"] = "application/x-www-form-urlencoded"
        sc, resp = await _broker_http_request("POST", url, str(cred.static_ip or ""), headers=headers, data=form_data)

    ok = isinstance(resp, dict) and str(resp.get("stat") or "").strip() == "Ok"
    return {
        "success": ok,
        "rate_limited": (not ok) and _is_rate_limit_error(sc, resp),
        "message": "Order modified" if ok else str(resp.get("errMsg", resp) if isinstance(resp, dict) else resp),
    }


async def _kotak_cancel(pos: Position, cred: Credential, broker_order_id: str, extra: Optional[dict] = None) -> Dict[str, Any]:
    url = f"{get_kotak_base_url(cred)}/quick/order/cancel"
    headers = get_kotak_headers(cred)
    headers["Content-Type"] = "application/x-www-form-urlencoded"
    form_data = {"jData": json.dumps({"on": str(broker_order_id), "am": "NO"})}
    sc, resp = await _broker_http_request("POST", url, str(cred.static_ip or ""), headers=headers, data=form_data)
    ok = isinstance(resp, dict) and str(resp.get("stat") or "").strip() == "Ok"
    return {"success": ok, "message": "Order cancelled" if ok else str(resp.get("errMsg", resp) if isinstance(resp, dict) else resp)}


async def _kotak_fetch_ltp(pos: Position, cred: Credential) -> float:
    base_j = json.loads(PayloadMaster.build_kotak_payload(pos)["jData"])
    tok = str(pos.token or "").strip()
    if not tok.isdigit():
        return 0.0
    sym_str = urllib.parse.quote(f"{base_j['es']}|{tok}", safe="|")
    url = f"{get_kotak_base_url(cred)}/script-details/1.0/quotes/neosymbol/{sym_str}/ltp"
    headers = get_kotak_headers(cred)
    try:
        _, resp = await _broker_http_request("GET", url, str(cred.static_ip or ""), headers=headers)
        items = resp if isinstance(resp, list) else (resp.get("data") if isinstance(resp, dict) else [])
        if isinstance(items, list):
            for it in items:
                if isinstance(it, dict) and _parse_float(it.get("ltp")) > 0:
                    return _parse_float(it.get("ltp"))
    except Exception:
        pass
    return 0.0


# ─────────────────────────────────────────────────────────────────────────────
# FYERS
# ─────────────────────────────────────────────────────────────────────────────

def _fyers_headers(cred: Credential) -> Dict[str, str]:
    return {
        "Authorization": get_fyers_auth_header(cred),
        "Content-Type": "application/json",
        "User-Agent": "Mozilla/5.0 (DRMT Fyers Adapter)",
    }


async def _fyers_place_mpp(pos: Position, cred: Credential, limit_price: float) -> Dict[str, Any]:
    auth_h = get_fyers_auth_header(cred)
    if not auth_h:
        return {"success": False, "message": f"No access_token for {cred.client_id}"}
    payload = PayloadMaster.build_fyers_payload(pos, limit_price=limit_price, force_limit=True)
    _, resp = await _broker_http_request("POST", FYERS_ORDERS_SYNC_URL, str(cred.static_ip or ""), headers=_fyers_headers(cred), json_data=payload)
    obj = resp[0] if isinstance(resp, list) and resp else resp
    if isinstance(obj, dict) and (str(obj.get("s", "")).lower() == "ok" or obj.get("code") == 200 or obj.get("id")):
        oid = str(obj.get("id") or obj.get("orderNum") or "")
        if oid:
            return {"success": True, "broker_order_id": oid, "immediate_price": 0.0, "message": "MPP Limit order placed"}
    msg = str(obj.get("message") or obj.get("errMsg") or resp) if isinstance(obj, dict) else str(resp)
    return {"success": False, "broker_order_id": "", "immediate_price": 0.0, "message": msg}


async def _fyers_get_status(pos: Position, cred: Credential, broker_order_id: str, extra: Optional[dict] = None) -> Dict[str, Any]:
    url = f"{FYERS_ORDERS_URL}?id={urllib.parse.quote(str(broker_order_id))}"
    sc, resp = await _broker_http_request("GET", url, str(cred.static_ip or ""), headers=_fyers_headers(cred))
    if _is_rate_limit_error(sc, resp):
        return {"state": "ERROR", "traded_price": 0.0, "reason": "Rate limited (429)", "rate_limited": True, "extra": {}}
    if isinstance(resp, dict) and isinstance(resp.get("orderBook"), list) and resp["orderBook"]:
        ob = resp["orderBook"][0]
        st = ob.get("status")
        tp = _parse_float(ob.get("tradedPrice"))
        if st == 2 or tp > 0:
            return {"state": "TRADED", "traded_price": round(tp, 2), "reason": "", "extra": {}}
        if st in (1, 5, 7):
            return {"state": "CANCELLED", "traded_price": 0.0, "reason": str(ob.get("message") or f"Status {st}"), "extra": {}}
    return {"state": "OPEN", "traded_price": 0.0, "reason": "", "extra": {}}


async def _fyers_modify(pos: Position, cred: Credential, broker_order_id: str, new_price: float, extra: Optional[dict] = None) -> Dict[str, Any]:
    payload = {
        "id": str(broker_order_id),
        "type": 1,
        "limitPrice": round_tick_price(new_price),
        "qty": abs(int(pos.quantity)),
        "stopPrice": 0,
        "disclosedQty": 0,
    }
    sc, resp = await _broker_http_request("PATCH", FYERS_ORDERS_SYNC_URL, str(cred.static_ip or ""), headers=_fyers_headers(cred), json_data=payload)
    ok = isinstance(resp, dict) and str(resp.get("s", "")).lower() == "ok"
    return {"success": ok, "rate_limited": (not ok) and _is_rate_limit_error(sc, resp), "message": "Order Modified" if ok else str(resp)}


async def _fyers_cancel(pos: Position, cred: Credential, broker_order_id: str, extra: Optional[dict] = None) -> Dict[str, Any]:
    payload = {"id": str(broker_order_id)}
    _, resp = await _broker_http_request("DELETE", FYERS_ORDERS_SYNC_URL, str(cred.static_ip or ""), headers=_fyers_headers(cred), json_data=payload)
    ok = isinstance(resp, dict) and str(resp.get("s", "")).lower() == "ok"
    return {"success": ok, "message": "Order Cancelled" if ok else str(resp)}


# ─────────────────────────────────────────────────────────────────────────────
# FLATTRADE (SDK PiConnect + Emerge Web)
# ─────────────────────────────────────────────────────────────────────────────

def _is_flattrade_sdk(cred: Credential) -> bool:
    return getattr(settings, "FLATTRADE_FLOW", "WEB").upper() == "SDK" and bool(cred.api_key and cred.api_secret)


def _flattrade_web_headers() -> Dict[str, str]:
    return {
        "Content-Type": "application/json",
        "User-Agent": "Mozilla/5.0",
        "source": "WEB",
        "device": "Chrome",
        "Origin": "https://emerge.flattrade.in",
        "Referer": "https://emerge.flattrade.in/",
    }


async def _flattrade_place_mpp(pos: Position, cred: Credential, limit_price: float) -> Dict[str, Any]:
    is_sdk = _is_flattrade_sdk(cred)
    if is_sdk:
        url = "https://piconnect.flattrade.in/PiConnectAPI/PlaceOrder"
        headers = {"Content-Type": "application/x-www-form-urlencoded", "User-Agent": "DRMT/2.0"}
        body = PayloadMaster.build_flattrade_sdk_payload(pos, cred, limit_price=limit_price)
        kw = {"data": body}
    else:
        url = "https://emergeapi.flattrade.in/placeOrder"
        headers = _flattrade_web_headers()
        body = PayloadMaster.build_flattrade_payload(pos, cred, limit_price=limit_price, force_limit=True)
        kw = {"json_data": body}

    try:
        _, resp = await _broker_http_request("POST", url, str(cred.static_ip or ""), headers=headers, **kw)
        data_str, ok, oid, is_auth = _parse_flattrade_response(resp)
    except PermissionError as pe:
        data_str, ok, oid, is_auth = str(pe), False, "", True

    if is_auth and not ok:
        new_tok = await login_flattrade(cred)
        if new_tok:
            cred.token = new_tok
            if is_sdk:
                kw = {"data": PayloadMaster.build_flattrade_sdk_payload(pos, cred, limit_price=limit_price)}
            else:
                body["jKey"] = new_tok
                body["jkey"] = new_tok
                kw = {"json_data": body}
            _, resp = await _broker_http_request("POST", url, str(cred.static_ip or ""), headers=headers, **kw)
            data_str, ok, oid, _ = _parse_flattrade_response(resp)

    if ok and oid:
        return {"success": True, "broker_order_id": oid, "immediate_price": 0.0, "message": "MPP Limit order placed"}
    return {"success": False, "broker_order_id": "", "immediate_price": 0.0, "message": data_str}


async def _flattrade_get_status(pos: Position, cred: Credential, broker_order_id: str, extra: Optional[dict] = None) -> Dict[str, Any]:
    is_sdk = _is_flattrade_sdk(cred)
    target = str(broker_order_id).strip()
    if is_sdk:
        url = "https://piconnect.flattrade.in/PiConnectAPI/OrderBook"
        form = PayloadMaster.encode_flattrade_sdk_form(json.dumps({"uid": cred.client_id}, separators=(",", ":")), cred.token)
        sc, resp = await _broker_http_request(
            "POST", url, str(cred.static_ip or ""),
            headers={"Content-Type": "application/x-www-form-urlencoded", "User-Agent": "DRMT/2.0"},
            data=form,
        )
        if _is_rate_limit_error(sc, resp):
            return {"state": "ERROR", "traded_price": 0.0, "reason": "Rate limited (429)", "rate_limited": True, "extra": {}}
        orders = resp if isinstance(resp, list) else []
    else:
        url = "https://emergeapi.flattrade.in/getOrderBook"
        sc, resp = await _broker_http_request(
            "POST", url, str(cred.static_ip or ""),
            headers=_flattrade_web_headers(),
            json_data={"uid": cred.client_id, "actid": cred.client_id, "jkey": cred.token},
        )
        if _is_rate_limit_error(sc, resp):
            return {"state": "ERROR", "traded_price": 0.0, "reason": "Rate limited (429)", "rate_limited": True, "extra": {}}
        orders = []
        if isinstance(resp, dict):
            orders.extend(resp.get("executedorderArr") or [])
            orders.extend(resp.get("openorderArr") or [])

    for o in orders:
        if not isinstance(o, dict):
            continue
        if str(o.get("norenordno") or "").strip() != target:
            continue
        ord_st = str(o.get("status") or "").upper().strip()
        if ord_st in ("REJECTED", "CANCELLED", "CANCELED"):
            return {"state": "CANCELLED", "traded_price": 0.0, "reason": str(o.get("rejreason") or o.get("errMsg") or ord_st), "extra": {}}
        avg_prc = _parse_float(o.get("avgprc") or o.get("flprc"))
        if avg_prc > 0 or ord_st in ("COMPLETE", "TRADED"):
            return {"state": "TRADED", "traded_price": round(avg_prc, 2), "reason": "", "extra": {}}
        return {"state": "OPEN", "traded_price": 0.0, "reason": "", "extra": {}}
    return {"state": "OPEN", "traded_price": 0.0, "reason": "", "extra": {}}


async def _flattrade_modify(pos: Position, cred: Credential, broker_order_id: str, new_price: float, extra: Optional[dict] = None) -> Dict[str, Any]:
    prc_str = str(round_tick_price(new_price))
    qty_str = str(abs(int(pos.quantity)))
    if _is_flattrade_sdk(cred):
        exch = PayloadMaster.build_flattrade_payload(pos, cred)["exch"]
        j_data = json.dumps({
            "uid": cred.client_id,
            "actid": cred.client_id,
            "norenordno": str(broker_order_id),
            "exch": exch,
            "tsym": pos.symbol,
            "qty": qty_str,
            "prc": prc_str,
            "prctyp": "LMT",
            "ret": "DAY",
        }, separators=(",", ":"))
        form = PayloadMaster.encode_flattrade_sdk_form(j_data, cred.token)
        sc, resp = await _broker_http_request(
            "POST", "https://piconnect.flattrade.in/PiConnectAPI/ModifyOrder",
            str(cred.static_ip or ""),
            headers={"Content-Type": "application/x-www-form-urlencoded", "User-Agent": "DRMT/2.0"},
            data=form,
        )
    else:
        sc, resp = await _broker_http_request(
            "POST", "https://emergeapi.flattrade.in/modifyorder",
            str(cred.static_ip or ""),
            headers=_flattrade_web_headers(),
            json_data={
                "uid": cred.client_id,
                "actid": cred.client_id,
                "norenordno": str(broker_order_id),
                "qty": qty_str,
                "prc": prc_str,
                "dscqty": "0",
                "jkey": cred.token,
            },
        )
    data_str, ok, _, _ = _parse_flattrade_response(resp)
    return {"success": ok, "rate_limited": (not ok) and _is_rate_limit_error(sc, resp), "message": "Order modified" if ok else data_str}


async def _flattrade_cancel(pos: Position, cred: Credential, broker_order_id: str, extra: Optional[dict] = None) -> Dict[str, Any]:
    if _is_flattrade_sdk(cred):
        form = PayloadMaster.encode_flattrade_sdk_form(
            json.dumps({"uid": cred.client_id, "norenordno": str(broker_order_id)}, separators=(",", ":")),
            cred.token,
        )
        _, resp = await _broker_http_request(
            "POST", "https://piconnect.flattrade.in/PiConnectAPI/CancelOrder",
            str(cred.static_ip or ""),
            headers={"Content-Type": "application/x-www-form-urlencoded", "User-Agent": "DRMT/2.0"},
            data=form,
        )
    else:
        _, resp = await _broker_http_request(
            "POST", "https://emergeapi.flattrade.in/cancelOrder",
            str(cred.static_ip or ""),
            headers=_flattrade_web_headers(),
            json_data={"uid": cred.client_id, "actid": cred.client_id, "norenordno": str(broker_order_id), "jkey": cred.token},
        )
    data_str, ok, _, _ = _parse_flattrade_response(resp)
    return {"success": ok, "message": "Order cancelled" if ok else data_str}


# ─────────────────────────────────────────────────────────────────────────────
# ALICE BLUE (Web OMK + Open-API SDK)
# ─────────────────────────────────────────────────────────────────────────────

def _alice_sdk_headers(cred: Credential) -> Dict[str, str]:
    return {"Authorization": f"Bearer {cred.token}", "Content-Type": "application/json"}


async def _alice_place_mpp(pos: Position, cred: Credential, limit_price: float) -> Dict[str, Any]:
    flow_mode = getattr(settings, "ALICE_BLUE_FLOW", "WEB").upper()
    if flow_mode == "SDK":
        url = ALICE_SDK_ORDER_URL
        headers = _alice_sdk_headers(cred)
        payload = PayloadMaster.build_alice_sdk_payload(pos, cred, limit_price=limit_price)
    else:
        url = ALICE_WEB_ORDER_URL
        headers = dict(ALICE_WEB_HEADERS)
        headers["Authorization"] = f"Bearer {cred.token}"
        payload = PayloadMaster.build_alice_web_payload(pos, cred, limit_price=limit_price, force_limit=True)

    auth_err = None
    data = None
    try:
        _, data = await _broker_http_request("POST", url, str(cred.static_ip or ""), headers=headers, json_data=payload)
    except PermissionError as pe:
        auth_err = pe

    if auth_err is None:
        ok, status_msg = _check_order_success(data, flow_mode)
        if ok:
            return {"success": True, "broker_order_id": status_msg, "immediate_price": 0.0, "message": "MPP Limit order placed"}
    else:
        status_msg = str(auth_err)

    if _is_alice_auth_error(data, auth_err):
        from credentials.aliceblue import login_aliceblue
        new_tok = await login_aliceblue(cred)
        if new_tok:
            headers["Authorization"] = f"Bearer {new_tok}"
            _, data = await _broker_http_request("POST", url, str(cred.static_ip or ""), headers=headers, json_data=payload)
            ok2, status_msg2 = _check_order_success(data, flow_mode)
            if ok2:
                return {"success": True, "broker_order_id": status_msg2, "immediate_price": 0.0, "message": "MPP Limit order placed"}
            status_msg = status_msg2

    return {"success": False, "broker_order_id": "", "immediate_price": 0.0, "message": status_msg}


async def _alice_get_status(pos: Position, cred: Credential, broker_order_id: str, extra: Optional[dict] = None) -> Dict[str, Any]:
    async def _query_sdk_history() -> Optional[Dict[str, Any]]:
        try:
            sc, resp = await _broker_http_request(
                "POST", ALICE_SDK_HISTORY_URL, str(cred.static_ip or ""), headers=_alice_sdk_headers(cred),
                json_data={"brokerOrderId": str(broker_order_id)},
            )
            if _is_rate_limit_error(sc, resp):
                return {"state": "ERROR", "traded_price": 0.0, "reason": "Rate limited (429)", "rate_limited": True, "extra": {}}
            if isinstance(resp, dict) and str(resp.get("status", "")).lower() == "ok" and isinstance(resp.get("result"), list) and resp["result"]:
                row = resp["result"][0]
                ost = str(row.get("orderStatus") or row.get("status") or "").lower().strip()
                if ost in ("rejected", "cancelled", "canceled"):
                    return {"state": "CANCELLED", "traded_price": 0.0, "reason": str(row.get("rejectionReason") or row.get("cancelReason") or ost), "extra": {}}
                tp = _parse_float(row.get("averageTradedPrice") or row.get("avgPrice"))
                if tp > 0 or ost in ("complete", "traded", "filled", "executed"):
                    return {"state": "TRADED", "traded_price": round(tp, 2), "reason": "", "extra": {}}
                return {"state": "OPEN", "traded_price": 0.0, "reason": "", "extra": {}}
        except Exception:
            pass
        return None

    async def _query_web_history() -> Optional[Dict[str, Any]]:
        try:
            web_h = dict(ALICE_WEB_HEADERS)
            web_h["Authorization"] = f"Bearer {cred.token}"
            sc, wresp = await _broker_http_request(
                "POST", ALICE_WEB_HISTORY_URL, str(cred.static_ip or ""), headers=web_h,
                json_data={"orderNo": str(broker_order_id)},
            )
            if _is_rate_limit_error(sc, wresp):
                return {"state": "ERROR", "traded_price": 0.0, "reason": "Rate limited (429)", "rate_limited": True, "extra": {}}
            items = wresp.get("result") if isinstance(wresp, dict) else (wresp if isinstance(wresp, list) else [])
            if isinstance(items, list) and items:
                for it in items:
                    if not isinstance(it, dict):
                        continue
                    st = str(it.get("status") or "").upper().strip()
                    if st in ("REJECTED", "CANCELLED", "CANCELED"):
                        return {"state": "CANCELLED", "traded_price": 0.0, "reason": str(it.get("reason") or it.get("emsg") or st), "extra": {}}
                    if st == "COMPLETE":
                        tp = _parse_float(it.get("avgPrice") or it.get("averageTradedPrice"))
                        return {"state": "TRADED", "traded_price": round(tp, 2), "reason": "", "extra": {}}
                return {"state": "OPEN", "traded_price": 0.0, "reason": "", "extra": {}}
        except Exception:
            pass
        return None

    flow_mode = getattr(settings, "ALICE_BLUE_FLOW", "WEB").upper()
    first, second = (_query_sdk_history, _query_web_history) if flow_mode == "SDK" else (_query_web_history, _query_sdk_history)
    res = await first()
    if res is not None:
        return res
    res = await second()
    if res is not None:
        return res

    return {"state": "OPEN", "traded_price": 0.0, "reason": "", "extra": {}}


async def _alice_modify(pos: Position, cred: Credential, broker_order_id: str, new_price: float, extra: Optional[dict] = None) -> Dict[str, Any]:
    payload = {
        "brokerOrderId": str(broker_order_id),
        "quantity": abs(int(pos.quantity)),
        "price": round_tick_price(new_price),
        "orderType": "LIMIT",
        "validity": "DAY",
        "disclosedQuantity": 0,
        "slTriggerPrice": 0.0,
    }
    sc, resp = await _broker_http_request(
        "POST", ALICE_SDK_MODIFY_URL, str(cred.static_ip or ""),
        headers=_alice_sdk_headers(cred), json_data=payload,
    )
    ok = isinstance(resp, dict) and str(resp.get("status", "")).lower() == "ok"
    return {"success": ok, "rate_limited": (not ok) and _is_rate_limit_error(sc, resp), "message": "Order modified" if ok else str(resp)}


async def _alice_cancel(pos: Position, cred: Credential, broker_order_id: str, extra: Optional[dict] = None) -> Dict[str, Any]:
    _, resp = await _broker_http_request(
        "POST", ALICE_SDK_CANCEL_URL, str(cred.static_ip or ""),
        headers=_alice_sdk_headers(cred), json_data={"brokerOrderId": str(broker_order_id)},
    )
    ok = isinstance(resp, dict) and str(resp.get("status", "")).lower() == "ok"
    return {"success": ok, "message": "Order cancelled" if ok else str(resp)}


# ─────────────────────────────────────────────────────────────────────────────
# MSTOCK
# ─────────────────────────────────────────────────────────────────────────────

def _mstock_headers(cred: Credential) -> Dict[str, str]:
    return {
        "Authorization": f"Bearer {cred.token}",
        "X-PrivateKey": cred.api_key or "",
        "X-Mirae-Version": "1",
        "Content-Type": "application/json",
    }


async def _resolve_mstock_symbol(pos: Position) -> str:
    tsym = await get_mstock_trading_symbol(pos.symbol, str(pos.token), pos.exchange)
    if tsym:
        return tsym
    tsym = pos.symbol
    if pos.exchange.upper() == "NSE" and not tsym.endswith("-EQ") and not any(s in tsym for s in ("CE", "PE", "FUT")):
        return f"{pos.symbol}-EQ"
    if pos.exchange.upper() == "BSE" and "-" not in tsym and not any(s in tsym for s in ("CE", "PE", "FUT")):
        return f"{pos.symbol}-A"
    return tsym


async def _mstock_place_mpp(pos: Position, cred: Credential, limit_price: float) -> Dict[str, Any]:
    tsym = await _resolve_mstock_symbol(pos)
    payload = PayloadMaster.build_mstock_payload(pos, tsym, limit_price=limit_price, force_limit=True)
    _, resp = await _broker_http_request(
        "POST", MSTOCK_REGULAR_URL, str(cred.static_ip or ""),
        headers=_mstock_headers(cred), json_data=payload,
    )
    obj = resp[0] if isinstance(resp, list) and resp else resp
    if isinstance(obj, dict):
        data_val = obj.get("data")
        if (obj.get("status") in (True, "true") or str(obj.get("message", "")).upper() == "SUCCESS") and isinstance(data_val, dict) and data_val.get("orderid"):
            return {"success": True, "broker_order_id": str(data_val["orderid"]), "immediate_price": 0.0, "message": "MPP Limit order placed"}
    return {"success": False, "broker_order_id": "", "immediate_price": 0.0, "message": str(resp)}


async def _mstock_get_status(pos: Position, cred: Credential, broker_order_id: str, extra: Optional[dict] = None) -> Dict[str, Any]:
    sc, resp = await _broker_http_request("GET", MSTOCK_ORDERS_URL, str(cred.static_ip or ""), headers=_mstock_headers(cred))
    if _is_rate_limit_error(sc, resp):
        return {"state": "ERROR", "traded_price": 0.0, "reason": "Rate limited (429)", "rate_limited": True, "extra": {}}
    if isinstance(resp, dict) and resp.get("status") and isinstance(resp.get("data"), list):
        target = str(broker_order_id).strip()
        for o in resp["data"]:
            if not isinstance(o, dict):
                continue
            if str(o.get("orderid") or "").strip() != target:
                continue
            st = str(o.get("status") or "").lower().strip()
            if st in ("rejected", "cancelled", "canceled"):
                return {"state": "CANCELLED", "traded_price": 0.0, "reason": str(o.get("text") or o.get("message") or st), "extra": {}}
            avg_p = _parse_float(o.get("averageprice"))
            if avg_p > 0 or st in ("complete", "traded", "filled"):
                return {"state": "TRADED", "traded_price": round(avg_p, 2), "reason": "", "extra": {}}
            return {"state": "OPEN", "traded_price": 0.0, "reason": "", "extra": {}}
    return {"state": "OPEN", "traded_price": 0.0, "reason": "", "extra": {}}


async def _mstock_modify(pos: Position, cred: Credential, broker_order_id: str, new_price: float, extra: Optional[dict] = None) -> Dict[str, Any]:
    tsym = await _resolve_mstock_symbol(pos)
    base = PayloadMaster.build_mstock_payload(pos, tsym, limit_price=new_price, force_limit=True)
    body = {
        "variety": "NORMAL",
        "orderid": str(broker_order_id),
        "ordertype": "LIMIT",
        "producttype": base["producttype"],
        "duration": "DAY",
        "price": base["price"],
        "quantity": base["quantity"],
        "tradingsymbol": base["tradingsymbol"],
        "symboltoken": base["symboltoken"],
        "exchange": base["exchange"],
        "triggerprice": "0",
    }
    url = f"{MSTOCK_REGULAR_URL}/{broker_order_id}"
    sc, resp = await _broker_http_request("PUT", url, str(cred.static_ip or ""), headers=_mstock_headers(cred), json_data=body)
    ok = isinstance(resp, dict) and bool(resp.get("status"))
    return {"success": ok, "rate_limited": (not ok) and _is_rate_limit_error(sc, resp), "message": "Order modified" if ok else str(resp)}


async def _mstock_cancel(pos: Position, cred: Credential, broker_order_id: str, extra: Optional[dict] = None) -> Dict[str, Any]:
    url = f"{MSTOCK_REGULAR_URL}/{broker_order_id}"
    _, resp = await _broker_http_request(
        "DELETE", url, str(cred.static_ip or ""),
        headers=_mstock_headers(cred), json_data={"variety": "NORMAL", "orderid": str(broker_order_id)},
    )
    ok = isinstance(resp, dict) and bool(resp.get("status"))
    return {"success": ok, "message": "Order cancelled" if ok else str(resp)}


async def _mstock_fetch_ltp(pos: Position, cred: Credential) -> float:
    exch = str(pos.exchange or "").upper().strip()
    if exch == "BSE":
        exch = "BFO"
    elif exch == "NSE":
        exch = "NFO"
    try:
        _, qresp = await asyncio.wait_for(
            _broker_http_request(
                "GET", MSTOCK_QUOTE_URL, str(cred.static_ip or ""),
                headers=_mstock_headers(cred),
                json_data={"mode": "LTP", "exchangeTokens": {exch: [str(pos.token)]}},
            ),
            timeout=2.0,
        )
        fetched = (qresp.get("data") or {}).get("fetched") if isinstance(qresp, dict) and isinstance(qresp.get("data"), dict) else []
        if isinstance(fetched, list) and fetched:
            return _parse_float(fetched[0].get("ltp"))
    except Exception:
        pass
    return 0.0


# ─────────────────────────────────────────────────────────────────────────────
# UNIFIED DISPATCHERS
# ─────────────────────────────────────────────────────────────────────────────

_BROKER_HANDLERS = {
    "AXIS DIRECT": {
        "place": _axis_place_mpp,
        "status": _axis_get_status,
        "modify": _axis_modify,
        "cancel": _axis_cancel,
        "ltp": _axis_fetch_ltp,
    },
    "KOTAK NEO": {
        "place": _kotak_place_mpp,
        "status": _kotak_get_status,
        "modify": _kotak_modify,
        "cancel": _kotak_cancel,
        "ltp": _kotak_fetch_ltp,
    },
    "FYERS": {
        "place": _fyers_place_mpp,
        "status": _fyers_get_status,
        "modify": _fyers_modify,
        "cancel": _fyers_cancel,
    },
    "FLATTRADE": {
        "place": _flattrade_place_mpp,
        "status": _flattrade_get_status,
        "modify": _flattrade_modify,
        "cancel": _flattrade_cancel,
    },
    "ALICE BLUE": {
        "place": _alice_place_mpp,
        "status": _alice_get_status,
        "modify": _alice_modify,
        "cancel": _alice_cancel,
    },
    "MSTOCK": {
        "place": _mstock_place_mpp,
        "status": _mstock_get_status,
        "modify": _mstock_modify,
        "cancel": _mstock_cancel,
        "ltp": _mstock_fetch_ltp,
    },
}


async def place_mpp_exit_order(pos: Position, cred: Credential, limit_price: float) -> Dict[str, Any]:
    """Places an MPP LIMIT exit order on the broker for the specified position."""
    handler = _BROKER_HANDLERS.get(_normalize_broker_key(cred.broker), {}).get("place")
    if not handler:
        return {"success": False, "broker_order_id": "", "immediate_price": 0.0, "message": f"Unsupported broker: {cred.broker}"}
    try:
        return await handler(pos, cred, limit_price)
    except Exception as e:
        await logger_api.error(f"❌ [MPP Place Exception] ({cred.client_id}) {pos.symbol}: {e}")
        return {"success": False, "broker_order_id": "", "immediate_price": 0.0, "message": str(e)}


async def get_mpp_order_status(pos: Position, cred: Credential, broker_order_id: str, extra: Optional[dict] = None) -> Dict[str, Any]:
    """Polls the broker for the execution/cancellation status of a pending MPP order."""
    handler = _BROKER_HANDLERS.get(_normalize_broker_key(cred.broker), {}).get("status")
    if not handler:
        return {"state": "ERROR", "traded_price": 0.0, "reason": f"Unsupported broker: {cred.broker}", "extra": {}}
    try:
        return await handler(pos, cred, broker_order_id, extra)
    except Exception as e:
        logger.debug(f"MPP status poll error for {cred.broker}:{pos.client_id} ({broker_order_id}): {e}")
        return {"state": "ERROR", "traded_price": 0.0, "reason": str(e), "extra": extra or {}}


async def modify_mpp_limit_order(
    pos: Position,
    cred: Credential,
    broker_order_id: str,
    new_price: float,
    extra: Optional[dict] = None,
) -> Dict[str, Any]:
    """Modifies an open MPP limit order price at the broker."""
    handler = _BROKER_HANDLERS.get(_normalize_broker_key(cred.broker), {}).get("modify")
    if not handler:
        return {"success": False, "message": f"Modify not supported for broker {cred.broker}"}
    try:
        return await handler(pos, cred, broker_order_id, new_price, extra)
    except Exception as e:
        await logger_api.error(f"❌ [MPP Modify Exception] ({cred.client_id}) {pos.symbol}: {e}")
        return {"success": False, "message": str(e)}


async def cancel_mpp_limit_order(
    pos: Position,
    cred: Credential,
    broker_order_id: str,
    extra: Optional[dict] = None,
) -> Dict[str, Any]:
    """Cancels an open MPP limit order at the broker."""
    handler = _BROKER_HANDLERS.get(_normalize_broker_key(cred.broker), {}).get("cancel")
    if not handler:
        return {"success": False, "message": f"Cancel not supported for broker {cred.broker}"}
    try:
        return await handler(pos, cred, broker_order_id, extra)
    except Exception as e:
        await logger_api.error(f"❌ [MPP Cancel Exception] ({cred.client_id}) {pos.symbol}: {e}")
        return {"success": False, "message": str(e)}


async def fetch_mpp_live_ltp(pos: Position, cred: Credential, fallback_ltp: float = 0.0) -> float:
    """Fetches freshest live LTP via broker quote API when available, falling back to latest Chronos LTP."""
    handler = _BROKER_HANDLERS.get(_normalize_broker_key(cred.broker), {}).get("ltp")
    if handler:
        val = await handler(pos, cred)
        if val and val > 0:
            return round_tick_price(val)
    return round_tick_price(fallback_ltp) if fallback_ltp > 0 else 0.0
