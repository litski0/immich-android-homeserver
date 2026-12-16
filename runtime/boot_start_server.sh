#!/data/data/com.termux/files/usr/bin/bash
# Copy or symlink to ~/.termux/boot/start_server.sh (chmod 700)
# Adjust REPO_DIR below if you cloned this repo somewhere other than ~/immich-android-homeserver

export PREFIX="/data/data/com.termux/files/usr"
export PATH="$PREFIX/bin:$HOME/.local/bin:$PATH"
export LD_LIBRARY_PATH="$PREFIX/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"

REPO_DIR="${REPO_DIR:-$HOME/immich-android-homeserver}"
LOG_FILE="$HOME/immich/logs/boot.log"
mkdir -p "$HOME/immich/logs" "$HOME/immich/pids"

{
    echo "============================================"
    echo "$(date '+%Y-%m-%d %H:%M:%S %Z') Termux:Boot starting..."

    command -v termux-wake-lock >/dev/null 2>&1 && termux-wake-lock || true

    # 1. Start SSH immediately for remote recovery
    pgrep -x sshd >/dev/null 2>&1 || sshd || true
    echo "sshd check complete (pgrep: $(pgrep -x sshd | tr '\n' ' '))"

    # Load optional SDCARD_IMMICH_DIR and NTFY_TOPIC
    if [ -f "$HOME/immich/compressor.env" ]; then
        set -a
        . "$HOME/immich/compressor.env"
        set +a
    fi

    # 2. If using an SD card, wait up to 60s for Android to mount it
    SD_OK=1
    if [ -n "${SDCARD_IMMICH_DIR:-}" ]; then
        SD_OK=0
        for i in $(seq 1 30); do
            if [ -d "$SDCARD_IMMICH_DIR" ]; then
                echo "SD card ready at $SDCARD_IMMICH_DIR (attempt $i)"
                SD_OK=1
                break
            fi
            sleep 2
        done
    fi

    # 3. Start Immich + Postgres + Redis + ML + Nightly Saver daemon
    START_SCRIPT=""
    for c in "$REPO_DIR/runtime/start_immich.sh" "$HOME/scripts_immich/start_immich.sh"; do
        [ -x "$c" ] && START_SCRIPT="$c" && break
    done

    if [ "$SD_OK" -eq 1 ] && [ -n "$START_SCRIPT" ]; then
        bash "$START_SCRIPT"
    else
        echo "ERROR: SD card missing or start_immich.sh not found; skipping Immich start"
    fi

    # 4. Start 5-minute watchdog daemon
    WATCHDOG_SCRIPT=""
    for c in "$REPO_DIR/runtime/watchdog.sh" "$HOME/scripts_immich/watchdog.sh"; do
        [ -x "$c" ] && WATCHDOG_SCRIPT="$c" && break
    done

    WPID=""
    [ -f "$HOME/immich/pids/watchdog.pid" ] && WPID=$(cat "$HOME/immich/pids/watchdog.pid" 2>/dev/null || true)
    if [ -n "$WPID" ] && kill -0 "$WPID" 2>/dev/null; then
        echo "watchdog already running (PID $WPID)"
    elif [ -n "$WATCHDOG_SCRIPT" ]; then
        nohup "$WATCHDOG_SCRIPT" >> "$HOME/immich/logs/watchdog.log" 2>&1 &
        echo $! > "$HOME/immich/pids/watchdog.pid"
        echo "watchdog started (PID $(cat "$HOME/immich/pids/watchdog.pid"))"
    fi

    # 5. Send boot notification via ntfy (retry while Wi-Fi/Tailscale connects)
    if [ -n "${NTFY_TOPIC:-}" ]; then
        WIFI_IP=$(ip -4 addr show wlan0 2>/dev/null | awk '/inet /{print $2}' | cut -d/ -f1 | head -n1 || true)
        TS_IP=$(ip -4 addr show 2>/dev/null | awk '/inet 100\./{print $2}' | cut -d/ -f1 | head -n1 || true)
        SD_LABEL="internal"
        [ -n "${SDCARD_IMMICH_DIR:-}" ] && SD_LABEL=$([ "$SD_OK" -eq 1 ] && echo "OK" || echo "MISSING")
        STATUS_LINE="Storage: ${SD_LABEL} | sshd: $(pgrep -x sshd >/dev/null && echo ON || echo OFF) | WiFi: ${WIFI_IP:-none} | Tailscale: ${TS_IP:-none}"
        for _ in $(seq 1 6); do
            if curl -fsS --max-time 10 -H "Title: Immich Server Booted" -d "$STATUS_LINE" \
                "${NTFY_URL:-https://ntfy.sh}/${NTFY_TOPIC}" >/dev/null 2>&1; then
                echo "Boot ntfy sent: $STATUS_LINE"
                break
            fi
            sleep 5
        done
    fi
} >> "$LOG_FILE" 2>&1
