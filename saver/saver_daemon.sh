#!/data/data/com.termux/files/usr/bin/bash
export PREFIX="/data/data/com.termux/files/usr"
export PATH="$PREFIX/bin:$HOME/.local/bin:$PATH"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

while true; do
    # Compute seconds until next 02:00 AM local time
    SLEEP_SECS=$(python3 - << 'PY'
import datetime
now = datetime.datetime.now()
target = now.replace(hour=2, minute=0, second=0, microsecond=0)
if target <= now:
    target += datetime.timedelta(days=1)
print(int((target - now).total_seconds()))
PY
)
    sleep "$SLEEP_SECS"
    "$SCRIPT_DIR/run_saver.sh" || true
    sleep 120
done
