from flask import Flask
from config import FLASK_SECRET_KEY, BOTS
from routes import register_routes
from utils import format_price, format_volume, format_profit
import threading
import time
from datetime import datetime as dt
import datetime
from coinex_api import fetch_coinex_index_prices
from data_access import load_account, save_account, load_bot_settings
from live_trading_state import load_live_trading_state, save_live_trading_state
from live_trading_logic import get_futures_balance, get_open_positions, _get_market_index_price, place_futures_order
from coinex_futures import cancel_all_stop_orders, get_all_pending_stop_orders, cancel_specific_stop_orders, place_stop_order, get_market_info
import logging
import json
import os
from zoneinfo import ZoneInfo
from utils import pretty_now

# Set up logging
logging.basicConfig(filename='/home/funwheeldrive/CoinBot3.0/app.log', level=logging.DEBUG, format='%(asctime)s %(levelname)s: %(message)s')

app = Flask(__name__)
app.secret_key = FLASK_SECRET_KEY

# Register Jinja2 filters and globals for use in all templates
app.jinja_env.filters['format_price'] = format_price
app.jinja_env.filters['format_volume'] = format_volume
app.jinja_env.filters['format_profit'] = format_profit
app.jinja_env.globals['datetime'] = datetime  # Add datetime module to template globals

register_routes(app)

def safe_usdt_balance(balance_data):
    try:
        if balance_data.get('code') == 0:
            for asset in balance_data.get("data", []):
                if asset.get("ccy") == "USDT":
                    return float(asset.get("available", 0.0))
        return 0.0
    except:
        return 0.0

last_known_day = dt.now(ZoneInfo("America/Edmonton")).strftime("%Y-%m-%d")

def clean_orphan_stop_orders():
    logging.info("Starting clean_orphan_stop_orders")
    try:
        live_positions = get_open_positions() or []
        if not live_positions and not isinstance(live_positions, list):
            logging.error("Failed to fetch open positions")
            return
        open_markets = set(pos.get('market') for pos in live_positions)
        logging.debug(f"Open markets: {open_markets}")
        
        pending_stops = get_all_pending_stop_orders() or []
        if not pending_stops and not isinstance(pending_stops, list):
            logging.error("Failed to fetch pending stop orders")
            return
        pending_markets = set(order.get('market') for order in pending_stops)
        logging.debug(f"Pending stop order markets: {pending_markets}")
        
        for market in pending_markets - open_markets:
            logging.info(f"Cleaning orphan stop orders for {market}")
            specific_results = cancel_specific_stop_orders(market)
            for spec_result in specific_results:
                if spec_result.get("code") == 0:
                    logging.info(f"Successfully canceled specific stop order for {market}: {spec_result}")
                else:
                    logging.error(f"Failed to cancel specific stop order for {market}: {spec_result.get('message')}")
                    # Retry cancellation once
                    time.sleep(1)
                    retry_result = cancel_specific_stop_orders(market)
                    for retry_res in retry_result:
                        if retry_res.get("code") == 0:
                            logging.info(f"Retry: Successfully canceled specific stop order for {market}: {retry_res}")
                        else:
                            logging.error(f"Retry: Failed to cancel specific stop order for {market}: {retry_res.get('message')}")
    except Exception as e:
        logging.error(f"Error in clean_orphan_stop_orders: {e}")

def ensure_sl_tp_orders():
    """Background loop to ensure all open positions have SL/TP orders."""
    logging.info("Starting ensure_sl_tp_orders")
    while True:
        try:
            live_positions = get_open_positions() or []
            if not live_positions and not isinstance(live_positions, list):
                logging.error("Failed to fetch open positions in ensure_sl_tp_orders")
                time.sleep(10)
                continue
            
            pending_stops = get_all_pending_stop_orders() or []
            if not pending_stops and not isinstance(pending_stops, list):
                logging.error("Failed to fetch pending stop orders in ensure_sl_tp_orders")
                time.sleep(10)
                continue
            
            for pos in live_positions:
                market = pos.get('market')
                side = pos.get('side')
                size = float(pos.get('open_interest', 0))
                entry_price = float(pos.get('avg_entry_price', 0))
                leverage = int(pos.get('leverage', 5))
                
                # Find bot_id associated with this position (assume bot_id from BOTS)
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
                
                # Check for existing SL/TP orders
                has_sl = False
                has_tp = False
                is_long = side == "long"
                sl_price = round(entry_price * (1 - stop_loss_pct / 100) if is_long else entry_price * (1 + stop_loss_pct / 100), 2)
                tp_price = round(entry_price * (1 + take_profit_pct / 100) if is_long else entry_price * (1 - take_profit_pct / 100), 2)
                for order in pending_stops:
                    if order.get('market') == market:
                        trigger_price = float(order.get('trigger_price', 0))
                        order_side = order.get('side')
                        if abs(trigger_price - sl_price) < 1.0 and order_side == ("sell" if is_long else "buy"):
                            has_sl = True
                        if abs(trigger_price - tp_price) < 1.0 and order_side == ("sell" if is_long else "buy"):
                            has_tp = True
                
                # Place missing SL/TP orders
                amount_precision = get_market_info(market)
                rounded_size = round(size, amount_precision)
                sl_side = "sell" if is_long else "buy"
                tp_side = "sell" if is_long else "buy"
                
                log_entry = {
                    "time": pretty_now(),
                    "action": "set_sl_tp",
                    "symbol": market,
                    "status": "live_sent",
                    "volume": rounded_size,
                    "leverage": leverage,
                    "entry": entry_price,
                    "bot": BOTS[bot_id]["name"],
                    "side": side.capitalize()
                }
                
                if not has_sl:
                    sl_result = place_stop_order(
                        market=market,
                        side=sl_side,
                        amount=rounded_size,
                        trigger_price=sl_price,
                        trigger_price_type="mark_price"
                    )
                    if sl_result.get("code") == 0:
                        logging.info(f"Placed stop-loss order for {market} at {sl_price}")
                        log_entry["stop_loss"] = sl_result
                        log_entry["sl_price"] = sl_price
                    else:
                        logging.error(f"Failed to place stop-loss order for {market}: {sl_result.get('message')}")
                        log_entry["stop_loss"] = {"status": "error", "message": sl_result.get("message")}
                
                if not has_tp:
                    tp_result = place_stop_order(
                        market=market,
                        side=tp_side,
                        amount=rounded_size,
                        trigger_price=tp_price,
                        trigger_price_type="mark_price"
                    )
                    if tp_result.get("code") == 0:
                        logging.info(f"Placed take-profit order for {market} at {tp_price}")
                        log_entry["take_profit"] = tp_result
                        log_entry["tp_price"] = tp_price
                    else:
                        logging.error(f"Failed to place take-profit order for {market}: {tp_result.get('message')}")
                        log_entry["take_profit"] = {"status": "error", "message": tp_result.get("message")}
                
                # Save log entry if SL/TP were placed or attempted
                if log_entry.get("stop_loss") or log_entry.get("take_profit"):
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
            
            time.sleep(10)  # Run every 10 seconds
        except Exception as e:
            logging.error(f"Error in ensure_sl_tp_orders: {e}")
            time.sleep(10)

def check_paper_tp_sl():
    symbols = set()
    for bot_id in BOTS:
        account = load_account(bot_id)
        symbols.update(account.get("positions", {}).keys())
    if not symbols:
        return
    prices = fetch_coinex_index_prices(list(symbols))
    for bot_id in BOTS:
        bot_settings = load_bot_settings(bot_id)
        kill_switch_pct = bot_settings.get("kill_switch_pct", 5.0)
        account = load_account(bot_id)
        positions = account.get("positions", {})
        trade_log = account.get("trade_log", [])
        balance = float(account["balance"])
        total_margin = sum(float(p["margin"]) for p in positions.values())
        total_pl = sum(float(pos["size"]) * (prices.get(symbol, pos["entry_price"]) - pos["entry_price"]) * (1 if pos["side"] == "long" else -1) for symbol, pos in positions.items())
        equity = balance + total_margin + total_pl
        try:
            with open(f"data/kill_switch_daily_{bot_id}.json", "r") as f:
                kill_data = json.load(f)
            day_start = float(kill_data.get("start_balance", equity))
            date_str = kill_data.get("date")
        except Exception:
            day_start = equity
            date_str = None
            logging.warning(f"check_paper_tp_sl: failed to load day_start for bot {bot_id}, defaulting to {day_start}")

        today_str = dt.now(ZoneInfo("America/Edmonton")).strftime("%Y-%m-%d")
        if date_str != today_str:
            with open(f"data/kill_switch_daily_{bot_id}.json", "w") as f:
                json.dump({"date": today_str, "start_balance": str(equity)}, f)
            day_start = equity
            logging.debug(f"check_paper_tp_sl: reset day_start={day_start} for bot {bot_id} on {today_str}")

        try:
            loss_pct = float((equity - day_start) / day_start * 100) if day_start else 0.0
            logging.debug(f"check_paper_tp_sl: bot {bot_id}, loss_pct={loss_pct}, equity={equity}, day_start={day_start}")
        except Exception as e:
            loss_pct = 0.0
            logging.error(f"Error calculating loss_pct for bot {bot_id}: {e}, equity={equity}, day_start={day_start}")

        updated = False
        bot_name = BOTS[bot_id]["name"]
        live_state = load_live_trading_state()
        if loss_pct <= -abs(kill_switch_pct):
            logging.info(f"Paper kill switch triggered for bot {bot_id}: loss_pct={loss_pct}")
            for symbol, pos in list(positions.items()):
                close_price = prices.get(symbol, pos["entry_price"])
                close_reason = "Kill Switch"
                sign = 1 if pos["side"] == "long" else -1
                if sign * (close_price - pos["entry_price"]) >= sign * (pos["take_profit_price"] - pos["entry_price"]):
                    close_price = pos["take_profit_price"]
                    close_reason = "Take Profit"
                elif sign * (close_price - pos["entry_price"]) <= sign * (pos["stop_loss_price"] - pos["entry_price"]):
                    close_price = pos["stop_loss_price"]
                    close_reason = "Stop Loss"
                pnl = pos["size"] * (close_price - pos["entry_price"]) * sign
                fee = pos["size"] * close_price * 0.0005
                balance += pos["margin"] + pnl - fee
                profit_pct = ((pnl - fee) / (pos["size"] * pos["entry_price"]) * 100) if pos["size"] else 0
                trade_log.append({
                    "time": pretty_now(),
                    "symbol": symbol,
                    "action": "sell" if pos["side"] == "long" else "cover",
                    "volume": pos["size"],
                    "entry": pos["entry_price"],
                    "exit": close_price,
                    "leverage": pos["leverage"],
                    "profit": pnl - fee,
                    "profit_pct": profit_pct,
                    "reason": close_reason,
                    "bot": bot_name,
                    "fee": fee,
                    "side": pos["side"].capitalize()
                })
                del positions[symbol]
                updated = True
        if updated:
            account["balance"] = balance
            account["positions"] = positions
            account["trade_log"] = trade_log
            save_account(bot_id, account)

def reset_live_day_start_loop():
    while True:
        try:
            now = dt.now(ZoneInfo("America/Edmonton"))
            today_str = now.strftime("%Y-%m-%d")
            try:
                with open("data/kill_switch_daily_total.json", "r") as f:
                    data = json.load(f)
                last_date = data.get("date")
            except Exception:
                last_date = None

            if last_date != today_str:
                balance_data = get_futures_balance()
                balance = 0.0
                if balance_data.get('code') == 0:
                    for asset in balance_data.get("data", []):
                        if asset.get("ccy") == "USDT":
                            balance = float(asset.get("available", 0.0))
                open_positions = get_open_positions() or []
                total_margin = sum(float(pos.get('margin', 0)) for pos in open_positions)
                total_unrealized_pl = sum(float(pos.get('unrealized_pnl', 0)) for pos in open_positions)
                total_equity = balance + total_margin + total_unrealized_pl
                with open("data/kill_switch_daily_total.json", "w") as f:
                    json.dump({"date": today_str, "start_balance": str(total_equity)}, f)
                logging.info(f"[Live Day Reset] Reset live trading day_start to {total_equity} on {today_str}")
            time.sleep(60)
        except Exception as e:
            logging.error(f"Error in reset_live_day_start_loop: {e}")
            time.sleep(60)

def live_position_watcher_loop():
    state_path = "data/live_positions_state.json"
    log_path = "data/live_trades.json"
    while True:
        try:
            try:
                with open(state_path, "r") as f:
                    last_positions = json.load(f)
            except Exception:
                last_positions = {}

            open_positions = get_open_positions() or []
            current_positions = {pos["market"]: pos for pos in open_positions}

            for market, old_pos in list(last_positions.items()):
                if market not in current_positions:
                    close_time = pretty_now()
                    side = old_pos["side"]
                    close_action = "sell" if side == "long" else "cover"
                    size = float(old_pos["open_interest"])
                    entry_price = float(old_pos["avg_entry_price"])
                    close_price = float(old_pos.get("settle_price", entry_price))
                    leverage = int(old_pos.get("leverage", 5))
                    margin = float(old_pos.get("margin_avbl", 0))
                    sign = 1 if side == "long" else -1
                    pnl = size * (close_price - entry_price) * sign
                    reason = "TP/SL"

                    try:
                        with open(log_path, "r") as f:
                            live_log = json.load(f)
                    except Exception:
                        live_log = []
                    live_log.append({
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
                        "side": side.capitalize()
                    })
                    with open(log_path, "w") as f:
                        json.dump(live_log, f, indent=2)
                    del last_positions[market]

            for pos in open_positions:
                market = pos["market"]
                last_positions[market] = pos
            with open(state_path, "w") as f:
                json.dump(last_positions, f, indent=2)
            time.sleep(10)
        except Exception as e:
            logging.error(f"live_position_watcher_loop error: {e}")
            time.sleep(30)

# Start both background threads
threading.Thread(target=reset_live_day_start_loop, daemon=True).start()
threading.Thread(target=live_position_watcher_loop, daemon=True).start()

def orphan_cleanup_loop():
    while True:
        try:
            clean_orphan_stop_orders()
            time.sleep(5)  # Run every 5 seconds; adjust as needed
        except Exception as e:
            logging.error(f"Error in orphan_cleanup_loop: {e}")
            time.sleep(5)

# Start the orphan cleanup thread
threading.Thread(target=orphan_cleanup_loop, daemon=True).start()

# Start the SL/TP checker thread
threading.Thread(target=ensure_sl_tp_orders, daemon=True).start()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=False)