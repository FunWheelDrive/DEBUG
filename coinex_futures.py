import os
import time
import requests
import hmac
import hashlib
import json
from dotenv import load_dotenv
import logging
from datetime import datetime
from zoneinfo import ZoneInfo

# Load API keys from .env
load_dotenv()
API_KEY = os.getenv("COINEX_API_KEY")
API_SECRET = os.getenv("COINEX_API_SECRET")
BASE_URL = "https://api.coinex.com"

# Set up logging
logging.basicConfig(filename='/home/funwheeldrive/CoinBot3.0/app.log', level=logging.DEBUG, format='%(asctime)s %(levelname)s: %(message)s')

def get_market_info(symbol):
    """
    Fetch market info for a symbol to get amount precision.
    Returns amount_precision (int) or default 6 on error.
    """
    path = "/v2/market/detail"
    method = "GET"
    query_params = {"market": symbol}
    params_str = '&'.join([f"{k}={query_params[k]}" for k in sorted(query_params)])
    signature, timestamp = sign(method, path, query_params, API_SECRET)
    headers = {
        "X-COINEX-KEY": API_KEY,
        "X-COINEX-SIGN": signature,
        "X-COINEX-TIMESTAMP": timestamp,
        "Content-Type": "application/json"
    }
    url = BASE_URL + path + "?" + params_str
    try:
        response = requests.get(url, headers=headers, timeout=10)
        response.raise_for_status()
        data = response.json()
        if data.get("code") == 0 and "data" in data and "market_info" in data["data"]:
            return int(data["data"]["market_info"].get("amount_precision", 6))
        logging.error(f"get_market_info: invalid response for {symbol}: {data}")
        return 6
    except Exception as e:
        logging.error(f"get_market_info: error for {symbol}: {e}")
        return 6

def sign(method, path, query_params, secret, body=None):
    params_str = ''
    if query_params:
        sorted_params = sorted(query_params.items())
        params_str = '?' + '&'.join([f"{k}={v}" for k, v in sorted_params])
    timestamp = str(int(time.time() * 1000))
    sign_str = method + path + params_str
    if body is not None and method == "POST":
        sign_str += body
    sign_str += timestamp
    signature = hmac.new(bytes(secret, 'latin-1'), bytes(sign_str, 'latin-1'), hashlib.sha256).hexdigest()
    return signature, timestamp

def get_futures_balance():
    path = "/v2/assets/futures/balance"
    method = "GET"
    query_params = {}
    signature, timestamp = sign(method, path, query_params, API_SECRET)
    headers = {
        "X-COINEX-KEY": API_KEY,
        "X-COINEX-SIGN": signature,
        "X-COINEX-TIMESTAMP": timestamp,
        "Content-Type": "application/json"
    }
    url = BASE_URL + path
    try:
        response = requests.get(url, headers=headers, timeout=10)
        response.raise_for_status()
        data = response.json()
        logging.debug(f"get_futures_balance: raw response={data}")
        return data
    except Exception as e:
        logging.error(f"get_futures_balance: failed to fetch balance: {e}")
        return {"code": -1, "message": str(e), "error": str(e)}

def get_open_positions():
    """
    Returns a list of dicts: [{market, open_interest, avg_entry_price, mark_price, leverage, margin_avbl, unrealized_pnl, fee, side}, ...]
    """
    path = "/v2/futures/pending-position"
    method = "GET"
    query_params = {"market_type": "FUTURES"}
    params_str = '&'.join([f"{k}={query_params[k]}" for k in sorted(query_params)])
    signature, timestamp = sign(method, path, query_params, API_SECRET)
    headers = {
        "X-COINEX-KEY": API_KEY,
        "X-COINEX-SIGN": signature,
        "X-COINEX-TIMESTAMP": timestamp,
        "Content-Type": "application/json"
    }
    url = BASE_URL + path + "?" + params_str
    try:
        response = requests.get(url, headers=headers, timeout=10)
        response.raise_for_status()
        data = response.json()
        logging.debug(f"get_open_positions: raw response={data}")
        open_positions = []
        if data.get("code") == 0 and "data" in data:
            for pos in data["data"]:
                open_positions.append({
                    "market": pos.get("market"),
                    "open_interest": pos.get("open_interest"),
                    "avg_entry_price": pos.get("avg_entry_price"),
                    "mark_price": pos.get("settle_price"),
                    "leverage": pos.get("leverage"),
                    "margin_avbl": pos.get("margin_avbl"),
                    "unrealized_pnl": pos.get("unrealized_pnl"),
                    "fee": pos.get("deal_asset_fee", "-"),
                    "side": pos.get("side"),
                })
        return open_positions
    except Exception as e:
        logging.error(f"Error fetching positions: {e}")
        return []

def cancel_all_stop_orders(market, retries=3, delay=1):
    """
    Cancel all stop orders (TP/SL) for a given market with retries.
    Returns a dict with the API response.
    """
    path = "/v2/futures/cancel-all-stop-order"
    method = "POST"
    query_params = {}
    body_data = {
        "market": market,
        "market_type": "FUTURES",
    }
    body_json = json.dumps(body_data, separators=(',', ':'))
    signature, timestamp = sign(method, path, query_params, API_SECRET, body=body_json)
    headers = {
        "X-COINEX-KEY": API_KEY,
        "X-COINEX-SIGN": signature,
        "X-COINEX-TIMESTAMP": timestamp,
        "Content-Type": "application/json"
    }
    url = BASE_URL + path
    for attempt in range(retries):
        try:
            response = requests.post(url, headers=headers, data=body_json, timeout=10)
            response.raise_for_status()
            data = response.json()
            logging.debug(f"cancel_all_stop_orders: response for {market}: {data}")
            return data
        except Exception as e:
            logging.error(f"cancel_all_stop_orders: attempt {attempt + 1} failed for {market}: {e}")
            if attempt < retries - 1:
                time.sleep(delay)
    return {"code": -1, "message": f"Failed to cancel stop orders for {market} after {retries} attempts"}

def cancel_specific_stop_orders(market):
    """
    Fetch and cancel specific stop orders for a given market.
    Returns list of cancellation results.
    """
    path = "/v2/futures/pending-stop-order"
    method = "GET"
    query_params = {"market_type": "FUTURES", "market": market}
    params_str = '&'.join([f"{k}={query_params[k]}" for k in sorted(query_params)])
    signature, timestamp = sign(method, path, query_params, API_SECRET)
    headers = {
        "X-COINEX-KEY": API_KEY,
        "X-COINEX-SIGN": signature,
        "X-COINEX-TIMESTAMP": timestamp,
        "Content-Type": "application/json"
    }
    url = BASE_URL + path + "?" + params_str
    results = []
    try:
        response = requests.get(url, headers=headers, timeout=10)
        response.raise_for_status()
        data = response.json()
        if data.get("code") == 0 and "data" in data:
            for order in data["data"]:
                cancel_path = "/v2/futures/cancel-stop-order"
                cancel_body = {"market": market, "market_type": "FUTURES", "stop_id": order.get("stop_id")}
                cancel_body_json = json.dumps(cancel_body, separators=(',', ':'))
                # Use empty query_params for POST signature
                cancel_signature, cancel_timestamp = sign("POST", cancel_path, {}, API_SECRET, cancel_body_json)
                cancel_headers = {
                    "X-COINEX-KEY": API_KEY,
                    "X-COINEX-SIGN": cancel_signature,
                    "X-COINEX-TIMESTAMP": cancel_timestamp,
                    "Content-Type": "application/json"
                }
                try:
                    cancel_response = requests.post(BASE_URL + cancel_path, headers=cancel_headers, data=cancel_body_json, timeout=10)
                    cancel_response.raise_for_status()
                    data = cancel_response.json()
                    logging.debug(f"cancel_specific_stop_orders: canceled stop_id {order.get('stop_id')} for {market}: {data}")
                    results.append(data)
                except Exception as e:
                    logging.error(f"cancel_specific_stop_orders: failed to cancel stop_id {order.get('stop_id')} for {market}: {e}")
                    results.append({"code": -1, "message": str(e)})
        return results
    except Exception as e:
        logging.error(f"cancel_specific_stop_orders: failed to fetch stop orders for {market}: {e}")
        return [{"code": -1, "message": str(e)}]

def place_futures_order(market, side, amount, leverage, price=None, order_type="market"):
    """
    Place a live futures order.
    side: "buy", "sell" (buy for open long/close short, sell for open short/close long)
    """
    path = "/v2/futures/order"
    method = "POST"
    query_params = {}
    body_data = {
        "market": market,
        "market_type": "FUTURES",
        "side": side,
        "type": order_type,
        "amount": str(round(amount, get_market_info(market))),
        "leverage": str(leverage),
    }
    if price is not None:
        body_data["price"] = str(price)
    body_json = json.dumps(body_data, sort_keys=True, separators=(',', ':'))
    signature, timestamp = sign(method, path, query_params, API_SECRET, body=body_json)
    headers = {
        "X-COINEX-KEY": API_KEY,
        "X-COINEX-SIGN": signature,
        "X-COINEX-TIMESTAMP": timestamp,
        "Content-Type": "application/json"
    }
    url = BASE_URL + path
    try:
        response = requests.post(url, headers=headers, data=body_json, timeout=10)
        response.raise_for_status()
        return response.json()
    except Exception as e:
        logging.error(f"place_futures_order: failed for {market}, side={side}: {e}")
        return {"code": -1, "message": str(e)}

def get_all_pending_stop_orders():
    """
    Fetch all pending stop orders across all markets.
    Returns list of dicts for pending stop orders.
    """
    path = "/v2/futures/pending-stop-order"
    method = "GET"
    query_params = {"market_type": "FUTURES"}
    params_str = '&'.join([f"{k}={query_params[k]}" for k in sorted(query_params)])
    signature, timestamp = sign(method, path, query_params, API_SECRET)
    headers = {
        "X-COINEX-KEY": API_KEY,
        "X-COINEX-SIGN": signature,
        "X-COINEX-TIMESTAMP": timestamp,
        "Content-Type": "application/json"
    }
    url = BASE_URL + path + "?" + params_str
    try:
        response = requests.get(url, headers=headers, timeout=10)
        response.raise_for_status()
        data = response.json()
        logging.debug(f"get_all_pending_stop_orders: raw response={data}")
        if data.get("code") == 0 and "data" in data:
            return data["data"]
        logging.error(f"get_all_pending_stop_orders: invalid response: {data}")
        return []
    except Exception as e:
        logging.error(f"get_all_pending_stop_orders: error fetching stop orders: {e}")
        return []

def place_stop_order(market, side, amount, trigger_price, trigger_price_type="mark_price"):
    """
    Place a stop order (stop-loss or take-profit) for a given market.
    """
    path = "/v2/futures/stop-order"
    method = "POST"
    query_params = {}
    is_long = side == "sell"  # For long positions, SL/TP are sell orders
    trigger_direction = "lower" if is_long else "higher" if side == "buy" else "lower"
    body_data = {
        "market": market,
        "market_type": "FUTURES",
        "side": side,
        "type": "market",
        "amount": str(round(amount, get_market_info(market))),
        "trigger_price": str(round(trigger_price, 2)),
        "trigger_price_type": trigger_price_type,
        "trigger_direction": trigger_direction
    }
    body_json = json.dumps(body_data, sort_keys=True, separators=(',', ':'))
    signature, timestamp = sign(method, path, query_params, API_SECRET, body=body_json)
    headers = {
        "X-COINEX-KEY": API_KEY,
        "X-COINEX-SIGN": signature,
        "X-COINEX-TIMESTAMP": timestamp,
        "Content-Type": "application/json"
    }
    url = BASE_URL + path
    try:
        response = requests.post(url, headers=headers, data=body_json, timeout=10)
        response.raise_for_status()
        data = response.json()
        logging.debug(f"place_stop_order: response for {market}, side={side}, trigger_price={trigger_price}, trigger_direction={trigger_direction}: {data}")
        if data.get("code") == 0:
            return data
        else:
            logging.error(f"place_stop_order: API error for {market}: {data.get('message')}")
            return {"code": -1, "message": data.get("message", "Unknown error")}
    except Exception as e:
        logging.error(f"place_stop_order: failed for {market}, side={side}, trigger_price={trigger_price}: {e}")
        return {"code": -1, "message": str(e)}

def get_trade_logs():
    """
    Fetch finished trade logs from CoinEx API.
    Returns list of trade log entries.
    """
    path = "/v2/futures/order"
    method = "GET"
    query_params = {"market_type": "FUTURES", "status": "finished"}
    params_str = '&'.join([f"{k}={query_params[k]}" for k in sorted(query_params)])
    signature, timestamp = sign(method, path, query_params, API_SECRET)
    headers = {
        "X-COINEX-KEY": API_KEY,
        "X-COINEX-SIGN": signature,
        "X-COINEX-TIMESTAMP": timestamp,
        "Content-Type": "application/json"
    }
    url = BASE_URL + path + "?" + params_str
    try:
        response = requests.get(url, headers=headers, timeout=10)
        response.raise_for_status()
        data = response.json()
        logging.debug(f"get_trade_logs: raw response={data}")
        if data.get("code") == 0 and "data" in data:
            trade_logs = []
            for trade in data["data"]:
                formatted_time = datetime.fromtimestamp(trade.get("created_at", 0) / 1000, tz=ZoneInfo("America/Edmonton")).strftime('%Y-%m-%d %H:%M:%S %Z')
                trade_logs.append({
                    "time": formatted_time,
                    "symbol": trade.get("market"),
                    "side": trade.get("side"),
                    "size": trade.get("filled_amount"),
                    "fill_price": trade.get("price"),
                    "leverage": trade.get("leverage", "-"),
                    "fees": trade.get("fee"),
                    "pl": trade.get("realized_pnl"),
                    "status": "finished",
                })
            return trade_logs
        logging.error(f"get_trade_logs: invalid response: {data}")
        return []
    except Exception as e:
        logging.error(f"get_trade_logs: error fetching trade logs: {e}")
        return []

def safe_usdt_balance(balance_data):
    """
    Extract USDT balance from balance_data.
    Returns float balance or None on any error.
    """
    try:
        logging.debug(f"safe_usdt_balance: input balance_data={balance_data}")
        if not isinstance(balance_data, dict):
            logging.error(f"safe_usdt_balance: invalid balance_data type: {type(balance_data)}")
            return None
        if balance_data.get('code') != 0:
            logging.error(f"safe_usdt_balance: API error: {balance_data.get('message', 'Unknown error')}, full_response={balance_data}")
            return None
        data = balance_data.get("data")
        if not isinstance(data, list):
            logging.error(f"safe_usdt_balance: invalid data structure: {type(data)}, full_response={balance_data}")
            return None
        for asset in data:
            if not isinstance(asset, dict):
                logging.error(f"safe_usdt_balance: invalid asset type: {type(asset)}, asset={asset}")
                continue
            if asset.get("ccy") == "USDT":
                balance = asset.get("available")
                if balance is None:
                    logging.error(f"safe_usdt_balance: USDT asset missing 'available' field: {asset}")
                    return None
                try:
                    balance_float = float(balance)
                    logging.debug(f"safe_usdt_balance: USDT balance={balance_float}")
                    return balance_float
                except (ValueError, TypeError) as e:
                    logging.error(f"safe_usdt_balance: failed to convert balance '{balance}' to float: {e}, asset={asset}")
                    return None
        logging.warning(f"safe_usdt_balance: no USDT asset found, balance_data={balance_data}")
        return None
    except Exception as e:
        logging.error(f"safe_usdt_balance: unexpected error: {e}, balance_data={balance_data}")
        return None