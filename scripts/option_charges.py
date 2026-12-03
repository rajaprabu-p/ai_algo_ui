"""Zerodha NIFTY options charges for one bought-then-sold position (no strategy imports).

The web app uses this to estimate charges for paper / live / backtest Excel files
written before the strategy added the charges_rs / net_pnl_rs columns. The rates and
formula are the same as scripts/strategy/engine.py (option_round_trip_charges);
scripts/tests/test_performance.py checks the two stay equal.
"""

OPTION_BROKERAGE_PER_ORDER_RS = 20.0  # flat per executed order (buy and sell each)
OPTION_STT_SELL_PCT = 0.15            # % of sell-side premium
OPTION_EXCHANGE_TXN_PCT = 0.03503     # NSE transaction charge, % of premium, both sides
OPTION_SEBI_PER_CRORE_RS = 10.0       # SEBI turnover fee, Rs per crore of premium, both sides
OPTION_STAMP_BUY_PCT = 0.003          # stamp duty, % of buy-side premium
OPTION_GST_PCT = 18.0                 # GST on brokerage + exchange + SEBI charges


def _num(value, default=0.0) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    return default if out != out else out   # NaN -> default


def option_round_trip_charges(entry_price, exit_price, qty) -> dict:
    """Charges in Rs (rounded to paise) by part, plus "total"."""
    qty = max(0, int(_num(qty)))
    buy_value = max(0.0, _num(entry_price)) * qty
    sell_value = max(0.0, _num(exit_price)) * qty
    turnover = buy_value + sell_value
    brokerage = 2.0 * OPTION_BROKERAGE_PER_ORDER_RS if turnover > 0 else 0.0
    stt = sell_value * OPTION_STT_SELL_PCT / 100.0
    exchange = turnover * OPTION_EXCHANGE_TXN_PCT / 100.0
    sebi = turnover * OPTION_SEBI_PER_CRORE_RS / 1e7
    stamp = buy_value * OPTION_STAMP_BUY_PCT / 100.0
    gst = (brokerage + exchange + sebi) * OPTION_GST_PCT / 100.0
    parts = {"brokerage": brokerage, "stt": stt, "exchange": exchange, "sebi": sebi, "stamp": stamp, "gst": gst}
    parts = {k: round(v, 2) for k, v in parts.items()}
    parts["total"] = round(sum(parts.values()), 2)
    return parts


def estimate_trade_charges(entry_price, exit_price, qty):
    """Total charges for one trade, or None when a price or the quantity is missing."""
    if _num(entry_price) <= 0 or _num(exit_price) <= 0 or _num(qty) <= 0:
        return None
    return option_round_trip_charges(entry_price, exit_price, qty)["total"]
