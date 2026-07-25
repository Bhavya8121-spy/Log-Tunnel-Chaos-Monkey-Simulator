import os
import time
import random
import threading
import requests
from flask import Flask, render_template_string, request, jsonify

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

HTML_TEMPLATE = """
<!DOCTYPE html>
<html>
<head>
    <title>Log Tunnel Hub & Simulator</title>
    <style>
        body { font-family: -apple-system, sans-serif; background: #05070d; color: #e8f2fb; padding: 40px; }
        .card { background: rgba(13,20,34,0.62); border: 1px solid rgba(120,190,255,0.14); padding: 24px; border-radius: 10px; margin-bottom: 20px; max-width: 650px; }
        h1, h2 { color: #4fd8ff; font-weight: 500; margin-top: 0; }
        .btn { background: rgba(79,216,255,0.16); border: 1px solid #4fd8ff; color: #eafcff; padding: 10px 16px; border-radius: 6px; cursor: pointer; text-decoration: none; display: inline-block; font-weight: 600; margin-right: 10px; margin-bottom: 10px; }
        .btn:hover { background: rgba(79,216,255,0.3); }
        .btn-green { border-color: #46e8a8; color: #46e8a8; background: rgba(70,232,168,0.1); }
        .btn-green:hover { background: rgba(70,232,168,0.25); }
        .btn-warn { border-color: #ffb648; color: #ffb648; background: rgba(255,182,72,0.1); }
        .btn-warn:hover { background: rgba(255,182,72,0.25); }
        .btn-red { border-color: #ff5d72; color: #ff5d72; background: rgba(255,93,114,0.1); }
        .btn-red:hover { background: rgba(255,93,114,0.25); }
        
        .header-row { display: flex; justify-content: space-between; align-items: center; }
        .stats-badge { background: rgba(0,0,0,0.4); padding: 10px 15px; border-radius: 8px; border: 1px solid rgba(255,182,72,0.3); }
        .chaos-score { color: #ffb648; font-family: monospace; font-size: 1.4em; font-weight: bold; }
        .visitor-nick { color: #46e8a8; font-weight: bold; }
        
        .status { margin-top: 10px; font-family: monospace; color: #ffb648; min-height: 20px; }
        code { background: #000; padding: 4px 8px; border-radius: 4px; color: #46e8a8; border: 1px solid rgba(70,232,168,0.3); }
    </style>
</head>
<body>
    <div class="header-row">
        <h1>◈ Log Tunnel Hub Control Center</h1>
        <div class="stats-badge">
            Chaos Score: <span id="chaosScore" class="chaos-score">0</span>
        </div>
    </div>
    
    <div class="card">
        <h2>1. System Portals</h2>
        <p>Welcome, <span id="welcomeNick" class="visitor-nick"></span>! Jump into the interfaces below:</p>
        <!-- Fixed: Dynamically resolving hostname to prevent localhost routing failures on VMs -->
        <button class="btn" onclick="openPortal(8080)">Open Log Tunnel UI</button>
        <button class="btn" onclick="openPortal(8082)">Open Mock E-Commerce API</button>
    </div>

    <div class="card">
        <h2>2. Live Demo Status</h2>
        <p><strong>Active Demo Visitors (<span id="visitorCount">0</span>):</strong> <span id="visitorList" style="color: #4fd8ff;"></span></p>
        <p style="color: #86a0b8; font-size: 0.9em;">Active API Key locked for demo: <code>{{ current_key }}</code></p>
    </div>

    <div class="card">
        <h2>3. Realistic Scenario Injection</h2>
        <p>Generate rich logs by triggering application logic. Contribute to the global chaos score!</p>
        <button class="btn btn-green" onclick="triggerRoute('/')">Normal Visit (Info)</button>
        <button class="btn btn-warn" onclick="triggerRoute('/checkout')">Low Inventory (Warning)</button>
        <button class="btn btn-red" onclick="triggerRoute('/pay')">Payment Timeout (Error)</button>
        <button class="btn btn-red" onclick="triggerRoute('/crash')">Database Crash (Fatal)</button>
        
        <hr style="border: 1px solid rgba(120,190,255,0.14); margin: 20px 0;">
        <p>Tired of clicking? Let the bots do it:</p>
        <button id="autoChaosBtn" class="btn btn-warn" onclick="toggleAutoChaos()">Start Auto Chaos</button>
        
        <div class="status" id="simStatus"></div>
    </div>

    <script>
        // Resolve host dynamically to fix VM connection failures
        function openPortal(port) {
            window.open(`http://${window.location.hostname}:${port}`, '_blank');
        }

        // Auto-assign a fun visitor nickname
        let nickname = localStorage.getItem("log_tunnel_nick");
        if (!nickname) {
            nickname = "Agent-" + Math.floor(Math.random() * 9000 + 1000);
            localStorage.setItem("log_tunnel_nick", nickname);
        }
        document.getElementById('welcomeNick').innerText = nickname;

        // Sync demo state continuously
        async function pollStatus() {
            // Heartbeat
            await fetch('/ping', {
                method: 'POST', 
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({nickname: nickname})
            });
            
            // Fetch state
            const res = await fetch('/status');
            const data = await res.json();
            
            document.getElementById('chaosScore').innerText = data.chaos_score;
            document.getElementById('visitorCount').innerText = data.visitors.length;
            document.getElementById('visitorList').innerText = data.visitors.join(', ');
            
            const autoBtn = document.getElementById('autoChaosBtn');
            if (data.auto_chaos) {
                autoBtn.innerText = "Stop Auto Chaos (Running)";
                autoBtn.className = "btn btn-red";
            } else {
                autoBtn.innerText = "Start Auto Chaos";
                autoBtn.className = "btn btn-warn";
            }
        }
        
        setInterval(pollStatus, 2000);
        pollStatus();

        async function toggleAutoChaos() {
            await fetch('/toggle-chaos', { method: 'POST' });
            pollStatus();
        }

        async function triggerRoute(route) {
            document.getElementById('simStatus').innerText = "Triggering " + route + " scenario... Check Dashboard!";
            await fetch('/simulate-route', { 
                method: 'POST', 
                headers: {'Content-Type': 'application/json'}, 
                body: JSON.stringify({ route: route, nickname: nickname }) 
            });
            pollStatus();
            setTimeout(() => { document.getElementById('simStatus').innerText = ""; }, 3000);
        }
    </script>
</body>
</html>
"""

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
    return render_template_string(HTML_TEMPLATE, current_key=CONFIG["api_key"])

@app.route("/status")
def status():
    return jsonify({
        "chaos_score": STATE["chaos_score"],
        "auto_chaos": STATE["auto_chaos"],
        "visitors": list(STATE["visitors"].keys())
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