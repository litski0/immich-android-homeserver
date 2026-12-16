#!/data/data/com.termux/files/usr/bin/bash
set -euo pipefail
export PREFIX="/data/data/com.termux/files/usr"
export PATH="$PREFIX/bin:$HOME/.local/bin:$PATH"
export LD_LIBRARY_PATH="$PREFIX/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

set -a
. "$HOME/immich/compressor.env"
set +a

mkdir -p "$HOME/immich/logs"
echo "=== $(date '+%Y-%m-%d %H:%M:%S %Z') Starting Storage Saver ===" >> "$HOME/immich/logs/saver.log"
python3 "$SCRIPT_DIR/immich_saver.py" "$@" 2>&1 | tee -a "$HOME/immich/logs/saver.log"
