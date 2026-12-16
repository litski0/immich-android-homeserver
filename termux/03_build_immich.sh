#!/data/data/com.termux/files/usr/bin/bash
# =============================================================================
# 03_build_immich.sh — Build & assemble Immich v2.5.6 natively on Android/Termux
# Adapted from https://github.com/Gennyi07/immich-native-android (arter97/immich-native)
#
# Key fixes applied:
#   1. ANDROID_API_LEVEL=31 (Android 12) + ZRAM-friendly Node heap limits.
#   2. pnpm-workspace.yaml allowBuilds patch (skips failing utimes build).
#   3. Raises Vite heap to 3584 MB for web/ frontend build so SvelteKit doesn't OOM.
#   4. Compiles sharp@0.34.5 natively against Termux libvips AFTER all pnpm steps
#      (without npm_config_platform=linux during final compile).
#   5. Uses hoisted standalone prod node_modules instead of cp -aL server/node_modules
#      (which broke workspace symlinks and dropped sub-dependencies).
#   6. Builds ML venv with --system-site-packages inheriting Termux's Bionic
#      onnxruntime/numpy/opencv/pillow/scipy, plus orjson.py & onnx shims.
# =============================================================================

set -xeuo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REV="${IMMICH_REV:-v2.5.6}"
IMMICH_PATH="$HOME/immich"
APP="$IMMICH_PATH/app"

for cmd in pnpm ffmpeg python3 node npm node-gyp perl; do
    if ! command -v "$cmd" >/dev/null 2>&1; then
        echo "ERROR: '$cmd' not found. Run termux/02_install_deps_termux.sh first." >&2
        exit 1
    fi
done

export NODE_OPTIONS="--max-old-space-size=2048"
export PATH="$PREFIX/bin:$HOME/.local/bin:$PATH"
export ANDROID_API_LEVEL=31
export TMPDIR="$PREFIX/tmp"
mkdir -p "$HOME/.local/bin" "$HOME/.gyp" "$TMPDIR"
echo "{ 'variables': { 'android_ndk_path': '' } }" > "$HOME/.gyp/include.gypi"

export PKG_CONFIG_PATH="$PREFIX/lib/pkgconfig"
export CPATH="$PREFIX/include/glib-2.0:$PREFIX/lib/glib-2.0/include:$PREFIX/include"
export LIBRARY_PATH="$PREFIX/lib"
export LD_LIBRARY_PATH="$PREFIX/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export npm_config_script_shell="$(which bash)"
export SHARP_FORCE_GLOBAL_LIBVIPS="1"
export SHARP_IGNORE_GLOBAL_LIBVIPS="0"
export COREPACK_ENABLE_AUTO_PIN=0
export PNPM_IGNORE_PACKAGEMANAGER=1
export OPENBLAS_NUM_THREADS=2
export BLIS_NUM_THREADS=2

for bin in pnpm npm npx node node-gyp; do
    bin_path="$(command -v "$bin" 2>/dev/null || true)"
    [ -n "$bin_path" ] && termux-fix-shebang "$bin_path" 2>/dev/null || true
done

rm -rf "$APP" "$IMMICH_PATH/i18n"
mkdir -p "$APP" "$IMMICH_PATH/upload" "$IMMICH_PATH/cache" "$IMMICH_PATH/logs" "$IMMICH_PATH/pids"

mkdir -p "$HOME/tmp"
TMP="$HOME/tmp/immich-build-$(uuidgen 2>/dev/null || date +%s)"
git clone https://github.com/immich-app/immich "$TMP" --depth=1 -b "$REV"
cd "$TMP"
git reset --hard "$REV"
rm -rf .git

# Rewrite container hardcoded /usr/src and /build paths to Termux paths
grep -Rl /usr/src | xargs -n1 sed -i -e "s@/usr/src@${IMMICH_PATH}@g"
grep -RlE '"/build"|'"'"'/build'"'" | \
    xargs -n1 sed -i \
        -e "s@\"/build\"@\"${APP}\"@g" \
        -e "s@'/build'@'${APP}'@g"
find . -name "package.json" -not -path "*/node_modules/*" | xargs -n1 sed -i '/"packageManager"/d'

fix_bin_shebangs() {
    local dir="${1:-node_modules/.bin}"
    find "$dir" -maxdepth 1 -type f 2>/dev/null | while read -r f; do
        head -c 20 "$f" 2>/dev/null | grep -q '^#!' && termux-fix-shebang "$f" 2>/dev/null || true
    done
}

# Allow native addon builds while disabling utimes (fails on Android)
python3 - << 'PY'
from pathlib import Path
w = Path("pnpm-workspace.yaml")
lines = w.read_text().splitlines() if w.exists() else ["packages:"]
out = []
skip = False
for l in lines:
    if l.startswith(("allowBuilds:", "onlyBuiltDependencies:")):
        skip = True
        continue
    if skip and (l.startswith(" ") or l.startswith("\t") or l.strip() == ""):
        continue
    skip = False
    out.append(l)
out += [
    "",
    "allowBuilds:",
    '  "@nestjs/core": true',
    '  "@parcel/watcher": true',
    '  "@swc/core": true',
    '  "bcrypt": true',
    '  "canvas": true',
    '  "cpu-features": true',
    '  "esbuild": true',
    '  "msgpackr-extract": true',
    '  "protobufjs": true',
    '  "sharp": true',
    '  "ssh2": true',
    '  "utimes": false',
]
w.write_text("\n".join(out) + "\n")
PY

echo "==> [1/6] Building server..."
cd "$TMP/server"
npm_config_platform=linux npm_config_arch=arm64 npm_config_libc=glibc pnpm install --no-frozen-lockfile --force
fix_bin_shebangs "node_modules/.bin"
[ -d "../node_modules/.bin" ] && fix_bin_shebangs "../node_modules/.bin" || true
pnpm run build

echo "==> [2/6] Building open-api TypeScript SDK..."
cd "$TMP/open-api/typescript-sdk"
npm_config_platform=linux npm_config_arch=arm64 npm_config_libc=glibc pnpm install --frozen-lockfile --force
pnpm run build

echo "==> [3/6] Compiling sharp natively against Termux libvips & building web UI..."
# Build sharp natively for android-arm64 against Termux libvips before Vite runs
SHARP_PKG_DIR="$(find "$TMP/node_modules/.pnpm" -maxdepth 4 -type d -path "*/node_modules/sharp" | head -n1)"
if [ -n "$SHARP_PKG_DIR" ]; then
    (
        cd "$SHARP_PKG_DIR"
        env -u npm_config_platform -u npm_config_libc SHARP_FORCE_GLOBAL_LIBVIPS=1 node install/build.js
    )
fi

cd "$TMP/web"
npm_config_platform=linux npm_config_arch=arm64 npm_config_libc=glibc pnpm install --frozen-lockfile --force
fix_bin_shebangs "node_modules/.bin"
NODE_OPTIONS="--max-old-space-size=3584" pnpm run build

echo "==> [4/6] Building plugins (tsc)..."
cd "$TMP/plugins"
npm_config_platform=linux npm_config_arch=arm64 npm_config_libc=glibc pnpm install --frozen-lockfile --force
pnpm run build:tsc || echo "WARN: plugins build:tsc failed, continuing"

# Recompile sharp + bcrypt after all pnpm --force installs and back them up
mkdir -p "$IMMICH_PATH/native_backups"
SHARP_PKG_DIR="$(find "$TMP/node_modules/.pnpm" -maxdepth 4 -type d -path "*/node_modules/sharp" | head -n1)"
if [ -n "$SHARP_PKG_DIR" ]; then
    (
        cd "$SHARP_PKG_DIR"
        env -u npm_config_platform -u npm_config_libc SHARP_FORCE_GLOBAL_LIBVIPS=1 node install/build.js
    )
    find "$SHARP_PKG_DIR" -name "sharp-android-arm64.node" -exec cp -a {} "$IMMICH_PATH/native_backups/" \;
fi
BCRYPT_NODE="$(find "$TMP/node_modules/.pnpm" -name "bcrypt_lib.node" | head -n1 || true)"
if [ -n "$BCRYPT_NODE" ]; then
    cp -a "$BCRYPT_NODE" "$IMMICH_PATH/native_backups/"
fi

echo "==> [5/6] Assembling standalone ~/immich/app with hoisted prod node_modules..."
cd "$TMP"
cp -a server/dist server/bin server/resources server/package.json "$APP/"
cp -a web/build "$APP/www"
mkdir -p "$APP/corePlugin"
[ -d "plugins/dist" ] && cp -a plugins/dist "$APP/corePlugin/" || mkdir -p "$APP/corePlugin/dist"
[ -f "plugins/manifest.json" ] && cp -a plugins/manifest.json "$APP/corePlugin/" || true
cp -a LICENSE "$APP/"
cp -a i18n "$IMMICH_PATH/"

cd "$APP"
pnpm install --prod --no-frozen-lockfile --force --ignore-scripts --config.node-linker=hoisted

# Restore native android-arm64 .node bindings into hoisted node_modules
if [ -f "$IMMICH_PATH/native_backups/sharp-android-arm64.node" ]; then
    mkdir -p "$APP/node_modules/@img/sharp-android-arm64/lib" "$APP/node_modules/sharp/src/build/Release"
    cp -a "$IMMICH_PATH/native_backups/sharp-android-arm64.node" "$APP/node_modules/@img/sharp-android-arm64/lib/"
    cp -a "$IMMICH_PATH/native_backups/sharp-android-arm64.node" "$APP/node_modules/sharp/src/build/Release/"
fi
if [ -f "$IMMICH_PATH/native_backups/bcrypt_lib.node" ]; then
    BCRYPT_TARGET="$(find "$APP/node_modules/bcrypt" -name "bcrypt_lib.node" | head -n1 || true)"
    [ -n "$BCRYPT_TARGET" ] && cp -a "$IMMICH_PATH/native_backups/bcrypt_lib.node" "$BCRYPT_TARGET" || true
fi

# Sanity check native server modules
node -e 'require("sharp"); console.log("sharp OK:", require("sharp").versions)'
node -e 'require("./dist/app.module.js"); console.log("dist/app.module.js OK")'

echo "==> [6/6] Setting up Python Machine Learning venv (--system-site-packages)..."
mkdir -p "$APP/machine-learning"
python3 -m venv --system-site-packages "$APP/machine-learning/venv"
(
    . "$APP/machine-learning/venv/bin/activate"
    pip install --upgrade pip wheel setuptools

    # Install FastAPI/Pydantic/Uvicorn/RapidOCR while reusing Termux native numpy/cv2/onnxruntime/pillow/scipy
    pip install --extra-index-url https://termux-user-repository.github.io/pypi/ \
        fastapi gunicorn uvicorn pydantic pydantic-settings \
        huggingface-hub ftpretty rapidocr-onnxruntime

    # Compile lightweight native deps against Termux headers
    pip install --no-build-isolation pyclipper shapely
    pip install --no-deps insightface==0.7.3

    SITE_PKGS="$(python -c 'import site; print(site.getsitepackages()[0])')"
    cp -a "$SCRIPT_DIR/shims/orjson.py" "$SITE_PKGS/orjson.py"
    cp -a "$SCRIPT_DIR/shims/onnx" "$SITE_PKGS/onnx"
)
cp -a "$TMP/machine-learning/immich_ml" "$APP/machine-learning/"

# GeoNames reverse geocoding data
mkdir -p "$APP/geodata"
cd "$APP/geodata"
wget -q -O admin1CodesASCII.txt https://download.geonames.org/export/dump/admin1CodesASCII.txt &
wget -q -O admin2Codes.txt https://download.geonames.org/export/dump/admin2Codes.txt &
wget -q -O cities500.zip https://download.geonames.org/export/dump/cities500.zip &
wget -q -O ne_10m_admin_0_countries.geojson https://raw.githubusercontent.com/nvkelso/natural-earth-vector/v5.1.2/geojson/ne_10m_admin_0_countries.geojson &
wait
unzip -o cities500.zip
date --iso-8601=seconds | tr -d "\n" > geodata-date.txt
rm -f cities500.zip

ln -sfn "$IMMICH_PATH/upload" "$APP/upload"
ln -sfn "$IMMICH_PATH/upload" "$APP/library"
ln -sfn "$IMMICH_PATH/upload" "$APP/machine-learning/upload"

cat > "$APP/start.sh" << 'STARTEOF'
#!/data/data/com.termux/files/usr/bin/bash
export PREFIX="/data/data/com.termux/files/usr"
export PATH="$PREFIX/bin:$HOME/.local/bin:$PATH"
export LD_LIBRARY_PATH="$PREFIX/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export SHARP_FORCE_GLOBAL_LIBVIPS=1
export NODE_OPTIONS="${NODE_OPTIONS:---max-old-space-size=1280}"

set -a
. /data/data/com.termux/files/home/immich/env
set +a

cd /data/data/com.termux/files/home/immich/app
exec node /data/data/com.termux/files/home/immich/app/dist/main.js "$@"
STARTEOF
chmod 700 "$APP/start.sh"

cat > "$APP/machine-learning/start.sh" << 'MLEOF'
#!/data/data/com.termux/files/usr/bin/bash
export PREFIX="/data/data/com.termux/files/usr"
export PATH="$PREFIX/bin:$HOME/.local/bin:$PATH"
export LD_LIBRARY_PATH="$PREFIX/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"

set -a
. /data/data/com.termux/files/home/immich/env
set +a

cd /data/data/com.termux/files/home/immich/app/machine-learning
. venv/bin/activate

export MACHINE_LEARNING_HOST="${MACHINE_LEARNING_HOST:-127.0.0.1}"
export MACHINE_LEARNING_PORT="${MACHINE_LEARNING_PORT:-3003}"
export MACHINE_LEARNING_WORKERS="${MACHINE_LEARNING_WORKERS:-1}"
export MACHINE_LEARNING_HTTP_KEEPALIVE_TIMEOUT_S="${MACHINE_LEARNING_HTTP_KEEPALIVE_TIMEOUT_S:-2}"
export MACHINE_LEARNING_WORKER_TIMEOUT="${MACHINE_LEARNING_WORKER_TIMEOUT:-300}"
export MACHINE_LEARNING_MODEL_TTL="${MACHINE_LEARNING_MODEL_TTL:-30}"
export MACHINE_LEARNING_MAX_BATCH_SIZE__FACIAL_RECOGNITION="${MACHINE_LEARNING_MAX_BATCH_SIZE__FACIAL_RECOGNITION:-1}"
export MACHINE_LEARNING_CACHE_FOLDER="${MACHINE_LEARNING_CACHE_FOLDER:-/data/data/com.termux/files/home/immich/cache}"
export HF_HOME="${HF_HOME:-/data/data/com.termux/files/home/immich/cache/hf}"

exec python -m gunicorn immich_ml.main:app \
    -k immich_ml.config.CustomUvicornWorker \
    -c immich_ml/gunicorn_conf.py \
    -b "${MACHINE_LEARNING_HOST}:${MACHINE_LEARNING_PORT}" \
    -w "${MACHINE_LEARNING_WORKERS}" \
    -t "${MACHINE_LEARNING_WORKER_TIMEOUT}" \
    --log-config-json immich_ml/log_conf.json \
    --keep-alive "${MACHINE_LEARNING_HTTP_KEEPALIVE_TIMEOUT_S}" \
    --graceful-timeout 10
MLEOF
chmod 700 "$APP/machine-learning/start.sh"

rm -rf "$TMP" "$HOME/.local/share/pnpm" "$HOME/.cache/pnpm" "$HOME/.cache/pip"

echo ""
echo "============================================"
echo "Immich built in $IMMICH_PATH"
echo "Next: create ~/immich/env from config/env.example and run runtime/start_immich.sh"
echo "============================================"
