import os
import time
import random
import threading
import requests
from flask import Flask, request, jsonify, send_from_directory

app = Flask(__name__)

# Security Fix: Make API key read-only and load from ENV (or default).
# Removed the unauthenticated /set-key route that allowed anyone to break the pipeline.
CONFIG = {
    "api_key": os.environ.get("LOG_TUNNEL_API_KEY", "YOUR_INITIAL_API_KEY_HERE")
}

# Global state for the fun features
STATE = {
    "chaos_score": 0,
    "auto_chaos": False,
    "visitors": {}  # Maps nickname -> last_seen timestamp
}

PANEL_DIR = os.path.dirname(os.path.abspath(__file__))  # panel.html is shared with the GitHub Pages demo

# --- Background Workers ---

def auto_chaos_worker():
    """Continuously hits the mock API in the background when Auto Chaos is toggled on."""
    routes = ["/", "/checkout", "/pay", "/crash"]
    weights = [0.60, 0.20, 0.15, 0.05]
    
    while True:
        if STATE["auto_chaos"]:
            route = random.choices(routes, weights=weights)[0]
            try:
                requests.get(f"http://host.docker.internal:8082{route}", timeout=2)
            except Exception:
                pass
            STATE["chaos_score"] += 1
        
        # Fire requests at a random interval between 0.5s and 2.5s
        time.sleep(random.uniform(0.5, 2.5))

def visitor_cleanup_worker():
    """Removes visitors who haven't pinged the server in the last 10 seconds."""
    while True:
        now = time.time()
        dead = [nick for nick, ts in STATE["visitors"].items() if now - ts > 10]
        for nick in dead:
            del STATE["visitors"][nick]
        time.sleep(5)

# Start workers
threading.Thread(target=auto_chaos_worker, daemon=True).start()
threading.Thread(target=visitor_cleanup_worker, daemon=True).start()

# --- Routes ---

@app.route("/")
def index():
    return send_from_directory(PANEL_DIR, "panel.html")

@app.route("/status")
def status():
    return jsonify({
        "chaos_score": STATE["chaos_score"],
        "auto_chaos": STATE["auto_chaos"],
        "visitors": list(STATE["visitors"].keys()),
        "api_key": CONFIG["api_key"]
    })

@app.route("/ping", methods=["POST"])
def ping():
    nickname = request.json.get("nickname", "Anonymous")
    STATE["visitors"][nickname] = time.time()
    return jsonify({"status": "ok"})

@app.route("/toggle-chaos", methods=["POST"])
def toggle_chaos():
    STATE["auto_chaos"] = not STATE["auto_chaos"]
    return jsonify({"auto_chaos": STATE["auto_chaos"]})

@app.route("/simulate-route", methods=["POST"])
def simulate_route():
    route = request.json.get("route", "/")
    nickname = request.json.get("nickname", "Anonymous")
    
    # Manual clicks grant a massive chaos score boost
    STATE["chaos_score"] += 10
    STATE["visitors"][nickname] = time.time()
    
    def hit():
        try:
            requests.get(f"http://host.docker.internal:8082{route}", timeout=2)
        except Exception:
            pass
            
    threading.Thread(target=hit).start()
    return jsonify({"status": "triggered", "chaos_score": STATE["chaos_score"]})

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8085)