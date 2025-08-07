from flask import render_template, request, redirect, url_for, flash, session
from config import BOTS, SETTINGS_PASSWORD
from data_access import load_bot_settings, save_bot_settings
import logging

logging.basicConfig(filename='/home/funwheeldrive/CoinBot3.0/app.log', level=logging.DEBUG, format='%(asctime)s %(levelname)s: %(message)s')

def register_settings_routes(app):
    @app.route('/settings/<bot_id>', methods=['GET', 'POST'])
    def settings(bot_id):
        if not session.get('settings_auth'):
            return redirect(url_for('settings_login', next=url_for('settings', bot_id=bot_id)))
        if bot_id not in BOTS:
            flash("Invalid bot ID", "error")
            return redirect(url_for('dashboard'))
        settings = load_bot_settings(bot_id)
        if request.method == 'POST':
            try:
                settings['leverage'] = int(request.form['leverage'])
                settings['stop_loss_pct'] = float(request.form['stop_loss_pct'])
                settings['take_profit_pct'] = float(request.form['take_profit_pct'])
                settings['kill_switch_pct'] = float(request.form['kill_switch_pct'])
                settings['allocation_pct'] = float(request.form['allocation_pct'])
                settings['buy_hours'] = request.form['buy_hours']
                settings['entry_order_type'] = request.form['entry_order_type']
                settings['exit_order_type'] = request.form['exit_order_type']
                if not (1 <= settings['leverage'] <= 20):
                    raise ValueError("Leverage must be between 1 and 20")
                if not (0.1 <= settings['stop_loss_pct'] <= 20):
                    raise ValueError("Stop loss % must be between 0.1 and 20")
                if not (0.1 <= settings['take_profit_pct'] <= 50):
                    raise ValueError("Take profit % must be between 0.1 and 50")
                if not (0.1 <= settings['kill_switch_pct'] <= 50):
                    raise ValueError("Kill switch % must be between 0.1 and 50")
                if not (1 <= settings['allocation_pct'] <= 100):
                    raise ValueError("Allocation % must be between 1 and 100")
                if settings['entry_order_type'] not in ['market', 'limit']:
                    raise ValueError("Invalid entry order type")
                if settings['exit_order_type'] not in ['market', 'limit']:
                    raise ValueError("Invalid exit order type")
                save_bot_settings(bot_id, settings)
                flash("Settings saved successfully", "success")
            except ValueError as e:
                flash(str(e), "error")
            return redirect(url_for('settings', bot_id=bot_id))
        return render_template(
            "settings.html",
            bot=BOTS[bot_id],
            settings=settings,
            kill_switch_help="Daily loss percentage to trigger position closure",
            allocation_pct_help="Percentage of balance to allocate per trade",
            buy_hours_help="E.g., 09:00-17:00,18:00-22:00 for allowed trading hours"
        )

    @app.route('/settings_login', methods=['GET', 'POST'])
    def settings_login():
        next_url = request.args.get('next', url_for('dashboard'))
        if request.method == 'POST':
            password = request.form.get('password')
            if password == SETTINGS_PASSWORD:
                session['settings_auth'] = True
                return redirect(next_url)
            else:
                flash("Incorrect password", "error")
                return render_template("settings_login.html", error="Incorrect password")
        return render_template("settings_login.html", error=None)

    @app.route('/settings_logout')
    def settings_logout():
        session.pop('settings_auth', None)
        flash("Logged out of settings", "success")
        return redirect(url_for('dashboard'))