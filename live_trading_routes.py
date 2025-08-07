from flask import render_template, request, jsonify, redirect, url_for, flash
from config import BOTS
from utils import pretty_now, format_price, format_volume, format_profit
from coinex_api import get_coinex_index_price
from data_access import load_account, load_bot_settings
from trading_logic import calculate_position_stats
from live_trading_state import load_live_trading_state
from coinex_futures import get_futures_balance, get_open_positions
from datetime import datetime as dt
from zoneinfo import ZoneInfo
import logging
import json
import traceback

logging.basicConfig(filename='/home/funwheeldrive/CoinBot3.0/app.log', level=logging.DEBUG, format='%(asctime)s %(levelname)s: %(message)s')

def safe_usdt_balance(balance_data):
    try:
        if balance_data.get('code') == 0:
            for asset in balance_data.get("data", []):
                if asset.get("ccy") == "USDT":
                    balance = asset.get("available", "0.0")
                    logging.debug(f"safe_usdt_balance: raw balance={balance}, type={type(balance)}")
                    return float(balance)
        logging.warning(f"safe_usdt_balance: no USDT asset found, balance_data={balance_data}")
    except Exception as e:
        logging.error(f"Error in safe_usdt_balance: {e}\n{traceback.format_exc()}")
    return 0.0

def register_live_trading_routes(app):
    @app.route('/live_trading')
    def live_trading():
        try:
            live_state = load_live_trading_state()
            master_enabled = any(live_state.get(bid, False) for bid in BOTS)
            bots_enabled = {bid: live_state.get(bid, False) for bid in BOTS}
            balance_data = get_futures_balance() or {}
            balance = safe_usdt_balance(balance_data)
            open_positions = get_open_positions() or []
            bot_positions = []
            bot_margins = []
            for pos in open_positions:
                market = pos.get('market')
                for bid in BOTS:
                    account = load_account(bid)
                    if market in account.get("positions", {}):
                        bot_positions.append(pos)
                        bot_margins.append(float(pos.get('margin_avbl', 0)))
            total_margin = sum(bot_margins)
            total_unrealized_pl = sum(float(pos.get('unrealized_pnl', 0)) for pos in bot_positions)
            current_total_account_balance = balance + total_margin + total_unrealized_pl
            today_str = dt.now(ZoneInfo("America/Edmonton")).strftime("%Y-%m-%d")
            try:
                with open(f"data/kill_switch_daily_master.json", "r") as f:
                    kill_data = json.load(f)
                day_start = float(kill_data.get("start_balance", current_total_account_balance))
                date_str = kill_data.get("date")
            except Exception:
                date_str = None
                day_start = current_total_account_balance
            if date_str != today_str:
                with open(f"data/kill_switch_daily_master.json", "w") as f:
                    json.dump({"date": today_str, "start_balance": str(current_total_account_balance)}, f)
            daily_pl = float((current_total_account_balance - day_start) / day_start * 100) if day_start > 0 else 0.0
            kill_switch_triggered = False
            settings = {bid: load_bot_settings(bid) for bid in BOTS}
            all_symbols = set(pos.get('market') for pos in open_positions)
            prices = {symbol: get_coinex_index_price(symbol) or 0.0 for symbol in all_symbols}
            positions = []
            for pos in open_positions:
                market = pos.get('market')
                bot_id = None
                for bid in BOTS:
                    account = load_account(bid)
                    if market in account.get("positions", {}):
                        bot_id = bid
                        break
                if not bot_id:
                    continue
                bot_settings = settings[bot_id]
                price_precision = int(bot_settings.get('price_precision', 2))
                current_price = prices.get(market, float(pos.get('avg_entry_price', 0)))
                is_long = pos.get('side') == 'long'
                stop_loss_pct = bot_settings.get('stop_loss_pct', 2.5)
                take_profit_pct = bot_settings.get('take_profit_pct', 3.0)
                sl_price = round(current_price * (1 - stop_loss_pct / 100) if is_long else current_price * (1 + stop_loss_pct / 100), price_precision)
                tp_price = round(current_price * (1 + take_profit_pct / 100) if is_long else current_price * (1 - take_profit_pct / 100), price_precision)
                position = {
                    'symbol': market,
                    'side': pos.get('side'),
                    'volume': float(pos.get('open_interest', 0)),
                    'entry_price': float(pos.get('avg_entry_price', 0)),
                    'current_price': current_price,
                    'pnl': float(pos.get('unrealized_pnl', 0)),
                    'leverage': float(pos.get('leverage', 5)),
                    'margin_used': float(pos.get('margin_avbl', 0)),
                    'stop_loss_price': sl_price,
                    'stop_loss_pct': stop_loss_pct,
                    'take_profit_price': tp_price,
                    'take_profit_pct': take_profit_pct,
                    'pl_class': 'positive' if float(pos.get('unrealized_pnl', 0)) > 0 else 'negative' if float(pos.get('unrealized_pnl', 0)) < 0 else 'neutral'
                }
                positions.append(position)
            position_stats = calculate_position_stats({p['symbol']: p for p in positions}, prices)
            positions_html = ""
            for pos in position_stats:
                positions_html += f"""
                    <tr>
                        <td>{pos['symbol']}</td>
                        <td>{pos['side'].capitalize()}</td>
                        <td>{format_volume(pos['volume'])}</td>
                        <td>{format_price(pos['entry_price'])}</td>
                        <td>{format_price(pos['current_price'])}</td>
                        <td class="{pos['pl_class']}">{format_profit(pos['pnl'])}</td>
                        <td>{pos['leverage']}x</td>
                        <td>{format_price(pos['margin_used'])}</td>
                        <td>{format_price(pos['stop_loss_price'])} ({round(pos['stop_loss_pct'], 2)}%)</td>
                        <td>{format_price(pos['take_profit_price'])} ({round(pos['take_profit_pct'], 2)}%)</td>
                    </tr>
                """
            trade_log = []
            for bid in BOTS:
                account = load_account(bid)
                trade_log.extend(account.get("trade_log", [])[::-1][:50])
            trade_logs_html = ""
            for entry in trade_log:
                if not entry.get('entry'):
                    continue
                trade_logs_html += f"""
                    <tr>
                        <td>{entry['time']}</td>
                        <td>{entry['symbol']}</td>
                        <td>{entry['action'].capitalize()}</td>
                        <td>{entry['side']}</td>
                        <td>{format_volume(entry['volume'])}</td>
                        <td>{format_price(entry['entry'])}</td>
                        <td>{format_price(entry.get('exit', 0))}</td>
                        <td>{entry['leverage']}x</td>
                        <td>{format_profit(entry.get('profit', 0))}</td>
                        <td>{round((entry.get('profit', 0) / (entry['volume'] * entry['entry'] or 1) * 100), 2)}%</td>
                        <td>{entry.get('reason', '-')}</td>
                        <td>{entry['bot']}</td>
                    </tr>
                """
            return render_template(
                "live_trading.html",
                bots=BOTS,
                balance=balance,
                daily_pl=daily_pl,
                bot_enabled=bots_enabled,
                master_enabled=master_enabled,
                settings=settings,
                kill_switch_status=kill_switch_triggered,
                positions_html=positions_html,
                trade_logs_html=trade_logs_html
            )
        except Exception as e:
            logging.error(f"Error in live_trading: {e}\n{traceback.format_exc()}")
            flash("Internal server error", "error")
            return redirect(url_for('live_trading'))