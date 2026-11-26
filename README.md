# Log Tunnel

A real-time log pipeline, plus a "Chaos Monkey" panel for breaking things on purpose and watching the system react.

**Live demo: https://bhavya8121-spy.github.io/Log-Tunnel-Chaos-Monkey-Simulator/main.html**

The live demo runs entirely in your browser: press a Chaos Monkey button and watch the log fly through the 3D tunnel. The logs are simulated because GitHub Pages can't host the Flask API, Postgres, Redis or the worker. To run the real pipeline, see [Running it](#running-it).

![demo](docs/demo.gif)
<!-- swap this for an actual screen recording of the chaos panel — this is the first thing people will look at -->

## What this actually is

I built this to understand how a production logging pipeline works end to end — not "the app prints an error somewhere," but the full path: an app throws, a Python shipper picks it up, it lands in Postgres, and a websocket streams the current queue depth out to a browser.

Instead of sitting around waiting for a real bug to show up to test any of this, I added a small control panel — the **Chaos Monkey Gateway** — that lets me fire fake failures (a dropped DB connection, a payment timeout, a slow query) at a mock e-commerce API on demand, and watch the dashboard respond in real time.

## Stack

| Piece | Role |
|---|---|
| Python | log shipper — reads errors, pushes them into the pipeline |
| PostgreSQL | stores/queues the log events |
| WebSockets | streams live queue depth to the browser |
| Three.js / WebGL | renders the 3D dashboard |
| Docker Compose | runs everything in containers — one compose file for core infra, one for the chaos demo |

## Running it

You need two things:

**Docker Desktop** — runs the database, the mock API, and the log shipper as containers.
- Mac/Windows: [download here](https://www.docker.com/products/docker-desktop/)
- Linux: install Docker Engine + Compose through your package manager
- Make sure it's actually running before the next step — this is the #1 thing that trips people up

**Python 3** — serves the dashboard locally so the browser doesn't choke on CORS.
- [python.org/downloads](https://www.python.org/downloads/)
- Mac usually ships with it already: check with `python3 --version`

### 1. Start the containers

```bash
chmod +x start.sh
./start.sh
```

Windows:
```
start.bat
```

### 2. Serve the dashboard

In a second terminal, from the project root:

```bash
python3 -m http.server 3000
```

Open **http://localhost:3000/main.html**

### 3. Break something

Open the Chaos Monkey panel and start triggering faults. Watch the queue depth spike in the 3D view as errors come in.

### 4. Shut it down

```bash
docker compose down -v
docker compose -p demo -f docker-compose.demo.yml down -v
```

The `-v` flag also wipes the mock DB volumes, so the next run starts clean.

## Rough edges (being honest)

- No auth on the Chaos Monkey panel — this is a local dev toy, don't expose it to the internet
- Queue depth updates are polled, not truly push-based, so under heavy fault load the graph can lag a second or two behind reality
- Only tested on Mac/Linux so far — the Windows path (`start.bat`) works but hasn't gotten the same mileage

