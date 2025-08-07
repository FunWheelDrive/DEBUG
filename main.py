from flask import Flask
from config import FLASK_SECRET_KEY, BOTS
from routes import register_routes
from utils import format_price, format_volume, format_profit
from background_tasks import clean_orphan_stop_orders, reset_live_day_start_loop, live_position_watcher_loop, ensure_sl_tp_orders
import threading
import datetime
import logging

logging.basicConfig(filename='/home/funwheeldrive/CoinBot3.0/app.log', level=logging.DEBUG, format='%(asctime)s %(levelname)s: %(message)s')

app = Flask(__name__)
app.secret_key = FLASK_SECRET_KEY

app.jinja_env.filters['format_price'] = format_price
app.jinja_env.filters['format_volume'] = format_volume
app.jinja_env.filters['format_profit'] = format_profit
app.jinja_env.globals['datetime'] = datetime

register_routes(app)

# Start background threads
threading.Thread(target=reset_live_day_start_loop, daemon=True).start()
threading.Thread(target=live_position_watcher_loop, daemon=True).start()
threading.Thread(target=clean_orphan_stop_orders, daemon=True).start()
threading.Thread(target=ensure_sl_tp_orders, daemon=True).start()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=False)