from flask import jsonify, request
from config import BOTS
from live_trading_logic import handle_live_webhook
from trading_logic import handle_paper_webhook
from live_trading_state import load_live_trading_state
import logging

logging.basicConfig(filename='/home/funwheeldrive/CoinBot3.0/app.log', level=logging.DEBUG, format='%(asctime)s %(levelname)s: %(message)s')

def register_webhook_routes(app):
    @app.route('/webhook/<bot_id>', methods=['POST'])
    def webhook(bot_id):
        if bot_id not in BOTS:
            return jsonify({"status": "error", "message": "Invalid bot ID"}), 400
        try:
            data = request.get_json()
            action = data.get('action')
            symbol = data.get('symbol')
            if not action or not symbol:
                return jsonify({"status": "error", "message": "Missing action or symbol"}), 400
            live_state = load_live_trading_state()
            if live_state.get(bot_id, False):
                result = handle_live_webhook(bot_id, action, symbol)
            else:
                result = handle_paper_webhook(bot_id, action, symbol)
            return jsonify(result)
        except Exception as e:
            logging.error(f"Webhook error for bot {bot_id}: {e}\n{traceback.format_exc()}")
            return jsonify({"status": "error", "message": str(e)}), 500