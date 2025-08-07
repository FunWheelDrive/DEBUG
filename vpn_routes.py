from flask import request, redirect, url_for, flash
from vpn_control import enable_vpn, disable_vpn
import logging

logging.basicConfig(filename='/home/funwheeldrive/CoinBot3.0/app.log', level=logging.DEBUG, format='%(asctime)s %(levelname)s: %(message)s')

def register_vpn_routes(app):
    @app.route('/vpn_toggle', methods=['POST'])
    def vpn_toggle():
        try:
            action = request.form.get('action')
            if action == 'enable':
                enable_vpn()
                flash("VPN enabled", "success")
            elif action == 'disable':
                disable_vpn()
                flash("VPN disabled", "success")
            else:
                flash("Invalid VPN action", "error")
            return redirect(url_for('dashboard'))
        except Exception as e:
            logging.error(f"VPN toggle error: {e}\n{traceback.format_exc()}")
            return redirect(url_for('dashboard'))