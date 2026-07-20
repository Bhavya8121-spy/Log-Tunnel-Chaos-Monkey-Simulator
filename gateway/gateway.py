# gateway/gateway.py
import time
import requests
import threading
from flask import Flask, render_template_string, request, jsonify

app = Flask(__name__)

CONFIG = {
    "api_key": "YOUR_INITIAL_API_KEY_HERE"
}

HTML_TEMPLATE = """
<!DOCTYPE html>
<html>
<head>
    <title>Log Tunnel Hub & Simulator</title>
    <style>
        body { font-family: -apple-system, sans-serif; background: #05070d; color: #e8f2fb; padding: 40px; }
        .card { background: rgba(13,20,34,0.62); border: 1px solid rgba(120,190,255,0.14); padding: 24px; border-radius: 10px; margin-bottom: 20px; max-width: 650px; }
        h1, h2 { color: #4fd8ff; font-weight: 500; }
        .btn { background: rgba(79,216,255,0.16); border: 1px solid #4fd8ff; color: #eafcff; padding: 10px 16px; border-radius: 6px; cursor: pointer; text-decoration: none; display: inline-block; font-weight: 600; margin-right: 10px; margin-bottom: 10px; }
        .btn:hover { background: rgba(79,216,255,0.3); }
        .btn-green { border-color: #46e8a8; color: #46e8a8; background: rgba(70,232,168,0.1); }
        .btn-green:hover { background: rgba(70,232,168,0.25); }
        .btn-warn { border-color: #ffb648; color: #ffb648; background: rgba(255,182,72,0.1); }
        .btn-warn:hover { background: rgba(255,182,72,0.25); }
        .btn-red { border-color: #ff5d72; color: #ff5d72; background: rgba(255,93,114,0.1); }
        .btn-red:hover { background: rgba(255,93,114,0.25); }
        input[type="text"] { width: 70%; padding: 8px; border-radius: 6px; border: 1px solid rgba(120,190,255,0.3); background: #060a12; color: #fff; }
        .status { margin-top: 10px; font-family: monospace; color: #ffb648; }
    </style>
</head>
<body>
    <h1>◈ Log Tunnel Hub Control Center</h1>
    
    <div class="card">
        <h2>1. System Portals</h2>
        <a href="http://localhost:8080" target="_blank" class="btn">Open Log Tunnel UI</a>
        <a href="http://localhost:8082" target="_blank" class="btn">Open Mock E-Commerce API</a>
    </div>

    <div class="card">
        <h2>2. Dynamic Token Configuration</h2>
        <input type="text" id="apiKeyInput" value="{{ current_key }}">
        <button class="btn" onclick="updateKey()">Save Key</button>
        <div class="status" id="keyStatus"></div>
    </div>

    <div class="card">
        <h2>3. Realistic Scenario Injection</h2>
        <p>Trigger specific application logic to generate rich logs:</p>
        <button class="btn btn-green" onclick="triggerRoute('/')">Normal Visit (Info)</button>
        <button class="btn btn-warn" onclick="triggerRoute('/checkout')">Low Inventory (Warning)</button>
        <button class="btn btn-red" onclick="triggerRoute('/pay')">Payment Timeout (Error)</button>
        <button class="btn btn-red" onclick="triggerRoute('/crash')">Database Crash (Fatal)</button>
        <div class="status" id="simStatus"></div>
    </div>

    <script>
        async function updateKey() {
            const val = document.getElementById('apiKeyInput').value;
            await fetch('/set-key', { method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({ api_key: val }) });
            document.getElementById('keyStatus').innerText = "✓ Key updated successfully.";
        }

        async function triggerRoute(route) {
            document.getElementById('simStatus').innerText = "Triggering " + route + " scenario... Check Dashboard!";
            await fetch('/simulate-route', { method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({ route: route }) });
            setTimeout(() => { document.getElementById('simStatus').innerText = ""; }, 3000);
        }
    </script>
</body>
</html>
"""

@app.route("/")
def index():
    return render_template_string(HTML_TEMPLATE, current_key=CONFIG["api_key"])

@app.route("/get-key")
def get_key():
    return jsonify({"api_key": CONFIG["api_key"]})

@app.route("/set-key", methods=["POST"])
def set_key():
    CONFIG["api_key"] = request.json.get("api_key", "")
    return jsonify({"status": "updated"})

@app.route("/simulate-route", methods=["POST"])
def simulate_route():
    route = request.json.get("route", "/")
    def hit():
        try:
            requests.get(f"http://host.docker.internal:8082{route}", timeout=2)
        except Exception:
            pass
    threading.Thread(target=hit).start()
    return jsonify({"status": "triggered"})

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8085)