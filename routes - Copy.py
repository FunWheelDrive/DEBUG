from flask import (
    render_template, render_template_string, request, jsonify,
    redirect, url_for, flash, session
)
from config import BOTS, SETTINGS_PASSWORD
from utils import (
    pretty_now, format_price, format_volume, format_profit
)
from coinex_api import get_coinex_index_price
from data_access import (
    load_account, save_account, load_bot_settings, save_bot_settings
)
from trading_logic import calculate_position_stats, handle_paper_webhook
from vpn_control import enable_vpn, disable_vpn, vpn_is_enabled
from coinex_futures import (
    get_futures_balance, get_open_positions, place_futures_order, get_trade_logs,
    cancel_all_stop_orders
)
from live_trading_state import (
    load_live_trading_state, save_live_trading_state, is_live_trading_enabled
)
from live_trading_logic import (
    handle_live_webhook, _get_market_index_price
)
from datetime import datetime as dt
import datetime
import json
import os
import logging
import traceback
from zoneinfo import ZoneInfo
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
        logging.error(f"Error in safe_usdt_balance: {e}, balance_data={balance_data}")
    return 0.0

def check_and_trigger_kill_switch(bot_id):
    live_state = load_live_trading_state()
    settings = load_bot_settings(bot_id)
    kill_switch_pct = settings.get("kill_switch_pct", 5.0)
    account = load_account(bot_id)
    try:
        with open(f"data/kill_switch_daily_{bot_id}.json", "r") as f:
            kill_data = json.load(f)
        day_start = float(kill_data.get("start_balance", 0.0))
        date_str = kill_data.get("date")
    except Exception:
        date_str = None
        day_start = 0.0
    today_str = dt.now(ZoneInfo("America/Edmonton")).strftime("%Y-%m-%d")
    positions = account.get("positions", {})
    all_symbols = set(positions.keys())
    prices = {symbol: get_coinex_index_price(symbol) for symbol in all_symbols}
    remaining_cash = float(account["balance"])
    total_positions_equity = 0.0
    for symbol, pos in positions.items():
        current_price = prices.get(symbol, pos["entry_price"])
        if current_price is None:
            logging.error(f"No price for {symbol}, using entry_price={pos['entry_price']}")
            current_price = pos["entry_price"]
        size = float(pos.get("size", 0))
        entry_price = float(pos.get("entry_price", 0))
        sign = 1 if pos.get("side") == "long" else -1
        unrealized_pl = size * (current_price - entry_price) * sign
        total_positions_equity += float(pos["margin"]) + unrealized_pl
    current_total_account_balance = remaining_cash + total_positions_equity
    if date_str != today_str:
        day_start = current_total_account_balance
        with open(f"data/kill_switch_daily_{bot_id}.json", "w") as f:
            json.dump({"date": today_str, "start_balance": str(day_start)}, f)
        logging.debug(f"check_and_trigger_kill_switch: reset day_start for bot {bot_id}: day_start={day_start}")
    daily_pl = float((current_total_account_balance - day_start) / day_start * 100) if day_start > 0 else 0.0
    logging.debug(f"check_and_trigger_kill_switch: bot_id={bot_id}, day_start={day_start}, current_total_account_balance={current_total_account_balance}, daily_pl={daily_pl}")
    if daily_pl < -kill_switch_pct:
        trade_log = account.get("trade_log", [])
        for symbol in list(positions.keys()):
            pos = positions[symbol]
            close_price = prices.get(symbol, pos["entry_price"])
            sign = 1 if pos["side"] == "long" else -1
            pnl = pos["size"] * (close_price - pos["entry_price"]) * sign
            fee = pos["size"] * close_price * 0.0005  # 0.05% taker fee
            profit_pct = ((pnl - fee) / (pos["size"] * pos["entry_price"]) * 100) if pos["size"] else 0
            remaining_cash += pos["margin"] + pnl - fee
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
                "reason": "Kill Switch",
                "bot": BOTS[bot_id]["name"],
                "fee": fee,
                "side": pos["side"].capitalize()
            })
        account["balance"] = remaining_cash
        account["positions"] = {}
        account["trade_log"] = trade_log
        save_account(bot_id, account)
        tomorrow = (dt.now(ZoneInfo("America/Edmonton")) + datetime.timedelta(days=1)).strftime("%Y-%m-%d")
        live_state[f"kill_switch_disabled_until_{bot_id}"] = tomorrow
        # Only close live positions if bot is enabled for live trading
        if live_state.get("master", False) and live_state.get(bot_id, False):
            open_positions = get_open_positions() or []
            for pos in open_positions:
                market = pos.get('market')
                logging.info(f"Kill switch: canceling stop orders for {market}")
                cancel_result = cancel_all_stop_orders(market)
                if cancel_result.get("code") != 0:
                    logging.warning(f"Kill switch: failed to cancel stop orders for {market}: {cancel_result.get('message')}")
                close_side = "sell" if pos.get("side") == "long" else "buy"
                amount = abs(float(pos.get('open_interest', 0)))
                place_futures_order(
                    market=market,
                    side=close_side,
                    amount=amount,
                    order_type="market"
                )
                logging.info(f"Global kill switch triggered by bot {bot_id}: Sold {pos.get('market')} at market price")
                price = _get_market_index_price(pos.get("market")) or float(pos.get("settle_price", 0.0))
                margin = float(pos.get("margin_avbl", 0.0))
                entry_price = float(pos.get("avg_entry_price", price))
                sign = 1 if pos.get("side") == "long" else -1
                pnl = amount * (price - entry_price) * sign
                live_log_path = "data/live_trades.json"
                os.makedirs("data", exist_ok=True)
                try:
                    with open(live_log_path, "r") as f:
                        live_log = json.load(f)
                except:
                    live_log = []
                live_log.append({
                    "time": pretty_now(),
                    "action": "sell" if pos.get("side") == "long" else "cover",
                    "symbol": pos.get("market", ""),
                    "status": "live_sent",
                    "volume": amount,
                    "leverage": pos.get("leverage", 5),
                    "entry_result": cancel_result,
                    "take_profit": None,
                    "stop_loss": None,
                    "tp_price": None,
                    "sl_price": None,
                    "bot": BOTS[bot_id]["name"],
                    "pnl": pnl,
                    "margin": margin,
                    "side": pos.get("side").capitalize()
                })
                with open(live_log_path, "w") as f:
                    json.dump(live_log, f, indent=2)
                # Remove from position state
                live_pos_state_path = "data/live_positions_state.json"
                try:
                    with open(live_pos_state_path, "r") as f:
                        pos_state = json.load(f)
                    if pos.get('market') in pos_state:
                        del pos_state[pos.get('market')]
                    with open(live_pos_state_path, "w") as f:
                        json.dump(pos_state, f, indent=2)
                except:
                    pass
            live_state["global_kill_switch_disabled_until"] = tomorrow
            live_state["master"] = False
            logging.info(f"Global kill switch triggered by bot {bot_id}: Master disabled until {tomorrow}")
        save_live_trading_state(live_state)
        return True
    return False

def check_trading_enabled(bot_id):
    live_state = load_live_trading_state()
    disable_until = live_state.get(f"kill_switch_disabled_until_{bot_id}")
    global_disable_until = live_state.get("global_kill_switch_disabled_until")
    today_str = dt.now(ZoneInfo("America/Edmonton")).strftime("%Y-%m-%d")
    return not ((disable_until and disable_until > today_str) or (global_disable_until and global_disable_until > today_str))

def register_routes(app):
    app.jinja_env.filters['timestamp_to_datetime'] = lambda ts: datetime.datetime.fromtimestamp(ts)

    @app.route('/')
    def dashboard():
        active_bot = request.args.get("active", "1.0")
        if active_bot not in BOTS:
            active_bot = list(BOTS.keys())[0]
        try:
            account = load_account(active_bot)
            logging.debug(f"dashboard: loaded account for bot {active_bot}, trade_log length={len(account.get('trade_log', []))}")
            bot_settings = load_bot_settings(active_bot)
            try:
                with open(f"data/kill_switch_daily_{active_bot}.json", "r") as f:
                    kill_data = json.load(f)
                day_start = float(kill_data.get("start_balance", 0.0))
                date_str = kill_data.get("date")
            except Exception:
                date_str = None
                day_start = 0.0
            today_str = dt.now(ZoneInfo("America/Edmonton")).strftime("%Y-%m-%d")
            if date_str != today_str:
                positions = account.get("positions", {})
                all_symbols = set(positions.keys())
                prices = {symbol: get_coinex_index_price(symbol) for symbol in all_symbols}
                remaining_cash = float(account["balance"])
                total_positions_equity = 0.0
                for symbol, pos in positions.items():
                    current_price = prices.get(symbol, pos["entry_price"])
                    if current_price is None:
                        logging.error(f"No price for {symbol}, using entry_price={pos['entry_price']}")
                        current_price = pos["entry_price"]
                    size = float(pos.get("size", 0))
                    entry_price = float(pos.get("entry_price", 0))
                    sign = 1 if pos.get("side") == "long" else -1
                    unrealized_pl = size * (current_price - entry_price) * sign
                    total_positions_equity += float(pos["margin"]) + unrealized_pl
                day_start = remaining_cash + total_positions_equity
                with open(f"data/kill_switch_daily_{active_bot}.json", "w") as f:
                    json.dump({"date": today_str, "start_balance": str(day_start)}, f)
                logging.debug(f"dashboard: reset day_start for bot {active_bot}: day_start={day_start}")
            all_symbols = set(account["positions"].keys())
            all_symbols.add("BTCUSDT")
            prices = {symbol: get_coinex_index_price(symbol) for symbol in all_symbols}
            btc_price = prices.get("BTCUSDT", 0.0)
            position_stats = calculate_position_stats(account["positions"], prices)
            total_margin = sum(pos['margin_used'] for pos in position_stats)
            total_pl = sum(pos['pnl'] for pos in position_stats)
            available_cash = float(account["balance"])
            equity = available_cash + total_margin + total_pl
            kill_switch_pct = bot_settings.get("kill_switch_pct", 5.0)
            daily_pl = float((equity - day_start) / day_start * 100) if day_start > 0 else 0.0
            logging.debug(f"dashboard: daily_pl={daily_pl}, type={type(daily_pl)}, equity={equity}, day_start={day_start}")
            live_state = load_live_trading_state()
            disable_until = live_state.get(f"kill_switch_disabled_until_{active_bot}")
            global_disable_until = live_state.get("global_kill_switch_disabled_until")
            kill_switch_engaged = (disable_until and disable_until > today_str) or (global_disable_until and global_disable_until > today_str)
            kill_switch_status = "Activated" if kill_switch_engaged else "Off"
            kill_switch_color = "red" if kill_switch_engaged else "green"
            bot_dashboard = {
                'bot': BOTS[active_bot],
                'account': account,
                'equity': equity,
                'available_cash': available_cash,
                'total_pl': total_pl,
                'daily_pl': daily_pl,
                'positions_html': render_template_string("""
                    {% for pos in position_stats %}
                        <tr>
                            <td>{{ pos['symbol'] }}</td>
                            <td>{{ pos['side']|capitalize }}</td>
                            <td>{{ pos['volume']|format_volume }}</td>
                            <td>{{ pos['entry_price']|format_price }}</td>
                            <td>{{ pos['current_price']|format_price }}</td>
                            <td>{{ pos['leverage'] }}x</td>
                            <td>{{ pos['margin_used']|format_price }}</td>
                            <td>{{ pos['position_size']|format_price }}</td>
                            <td class="{{ pos['pl_class'] }}">{{ pos['pnl']|format_profit }}</td>
                            <td>{{ pos['stop_loss_pct']|round(2) }}%</td>
                            <td>{{ pos['stop_loss_price']|format_price }}</td>
                            <td>{{ pos['take_profit_pct']|round(2) }}%</td>
                            <td>{{ pos['take_profit_price']|format_price }}</td>
                        </tr>
                    {% else %}
                        <tr><td colspan="13">No open positions</td></tr>
                    {% endfor %}
                """, position_stats=position_stats, format_price=format_price,
                     format_volume=format_volume, format_profit=format_profit),
            }
            trade_log = account["trade_log"]
            now = dt.now(ZoneInfo("America/Edmonton"))
            logging.debug(f"dashboard: rendering with now={now}, today={now.strftime('%Y-%m-%d')}")
            vpn_enabled, vpn_location = vpn_is_enabled()
            return render_template(
                "dashboard.html",
                dashboard=bot_dashboard,
                active=active_bot,
                vpn_enabled=vpn_enabled,
                vpn_location=vpn_location,
                now=now,
                btc_price=btc_price,
                bots=BOTS,
                trade_log=trade_log,
                daily_pl=daily_pl,
                kill_switch_status=kill_switch_status or "Off",
                kill_switch_color=kill_switch_color or "green",
                datetime=datetime
            )
        except Exception as e:
            logging.error(f"Error in dashboard route: {e}")
            return jsonify({"status": "error", "message": "Internal server error in dashboard"}), 500

    @app.route('/live_trading', methods=['GET', 'POST'])
    def live_trading():
        if not session.get('settings_auth'):
            return redirect(url_for('settings_login', redirect_to='live_trading'))
        bots = BOTS
        live_state = load_live_trading_state()
        master_enabled = live_state.get("master", False)
        bot_enabled = {bot_id: live_state.get(bot_id, False) for bot_id in bots}
        settings = {bot_id: load_bot_settings(bot_id) for bot_id in bots}
        balance_data = get_futures_balance()
        balance = safe_usdt_balance(balance_data)
        logging.debug(f"live_trading: balance={balance}, type={type(balance)}")
        daily_pl = {}
        for bot_id in bots:
            account = load_account(bot_id)
            try:
                with open(f"data/kill_switch_daily_{bot_id}.json", "r") as f:
                    kill_data = json.load(f)
                day_start = float(kill_data.get("start_balance", 0.0))
                date_str = kill_data.get("date")
            except Exception:
                date_str = None
                day_start = 0.0
            today_str = dt.now(ZoneInfo("America/Edmonton")).strftime("%Y-%m-%d")
            positions = account.get("positions", {})
            all_symbols = set(positions.keys())
            prices = {symbol: get_coinex_index_price(symbol) for symbol in all_symbols}
            remaining_cash = float(account["balance"])
            total_positions_equity = 0.0
            for symbol, pos in positions.items():
                current_price = prices.get(symbol, pos["entry_price"])
                if current_price is None:
                    logging.error(f"No price for {symbol}, using entry_price={pos['entry_price']}")
                    current_price = pos["entry_price"]
                size = float(pos.get("size", 0))
                entry_price = float(pos.get("entry_price", 0))
                sign = 1 if pos.get("side") == "long" else -1
                unrealized_pl = size * (current_price - entry_price) * sign
                total_positions_equity += float(pos["margin"]) + unrealized_pl
            current_total_account_balance = remaining_cash + total_positions_equity
            if date_str != today_str:
                day_start = current_total_account_balance
                with open(f"data/kill_switch_daily_{bot_id}.json", "w") as f:
                    json.dump({"date": today_str, "start_balance": str(day_start)}, f)
                logging.debug(f"live_trading: reset day_start for bot {bot_id}: day_start={day_start}")
            try:
                daily_pl[bot_id] = float((current_total_account_balance - day_start) / day_start * 100) if day_start > 0 else 0.0
                logging.debug(f"live_trading: daily_pl[{bot_id}]={daily_pl[bot_id]}, current_total_account_balance={current_total_account_balance}, day_start={day_start}")
            except Exception as e:
                logging.error(f"Error calculating daily_pl for bot {bot_id}: {e}, current_total_account_balance={current_total_account_balance}, day_start={day_start}")
                daily_pl[bot_id] = 0.0
        # Fetch open positions
        open_positions = get_open_positions() or []
        for pos in open_positions:
            symbol = pos.get('market', '')
            pos['symbol'] = symbol
            pos['size'] = float(pos.get('open_interest') or 0)
            pos['entry_price'] = float(pos.get('avg_entry_price') or 0)
            pos['current_price'] = _get_market_index_price(symbol) or float(pos.get('settle_price') or 0)
            leverage = pos.get('leverage', 5)
            if isinstance(leverage, dict):
                leverage = 5
            pos['leverage'] = int(leverage)
            margin_avbl = pos.get('margin_avbl', 0)
            if margin_avbl is None:
                logging.error(f"live_trading: margin_avbl is None for position {pos}, using 0")
                margin_avbl = 0
            pos['margin'] = float(margin_avbl)
            pos['unrealized_pl'] = float(pos.get('unrealized_pnl', 0))
            pos['fees'] = pos.get('fee', '-')
            bot_id = None
            for bid in bots:
                if pos.get('bot') == BOTS[bid].get('name'):
                    bot_id = bid
                    break
            if bot_id:
                bot_settings = load_bot_settings(bot_id)
                stop_loss_pct = bot_settings.get('stop_loss_pct', 2.5)
                take_profit_pct = bot_settings.get('take_profit_pct', 3.0)
                entry_price = pos['entry_price']
                pos['stop_loss_price'] = round(entry_price * (1 - stop_loss_pct / 100) if pos.get('side') == 'long' else entry_price * (1 + stop_loss_pct / 100), 2)
                pos['take_profit_price'] = round(entry_price * (1 + take_profit_pct / 100) if pos.get('side') == 'long' else entry_price * (1 - take_profit_pct / 100), 2)
                pos['stop_loss_pct'] = stop_loss_pct
                pos['take_profit_pct'] = take_profit_pct
            else:
                pos['stop_loss_price'] = 0.0
                pos['take_profit_price'] = 0.0
                pos['stop_loss_pct'] = 0.0
                pos['take_profit_pct'] = 0.0
        # Calculate total equity (available + margins + unrealized PNL)
        total_margin = sum(float(pos.get('margin', 0)) for pos in open_positions)
        total_unrealized_pl = sum(float(pos.get('unrealized_pnl', 0)) for pos in open_positions)
        total_equity = balance + total_margin + total_unrealized_pl
        logging.debug(f"live_trading: total_equity={total_equity}, balance={balance}, total_margin={total_margin}, total_unrealized_pl={total_unrealized_pl}")
        # Use total_equity for day-start and P&L
        try:
            with open("data/kill_switch_daily_total.json", "r") as f:
                kill_data = json.load(f)
            total_day_start = float(kill_data.get("start_balance", total_equity))
            date_str = kill_data.get("date")
        except Exception:
            total_day_start = total_equity
            date_str = None
        today_str = dt.now(ZoneInfo("America/Edmonton")).strftime("%Y-%m-%d")
        if date_str != today_str:
            total_day_start = total_equity
            with open("data/kill_switch_daily_total.json", "w") as f:
                json.dump({"date": today_str, "start_balance": str(total_day_start)}, f)
            logging.info(f"live_trading: Reset total_day_start to {total_day_start} on {today_str}")
        total_daily_pl = float((total_equity - total_day_start) / total_day_start * 100) if total_day_start > 0 else 0.0
        logging.debug(f"live_trading: total_daily_pl={total_daily_pl}, total_equity={total_equity}, total_day_start={total_day_start}")
        live_log_path = "data/live_trades.json"
        try:
            with open(live_log_path, "r") as f:
                raw_logs = json.load(f)
        except Exception:
            raw_logs = []
        trade_logs = []
        enabled_bot_ids = [bid for bid, enabled in bot_enabled.items() if enabled and live_state.get("master", False)]
        for entry in raw_logs:
            if entry.get('bot') in [BOTS[bid]["name"] for bid in enabled_bot_ids]:
                entry_result = entry.get('entry_result', {}).get('data', {})
                pl = float(entry_result.get('realized_pnl', 0))
                fee = float(entry_result.get('fee', 0))
                fill_price = float(entry_result.get('last_filled_price') or entry_result.get('avg_price', 0))
                size = float(entry.get('volume', entry_result.get('filled_amount', 0)))
                if size == 0:
                    continue
                leverage = entry.get('leverage', entry_result.get('leverage', 5))
                if isinstance(leverage, dict):
                    leverage = 5
                trade_logs.append({
                    'time': entry.get('time', ''),
                    'symbol': entry.get('symbol', ''),
                    'side': entry.get('side', entry_result.get('side', '')).capitalize(),
                    'status': entry.get('status', 'Filled'),
                    'size': size,
                    'fill_price': float(entry_result.get('last_filled_price') or entry_result.get('avg_price', 0)),
                    'leverage': leverage,
                    'pl': pl,
                    'fee': fee,
                    'bot': entry.get('bot', '-'),
                    'stop_loss_price': entry.get('sl_price', 0.0),
                    'take_profit_price': entry.get('tp_price', 0.0),
                    'reason': entry.get('reason', 'Signal')
                })
        trade_logs.sort(key=lambda x: x['time'], reverse=True)  # Sort by time, newest first
        today_str = dt.now(ZoneInfo("America/Edmonton")).strftime("%Y-%m-%d")
        logging.debug(f"live_trading: open_positions length={len(open_positions)}, trade_logs length={len(trade_logs)}")
        positions_html = render_template_string("""
            {% for pos in open_positions %}
                <tr>
                    <td>{{ pos['symbol'] }}</td>
                    <td>{{ pos['size']|format_volume }}</td>
                    <td>{{ pos['entry_price']|format_price }}</td>
                    <td>{{ pos['current_price']|format_price }}</td>
                    <td>{{ pos['leverage'] }}x</td>
                    <td>{{ pos['margin']|format_price }}</td>
                    <td>{{ (pos['size']|float * pos['current_price']|float)|format_price }}</td>
                    <td class="{{ 'positive' if pos['unrealized_pl']|float > 0 else 'negative' if pos['unrealized_pl']|float < 0 else 'neutral' }}">{{ pos['unrealized_pl']|format_profit }}</td>
                    <td class="{{ 'positive' if pos['unrealized_pl']|float > 0 else 'negative' if pos['unrealized_pl']|float < 0 else 'neutral' }}">{{ ((pos['unrealized_pl']|float) / (pos['margin']|float * pos['leverage']|float) * 100)|round(2) if (pos['margin']|float * pos['leverage']|float) else 0.0 }}%</td>
                    <td>{{ pos['fees'] }}</td>
                </tr>
            {% else %}
                <tr><td colspan="10">No open positions</td></tr>
            {% endfor %}
        """, open_positions=open_positions, format_price=format_price, format_volume=format_volume, format_profit=format_profit)
        trade_logs_html = render_template_string("""
            {% for entry in trade_logs %}
                {% if entry.time.startswith(selected_date) %}
                    <tr>
                        <td>{{ entry['time'] }}</td>
                        <td>{{ entry['symbol'] }}</td>
                        <td>{{ entry['side'] }}</td>
                        <td>{{ entry['status']|default('Filled') }}</td>
                        <td>{{ entry['size']|format_volume }}</td>
                        <td>{{ entry['fill_price']|format_price }}</td>
                        <td>{{ entry['fill_price']|format_price }}</td>
                        <td>{{ entry['leverage']|default('-') }}x</td>
                        <td class="{{ 'positive' if (entry['pl']|float - entry['fee']|float) > 0 else 'negative' if (entry['pl']|float - entry['fee']|float) < 0 else 'neutral' }}">{{ (entry['pl']|float - entry['fee']|float)|format_profit }}</td>
                        <td>{{ ((entry['pl']|float - entry['fee']|float) / (entry['size']|float * entry['fill_price']|float) * 100)|round(2) if (entry['size']|float * entry['fill_price']|float) else 0.0 }}%</td>
                        <td>{{ entry['reason']|default('Signal') }}</td>
                    </tr>
                {% endif %}
                {% else %}
                    <tr><td colspan="11">No trades for {{ selected_date }}</td></tr>
                {% endfor %}
        """, trade_logs=trade_logs, format_price=format_price, format_volume=format_volume, format_profit=format_profit, selected_date=today_str)
        if request.method == 'POST':
            try:
                kill_switch_pct = float(request.form.get("kill_switch_pct", 5.0))
                for bot_id in bots:
                    bot_settings = load_bot_settings(bot_id)
                    bot_settings["kill_switch_pct"] = kill_switch_pct
                    save_bot_settings(bot_id, bot_settings)
                live_state["master"] = "master_enabled" in request.form
                for bot_id in bots:
                    live_state[bot_id] = f"bot_enabled_{bot_id}" in request.form
                save_live_trading_state(live_state)
                flash("Live trading settings saved!", "success")
                return redirect(url_for('live_trading'))
            except Exception as e:
                logging.error(f"Error processing POST in live_trading: {e}")
                flash("Error saving settings", "danger")
        try:
            now = dt.now(ZoneInfo("America/Edmonton"))
            kill_switch_pct = list(settings.values())[0].get('kill_switch_pct', 5.0) if settings else 5.0
            logging.debug(f"live_trading: rendering with now={now}, today={now.strftime('%Y-%m-%d')}")
            return render_template(
                "live_trading.html",
                bots=bots,
                master_enabled=master_enabled,
                bot_enabled=bot_enabled,
                settings=settings,
                daily_pl=total_daily_pl,
                balance=balance,
                positions_html=positions_html,
                trade_logs=trade_logs,
                now=now,
                datetime=datetime,
                kill_switch_pct=kill_switch_pct
            )
        except Exception as e:
            logging.error(f"Error in live_trading route: {e}")
            return jsonify({"status": "error", "message": "Internal server error in live trading"}), 500

    @app.route('/webhook', methods=['POST'])
    def webhook():
        try:
            data = request.get_json(force=True)
            bot_id = str(data.get("bot", "1.0"))
            symbol = data.get("symbol", "").upper()
            action = data.get("action", "").lower()
            logging.debug(f"webhook: received payload bot_id={bot_id}, symbol={symbol}, action={action}")
            if not symbol:
                return jsonify({"status": "error", "message": "Symbol is required"}), 400
            if check_and_trigger_kill_switch(bot_id):
                return jsonify({"status": "kill_switch_triggered", "message": f"Kill switch activated for bot {bot_id}, trading disabled until tomorrow"})
            if not check_trading_enabled(bot_id):
                return jsonify({"status": "disabled", "message": f"Trading disabled for bot {bot_id} due to kill switch"})
            paper_result = handle_paper_webhook(bot_id, action, symbol)
            live_result = None
            live_state = load_live_trading_state()
            if live_state.get("master", False) and live_state.get(bot_id, False):
                live_result = handle_live_webhook(bot_id, action, symbol)
            return jsonify({
                "status": "success",
                "paper_result": paper_result,
                "live_result": live_result
            })
        except Exception as e:
            logging.error(f"Error in webhook: {e}")
            logging.error(traceback.format_exc())
            return jsonify({"status": "error", "message": str(e)}), 500

    @app.route('/settings_login', methods=['GET', 'POST'])
    def settings_login():
        error = ""
        if request.method == "POST":
            password = request.form.get("password", "")
            if password == SETTINGS_PASSWORD:
                session['settings_auth'] = True
                flash("Logged in successfully!", "success")
                redirect_to = request.args.get('redirect_to', 'settings')
                if redirect_to == 'live_trading':
                    return redirect(url_for('live_trading'))
                return redirect(url_for('settings', bot=request.args.get('bot', '1.0')))
            else:
                error = "Incorrect password"
        return render_template_string("""
            <h2>Enter Settings Password</h2>
            <form method="POST">
                <input type="password" name="password" autofocus>
                <button type="submit">Login</button>
            </form>
            {% if error %}<div style="color:red">{{ error }}</div>{% endif %}
            <p><a href="{{ url_for('dashboard') }}">Back to dashboard</a></p>
        """, error=error)

    @app.route('/settings_logout')
    def settings_logout():
        session.pop('settings_auth', None)
        flash("Logged out.", "info")
        return redirect(url_for('dashboard'))

    @app.route('/settings', methods=['GET', 'POST'])
    def settings():
        if not session.get('settings_auth'):
            return redirect(url_for('settings_login', bot=request.args.get('bot', '1.0')))
        bot_id = request.args.get('bot', '1.0')
        if bot_id not in BOTS:
            return redirect(url_for('dashboard'))
        settings = load_bot_settings(bot_id)
        if request.method == 'POST':
            try:
                leverage = int(request.form.get('leverage', 5))
                stop_loss_pct = float(request.form.get('stop_loss_pct', 2.5))
                take_profit_pct = float(request.form.get('take_profit_pct', 3.0))
                buy_hours = request.form.get('buy_hours', '00:00-23:59').strip()
                kill_switch_pct = float(request.form.get('kill_switch_pct', 5.0))
                allocation_pct = float(request.form.get('allocation_pct', 100.0))
                if not (1 <= leverage <= 20):
                    flash("Leverage must be between 1 and 20", "danger")
                elif not (0.1 <= stop_loss_pct <= 20):
                    flash("Stop loss must be between 0.1% and 20%", "danger")
                elif not (0.1 <= take_profit_pct <= 50):
                    flash("Take profit must be between 0.1% and 50%", "danger")
                elif not (0.1 <= kill_switch_pct <= 50):
                    flash("Kill switch % must be between 0.1 and 50", "danger")
                elif not (1 <= allocation_pct <= 100):
                    flash("Allocation % must be between 1% and 100%", "danger")
                else:
                    save_bot_settings(bot_id, {
                        'leverage': leverage,
                        'stop_loss_pct': stop_loss_pct,
                        'take_profit_pct': take_profit_pct,
                        'buy_hours': buy_hours,
                        'kill_switch_pct': kill_switch_pct,
                        'allocation_pct': allocation_pct
                    })
                    flash("Settings saved successfully!", "success")
                    return redirect(url_for('settings', bot=bot_id))
            except ValueError:
                flash("Invalid input values", "danger")
        buy_hours_help = "Example: 09:00-16:00,19:00-22:00 (leave blank for 24h trading). Multiple time windows comma-separated. Uses local time."
        kill_switch_help = "Percentage loss of daily equity that triggers position sell-off for this bot. Range: 0.1-50%."
        allocation_pct_help = "Percentage of available cash to allocate per position. Range: 1-100%."
        return render_template_string('''
            <h2>Settings for {{ bot["name"] }}</h2>
            <form method="POST">
                <div class="mb-3">
                    <label class="form-label">Leverage</label>
                    <input type="number" name="leverage" value="{{ settings['leverage'] }}" min="1" max="20" class="form-control">
                </div>
                <div class="mb-3">
                    <label class="form-label">Stop Loss (%)</label>
                    <input type="number" name="stop_loss_pct" value="{{ settings['stop_loss_pct'] }}" step="0.1" min="0.1" max="20" class="form-control">
                </div>
                <div class="mb-3">
                    <label class="form-label">Take Profit (%)</label>
                    <input type="number" name="take_profit_pct" value="{{ settings['take_profit_pct'] }}" step="0.1" min="0.1" max="50" class="form-control">
                </div>
                <div class="mb-3">
                    <label class="form-label">Kill Switch % Loss</label>
                    <input type="number" name="kill_switch_pct" value="{{ settings['kill_switch_pct'] }}" step="0.1" min="0.1" max="50" class="form-control">
                    <div style="font-size:0.94em;color:#999;margin-top:2px;">{{ kill_switch_help }}</div>
                </div>
                <div class="mb-3">
                    <label class="form-label">Allocation % per Position</label>
                    <input type="number" name="allocation_pct" value="{{ settings['allocation_pct'] }}" step="0.1" min="1" max="100" class="form-control">
                    <div style="font-size:0.94em;color:#999;margin-top:2px;">{{ allocation_pct_help }}</div>
                </div>
                <div class="mb-3">
                    <label class="form-label">Allowed Buy Hours (local time)</label>
                    <input type="text" name="buy_hours" value="{{ settings['buy_hours'] }}" class="form-control">
                    <div style="font-size:0.94em;color:#999;margin-top:2px;">{{ buy_hours_help }}</div>
                </div>
                <button type="submit" class="btn btn-primary">Save</button>
                <a href="{{ url_for('dashboard') }}" class="btn btn-secondary">Cancel</a>
            </form>
        ''', bot=BOTS[bot_id], settings=settings, buy_hours_help=buy_hours_help, kill_switch_help=kill_switch_help, allocation_pct_help=allocation_pct_help)

# END register_routes