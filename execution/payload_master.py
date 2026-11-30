"""
execution/payload_master.py — Centralized Order Payload Master for DRMT V2.
Unifies order payload generation across all 6 supported brokers:
1. AXIS DIRECT
2. KOTAK NEO
3. MSTOCK
4. ALICE BLUE (Web & SDK)
5. FLATTRADE
6. FYERS
Ensures consistent product codes, transaction side inversion on square-off,
and exchange segment routing across the entire execution engine.
"""

import hashlib
import json
import uuid
from typing import Dict, Any, List, Optional
from models.schemas import Position, Credential

from execution.axis_instruments import get_axis_script_id
from execution.kotak_instruments import resolve_kotak_exchange_segment
from execution.flattrade_instruments import resolve_flattrade_exchange
from execution.alice_instruments import resolve_alice_exchange
from execution.mpp_eligible import round_tick_price


class PayloadMaster:
    """Central factory for building broker-compliant exit/square-off order payloads."""

    @staticmethod
    def build_axis_payload(pos: Position, cred: Credential, limit_price: Optional[float] = None) -> Dict[str, Any]:
        """Builds Axis Direct order payload with Market Protection Pricing (MPP) for Options."""
        raw_qty = int(pos.quantity)
        if raw_qty == 0:
            raise ValueError(f"Cannot build Axis Direct exit order for zero-quantity position: {pos.symbol}")
        txn_type = "SELL" if raw_qty > 0 else "BUY"
        qty = abs(raw_qty)

        exch_upper = str(pos.exchange or "").upper().strip()
        sym_upper = str(pos.symbol or "").upper().strip()
        is_derivative = exch_upper in ("NFO", "BFO", "NSE_FO", "BSE_FO") or any(
            x in sym_upper for x in ("-CE", "-PE", " CE", " PE", " FUT", "-FUT")
        )
        seg = "FO" if is_derivative else "EQ"

        if "_" in exch_upper:
            exchange_formatted = exch_upper
        elif is_derivative:
            exchange_formatted = "BSE_FO" if ("BSE" in exch_upper or "BFO" in exch_upper) else "NSE_FO"
        else:
            exchange_formatted = "BSE_EQ" if ("BSE" in exch_upper) else "NSE_EQ"

        if limit_price is not None and limit_price > 0:
            order_price = round_tick_price(limit_price)
        else:
            is_option = any(x in sym_upper for x in ("-CE", "-PE", " CE", " PE")) or exch_upper in ("NFO", "BFO")
            if is_option:
                order_price = float(pos.ltp) if pos.ltp > 0 else float(pos.avg_price)
                order_price = round(order_price, 2)
            else:
                order_price = 0.0

        script_id = str(pos.token or "").strip()
        if not script_id.isdigit():
            script_id = get_axis_script_id(pos.symbol) or script_id or str(pos.symbol)
        order_ref_id = str(uuid.uuid4())[:15]

        return {
            "orderRefId": order_ref_id,
            "segment": seg,
            "exchange": exchange_formatted,
            "scriptId": script_id,
            "transactionType": txn_type,
            "productType": "DELIVERY",
            "orderType": "RL",
            "totalQty": qty,
            "disclosedQty": 0,
            "orderPrice": order_price,
            "triggerPrice": 0.0,
            "validityType": "DAY",
            "validityDays": 1,
            "isAmo": False,
        }

    @staticmethod
    def build_kotak_payload(
        pos: Position,
        limit_price: Optional[float] = None,
        force_limit: bool = False,
    ) -> Dict[str, str]:
        """Builds Kotak Neo urlencoded form payload for market or MPP limit exit."""
        kotak_txn = "S" if pos.quantity > 0 else "B"
        qty = abs(pos.quantity)

        prod_upper = (pos.product_type or "").upper()
        if prod_upper in ("CNC", "DELIVERY", "C"):
            product_code = "CNC"
        elif prod_upper in ("NRML", "NORMAL", "CARRYFORWARD", "M"):
            product_code = "NRML"
        else:
            product_code = "MIS"

        ex_seg = resolve_kotak_exchange_segment(pos.exchange, pos.symbol)

        tok_val = str(pos.token or "").strip()
        if not tok_val.isdigit():
            # In-memory fast lookup fallback from Kotak instruments
            try:
                from execution.kotak_instruments import _kotak_symbol_to_token
                sym_clean = str(pos.symbol or "").strip().upper()
                base_sym = sym_clean.replace("-EQ", "")
                lookup = (
                    _kotak_symbol_to_token.get(f"{ex_seg}:{sym_clean}")
                    or _kotak_symbol_to_token.get(sym_clean)
                    or _kotak_symbol_to_token.get(f"{ex_seg}:{base_sym}")
                    or _kotak_symbol_to_token.get(base_sym)
                )
                if lookup and str(lookup).isdigit():
                    tok_val = str(lookup)
            except Exception:
                pass

        is_limit = force_limit and limit_price is not None and limit_price > 0
        pr_str = str(round_tick_price(limit_price)) if is_limit else "0"
        pt_str = "L" if is_limit else "MKT"
        tp_str = "0" if is_limit else (tok_val or str(pos.token or pos.symbol))

        order_values = {
            "am": "NO",
            "dq": "0",
            "es": ex_seg,
            "mp": "0",
            "pc": product_code,
            "pr": pr_str,
            "pt": pt_str,
            "qt": str(qty),
            "rt": "DAY",
            "tp": tp_str,
            "ts": str(pos.symbol).strip(),
            "tt": kotak_txn,
            "ig": str(uuid.uuid4())[:15],
            "os": "APP",
        }
        return {"jData": json.dumps(order_values)}

    @staticmethod
    def build_mstock_payload(
        pos: Position,
        trading_symbol: str,
        limit_price: Optional[float] = None,
        force_limit: bool = False,
    ) -> Dict[str, Any]:
        """Builds MStock OpenAPI regular market or MPP limit exit payload."""
        prod_type = (pos.product_type or "").upper()
        if prod_type in ("NFO", "BFO", "NCR", "CARRYFORWARD", "NRML"):
            prod_type = "CARRYFORWARD"
        elif prod_type in ("MIS", "INTRADAY"):
            prod_type = "INTRADAY"
        elif prod_type in ("CNC", "DELIVERY"):
            prod_type = "DELIVERY"

        tran_type = "SELL" if pos.quantity > 0 else "BUY"
        qty = abs(pos.quantity)
        order_tag = str(uuid.uuid4()).replace("-", "")[:15]
        is_limit = force_limit and limit_price is not None and limit_price > 0

        return {
            "variety": "NORMAL",
            "tradingsymbol": trading_symbol or pos.symbol,
            "symboltoken": str(pos.token),
            "exchange": pos.exchange,
            "transactiontype": tran_type,
            "ordertype": "LIMIT" if is_limit else "MARKET",
            "quantity": str(qty),
            "producttype": prod_type,
            "price": str(round_tick_price(limit_price)) if is_limit else "0",
            "triggerprice": "0",
            "squareoff": "0",
            "stoploss": "0",
            "trailingStopLoss": "",
            "disclosedquantity": "0",
            "duration": "DAY",
            "ordertag": order_tag,
        }

    @staticmethod
    def _resolve_alice_product(product_type: Any, resolved_exchange: str, is_sdk: bool = False) -> str:
        """Resolves normalized AliceBlue product code symmetrically across Web (OMK) and SDK flows."""
        prod_upper = str(product_type or "").strip().upper()
        is_cash = resolved_exchange in ("NSE", "BSE")

        if prod_upper in ("INTRADAY", "MIS", "I", "BO", "B", "CO", "H"):
            return "INTRADAY" if is_sdk else "MIS"
        if prod_upper in ("DELIVERY", "CNC", "LONGTERM", "C"):
            if is_sdk:
                return "LONGTERM" if is_cash else "NORMAL"
            return "CNC" if is_cash else "NRML"
        if prod_upper == "MTF":
            if is_sdk:
                return "MTF" if is_cash else "NORMAL"
            return "MTF" if is_cash else "NRML"
        if prod_upper in ("CARRYFORWARD", "NRML", "NORMAL", "MARGIN", "M"):
            if is_sdk:
                return "LONGTERM" if is_cash else "NORMAL"
            return "CNC" if is_cash else "NRML"
        return "INTRADAY" if is_sdk else "MIS"

    @staticmethod
    def build_alice_web_payload(
        pos: Position,
        cred: Optional[Credential] = None,
        limit_price: Optional[float] = None,
        force_limit: bool = False,
    ) -> List[Dict[str, Any]]:
        """Builds Alice Blue ANT Web OMK order payload."""
        trans_type = "S" if pos.quantity > 0 else "B"
        qty = abs(pos.quantity)
        exch = resolve_alice_exchange(pos.exchange, pos.symbol)
        prod = PayloadMaster._resolve_alice_product(pos.product_type, exch, is_sdk=False)
        cid = (cred.client_id if cred and cred.client_id else getattr(pos, "client_id", "DRMT_DEFAULT")) or "DRMT_DEFAULT"
        device_id = hashlib.md5(f"DRMT_ALICE_{cid}".encode()).hexdigest()
        is_limit = force_limit and limit_price is not None and limit_price > 0
        price_val = round_tick_price(limit_price) if is_limit else 0

        return [{
            "deviceNumber": device_id,
            "exchange": exch,
            "token": str(pos.token),
            "tradingSymbol": pos.symbol,
            "ltp": "",
            "qty": str(qty),
            "price": price_val,
            "product": prod,
            "priceType": "LMT" if is_limit else "MKT",
            "orderType": "Regular",
            "transType": trans_type,
            "ret": "DAY",
            "triggerPrice": 0,
            "disclosedQty": "",
            "mktProtection": "",
            "target": "",
            "stopLoss": "",
            "trailingStopLoss": "",
            "orderTag": "DRMT_EXIT",
        }]

    @staticmethod
    def build_alice_sdk_payload(
        pos: Position,
        cred: Optional[Credential] = None,
        limit_price: Optional[float] = None,
    ) -> List[Dict[str, Any]]:
        """Builds Alice Blue Open-API SDK order payload with explicit MPP or marketable limit safeguard."""
        trans_type = "SELL" if pos.quantity > 0 else "BUY"
        qty = abs(pos.quantity)
        exch = resolve_alice_exchange(pos.exchange, pos.symbol)
        prod = PayloadMaster._resolve_alice_product(pos.product_type, exch, is_sdk=True)

        if limit_price is not None and limit_price > 0:
            order_limit_price = round_tick_price(limit_price)
        else:
            base_price = pos.ltp if (pos.ltp and pos.ltp > 0) else (pos.avg_price if (pos.avg_price and pos.avg_price > 0) else 0.0)
            if base_price > 0:
                raw_price = max(0.05, base_price * 0.99) if trans_type == "SELL" else (base_price * 1.01)
                order_limit_price = round_tick_price(raw_price)
            else:
                order_limit_price = 0.05

        cid = (cred.client_id if cred and cred.client_id else getattr(pos, "client_id", "DRMT_DEFAULT")) or "DRMT_DEFAULT"
        device_id = hashlib.md5(f"DRMT_ALICE_{cid}".encode()).hexdigest()

        return [{
            "exchange": exch,
            "instrumentId": str(pos.token),
            "transactionType": trans_type,
            "quantity": qty,
            "product": prod,
            "orderComplexity": "REGULAR",
            "orderType": "LIMIT",
            "validity": "DAY",
            "price": order_limit_price,
            "disclosedQuantity": 0,
            "orderTag": "DRMT_EXIT",
            "deviceId": device_id,
        }]

    @staticmethod
    def _resolve_flattrade_prd(product_type: Any) -> str:
        """Maps normalized product types into Flattrade single-letter product codes."""
        prod_type = str(product_type or "").upper()
        if prod_type in ("CNC", "DELIVERY", "C"):
            return "C"
        if prod_type in ("NRML", "NORMAL", "CARRYFORWARD", "M"):
            return "M"
        if prod_type in ("MIS", "INTRADAY", "I"):
            return "I"
        if prod_type in ("BO", "B"):
            return "B"
        if prod_type in ("CO", "H"):
            return "H"
        return prod_type

    @staticmethod
    def build_flattrade_payload(
        pos: Position,
        cred: Credential,
        limit_price: Optional[float] = None,
        force_limit: bool = False,
    ) -> Dict[str, Any]:
        """Builds Flattrade Shoonya JSON order payload."""
        tran_type = "S" if pos.quantity > 0 else "B"
        qty = abs(pos.quantity)
        prd = PayloadMaster._resolve_flattrade_prd(pos.product_type)
        exch = resolve_flattrade_exchange(pos.exchange, pos.symbol)
        app_inst_id = str(uuid.uuid4())
        is_limit = force_limit and limit_price is not None and limit_price > 0

        return {
            "uid": cred.client_id,
            "actid": cred.client_id,
            "exch": exch,
            "tsym": pos.symbol,
            "qty": str(qty),
            "prc": str(round_tick_price(limit_price)) if is_limit else "0",
            "prd": prd,
            "trantype": tran_type,
            "prctyp": "LMT" if is_limit else "MKT",
            "ret": "DAY",
            "remarks": app_inst_id,
            "app_inst_id": app_inst_id,
            "jKey": cred.token,
            "jkey": cred.token,
        }

    @staticmethod
    def encode_flattrade_sdk_form(j_data: str, j_key: str) -> str:
        """Builds Pi Connect jData/jKey body preserving raw JSON syntax while escaping '&' as \\u0026."""
        safe_j_data = str(j_data or "").replace("&", "\\u0026")
        return f"jData={safe_j_data}&jKey={j_key or ''}"

    @staticmethod
    def build_flattrade_sdk_payload(
        pos: Position,
        cred: Credential,
        limit_price: Optional[float] = None,
    ) -> str:
        """Builds Flattrade Pi Connect form-encoded order payload (jData=...&jKey=...)."""
        tran_type = "S" if pos.quantity > 0 else "B"
        qty = abs(pos.quantity)
        prd = PayloadMaster._resolve_flattrade_prd(pos.product_type)
        exch = resolve_flattrade_exchange(pos.exchange, pos.symbol)
        remarks = str(uuid.uuid4()).replace("-", "")[:15]

        if limit_price is not None and limit_price > 0:
            order_limit_price = round_tick_price(limit_price)
        else:
            # Calculate marketable limit price to satisfy Flattrade ALGO_CHK rule (MKT orders rejected for API)
            base_price = float(pos.ltp) if (pos.ltp and pos.ltp > 0) else (float(pos.avg_price) if (pos.avg_price and pos.avg_price > 0) else 0.0)
            sym_upper = str(pos.symbol or "").upper()
            is_option = any(x in sym_upper for x in ("-CE", "-PE", " CE", " PE")) or str(pos.exchange).upper() in ("NFO", "BFO")
            buffer_pct = 0.05 if is_option else 0.01

            if base_price > 0:
                raw_price = max(0.05, base_price * (1.0 - buffer_pct)) if tran_type == "S" else base_price * (1.0 + buffer_pct)
                order_limit_price = round_tick_price(raw_price)
            else:
                order_limit_price = 0.05

        j_data = json.dumps({
            "uid": cred.client_id,
            "actid": cred.client_id,
            "exch": exch,
            "tsym": pos.symbol,
            "qty": str(qty),
            "prc": str(order_limit_price),
            "prd": prd,
            "trantype": tran_type,
            "prctyp": "LMT",
            "ret": "DAY",
            "remarks": remarks,
        }, separators=(",", ":"))

        return PayloadMaster.encode_flattrade_sdk_form(j_data, cred.token)

    @staticmethod
    def build_fyers_payload(
        pos: Position,
        limit_price: Optional[float] = None,
        force_limit: bool = False,
    ) -> Dict[str, Any]:
        """Builds Fyers API v3 market or MPP limit exit order payload."""
        tran_type = -1 if pos.quantity > 0 else 1
        qty = abs(pos.quantity)

        prod = (pos.product_type or "").upper()
        if prod in ("CNC", "DELIVERY", "C"):
            fyers_product = "CNC"
        elif prod in ("NRML", "NORMAL", "CARRYFORWARD", "M"):
            fyers_product = "MARGIN"
        elif prod in ("BO", "B"):
            fyers_product = "BO"
        elif prod in ("CO", "H"):
            fyers_product = "CO"
        else:
            fyers_product = "INTRADAY"

        is_limit = force_limit and limit_price is not None and limit_price > 0

        return {
            "symbol": pos.symbol,
            "qty": qty,
            "type": 1 if is_limit else 2,
            "side": tran_type,
            "productType": fyers_product,
            "limitPrice": round_tick_price(limit_price) if is_limit else 0,
            "stopPrice": 0,
            "validity": "DAY",
            "disclosedQty": 0,
            "offlineOrder": False,
            "stopLoss": 0,
            "takeProfit": 0,
        }
