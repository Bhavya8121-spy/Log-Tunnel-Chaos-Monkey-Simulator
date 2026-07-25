
import os
import time
import requests
from typing import List, Dict, Optional, Iterator

API_URL: str = os.environ.get("LOG_TUNNEL_API_URL", "http://localhost:5001/logs/batch")
LOG_FILE_PATH: str = "/var/log/demo/app.log"

def classify_level(line: str) -> str:
    """Heuristic logic to classify log levels from raw text strings."""
    lower_line = line.lower()
    if any(keyword in lower_line for keyword in ["error", " 500 ", " 502 "]):
        return "error"
    if any(keyword in lower_line for keyword in ["warn", " 404 ", " 401 "]):
        return "warning"
    return "info"

def fetch_api_key(session: requests.Session) -> Optional[str]:
    """Dynamically fetch the absolute latest key from the gateway portal."""
    try:
        response = session.get("http://host.docker.internal:8085/get-key", timeout=2)
        response.raise_for_status()
        return response.json().get("api_key")
    except requests.RequestException as e:
        print(f"Could not retrieve dynamic key framework context: {e}")
        return None

# Update just this function inside ship_logs.py
def ship_batch(batch):
    if not batch:
        return
    
    # Read directly from the environment instead of relying on the removed gateway endpoint
    api_key = os.environ.get("LOG_TUNNEL_API_KEY")
    if not api_key:
        print("Could not retrieve API key from environment.")
        return

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json"
    }
    try:
        # Uses LOG_TUNNEL_API_URL which defaults to http://localhost:5001/logs/batch if unset
        response = requests.post(API_URL, json=batch, headers=headers, timeout=5)
        if response.status_code == 201:
            print(f"Shipped {len(batch)} logs.")
        else:
            print(f"Rejected: status {response.status_code} (Check your API Key settings!)")
    except Exception as e:
        print(f"Network error mapping shipping metrics: {e}")

def tail_log_file(filepath: str) -> Iterator[str]:
    """Generator that continuously yields new lines from a file."""
    with open(filepath, "r") as f:
        f.seek(0, os.SEEK_END)
        while True:
            line = f.readline()
            if not line:
                time.sleep(0.1)
                continue
            
            clean_line = line.strip()
            if clean_line:
                yield clean_line

def main() -> None:
    print(f"Starting Company Log Shipper. Monitoring: {LOG_FILE_PATH}")
    
    while not os.path.exists(LOG_FILE_PATH):
        print("Waiting for website access log file to be generated...")
        time.sleep(2)

    buffer: List[Dict[str, str]] = []
    last_flush_time = time.time()
    
    # Use a session to persist connections across flush cycles
    with requests.Session() as session:
        with open(LOG_FILE_PATH, "r") as f:
            # Move the pointer to the end of the file so we only stream new live traffic entries
            f.seek(0, os.SEEK_END)
            
            while True:
                line = f.readline()
                if line:
                    clean_line = line.strip()
                    if clean_line:
                        log_object = {
                            "service": "mock-ecommerce-api", 
                            "level": classify_level(clean_line),
                            "message": clean_line
                        }
                        buffer.append(log_object)
                else:
                    # No new line found, pause briefly to save processor utilization
                    time.sleep(0.1)

                # Flush strategy: Send if batch reaches size limits or if 2 seconds pass.
                # This is now outside the file-read condition, so it runs continuously!
                current_time = time.time()
                if len(buffer) >= 10 or (current_time - last_flush_time >= 2.0 and buffer):
                    ship_batch(buffer, session)
                    buffer = []
                    last_flush_time = current_time

if __name__ == "__main__":
    main()