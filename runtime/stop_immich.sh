#!/data/data/com.termux/files/usr/bin/bash
export PREFIX="/data/data/com.termux/files/usr"
export PATH="$PREFIX/bin:$HOME/.local/bin:$PATH"
IMMICH_PATH="$HOME/immich"
PID_DIR="$IMMICH_PATH/pids"

echo "[1/6] Stopping Immich Server..."
if [ -f "$PID_DIR/immich-server.pid" ]; then
    kill "$(cat "$PID_DIR/immich-server.pid")" 2>/dev/null || true
    rm -f "$PID_DIR/immich-server.pid"
fi
pkill -f "immich/app/dist/main.js|immich-api|immich-microservices" 2>/dev/null || true

echo "[2/6] Stopping Machine Learning..."
if [ -f "$PID_DIR/machine-learning.pid" ]; then
    kill "$(cat "$PID_DIR/machine-learning.pid")" 2>/dev/null || true
    rm -f "$PID_DIR/machine-learning.pid"
fi
pkill -f "immich_ml.main:app" 2>/dev/null || true

echo "[3/6] Stopping Redis..."
redis-cli shutdown 2>/dev/null || true
rm -f "$PID_DIR/redis.pid"

echo "[4/6] Stopping PostgreSQL..."
proot-distro login debian --user postgres -- \
    /usr/lib/postgresql/17/bin/pg_ctl -D /var/lib/postgresql/17/main stop 2>/dev/null || true
if [ -f "$PID_DIR/postgres.pid" ]; then
    kill "$(cat "$PID_DIR/postgres.pid")" 2>/dev/null || true
    rm -f "$PID_DIR/postgres.pid"
fi

echo "[5/6] Stopping Nightly Storage Saver..."
if [ -f "$PID_DIR/saver.pid" ]; then
    kill "$(cat "$PID_DIR/saver.pid")" 2>/dev/null || true
    rm -f "$PID_DIR/saver.pid"
fi
pkill -f "saver_daemon.sh" 2>/dev/null || true

echo "[6/6] Stopping Watchdog..."
if [ -f "$PID_DIR/watchdog.pid" ]; then
    kill "$(cat "$PID_DIR/watchdog.pid")" 2>/dev/null || true
    rm -f "$PID_DIR/watchdog.pid"
fi
pkill -f "watchdog.sh" 2>/dev/null || true

echo "All Immich services stopped."
