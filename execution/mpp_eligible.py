"""
execution/mpp_eligible.py — Instrument Classification & MPP Eligibility Rules.

Implements Plato-aligned MPP rules for DRMT exits:
- Stock Options (OPTSTK): MPP-eligible across ALL brokers.
- Index Options (OPTIDX): MPP-eligible for Axis Direct and Kotak Neo.
- Cash Equity, Futures, and Index Options on other brokers: standard immediate exit.
"""

import re
from models.schemas import Position

_INDEX_ROOTS = (
    "BANKNIFTY",
    "MIDCPNIFTY",
    "FINNIFTY",
    "NIFTYNXT50",
    "NIFTYIT",
    "NIFTY",
    "SENSEX50",
    "BANKEX",
    "SENSEX",
    "INDIAVIX",
)

_MPP_OPTIDX_BROKERS = {
    "AXIS",
    "AXIS DIRECT",
    "AXISDIRECT",
    "KOTAK",
    "KOTAK NEO",
    "KOTAKNEO",
}

_COMPACT_OPTION_RE = re.compile(r"\d{2}[A-Z]{3}\d{2}[CP]\d+(?:\.\d+)?$")
_WEEKLY_OPTION_RE = re.compile(r"[A-Z]+\d{2}[A-Z]\d{2,}[CP]\d+(?:\.\d+)?$")


def round_tick_price(price: float, tick: float = 0.05) -> float:
    """Rounds a positive price to the nearest NSE/BSE option tick (0.05)."""
    try:
        val = float(price or 0.0)
    except (TypeError, ValueError):
        return 0.0
    if val <= 0:
        return 0.0
    rounded = round(round(val / tick) * tick, 2)
    return max(tick, rounded)


def _strip_exchange_prefix(symbol: str) -> str:
    """Removes exchange prefix like 'NSE:' or 'NFO:' from a symbol string."""
    sym = str(symbol or "").strip().upper()
    if ":" in sym:
        sym = sym.split(":", 1)[1].strip()
    return sym


def _is_index_symbol(clean_sym: str) -> bool:
    """Returns True when the normalized symbol starts with a recognized index underlying."""
    for root in _INDEX_ROOTS:
        if clean_sym.startswith(root):
            rest = clean_sym[len(root):]
            if not rest or rest[0].isdigit() or rest[0] in (" ", "-"):
                return True
    return False


def classify_instrument_type(pos: Position) -> str:
    """Classifies a Position into OPTIDX, OPTSTK, FUTIDX, FUTSTK, or EQUITY."""
    clean_sym = _strip_exchange_prefix(getattr(pos, "symbol", ""))
    is_idx = _is_index_symbol(clean_sym)

    if clean_sym.endswith("FUT") or "-FUT" in clean_sym or " FUT" in clean_sym:
        return "FUTIDX" if is_idx else "FUTSTK"

    is_option_suffix = clean_sym.endswith(("CE", "PE", "-CE", "-PE", " CE", " PE"))
    is_compact_opt = bool(_COMPACT_OPTION_RE.search(clean_sym) or _WEEKLY_OPTION_RE.search(clean_sym))
    if is_option_suffix or is_compact_opt:
        return "OPTIDX" if is_idx else "OPTSTK"

    return "EQUITY"


def is_mpp_eligible(pos: Position) -> bool:
    """Returns True when a Position qualifies for async MPP Limit + Chasing exit."""
    inst_type = classify_instrument_type(pos)
    if inst_type == "OPTSTK":
        return True
    if inst_type == "OPTIDX":
        broker_norm = str(getattr(pos, "broker", "") or "").strip().upper()
        return broker_norm in _MPP_OPTIDX_BROKERS
    return False


def get_chase_interval_seconds(instrument_type: str) -> int:
    """Returns Plato chasing interval: 5s for OPTIDX, 30s for OPTSTK."""
    return 5 if str(instrument_type or "").upper() == "OPTIDX" else 30


def build_position_key(pos: Position) -> str:
    """Builds canonical uppercase key matching execution.engine._build_exit_key."""
    return ":".join((
        str(pos.broker or "").strip().upper(),
        str(pos.client_id or "").strip().upper(),
        str(pos.symbol or "").strip().upper(),
        str(pos.exchange or "").strip().upper(),
        str(pos.product_type or "").strip().upper(),
    ))
