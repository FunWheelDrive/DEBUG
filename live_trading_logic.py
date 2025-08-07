import os
import json
import hmac
import hashlib
import requests
import time
from datetime import datetime
from dotenv import load_dotenv
from data_access import load_live_trading_state, save_live_trading_state
from data_access import load_bot_settings
from utils import pretty_now
from config import BOTS
from coinex_futures import cancel_all_stop_orders, cancel_specific_stop_orders, get_futures_balance
import logging

# Load .env file for keys
load_dotenv()
API_KEY = os.getenv("COINEX_API_KEY")
API_SECRET = os.getenv("COINEX_API_SECRET")
COINEX_BASE = "https://api.coinex.com/v2"

logging.basicConfig(filename='/home/funwheeldrive/CoinBot3.0/app.log', level=logging.DEBUG, format='%(asctime)s %(levelname)s: %(message)s')

def _sign_request(method, path, secret, params=None, body=""):
    if not secret:
        logging.error("API_SECRET is empty or not set")
        raise ValueError("API_SECRET is required for signing")
    if params is None:
        params = {}
    timestamp = str(int(time.time() * 1000))
    full_path = f"/v2{path}" if not path.startswith("/v2") else path
    query = "&".join([f"{k}={params[k]}" for k in sorted(params)]) if params else ""
    full_path = full_path + ("?" + query if query else "")
    sign_str = method.upper() + full_path + body + timestamp
    signature = hmac.new(secret.encode('utf-8'), sign_str.encode('utf-8'), hashlib.sha256).hexdigest()
    return signature, timestamp

def _headers(signature, timestamp):
    return {
        "X-COINEX-KEY": API_KEY,
        "X-COINEX-SIGN": signature,
        "X-COINEX-TIMESTAMP": timestamp,
        "Content-Type": "application/json"
    }

def _parse_buy_hours(buy_hours_str):
    windows = []
    if not buy_hours_str:
        return windows
    for window in buy_hours_str.split(","):
        window = window.strip()
        if "-" not in window:
            continue
        start_str, end_str = window.split("-")
        try:
            start = datetime.strptime(start_str.strip(), "%H:%M").time()
            end = datetime.strptime(end_str.strip(), "%H:%M").time()
            windows.append((start, end))
        except:
            continue
    return windows

def _in_buy_hours(windows):
    if not windows:
        return True  # Allow 24/7 if no windows specified
    now_time = datetime.now().time()
    for start, end in windows:
        if start <= now_time <= end:
            return True
    return False

def _get_market_index_price(symbol):
    path = "/futures/index"
    url = COINEX_BASE + path
    resp = requests.get(url, params={"market": symbol})
    try:
        data = resp.json()
        if data.get("code") == 0:
            return float(data["data"][0]["price"])
    except Exception:
        pass
    return None

def get_open_positions():
    path = "/futures/pending-position"
    url = COINEX_BASE + path
    params = {"market_type": "FUTURES"}
    signature, timestamp = _sign_request("GET", path, API_SECRET, params)
    headers = _headers(signature, timestamp)
    try:
        resp = requests.get(url, headers=headers, params=params)
        resp.raise_for_status()
        result = resp.json()
        if result.get("code") == 0:
            return result.get("data", [])
        else:
            return []
    except Exception as e:
        logging.error(f"get_open_positions: failed to fetch positions: {e}")
        return []

def place_futures_order(market, side, amount, order_type="market", price=None, leverage=None):
    path = "/futures/order"
    url = COINEX_BASE + path
    order_params = {
        "market": market,
        "market_type": "FUTURES",
        "side": side,
        "type": order_type,
        "amount": str(amount),
    }
    if price is not None and order_type == "limit":
        order_params["price"] = str(price)
    if leverage is not None:
        order_params["leverage"] = str(leverage)
    body_json = json.dumps(order_params, separators=(',', ':'))
    signature, timestamp = _sign_request("POST", path, API_SECRET, {}, body_json)
    headers = _headers(signature, timestamp)
    resp = requests.post(url, headers=headers, data=body_json)
    return resp.json()

def adjust_position_leverage(market, leverage, margin_mode="isolated"):
    path = "/futures/adjust-position-leverage"
    url = COINEX_BASE + path
    params = {
        "market": market,
        "market_type": "FUTURES",
        "margin_mode": margin_mode,
        "leverage": leverage
    }
    body_json = json.dumps(params, separators=(',', ':'))
    signature, timestamp = _sign_request("POST", path, API_SECRET, {}, body_json)
    headers = _headers(signature, timestamp)
    resp = requests.post(url, headers=headers, data=body_json)
    result = resp.json()
    return result

def handle_live_webhook(bot_id, action, symbol):
    logging.info(f"handle_live_webhook: processing action={action}, symbol={symbol}, bot_id={bot_id}")
    live_state = load_live_trading_state()
    if not (live_state.get("master", False) and live_state.get(bot_id, False)):
        logging.info(f"handle_live_webhook: live trading disabled for bot {bot_id}")
        return {"status": "error", "message": f"Live trading is disabled for bot {bot_id}."}

    settings = load_bot_settings(bot_id)
    leverage = int(settings.get("leverage", 5))
    stop_loss_pct = settings.get("stop_loss_pct", 2.5)
    take_profit_pct = settings.get("take_profit_pct", 3.0)
    allocation_pct = settings.get("allocation_pct", 100)
    buy_windows = _parse_buy_hours(settings.get("buy_hours", ""))
    entry_order_type = "market"
    exit_order_type = "market"

    if action in ["buy", "short"]:
        if not _in_buy_hours(buy_windows):
            return {"status": "skipped_out_of_hours", "message": f"Trade skipped for {symbol} due to buy hours restriction"}

        is_long = action == "buy"
        order_side = "buy" if is_long else "sell"
        current_pos = next((p for p in get_open_positions() if p['market'] == symbol), None)
        if current_pos and current_pos['side'] != ("long" if is_long else "short"):
            cancel_all_stop_orders(symbol)
            close_side = "sell" if current_pos['side'] == "long" else "buy"
            close_amount = abs(float(current_pos.get("open_interest", 0)))
            close_result = place_futures_order(
                market=symbol,
                side=close_side,
                amount=close_amount,
                order_type=exit_order_type,
                price=_get_market_index_price(symbol) if exit_order_type == "limit" else None
            )
            # Log the close
            close_log_entry = {
                "time": pretty_now(),
                "action": "sell" if current_pos['side'] == "long" else "cover",
                "symbol": symbol,
                "status": "live_sent",
                "order_type": exit_order_type,
                "volume": close_amount,
                "leverage": current_pos.get("leverage", 5),
                "entry_result": close_result,
                "take_profit": None,
                "stop_loss": None,
                "tp_price": None,
                "sl_price": None,
                "bot": BOTS[bot_id]["name"],
                "pnl": float(current_pos.get("unrealized_pnl", 0)),
                "margin": float(current_pos.get("margin_avbl", 0)),
                "reason": "Opposite Signal"
            }
            live_log_path = "data/live_trades.json"
            os.makedirs("data", exist_ok=True)
            try:
                with open(live_log_path, "r") as f:
                    live_log = json.load(f)
            except:
                live_log = []
            live_log.append(close_log_entry)
            with open(live_log_path, "w") as f:
                json.dump(live_log, f, indent=2)

        # Get balance for new position
        balance_data = get_futures_balance()
        available = 0.0
        if balance_data.get('code') == 0:
            for asset in balance_data.get("data", []):
                if asset.get("ccy") == "USDT":
                    available = float(asset.get("available", 0.0))
        margin = available * (allocation_pct / 100)
        position_value = margin * leverage
        price = _get_market_index_price(symbol)
        if not price:
            return {"status": "error", "message": f"Can't get price for {symbol}"}
        volume = round(position_value / price, 6)

        # Place entry order (market or limit)
        entry_result = place_futures_order(
            market=symbol,
            side=order_side,
            amount=volume,
            order_type=entry_order_type,
            price=price if entry_order_type == "limit" else None,
            leverage=leverage
        )

        adjust_position_leverage(symbol, leverage)

        entry_price = price
        if is_long:
            tp_price = round(entry_price * (1 + take_profit_pct / 100), 2)
            sl_price = round(entry_price * (1 - stop_loss_pct / 100), 2)
            close_side = "sell"
        else:
            tp_price = round(entry_price * (1 - take_profit_pct / 100), 2)
            sl_price = round(entry_price * (1 + stop_loss_pct / 100), 2)
            close_side = "buy"

        # TP order
        tp_params = {
            "market": symbol,
            "market_type": "FUTURES",
            "side": close_side,
            "type": "limit",
            "amount": str(volume),
            "price": str(tp_price),
            "trigger_price": str(tp_price),
            "trigger_price_type": "mark_price",
        }
        tp_body_json = json.dumps(tp_params, separators=(',', ':'))
        tp_signature, tp_timestamp = _sign_request("POST", "/futures/stop-order", API_SECRET, {}, tp_body_json)
        tp_headers = _headers(tp_signature, tp_timestamp)
        tp_resp = requests.post(COINEX_BASE + "/futures/stop-order", headers=tp_headers, data=tp_body_json)
        tp_result = tp_resp.json()

        # SL order
        sl_params = {
            "market": symbol,
            "market_type": "FUTURES",
            "side": close_side,
            "type": "limit",
            "amount": str(volume),
            "price": str(sl_price),
            "trigger_price": str(sl_price),
            "trigger_price_type": "mark_price",
        }
        sl_body_json = json.dumps(sl_params, separators=(',', ':'))
        sl_signature, sl_timestamp = _sign_request("POST", "/futures/stop-order", API_SECRET, {}, sl_body_json)
        sl_headers = _headers(sl_signature, sl_timestamp)
        sl_resp = requests.post(COINEX_BASE + "/futures/stop-order", headers=sl_headers, data=sl_body_json)
        sl_result = sl_resp.json()

        # Save position state (if any; assuming it's handled elsewhere as per original comments)

        log_entry = {
            "time": pretty_now(),
            "action": action,
            "symbol": symbol,
            "status": "live_sent",
            "order_type": entry_order_type,
            "volume": volume,
            "leverage": leverage,
            "entry_result": entry_result,
            "take_profit": tp_result,
            "stop_loss": sl_result,
            "tp_price": tp_price,
            "sl_price": sl_price,
            "bot": BOTS[bot_id]["name"]
        }

    elif action in ["sell", "cover"]:
        is_closing_long = action == "sell"
        expected_pos_side = "long" if is_closing_long else "short"
        current_pos = next((p for p in get_open_positions() if p['market'] == symbol), None)
        if not current_pos or current_pos.get("side") != expected_pos_side:
            return {"status": "skipped", "message": "No matching position to close"}

        size = float(current_pos.get("open_interest", 0))
        if size == 0:
            return {"status": "skipped", "message": "Position size is zero"}

        cancel_all_stop_orders(symbol)
        close_side = "sell" if is_closing_long else "buy"
        close_result = place_futures_order(
            market=symbol,
            side=close_side,
            amount=abs(size),
            order_type=exit_order_type,
            price=_get_market_index_price(symbol) if exit_order_type == "limit" else None
        )

        price = _get_market_index_price(symbol)
        if not price:
            price = float(current_pos.get("settle_price", 0.0))
        entry_price = float(current_pos.get("avg_entry_price", price))
        sl_price = round(entry_price * (1 - stop_loss_pct / 100) if expected_pos_side == "long" else entry_price * (1 + stop_loss_pct / 100), 2)
        tp_price = round(entry_price * (1 + take_profit_pct / 100) if expected_pos_side == "long" else entry_price * (1 - take_profit_pct / 100), 2)

        log_entry = {
            "time": pretty_now(),
            "action": action,
            "symbol": symbol,
            "status": "live_sent",
            "order_type": exit_order_type,
            "volume": size,
            "leverage": current_pos.get("leverage", 5),
            "entry_result": close_result,
            "take_profit": None,
            "stop_loss": None,
            "tp_price": tp_price,
            "sl_price": sl_price,
            "bot": BOTS[bot_id]["name"],
            "pnl": float(current_pos.get("unrealized_pnl", 0)),
            "margin": float(current_pos.get("margin_avbl", 0)),
            "reason": "Signal"
        }
    else:
        return {"status": "error", "message": f"Unsupported action: {action}"}

    # Save log entry
    live_log_path = "data/live_trades.json"
    os.makedirs("data", exist_ok=True)
    try:
        with open(live_log_path, "r") as f:
            live_log = json.load(f)
    except:
        live_log = []
    live_log.append(log_entry)
    with open(live_log_path, "w") as f:
        json.dump(live_log, f, indent=2)
    return log_entry