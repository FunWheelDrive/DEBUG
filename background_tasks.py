import threading
import time
from datetime import datetime as dt
from coinex_api import fetch_coinex_index_prices
from data_access import load_account, save_account, load_bot_settings
from live_trading_state import load_live_trading_state
from live_trading_logic import get_futures_balance, get_open_positions, _get_market_index_price, place_futures_order
from coinex_futures import cancel_all_stop_orders, get_all_pending_stop_orders, cancel_specific_stop_orders, place_stop_order, get_market_info
from config import BOTS
from utils import pretty_now
import logging
import json
import os
import requests
from zoneinfo import ZoneInfo

logging.basicConfig(filename='/home/funwheeldrive/CoinBot3.0/app.log', level=logging.DEBUG, format='%(asctime)s %(levelname)s: %(message)s')

def safe_usdt_balance(balance_data):
    try:
        if balance_data.get('code') == 0:
            for asset in balance_data.get("data", []):
                if asset.get("ccy") == "USDT":
                    return float(asset.get("available", 0.0))
        return 0.0
    except Exception as e:
        logging.error(f"Error in safe_usdt_balance: {e}\n{traceback.format_exc()}")
        return 0.0

def clean_orphan_stop_orders():
    logging.info("Starting clean_orphan_stop_orders")
    while True:
        try:
            live_positions = get_open_positions() or []
            if not isinstance(live_positions, list):
                logging.error("Failed to fetch open positions")
                time.sleep(30)
                continue
            open_markets = set(pos.get('market', '') for pos in live_positions)
            logging.debug(f"Open markets: {open_markets}")
            pending_stops = get_all_pending_stop_orders() or []
            if not isinstance(pending_stops, list):
                logging.error("Failed to fetch pending stop orders")
                time.sleep(30)
                continue
            pending_markets = set(order.get('market', '') for order in pending_stops)
            logging.debug(f"Pending stop order markets: {pending_markets}")
            for market in pending_markets - open_markets:
                logging.info(f"Cleaning orphan stop orders for {market}")
                specific_results = cancel_specific_stop_orders(market)
                for spec_result in specific_results:
                    if spec_result.get("code") == 0:
                        logging.info(f"Successfully canceled specific stop order for {market}: {spec_result}")
                    else:
                        logging.error(f"Failed to cancel specific stop order for {market}: {spec_result.get('message')}")
                        time.sleep(1)
                        retry_result = cancel_specific_stop_orders(market)
                        for retry_res in retry_result:
                            if retry_res.get("code") == 0:
                                logging.info(f"Retry: Successfully canceled specific stop order for {market}: {retry_res}")
                            else:
                                logging.error(f"Retry: Failed to cancel specific stop order for {market}: {retry_res.get('message')}")
            time.sleep(30)
        except Exception as e:
            logging.error(f"Error in clean_orphan_stop_orders: {e}\n{traceback.format_exc()}")
            time.sleep(60)

def reset_live_day_start_loop():
    while True:
        try:
            now = dt.now(ZoneInfo("America/Edmonton"))
            today_str = now.strftime("%Y-%m-%d")
            live_state = load_live_trading_state()
            active_bots = [bid for bid in BOTS if live_state.get(bid, False)]
            if not active_bots:
                time.sleep(60)
                continue
            balance_data = get_futures_balance() or {}
            balance = safe_usdt_balance(balance_data)
            open_positions = get_open_positions() or []
            total_margin = sum(float(pos.get('margin_avbl', 0)) for pos in open_positions)
            total_unrealized_pl = sum(float(pos.get('unrealized_pnl', 0)) for pos in open_positions)
            total_equity = balance + total_margin + total_unrealized_pl
            bot_positions = {bid: [] for bid in active_bots}
            bot_margins = {bid: 0.0 for bid in active_bots}
            for pos in open_positions:
                market = pos.get('market')
                margin = float(pos.get('margin_avbl', 0))
                assigned = False
                for bid in active_bots:
                    account = load_account(bid)
                    if market in account.get("positions", {}):
                        bot_positions[bid].append(pos)
                        bot_margins[bid] += margin
                        assigned = True
                        break
                if not assigned and active_bots:
                    bot_positions[active_bots[0]].append(pos)
                    bot_margins[active_bots[0]] += margin
            total_bot_margin = sum(bot_margins.values()) or 1.0
            for bid in active_bots:
                try:
                    with open(f"data/kill_switch_daily_{bid}.json", "r") as f:
                        data = json.load(f)
                    last_date = data.get("date")
                except Exception:
                    last_date = None
                if last_date != today_str:
                    bot_pos = bot_positions[bid]
                    bot_margin = bot_margins[bid]
                    bot_unreal = sum(float(pos.get('unrealized_pnl', 0)) for pos in bot_pos)
                    bot_proportional_balance = balance * (bot_margin / total_bot_margin) if total_bot_margin > 0 else balance / len(active_bots)
                    bot_start = bot_proportional_balance + bot_margin + bot_unreal
                    with open(f"data/kill_switch_daily_{bid}.json", "w") as f:
                        json.dump({"date": today_str, "start_balance": str(bot_start)}, f)
                    logging.info(f"[Live Day Reset] Reset live trading day_start for bot {bid} to {bot_start} on {today_str}")
            time.sleep(60)
        except Exception as e:
            logging.error(f"Error in reset_live_day_start_loop: {e}\n{traceback.format_exc()}")
            time.sleep(60)

def live_position_watcher_loop():
    state_path = "data/position_watcher.json"
    os.makedirs("data", exist_ok=True)
    try:
        with open(state_path, "r") as f:
            last_positions = json.load(f)
    except Exception:
        last_positions = {}
    while True:
        try:
            open_positions = get_open_positions() or []
            if not isinstance(open_positions, list):
                logging.error("Failed to fetch open positions")
                time.sleep(30)
                continue
            for market in list(last_positions.keys()):
                if not any(pos.get('market') == market for pos in open_positions):
                    pos = last_positions[market]
                    close_price = _get_market_index_price(market)
                    if not close_price:
                        logging.warning(f"No current price for {market}, using settle_price")
                        close_price = float(pos.get("settle_price", 0.0))
                    entry_price = float(pos.get("avg_entry_price", 0))
                    size = float(pos.get("open_interest", 0))
                    leverage = float(pos.get("leverage", 5))
                    margin = float(pos.get("margin_avbl", 0))
                    side = pos.get("side", "long")
                    close_time = pretty_now()
                    close_action = "sell" if side == "long" else "buy"
                    sign = 1 if side == "long" else -1
                    pnl = size * (close_price - entry_price) * sign
                    reason = "TP/SL"
                    try:
                        url = f"https://api.coinex.com/v2/futures/order/finished"
                        params = {'market': market, 'market_type': 'FUTURES', 'timestamp': int(time.time() * 1000)}
                        from coinex_futures import CoinexFutures
                        coinex = CoinexFutures(os.getenv("COINEX_API_KEY"), os.getenv("COINEX_API_SECRET"))
                        params['sign'] = coinex._sign(params)
                        headers = {'X-COINEX-KEY': coinex.api_key}
                        response = requests.get(url, params=params, headers=headers, timeout=10)
                        response.raise_for_status()
                        orders = response.json().get('data', [])
                        for order in orders:
                            if order.get('market') == market and order.get('side') == ('sell' if side == 'long' else 'buy'):
                                reason = "TradingView Signal" if order.get('source') == 'web' else reason
                                break
                    except Exception as e:
                        logging.error(f"Failed to fetch order history for {market}: {e}")
                    bot_id = None
                    for bid in BOTS:
                        account = load_account(bid)
                        if market in account.get("positions", {}):
                            bot_id = bid
                            break
                    if not bot_id:
                        bot_id = list(BOTS.keys())[0]
                    log_path = "data/live_trades.json"
                    try:
                        with open(log_path, "r") as f:
                            live_log = json.load(f)
                    except Exception:
                        live_log = []
                    log_entry = {
                        "time": close_time,
                        "action": close_action,
                        "symbol": market,
                        "status": "live_sent",
                        "volume": size,
                        "leverage": leverage,
                        "entry": entry_price,
                        "exit": close_price,
                        "profit": pnl,
                        "reason": reason,
                        "margin": margin,
                        "side": side.capitalize(),
                        "bot": BOTS[bot_id]["name"]
                    }
                    live_log.append(log_entry)
                    with open(log_path, "w") as f:
                        json.dump(live_log, f, indent=2)
                    account = load_account(bot_id)
                    positions = account.get("positions", {})
                    if market in positions:
                        del positions[market]
                    account["positions"] = positions
                    account["trade_log"].append(log_entry)
                    save_account(bot_id, account)
                    del last_positions[market]
            for pos in open_positions:
                market = pos.get("market", '')
                if market:
                    last_positions[market] = pos
            with open(state_path, "w") as f:
                json.dump(last_positions, f, indent=2)
            time.sleep(10)
        except Exception as e:
            logging.error(f"live_position_watcher_loop error: {e}\n{traceback.format_exc()}")
            time.sleep(30)

def ensure_sl_tp_orders():
    logging.info("Starting ensure_sl_tp_orders")
    while True:
        try:
            live_positions = get_open_positions() or []
            if not isinstance(live_positions, list):
                logging.error("Failed to fetch open positions in ensure_sl_tp_orders")
                time.sleep(10)
                continue
            pending_stops = get_all_pending_stop_orders() or []
            if not isinstance(pending_stops, list):
                logging.error("Failed to fetch pending stop orders in ensure_sl_tp_orders")
                time.sleep(10)
                continue
            for pos in live_positions:
                market = pos.get('market', '')
                if not market:
                    logging.warning(f"Skipping position with no market: {pos}")
                    continue
                side = pos.get('side', '')
                size = float(pos.get('open_interest', 0) or 0)
                entry_price = float(pos.get('avg_entry_price', 0) or 0)
                leverage = int(pos.get('leverage', 5) or 5)
                bot_id = None
                for bid in BOTS:
                    account = load_account(bid)
                    if market in account.get("positions", {}):
                        bot_id = bid
                        break
                if not bot_id:
                    logging.warning(f"No bot found for position in {market}")
                    continue
                settings = load_bot_settings(bot_id)
                stop_loss_pct = settings.get("stop_loss_pct", 2.5)
                take_profit_pct = settings.get("take_profit_pct", 3.0)
                market_info = get_market_info(market)
                precision = int(market_info.get('data', {}).get('price_precision', 2))
                has_sl = False
                has_tp = False
                is_long = side == "long"
                sl_price = round(entry_price * (1 - stop_loss_pct / 100) if is_long else entry_price * (1 + stop_loss_pct / 100), precision)
                tp_price = round(entry_price * (1 + take_profit_pct / 100) if is_long else entry_price * (1 - take_profit_pct / 100), precision)
                for stop in pending_stops:
                    if stop.get('market') == market:
                        if stop.get('side') == ('sell' if is_long else 'buy') and stop.get('trigger_price_type') == 'mark_price':
                            if abs(float(stop.get('trigger_price')) - sl_price) < 0.01:
                                has_sl = True
                            if abs(float(stop.get('trigger_price')) - tp_price) < 0.01:
                                has_tp = True
                if not has_sl:
                    sl_side = 'sell' if is_long else 'buy'
                    result = place_stop_order(market, sl_side, size, sl_price, 'mark_price')
                    if result.get("code") == 0:
                        logging.info(f"Placed missing SL for {market}: {sl_price}")
                    else:
                        logging.error(f"Failed to place SL for {market}: {result.get('message')}")
                if not has_tp:
                    tp_side = 'sell' if is_long else 'buy'
                    result = place_stop_order(market, tp_side, size, tp_price, 'mark_price')
                    if result.get("code") == 0:
                        logging.info(f"Placed missing TP for {market}: {tp_price}")
                    else:
                        logging.error(f"Failed to place TP for {market}: {result.get('message')}")
            time.sleep(30)
        except Exception as e:
            logging.error(f"Error in ensure_sl_tp_orders: {e}\n{traceback.format_exc()}")
            time.sleep(60)