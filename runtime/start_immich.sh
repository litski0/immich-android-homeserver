#!/data/data/com.termux/files/usr/bin/bash
set -euo pipefail

export PREFIX="/data/data/com.termux/files/usr"
export PATH="$PREFIX/bin:$HOME/.local/bin:$PATH"
export LD_LIBRARY_PATH="$PREFIX/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
IMMICH_PATH="$HOME/immich"
APP="$IMMICH_PATH/app"
LOG_DIR="$IMMICH_PATH/logs"
PID_DIR="$IMMICH_PATH/pids"

SAVER_DAEMON=""
for candidate in "$SCRIPT_DIR/../saver/saver_daemon.sh" "$HOME/scripts_immich/saver_daemon.sh"; do
    if [ -x "$candidate" ]; then
        SAVER_DAEMON="$candidate"
        break
    fi
done

mkdir -p "$LOG_DIR" "$PID_DIR" "$IMMICH_PATH/cache" "$IMMICH_PATH/upload"
command -v termux-wake-lock >/dev/null 2>&1 && termux-wake-lock || true

echo "[1/5] Checking/starting PostgreSQL 17 (proot + pg_shm.so)..."
if proot-distro login debian --user postgres -- /usr/lib/postgresql/17/bin/pg_isready -h 127.0.0.1 -p 5432 >/dev/null 2>&1; then
    echo "    PostgreSQL already running"
else
    proot-distro login debian --user postgres -- bash -c \
        "rm -f /var/lib/postgresql/17/main/postmaster.pid" >/dev/null 2>&1 || true
    nohup proot-distro login debian --user postgres -- env LD_PRELOAD=/usr/local/lib/pg_shm.so \
        /usr/lib/postgresql/17/bin/postgres -D /var/lib/postgresql/17/main \
        >> "$LOG_DIR/postgres.log" 2>&1 &
    echo $! > "$PID_DIR/postgres.pid"
    for _ in $(seq 1 20); do
        if proot-distro login debian --user postgres -- /usr/lib/postgresql/17/bin/pg_isready -h 127.0.0.1 -p 5432 >/dev/null 2>&1; then
            break
        fi
        sleep 1
    done
    if ! proot-distro login debian --user postgres -- /usr/lib/postgresql/17/bin/pg_isready -h 127.0.0.1 -p 5432 >/dev/null 2>&1; then
        echo "ERROR: PostgreSQL failed to start. Check $LOG_DIR/postgres.log"
        exit 1
    fi
    echo "    PostgreSQL ready"
fi

echo "[2/5] Checking/starting Redis..."
if redis-cli ping >/dev/null 2>&1; then
    echo "    Redis already running"
else
    redis-server --daemonize yes \
        --dir "$IMMICH_PATH/cache" \
        --logfile "$LOG_DIR/redis.log" \
        --pidfile "$PID_DIR/redis.pid"
    sleep 1
    redis-cli ping >/dev/null
    echo "    Redis ready"
fi

echo "[3/5] Checking/starting Immich Machine Learning..."
if curl -fsS http://127.0.0.1:3003/ping >/dev/null 2>&1; then
    echo "    Machine Learning already running"
else
    nohup "$APP/machine-learning/start.sh" >> "$LOG_DIR/machine-learning.log" 2>&1 &
    echo $! > "$PID_DIR/machine-learning.pid"
    for _ in $(seq 1 30); do
        if curl -fsS http://127.0.0.1:3003/ping >/dev/null 2>&1; then
            break
        fi
        sleep 1
    done
    if ! curl -fsS http://127.0.0.1:3003/ping >/dev/null 2>&1; then
        echo "ERROR: Machine Learning did not answer /ping. Tail of log:"
        tail -n 30 "$LOG_DIR/machine-learning.log" || true
        exit 1
    fi
    echo "    Machine Learning ready (http://127.0.0.1:3003/ping)"
fi

echo "[4/5] Checking/starting Immich Server..."
if curl -fsS http://127.0.0.1:2283/api/server/ping >/dev/null 2>&1; then
    echo "    Immich Server already running"
else
    nohup "$APP/start.sh" >> "$LOG_DIR/immich-server.log" 2>&1 &
    echo $! > "$PID_DIR/immich-server.pid"
    for _ in $(seq 1 60); do
        if curl -fsS http://127.0.0.1:2283/api/server/ping >/dev/null 2>&1; then
            break
        fi
        sleep 2
    done
    if ! curl -fsS http://127.0.0.1:2283/api/server/ping >/dev/null 2>&1; then
        echo "ERROR: Immich Server did not answer /api/server/ping. Tail of log:"
        tail -n 40 "$LOG_DIR/immich-server.log" || true
        exit 1
    fi
    echo "    Immich Server ready (http://127.0.0.1:2283/api/server/ping)"
fi

echo ""
echo "[5/5] Checking/starting Nightly Storage Saver (02:00 AM)..."
if [ -n "$SAVER_DAEMON" ] && [ -f "$IMMICH_PATH/compressor.env" ]; then
    if [ -f "$PID_DIR/saver.pid" ] && kill -0 "$(cat "$PID_DIR/saver.pid")" 2>/dev/null; then
        echo "    Nightly Saver already running"
    else
        nohup "$SAVER_DAEMON" >> "$LOG_DIR/saver-daemon.log" 2>&1 &
        echo $! > "$PID_DIR/saver.pid"
        echo "    Nightly Saver scheduled for 02:00 AM (PID $(cat "$PID_DIR/saver.pid"))"
    fi
else
    echo "    Skipping Nightly Saver (copy config/compressor.env.example to ~/immich/compressor.env to enable)"
fi

echo "============================================"
echo "Immich is RUNNING!"
WIFI_IP=$(ip -4 addr show wlan0 2>/dev/null | awk '/inet /{print $2}' | cut -d/ -f1 | head -n1 || true)
TS_IP=$(ip -4 addr show 2>/dev/null | awk '/inet 100\./{print $2}' | cut -d/ -f1 | head -n1 || true)
echo "  Local:     http://127.0.0.1:2283"
[ -n "$WIFI_IP" ] && echo "  Wi-Fi LAN: http://${WIFI_IP}:2283" || true
[ -n "$TS_IP" ] && echo "  Tailscale: http://${TS_IP}:2283" || true
echo "  Logs:      $LOG_DIR/"
echo "  Stop:      $SCRIPT_DIR/stop_immich.sh"
echo "============================================"
