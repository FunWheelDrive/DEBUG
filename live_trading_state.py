import os
import json

LIVE_TRADING_STATE_FILE = os.path.join("data", "live_trading_state.json")

def load_live_trading_state():
    try:
        with open(LIVE_TRADING_STATE_FILE, "r") as f:
            return json.load(f)
    except Exception:
        return {}

def save_live_trading_state(state):
    os.makedirs(os.path.dirname(LIVE_TRADING_STATE_FILE), exist_ok=True)
    with open(LIVE_TRADING_STATE_FILE, "w") as f:
        json.dump(state, f)

def is_live_trading_enabled(bot_id):
    state = load_live_trading_state()
    return bool(state.get(bot_id, False))
