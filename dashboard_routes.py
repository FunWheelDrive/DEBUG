from flask import render_template, redirect, url_for, flash
from config import BOTS
from utils import format_price
from coinex_api import fetch_coinex_index_prices
from data_access import load_account
from trading_logic import calculate_position_stats
import logging

logging.basicConfig(filename='/home/funwheeldrive/CoinBot3.0/app.log', level=logging.DEBUG, format='%(asctime)s %(levelname)s: %(message)s')

def register_dashboard_routes(app):
    @app.route('/')
    @app.route('/dashboard')
    def dashboard():
        try:
            accounts = {bid: load_account(bid) for bid in BOTS}
            prices = fetch_coinex_index_prices(list(set(
                symbol for bid in BOTS
                for symbol in load_account(bid).get("positions", {})
            )))
            total_balance = 0
            total_pl = 0
            total_daily_pl = 0
            for bid, account in accounts.items():
                balance = float(account.get("balance", 0))
                positions = account.get("positions", {})
                position_equity = 0
                for symbol, pos in positions.items():
                    current_price = prices.get(symbol, pos.get("entry_price", 0))
                    if current_price == 0:
                        logging.error(f"No price for {symbol}, using entry_price={pos.get('entry_price', 0)}")
                        current_price = pos.get("entry_price", 0)
                    unrealized_pl = pos["size"] * (current_price - pos["entry_price"]) * (1 if pos["side"] == "long" else -1)
                    position_equity += pos["margin"] + unrealized_pl
                account_total = balance + position_equity
                total_balance += account_total
                try:
                    with open(f"data/kill_switch_daily_{bid}.json", "r") as f:
                        kill_data = json.load(f)
                    day_start = float(kill_data.get("start_balance", account_total))
                    daily_pl = (account_total - day_start) / day_start * 100 if day_start > 0 else 0
                    total_daily_pl += daily_pl
                    total_pl += account_total - float(account.get("start_balance", account_total))
                except Exception:
                    logging.error(f"Error reading kill switch data for bot {bid}")
            return render_template(
                "dashboard.html",
                bots=BOTS,
                total_balance=format_price(total_balance),
                total_pl=format_price(total_pl),
                total_daily_pl=total_daily_pl,
                accounts=accounts,
                prices=prices
            )
        except Exception as e:
            logging.error(f"Error in dashboard: {e}\n{traceback.format_exc()}")
            flash("Internal server error", "error")
            return redirect(url_for('dashboard'))