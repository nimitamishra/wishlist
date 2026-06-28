#!/usr/bin/env bash
# Launch the wishlist app locally (serves the page + add/suggest/cheaper API).
set -e
cd "$(dirname "$0")"

PORT="${1:-8777}"
echo "Starting wishlist at http://localhost:$PORT ..."
pkill -f "http.server $PORT" 2>/dev/null || true
pkill -f "server.py $PORT" 2>/dev/null || true
pkill -f "server.py" 2>/dev/null || true
sleep 0.4
python3 server.py "$PORT" >/tmp/wishlist_server.log 2>&1 &
sleep 1
open "http://localhost:$PORT/"
echo "Server PID $!. Logs: /tmp/wishlist_server.log . Stop with: pkill -f server.py"
