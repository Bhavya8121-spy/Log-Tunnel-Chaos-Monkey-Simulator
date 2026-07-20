# Save this as: ship_logs.py
import os
import time
import requests
import re

API_KEY = os.environ.get("LOG_TUNNEL_API_KEY")
API_URL = os.environ.get("LOG_TUNNEL_API_URL", "http://localhost:5001/logs/batch")
LOG_FILE_PATH = "/var/log/demo/app.log"

def classify_level(line):
    """Heuristic logic to classify log levels from raw text strings."""
    lower_line = line.lower()
    if "error" in lower_line or " 500 " in lower_line or " 502 " in lower_line:
        return "error"
    elif "warn" in lower_line or " 404 " in lower_line or " 401 " in lower_line:
        return "warning"
    return "info"

# Update just this function inside ship_logs.py
def ship_batch(batch):
    if not batch:
        return
    
    # Dynamically fetch the absolute latest key from the gateway portal
    try:
        key_res = requests.get("http://host.docker.internal:8085/get-key", timeout=2)
        api_key = key_res.json().get("api_key")
    except Exception as e:
        print(f"Could not retrieve dynamic key framework context: {e}")
        return

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json"
    }
    try:
        response = requests.post(API_URL, json=batch, headers=headers, timeout=5)
        if response.status_code == 201:
            print(f"Shipped {len(batch)} logs.")
        else:
            print(f"Rejected: status {response.status_code} (Check your API Key settings!)")
    except Exception as e:
        print(f"Network error mapping shipping metrics: {e}")

def main():
    print(f"Starting Company Log Shipper. Monitoring: {LOG_FILE_PATH}")
    
    # Wait for the website to initialize and create the target log file
    while not os.path.exists(LOG_FILE_PATH):
        print("Waiting for website access log file to be generated...")
        time.sleep(2)

    with open(LOG_FILE_PATH, "r") as f:
        # Move the pointer to the end of the file so we only stream new live traffic entries
        f.seek(0, os.SEEK_END)
        
        buffer = []
        last_flush_time = time.time()

        while True:
            line = f.readline()
            if line:
                clean_line = line.strip()
                if not clean_line:
                    continue
                
                # Reshape standard web text line to match Log Tunnel schema constraints
                log_object = {
                    "service": "mock-ecommerce-api", 
                    "level": classify_level(clean_line),
                    "message": clean_line
                }
                buffer.append(log_object)
            else:
                # No new line found, pause briefly to save processor utilization
                time.sleep(0.1)

            # Flush strategy: Send if batch reaches size limits or if 2 seconds pass
            current_time = time.time()
            if len(buffer) >= 10 or (current_time - last_flush_time >= 2.0 and buffer):
                ship_batch(buffer)
                buffer = []
                last_flush_time = current_time

if __name__ == "__main__":
    main()