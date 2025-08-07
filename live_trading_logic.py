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
from coinex_futures import cancel_all_stop_orders, cancel_specific_stop_orders, get_futures_balance, safe_usdt_balance, get_market_info
import logging
from zoneinfo import ZoneInfo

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
    now_time = datetime.now(ZoneInfo("America/Edmonton")).time()
    for start, end in windows:
        if start <= now_time <= end:
            return True
    return False

def _get_market_index_price(symbol):
    path = "/futures/index"
    url = COINEX_BASE + path
    try:
        resp = requests.get(url, params={"market": symbol}, timeout=10)
        resp.raise_for_status()
        data = resp.json()
        if data.get("code") == 0 and data.get("data"):
            return float(data["data"][0]["price"])
    except Exception as e:
        logging.error(f"_get_market_index_price: failed for {symbol}: {e}")
    return None

def get_open_positions():
    path = "/futures/pending-position"
    url = COINEX_BASE + path
    params = {"market_type": "FUTURES"}
    signature, timestamp = _sign_request("GET", path, API_SECRET, params)
    headers = _headers(signature, timestamp)
    try:
        resp = requests.get(url, headers=headers, params=params, timeout=10)
        resp.raise_for_status()
        result = resp.json()
        if result.get("code") == 0:
            return result.get("data", [])
        else:
            logging.error(f"get_open_positions: API error: {result.get('message')}")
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
    try:
        resp = requests.post(url, headers=headers, data=body_json, timeout=10)
        resp.raise_for_status()
        return resp.json()
    except Exception as e:
        logging.error(f"place_futures_order: failed for {market}, side={side}: {e}")
        return {"code": -1, "message": str(e)}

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
    try:
        resp = requests.post(url, headers=headers, data=body_json, timeout=10)
        resp.raise_for_status()
        result = resp.json()
        return result
    except Exception as e:
        logging.error(f"adjust_position_leverage: failed for {market}: {e}")
        return {"code": -1, "message": str(e)}

def handle_live_webhook(bot_id, action, symbol):
    try:
        logging.info(f"handle_live_webhook: processing action={action}, symbol={symbol}, bot_id={bot_id}")
        live_state = load_live_trading_state()
        if not (live_state.get("master", False) and live_state.get(bot_id, False)):
            return {"status": "skipped", "message": "Live trading disabled"}

        settings = load_bot_settings(bot_id)
        leverage = settings.get("leverage", 5)
        stop_loss_pct = settings.get("stop_loss_pct", 2.5)
        take_profit_pct = settings.get("take_profit_pct", 3.0)
        allocation_pct = settings.get("allocation_pct", 100)
        buy_hours = settings.get("buy_hours", "")
        entry_order_type = settings.get("entry_order_type", "market")
        exit_order_type = settings.get("exit_order_type", "market")

        # Fetch balance with error handling
        balance_data = get_futures_balance()
        balance = safe_usdt_balance(balance_data)
        if balance is None or balance <= 0:
            logging.error(f"Failed to fetch valid USDT balance for {symbol}")
            return {"status": "error", "message": "Balance fetch failed"}

        if action in ["buy", "short"]:
            buy_windows = _parse_buy_hours(buy_hours)
            if not _in_buy_hours(buy_windows):
                return {"status": "skipped_out_of_hours", "message": f"Trade skipped for {symbol} due to buy hours restriction"}

            # Index price with fallback
            entry_price = _get_market_index_price(symbol)
            if entry_price is None or entry_price <= 0:
                logging.error(f"Failed to fetch valid index price for {symbol}")
                return {"status": "error", "message": "Price fetch failed"}

            margin = balance * (allocation_pct / 100)
            if margin <= 0:
                return {"status": "error", "message": "Insufficient balance for margin"}

            amount_precision = get_market_info(symbol)
            volume = round(margin * leverage / entry_price, amount_precision)

            is_long = action == "buy"
            side = "buy" if is_long else "sell"
            close_side = "sell" if is_long else "buy"

            current_pos = next((p for p in get_open_positions() if p['market'] == symbol), None)
            if current_pos and current_pos.get("side") != ("long" if is_long else "short"):
                cancel_all_stop_orders(symbol)
                close_result = place_futures_order(
                    market=symbol,
                    side="sell" if current_pos["side"] == "long" else "buy",
                    amount=float(current_pos.get("open_interest", 0)),
                    order_type=exit_order_type,
                    price=_get_market_index_price(symbol) if exit_order_type == "limit" else None
                )
                if close_result.get("code") != 0:
                    logging.error(f"Failed to close opposite position for {symbol}: {close_result.get('message')}")
                    return {"status": "error", "message": f"Failed to close opposite position: {close_result.get('message')}"}

            # Leverage adjustment with logging
            if current_pos:
                adjust_result = adjust_position_leverage(symbol, leverage)
                if adjust_result.get("code") != 0:
                    logging.warning(f"Leverage adjustment failed for {symbol}: {adjust_result.get('message')}")

            # Place entry order
            entry_result = place_futures_order(
                market=symbol,
                side=side,
                amount=volume,
                order_type=entry_order_type,
                price=entry_price if entry_order_type == "limit" else None,
                leverage=leverage
            )

            # Check entry success before TP/SL
            if entry_result.get("code") != 0:
                logging.error(f"Entry order failed for {symbol}: {entry_result.get('message')}")
                return {"status": "error", "message": f"Entry order failed: {entry_result.get('message')}"}

            # Handle partial fills
            filled_amount = float(entry_result["data"].get("filled_amount", volume))
            if filled_amount != volume:
                logging.warning(f"Partial fill for {symbol}: requested {volume}, filled {filled_amount}")
                volume = filled_amount  # Adjust for TP/SL

            tp_price = round(entry_price * (1 + take_profit_pct / 100), 2) if is_long else round(entry_price * (1 - take_profit_pct / 100), 2)
            sl_price = round(entry_price * (1 - stop_loss_pct / 100), 2) if is_long else round(entry_price * (1 + stop_loss_pct / 100), 2)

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
            try:
                tp_resp = requests.post(COINEX_BASE + "/futures/stop-order", headers=tp_headers, data=tp_body_json, timeout=10)
                tp_resp.raise_for_status()
                tp_result = tp_resp.json()
            except Exception as e:
                logging.error(f"Take-profit order failed for {symbol}: {e}")
                return {"status": "error", "message": f"Take-profit order failed: {str(e)}"}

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
            try:
                sl_resp = requests.post(COINEX_BASE + "/futures/stop-order", headers=sl_headers, data=sl_body_json, timeout=10)
                sl_resp.raise_for_status()
                sl_result = sl_resp.json()
            except Exception as e:
                logging.error(f"Stop-loss order failed for {symbol}: {e}")
                return {"status": "error", "message": f"Stop-loss order failed: {str(e)}"}

            log_entry = {
                "time": pretty_now(),
                "action": action,
                "symbol": symbol,
                "status": "live_sent",
                "volume": volume,
                "leverage": leverage,
                "entry_result": entry_result,
                "take_profit": tp_result,
                "stop_loss": sl_result,
                "tp_price": tp_price,
                "sl_price": sl_price,
                "bot": BOTS[bot_id]["name"],
                "pnl": float(entry_result["data"].get("realized_pnl", 0)),
                "margin": margin,
                "entry": float(entry_result["data"].get("last_filled_price", entry_price)),
                "exit": float(entry_result["data"].get("last_filled_price", entry_price)),
                "profit": float(entry_result["data"].get("realized_pnl", 0)) - float(entry_result["data"].get("fee", 0)),
                "side": "Long" if is_long else "Short"
            }

        elif action in ["sell", "coversell", "cover"]:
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
                amount=size,
                order_type=exit_order_type,
                price=_get_market_index_price(symbol) if exit_order_type == "limit" else None
            )

            if close_result.get("code") != 0:
                logging.error(f"Close order failed for {symbol}: {close_result.get('message')}")
                return {"status": "error", "message": f"Close order failed: {close_result.get('message')}"}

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
                "volume": size,
                "leverage": current_pos.get("leverage", 5),
                "entry_result": close_result,
                "take_profit": None,
                "stop_loss": None,
                "tp_price": tp_price,
                "sl_price": sl_price,
                "bot": BOTS[bot_id]["name"],
                "pnl": float(close_result["data"].get("realized_pnl", 0)),
                "margin": float(current_pos.get("margin_avbl", 0)),
                "entry": entry_price,
                "exit": float(close_result["data"].get("last_filled_price", price)),
                "profit": float(close_result["data"].get("realized_pnl", 0)) - float(close_result["data"].get("fee", 0)),
                "side": current_pos.get("side").capitalize()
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
    except Exception as e:
        logging.error(f"handle_live_webhook: unexpected error for bot_id={bot_id}, action={action}, symbol={symbol}: {str(e)}")
        return {"status": "error", "message": f"Internal server error: {str(e)}"}