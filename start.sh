#!/bin/bash
# start.sh
set -e

echo "◈ Starting Log Tunnel Infrastructure..."
docker compose up -d

echo "◈ Starting Chaos Monkey Demo Environment..."
docker compose -p demo -f docker-compose.demo.yml up -d --build

echo "✓ All systems go!"
echo "Dashboard: http://localhost:8080"
echo "Chaos Monkey Gateway: http://localhost:8085"