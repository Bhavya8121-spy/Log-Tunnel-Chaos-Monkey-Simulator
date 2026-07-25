# mock_site/mock_app.py
import logging
import os
from flask import Flask

app = Flask(__name__)

# Suppress standard Werkzeug output to keep custom logs clean
log = logging.getLogger('werkzeug')
log.setLevel(logging.ERROR)

os.makedirs('/var/log/demo', exist_ok=True)
logging.basicConfig(
    filename='/var/log/demo/app.log', 
    level=logging.INFO, 
    format='%(asctime)s [%(levelname)s] %(message)s'
)

@app.route('/')
def index():
    app.logger.info("User visited the storefront.")
    return "Storefront Active"

@app.route('/checkout')
def checkout():
    app.logger.warning("Checkout initiated, but inventory is running low for item #482.")
    return "Checkout Pending"

@app.route('/pay')
def pay():
    app.logger.error("Payment gateway timeout: Upstream Stripe API did not respond in 5000ms.")
    return "Payment Failed", 500

@app.route('/crash')
def crash():
    app.logger.error("FATAL: Database connection lost. psycopg2.OperationalError: server closed the connection unexpectedly.")
    return "Internal Server Error", 500

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=80)