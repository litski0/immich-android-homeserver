#!/data/data/com.termux/files/usr/bin/bash
export PREFIX="/data/data/com.termux/files/usr"
export PATH="$PREFIX/bin:$HOME/.local/bin:$PATH"
export LD_LIBRARY_PATH="$PREFIX/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
START_SCRIPT=""
for candidate in "$SCRIPT_DIR/start_immich.sh" "$HOME/scripts_immich/start_immich.sh"; do
    if [ -x "$candidate" ]; then
        START_SCRIPT="$candidate"
        break
    fi
done

LOG_FILE="$HOME/immich/logs/watchdog.log"
mkdir -p "$HOME/immich/logs" "$HOME/immich/pids"

load_env() {
    if [ -f "$HOME/immich/compressor.env" ]; then
        set -a
        . "$HOME/immich/compressor.env"
        set +a
    fi
}

notify() {
    local title="$1"
    local msg="$2"
    load_env
    if [ -n "${NTFY_TOPIC:-}" ]; then
        curl -fsS --max-time 15 -H "Title: $title" -d "$msg" \
            "${NTFY_URL:-https://ntfy.sh}/${NTFY_TOPIC}" >/dev/null 2>&1 || true
    fi
}

while true; do
    sleep 300
    load_env

    # Ensure sshd stays alive
    if ! pgrep -x sshd >/dev/null 2>&1; then
        echo "$(date '+%Y-%m-%d %H:%M:%S') sshd down, restarting..." >> "$LOG_FILE"
        sshd || true
    fi

    # Optional SD card check (if SDCARD_IMMICH_DIR is configured in compressor.env)
    if [ -n "${SDCARD_IMMICH_DIR:-}" ] && [ ! -d "$SDCARD_IMMICH_DIR" ]; then
        echo "$(date '+%Y-%m-%d %H:%M:%S') WARNING: SD card $SDCARD_IMMICH_DIR missing!" >> "$LOG_FILE"
        notify "Immich Alert" "SD card directory $SDCARD_IMMICH_DIR is not mounted!"
        continue
    fi

    # Check Immich API + Postgres health
    API_OK=0
    PG_OK=0
    curl -fsS --max-time 5 http://127.0.0.1:2283/api/server/ping >/dev/null 2>&1 && API_OK=1 || true
    proot-distro login debian --user postgres -- /usr/lib/postgresql/17/bin/pg_isready -h 127.0.0.1 -p 5432 >/dev/null 2>&1 && PG_OK=1 || true

    if [ "$API_OK" -ne 1 ] || [ "$PG_OK" -ne 1 ]; then
        echo "$(date '+%Y-%m-%d %H:%M:%S') Immich unhealthy (API=$API_OK PG=$PG_OK), restarting..." >> "$LOG_FILE"
        if [ -n "$START_SCRIPT" ] && "$START_SCRIPT" >> "$LOG_FILE" 2>&1; then
            notify "Immich Watchdog" "Immich or Postgres went down (API=$API_OK PG=$PG_OK) and was automatically restarted."
        else
            notify "Immich Watchdog ERROR" "Immich failed to restart! Check ~/immich/logs/ via SSH."
        fi
    fi
done
