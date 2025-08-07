import os
import json
from config import BOTS, DATA_DIR, STARTING_BALANCE
from threading import Lock
import logging

file_lock = Lock()

def load_account(bot_id):
    data_file = BOTS[bot_id]["data_file"]
    if not os.path.exists(data_file):
        return {"balance": STARTING_BALANCE, "positions": {}, "trade_log": []}
    with file_lock, open(data_file, "r") as f:
        account = json.load(f)
    account.setdefault("balance", STARTING_BALANCE)
    if not isinstance(account["balance"], (int, float)):
        logging.error(f"load_account: invalid balance type for bot {bot_id}, balance={account['balance']}, resetting to {STARTING_BALANCE}")
        account["balance"] = STARTING_BALANCE
    account.setdefault("positions", {})
    account.setdefault("trade_log", [])
    return account

def save_account(bot_id, account):
    data_file = BOTS[bot_id]["data_file"]
    with file_lock, open(data_file, "w") as f:
        json.dump(account, f, indent=2)

def load_bot_settings(bot_id):
    settings_file = os.path.join(DATA_DIR, f"settings_{bot_id}.json")
    default_settings = {
        "leverage": 5,
        "stop_loss_pct": 2.5,
        "take_profit_pct": 3.0,
        "buy_hours": "00:00-23:59",
        "allocation_pct": 100,
        "kill_switch_pct": 5.0,
        "entry_order_type": "market",  # New: Default to market for entries
        "exit_order_type": "market"   # New: Default to market for exits
    }
    if not os.path.exists(settings_file):
        return default_settings
    with file_lock, open(settings_file, "r") as f:
        settings = json.load(f)
    for k, v in default_settings.items():
        settings.setdefault(k, v)
    return settings

def save_bot_settings(bot_id, settings):
    settings_file = os.path.join(DATA_DIR, f"settings_{bot_id}.json")
    with file_lock, open(settings_file, "w") as f:
        json.dump(settings, f, indent=2)

# --- PATCHED: Add these functions for live trading state ---

LIVE_STATE_FILE = os.path.join(DATA_DIR, "live_trading_state.json")

def load_live_trading_state():
    if not os.path.exists(LIVE_STATE_FILE):
        return {}
    with file_lock, open(LIVE_STATE_FILE, "r") as f:
        return json.load(f)

def save_live_trading_state(state):
    os.makedirs(DATA_DIR, exist_ok=True)
    with file_lock, open(LIVE_STATE_FILE, "w") as f:
        json.dump(state, f, indent=2)