import os
import time
import requests
import hmac
import hashlib
from dotenv import load_dotenv

# Load API keys from .env
load_dotenv()
API_KEY = os.getenv("COINEX_API_KEY")
API_SECRET = os.getenv("COINEX_API_SECRET")

def sign(method, path, query_params, secret):
    params_str = ''
    if query_params:
        params_str = '&'.join([f"{k}={query_params[k]}" for k in query_params])  # No sorted
    timestamp = str(int(time.time() * 1000))
    sign_str = method + path + params_str + timestamp
    return hmac.new(secret.encode(), sign_str.encode(), hashlib.sha256).hexdigest(), timestamp

def get_futures_balance():
    base_url = "https://api.coinex.com"
    path = "/v2/assets/futures/balance"  # Confirmed correct
    method = "GET"
    query_params = {}
    
    signature, timestamp = sign(method, path, query_params, API_SECRET)
    
    headers = {
        "X-COINEX-KEY": API_KEY,
        "X-COINEX-SIGN": signature,
        "X-COINEX-TIMESTAMP": timestamp,
    }
    
    url = base_url + path
    response = requests.get(url, headers=headers)
    print("Status Code:", response.status_code)
    try:
        json_response = response.json()
        print("Response:", json_response)
        if json_response.get('code') != 0:
            print(f"Error: {json_response.get('message')}")
    except Exception:
        print("Raw Response:", response.text)

if __name__ == "__main__":
    print("=== CoinEx Futures Balance Check (v2/assets/futures/balance) ===")
    if not API_KEY or not API_SECRET:
        print("Error: COINEX_API_KEY and COINEX_API_SECRET must be set in your .env file")
        exit(1)
    if len(API_SECRET) != 64:
        print("Warning: API_SECRET should be 64 characters long. Recopy it from CoinEx.")
    get_futures_balance()
    print("KEY:", API_KEY)
    print("SECRET:", API_SECRET)
    print("KEY (repr):", repr(API_KEY))
    print("SECRET (repr):", repr(API_SECRET))