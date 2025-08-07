import requests

def get_coinex_index_price(symbol):
    """
    Fetch the index price for a single futures market symbol (e.g. 'BTCUSDT') from CoinEX.
    Returns price as float, or 0.0 on error.
    """
    url = f"https://api.coinex.com/v2/futures/index?market={symbol}"
    try:
        resp = requests.get(url, timeout=10)
        resp.raise_for_status()
        data = resp.json()
        if data.get('code', 1) == 0 and data.get('data'):
            for market in data['data']:
                if market.get('market', '').upper() == symbol.upper():
                    return float(market['price'])
    except Exception as e:
        print(f"Error fetching CoinEx index price for {symbol}: {e}")
    return 0.0

def fetch_coinex_index_prices(symbols):
    """
    Fetch index prices for a list of symbols (e.g. ['BTCUSDT','ETHUSDT']).
    Returns dict {symbol: price}.
    """
    if not symbols:
        return {}
    # Join symbols for API (max 10 allowed)
    market_param = ",".join(symbols)
    url = f"https://api.coinex.com/v2/futures/index?market={market_param}"
    prices = {symbol: 0.0 for symbol in symbols}
    try:
        resp = requests.get(url, timeout=10)
        resp.raise_for_status()
        data = resp.json()
        if data.get('code', 1) == 0 and data.get('data'):
            for market in data['data']:
                sym = market.get('market', '').upper()
                if sym in prices:
                    prices[sym] = float(market.get('price', 0.0))
    except Exception as e:
        print(f"Error fetching CoinEx index prices: {e}")
    return prices
