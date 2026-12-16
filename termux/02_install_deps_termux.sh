#!/data/data/com.termux/files/usr/bin/bash
# =============================================================================
# 02_install_deps_termux.sh — Native Termux dependencies for Immich + ML + Saver
#
# Fixes over upstream:
#   - Uses nodejs-lts (v24) instead of cutting-edge nodejs (v26) for ABI stability.
#   - Uses libopenblas (Termux package name) instead of non-existent openblas.
#   - Enables x11-repo + tur-repo to install Termux's native Android Bionic
#     builds of onnxruntime, numpy, opencv, pillow, scipy, scikit-image, tokenizers.
#   - Installs libgeos (for shapely), perl + libwebp (for exiftool/cwebp),
#     openssh + termux-api + which.
#   - Fixes shebangs on pnpm/npm/npx/node-gyp immediately.
# =============================================================================

set -euo pipefail

echo "==> [1/7] Updating Termux and enabling x11-repo + tur-repo..."
pkg update -y
pkg install -y x11-repo tur-repo
pkg update -y

echo "==> [2/7] Installing base utilities and native build toolchain..."
pkg install -y \
    git curl wget unzip jq uuid-utils which \
    build-essential pkg-config autoconf libtool clang make binutils \
    openssh perl tmux

echo "==> [3/7] Installing Node.js LTS, pnpm, and node-gyp..."
pkg install -y nodejs-lts
npm install -g pnpm --force --allow-scripts=pnpm
npm install -g node-gyp --force

for bin in pnpm npm npx node-gyp; do
    p="$(command -v "$bin" 2>/dev/null || true)"
    [ -n "$p" ] && termux-fix-shebang "$p" 2>/dev/null || true
done
echo "    node: $(node --version), pnpm: $(pnpm --version)"

echo "==> [4/7] Installing native image, video, and database dependencies..."
pkg install -y \
    libvips libraw libheif libjpeg-turbo libwebp libpng libtiff \
    librsvg giflib libexif cgif \
    redis ffmpeg

echo "==> [5/7] Installing native Android Python ML packages (Bionic aarch64)..."
pkg install -y \
    python uv \
    fftw libopenblas libgeos dbus \
    python-onnxruntime python-numpy opencv-python python-pillow \
    python-scipy python-scikit-image python-tokenizers python-hf-xet python-rpds-py

echo "==> [6/7] Configuring PATH and ANDROID_API_LEVEL=31 in ~/.bashrc..."
mkdir -p "$HOME/.local/bin"
if ! grep -q '\.local/bin' "$HOME/.bashrc" 2>/dev/null; then
    echo 'export PATH="$HOME/.local/bin:$PREFIX/bin:$PATH"' >> "$HOME/.bashrc"
fi
if ! grep -q 'ANDROID_API_LEVEL' "$HOME/.bashrc" 2>/dev/null; then
    echo 'export ANDROID_API_LEVEL=31' >> "$HOME/.bashrc"
fi

echo "==> [7/7] Verifying versions..."
node --version
pnpm --version
python3 --version
ffmpeg -version 2>&1 | head -1
redis-server --version
echo "libvips: $(pkg-config --modversion vips)"
python3 -c "import onnxruntime, numpy, cv2, PIL.Image, scipy; print('Native ML imports OK:', onnxruntime.__version__, numpy.__version__, cv2.__version__)"
echo "============================================"
echo "Termux dependencies installed."
echo "============================================"
