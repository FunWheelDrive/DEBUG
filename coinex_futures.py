import os
import time
import requests
import hmac
import hashlib
import json
from dotenv import load_dotenv
import logging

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
    path = "/v2/market/info"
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
        response = requests.get(url, headers=headers)
        data = response.json()
        if data.get("code") == 0 and "data" in data:
            for market in data["data"]:
                if market.get("market") == symbol:
                    return int(market.get("amount_precision", 6))
    except Exception as e:
        logging.error(f"Error fetching market info for {symbol}: {e}")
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
    response = requests.get(url, headers=headers)
    try:
        return response.json()
    except Exception:
        return {"error": response.text}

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
    response = requests.get(url, headers=headers)
    try:
        data = response.json()
        logging.debug(f"get_open_positions: raw response={data}")
        open_positions = []
        if data.get("code") == 0 and "data" in data:
            for pos in data["data"]:
                open_positions.append({
                    "market": pos.get("market"),
                    "open_interest": pos.get("open_interest"),  # Updated from pos.get("amount")
                    "avg_entry_price": pos.get("avg_entry_price"),  # Updated from pos.get("open_price")
                    "mark_price": pos.get("settle_price"),  # Use settle_price as fallback (no mark_price in v2)
                    "leverage": pos.get("leverage"),
                    "margin_avbl": pos.get("margin_avbl"),  # Updated from pos.get("margin")
                    "unrealized_pnl": pos.get("unrealized_pnl"),
                    "fee": pos.get("deal_asset_fee", "-"),  # Optional: If fees are available; otherwise keep default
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
    for attempt in range(retries):
        signature, timestamp = sign(method, path, query_params, API_SECRET, body=body_json)
        headers = {
            "X-COINEX-KEY": API_KEY,
            "X-COINEX-SIGN": signature,
            "X-COINEX-TIMESTAMP": timestamp,
            "Content-Type": "application/json"
        }
        url = BASE_URL + path
        try:
            response = requests.post(url, headers=headers, data=body_json)
            result = response.json()
            logging.debug(f"cancel_all_stop_orders: market={market}, attempt={attempt + 1}, request={body_json}, response={result}")
            if result.get("code") == 0:
                return result
            logging.warning(f"cancel_all_stop_orders: attempt {attempt + 1} failed for {market}: {result.get('message')}")
            time.sleep(delay)
        except Exception as e:
            logging.error(f"cancel_all_stop_orders: attempt {attempt + 1} error for {market}: {e}")
            time.sleep(delay)
    return {"code": -1, "message": f"Failed to cancel stop orders for {market} after {retries} attempts"}

def cancel_specific_stop_orders(market):
    """
    Fetch and cancel specific stop orders for a market.
    Returns a list of cancellation results.
    """
    path = "/v2/futures/pending-stop-order"
    method = "GET"
    query_params = {"market": market, "market_type": "FUTURES"}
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
        response = requests.get(url, headers=headers)
        logging.debug(f"cancel_specific_stop_orders: fetch response status={response.status_code}, text={response.text}")
        data = response.json()
        logging.debug(f"cancel_specific_stop_orders: fetch orders for {market}, response={data}")
        if data.get("code") != 0 or "data" not in data:
            return [{"code": -1, "message": f"Failed to fetch stop orders: {data.get('message')}"}]
        results = []
        for order in data["data"]:
            stop_id = order.get("stop_id")
            if not stop_id:
                logging.warning(f"No stop_id found for order in {market}: {order}")
                continue
            cancel_path = "/v2/futures/cancel-stop-order"
            cancel_body = {"market": market, "market_type": "FUTURES", "stop_id": stop_id}
            cancel_body_json = json.dumps(cancel_body, sort_keys=True, separators=(',', ':'))
            cancel_signature, cancel_timestamp = sign("POST", cancel_path, {}, API_SECRET, cancel_body_json)
            cancel_headers = {
                "X-COINEX-KEY": API_KEY,
                "X-COINEX-SIGN": cancel_signature,
                "X-COINEX-TIMESTAMP": cancel_timestamp,
                "Content-Type": "application/json"
            }
            cancel_response = requests.post(BASE_URL + cancel_path, headers=cancel_headers, data=cancel_body_json)
            cancel_result = cancel_response.json()
            logging.debug(f"cancel_specific_stop_orders: stop_id={stop_id}, response={cancel_result}")
            results.append(cancel_result)
        return results
    except Exception as e:
        logging.error(f"cancel_specific_stop_orders: error for {market}: {e}")
        return [{"code": -1, "message": f"Failed to cancel specific stop orders: {e}"}]

def get_trade_logs():
    """
    Returns a list of dicts: [{time, symbol, side, size, fill_price, leverage, fees, pl, status}, ...]
    """
    path = "/v2/futures/finished-order"
    method = "GET"
    query_params = {"market_type": "FUTURES", "limit": "50"}
    params_str = '&'.join([f"{k}={query_params[k]}" for k in sorted(query_params)])
    signature, timestamp = sign(method, path, query_params, API_SECRET)
    headers = {
        "X-COINEX-KEY": API_KEY,
        "X-COINEX-SIGN": signature,
        "X-COINEX-TIMESTAMP": timestamp,
        "Content-Type": "application/json"
    }
    url = BASE_URL + path + "?" + params_str
    response = requests.get(url, headers=headers)
    try:
        data = response.json()
        trade_logs = []
        if data.get("code") == 0 and "data" in data:
            for trade in data["data"]:
                trade_logs.append({
                    "time": trade.get("created_at"),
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
    except Exception as e:
        logging.error(f"Error fetching trade logs: {e}")
        return []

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
    response = requests.post(url, headers=headers, data=body_json)
    try:
        return response.json()
    except Exception:
        return {"error": response.text}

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
        response = requests.get(url, headers=headers)
        data = response.json()
        logging.debug(f"get_all_pending_stop_orders: raw response={data}")
        if data.get("code") == 0 and "data" in data:
            return data["data"]
        return []
    except Exception as e:
        logging.error(f"Error fetching all pending stop orders: {e}")
        return []