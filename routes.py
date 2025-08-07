from dashboard_routes import register_dashboard_routes
from live_trading_routes import register_live_trading_routes
from settings_routes import register_settings_routes
from webhook_routes import register_webhook_routes
from vpn_routes import register_vpn_routes

def register_routes(app):
    register_dashboard_routes(app)
    register_live_trading_routes(app)
    register_settings_routes(app)
    register_webhook_routes(app)
    register_vpn_routes(app)