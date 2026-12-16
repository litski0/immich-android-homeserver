# Immich Native on Android (4 GB RAM Home Server)

Run a full, self-hosted **[Immich](https://github.com/immich-app/immich) (`v2.5.6`)** photo & video server directly on a stock, non-rooted Android phone using **Termux** + **proot-distro Debian** — with **microSD storage offloading**, a **Google Photos–style Nightly Storage Saver**, **5-minute auto-recovery watchdog**, **auto-boot on restart**, **Tailscale remote access**, and **`ntfy` push notifications**.

**Tested on:** Samsung Galaxy M21 (4 GB RAM + 4 GB ZRAM, Android 12 / API 31, Linux kernel `4.14.113`, 64 GB internal storage + 64 GB microSD card) — designed for low-RAM (4 GB / 64 GB) Android devices.

---

## Credits & Attribution
- **Cloned Base Repo:** [`Gennyi07/immich-native-android`](https://github.com/Gennyi07/immich-native-android) — this project started by cloning Gennyi07's Termux + proot-Debian port and fixing everything needed to make it build and run reliably on older Android kernels (`4.14`) and 4 GB RAM devices.
- **Original Inspiration:** [`arter97/immich-native`](https://github.com/arter97/immich-native)
- **Upstream Application:** [`immich-app/immich`](https://github.com/immich-app/immich)
- **Built & Debugged With:** **Antigravity** (Google Deepmind's agentic AI assistant) — diagnosed the dead-screen recovery, wrote the `pg_shm.so` / `orjson` / `onnx` Android compatibility fixes, Storage Saver compressor + unit tests, `Termux:Boot` / watchdog automation, and documentation.

---

## Architecture

```
proot-distro Debian (trixie, non-root user: postgres)
└── PostgreSQL 17 + pgvector 0.8.0 + VectorChord 1.1.1 (with LD_PRELOAD=pg_shm.so)
        ↓ 127.0.0.1:5432
Termux (native Android Bionic aarch64)
├── Redis
├── Node.js 24 LTS  → Immich Server & Web UI     (port 2283)
├── Python + ONNX   → Immich Machine Learning     (port 3003)
├── Storage Saver   → Nightly 02:00 AM compressor + EXIF preservation
├── Watchdog        → 5-minute health check & auto-restart
└── OpenSSH + Tailscale + ntfy alerts + Termux:Boot
```

---

## What Was Fixed (Compared to the Upstream Repo)

If you tried the upstream scripts on an older or 4 GB RAM Android phone, you likely hit several blockers. Here is every fix included in this repo:

1. **PostgreSQL 17 & VectorChord on Android 4.14 Kernels (`postgres/01_setup_postgres_debian.sh` & `postgres/pg_shm.c`)**
   - **Dead repo URL:** `packages.tensorchord.ai` failed DNS resolution. Fixed by installing `postgresql-17-pgvector` from Debian `trixie` and downloading `postgresql-17-vchord_1.1.1-1_arm64.deb` directly from GitHub (`supervc-stack/VectorChord`).
   - **SysV shared memory crash / `initdb` hang:** Older Android kernels (e.g. Linux `4.14`) reject `shmget()` (`ENOSYS`/`SIGSYS`) and `proot --sysvipc` deadlocks `initdb` during shared-buffer detection. Fixed by compiling a tiny `LD_PRELOAD` library (`/usr/local/lib/pg_shm.so`) that backs `shmget`/`shmat`/`shmdt`/`shmctl` with `/dev/shm` files and runs `initdb` & `postgres` directly as `--user postgres`.

2. **Termux Build Toolchain (`termux/02_install_deps_termux.sh`)**
   - Uses `nodejs-lts` (`v24`) instead of cutting-edge `nodejs` (`v26`) to avoid native ABI mismatches.
   - Replaces `openblas` (missing in Termux) with `libopenblas` + `libgeos` (needed for `shapely`), plus `perl` and `libwebp` (`exiftool` + lossless `.webp`).
   - Runs `termux-fix-shebang` on `pnpm`, `npm`, `npx`, and `node-gyp`.

3. **Immich Build & Native Addons (`termux/03_build_immich.sh`)**
   - **API level & RAM limits:** Sets `ANDROID_API_LEVEL=31`, builds `server/` with `2048 MB` Node heap, and temporarily bumps Vite's heap to `3584 MB` (using ZRAM swap) so `web/` doesn't crash with `JavaScript heap out of memory` on 4 GB RAM devices.
   - **`pnpm` build allowlist:** Patches `pnpm-workspace.yaml` with `allowBuilds` for native addons (`sharp`, `bcrypt`, `canvas`, `@swc/core`, etc.) and disables `"utimes": false` (which fails `node-pre-gyp` on Android).
   - **Broken `sharp` & symlinked `node_modules`:** Upstream used `npm_config_platform=linux` (skipping `sharp-android-arm64.node`), wiped `sharp` during `plugins/` `pnpm install --force`, and used `cp -aL server/node_modules` (dropping sub-dependencies like `detect-libc` and `tslib`). Fixed by installing a standalone hoisted production `node_modules` for `server/package.json` and restoring freshly compiled `sharp-android-arm64.node` (linked against Termux `libvips`) and `bcrypt_lib.node` *after* all `pnpm install` steps.
   - **Skipped unused NAS WebDAV patch:** Disabled `webdav_patch.sh` / `webdav_postbuild.sh` (which only exists for `http://` WebDAV external libraries and hardcoded an external NAS IP).

4. **Native Android Python Machine Learning (`termux/03_build_immich.sh` & `termux/shims/`)**
   - Standard PyPI `manylinux` wheels expect Linux `glibc` and fail on Android `Bionic`. Fixed by enabling Termux's `x11-repo` and `tur-repo` and creating the ML venv with `--system-site-packages` so it uses Termux's native Android binaries for `onnxruntime`, `numpy`, `opencv-python`, `pillow`, `scipy`, `scikit-image`, and `tokenizers`.
   - Added lightweight shims in `termux/shims/` for `orjson` (Rust-free JSON + NumPy wrapper) and `onnx` (with `MACHINE_LEARNING_MAX_BATCH_SIZE__FACIAL_RECOGNITION=1` so InsightFace doesn't invoke `onnx.load`).
   - Added `MACHINE_LEARNING_MODEL_TTL=30` so ONNX models unload 30 seconds after inference to save RAM.

5. **Reliable Start & Stop Scripts (`runtime/start_immich.sh` & `runtime/stop_immich.sh`)**
   - Starts PostgreSQL with `LD_PRELOAD=/usr/local/lib/pg_shm.so`, skips already-running services, polls actual health endpoints (`pg_isready`, `redis-cli ping`, `:3003/ping`, `:2283/api/server/ping`), holds `termux-wake-lock`, and kills renamed Node processes (`immich-api`, `immich-microservices`) cleanly on stop.

6. **Brand-New Additions Not in the Upstream Repo**
   - **microSD Card Offloading:** Stores media, thumbnails, and encoded videos on `/storage/<SD-UUID>/Immich` while keeping Postgres/Redis/AI models on fast internal storage.
   - **Google Photos–Style Nightly Storage Saver (`saver/`):** Compresses photos/videos nightly at `02:00 AM`, keeps metadata intact, respects a **`Keep Original`** album, and tags processed items **`compressed`**.
   - **Auto-Boot + Watchdog (`runtime/`):** Automatically starts on reboot via `Termux:Boot`, checks every 5 minutes, restarts crashed services, and pushes status alerts via **`ntfy`**.

---

## Step-by-Step Setup Guide

### Step 0: Prerequisites on the Phone

1. Install **Termux** from the [official Termux GitHub Releases](https://github.com/termux/termux-app/releases) (do **not** use the outdated Google Play version).
2. *(Needed later for Step 7)* Install **Termux:Boot** (`com.termux.boot`) from the **same GitHub signing flavor** (e.g., matching GitHub debug APK), open it once, and close it.
3. Open Termux, grant storage permission, install `proot-distro` + Debian, and clone this repository:

```bash
termux-setup-storage
pkg update -y && pkg install -y git proot-distro
proot-distro install debian
git clone https://github.com/<your-username>/immich-android-homeserver.git ~/immich-android-homeserver
cd ~/immich-android-homeserver
```

---

### Step 1: Set Up PostgreSQL 17 + VectorChord (Inside proot Debian)

Android doesn't run PostgreSQL natively, so we run PostgreSQL 17 inside `proot-distro` Debian with our `pg_shm.so` shared-memory shim.

Run this from Termux:

```bash
cd ~/immich-android-homeserver
proot-distro login debian -- bash /data/data/com.termux/files/home/immich-android-homeserver/postgres/01_setup_postgres_debian.sh
```

When it finishes, it creates the `immich` database with `vector` + `vchord` extensions and prints a random `DB_PASSWORD` (also saved to `~/immich_db_password.tmp`).

---

### Step 2: Install Termux Native Packages & Build Tools

This installs Node.js 24 LTS, `pnpm`, `libvips`, `ffmpeg`, `redis`, `openssh`, `perl`, `libwebp`, and Termux's native Android builds of OpenCV, NumPy, SciPy, Pillow, and ONNX Runtime.

```bash
cd ~/immich-android-homeserver
chmod +x termux/*.sh runtime/*.sh saver/*.sh saver/*.py postgres/*.sh
./termux/02_install_deps_termux.sh
source ~/.bashrc
```

---

### Step 3: Build Immich & the Machine Learning Service

Building compiles TypeScript, bundles the SvelteKit web UI, compiles `sharp` and `bcrypt` for Android, sets up the Python ML environment, and downloads GeoNames location data (~25–60 minutes depending on phone speed).

Tip: Run inside `tmux` so Android or your SSH session closing won't interrupt the build:

```bash
tmux new -s immich_build
cd ~/immich-android-homeserver
./termux/03_build_immich.sh 2>&1 | tee ~/immich_build.log
```

*(If your phone has 4 GB RAM, make sure Android ZRAM swap is active before starting — `free -h` should show ~3.5+ GB swap. If Termux gets killed mid-build, keep the phone screen on / plugged into power.)*

---

### Step 4: Configure Immich (`~/immich/env`) & Optional SD Card Storage

Copy the example environment file and insert the PostgreSQL password from Step 1:

```bash
mkdir -p ~/immich
cp ~/immich-android-homeserver/config/env.example ~/immich/env
sed -i "s/CHANGE_ME_STRONG_RANDOM_PASSWORD/$(cat ~/immich_db_password.tmp)/" ~/immich/env
cat ~/immich/env
```

*(Optional)* **Move photo/video storage to a microSD card** (recommended if internal storage is small; keep Postgres & Redis on internal storage):

1. Find your SD card folder name under `/storage/` (looks like `/storage/XXXX-XXXX`):
   ```bash
   ls /storage
   ```
2. Create an `Immich` folder on the SD card, copy the initial upload folders/markers, symlink them, and point `env` to the SD card (replace `XXXX-XXXX` with your SD card ID):
   ```bash
   SD_DIR="/storage/XXXX-XXXX/Immich"
   mkdir -p "$SD_DIR"
   cp -a ~/immich/upload/. "$SD_DIR/"
   rm -rf ~/immich/upload
   ln -sfn "$SD_DIR" ~/immich/upload
   ln -sfn "$SD_DIR" ~/immich/app/upload
   ln -sfn "$SD_DIR" ~/immich/app/library
   ln -sfn "$SD_DIR" ~/immich/app/machine-learning/upload
   sed -i "s|^UPLOAD_LOCATION=.*|UPLOAD_LOCATION=$SD_DIR|" ~/immich/env
   echo "IMMICH_MEDIA_LOCATION=$SD_DIR" >> ~/immich/env
   ```

---

### Step 5: Start, Verify, and Stop Immich

Start all services (PostgreSQL, Redis, Machine Learning, Immich Server):

```bash
~/immich-android-homeserver/runtime/start_immich.sh
```

Verify everything responds:

```bash
curl -fsS http://127.0.0.1:3003/ping && echo ""
curl -fsS http://127.0.0.1:2283/api/server/ping && echo ""
```

Open **`http://<phone-wifi-ip>:2283`** from any browser on the same Wi-Fi to create your admin account!

To stop everything cleanly later:

```bash
~/immich-android-homeserver/runtime/stop_immich.sh
```

---

### Step 6: Added Feature — Google Photos–Style Nightly Storage Saver

Immich doesn't compress originals out of the box. The included `saver/` tool gives you an automatic **Storage Saver** pipeline that runs nightly at **02:00 AM**:

- **Photos:** Caps resolution at **16 MP**. Converts `.jpg`/`.heic` and large opaque `.png` (`> 1.5 MB`) to progressive **`.jpg` (Quality 85)**, or small/transparent `.png` to lossless **`.webp`** (`cwebp -lossless`). Skips small images (`< 250 KB`) or < 15% savings.
- **Videos:** Caps the short edge at **1080p** and re-encodes H.264 (`-crf 23 -preset veryfast`, low CPU priority `nice -n 19`, 2 threads).
- **Preserves Metadata:** Copies EXIF, GPS coordinates, orientation, and creation timestamps via Immich's bundled `exiftool`.
- **Opt-Out & Deduplication:**
  - Create an album named **`Keep Original`** in Immich and put any photos/videos there that you never want compressed.
  - Compressed assets are replaced in place via Immich's API (`PUT /api/assets/:id/original`), the trash backup copy is cleaned up (`DELETE /api/assets` with `force: true`), and the asset is tagged **`compressed`** + recorded in `~/immich/saver_state.db` so it is never re-compressed.

#### Enable & Test Storage Saver

1. In Immich Web UI, go to **Account Settings → API Keys → New API Key**.
2. Create `~/immich/compressor.env` from the template and paste your key (plus SD card path if you used Step 4):
   ```bash
   cp ~/immich-android-homeserver/config/compressor.env.example ~/immich/compressor.env
   nano ~/immich/compressor.env
   ```
3. Run the unit tests to verify everything works:
   ```bash
   python3 -m unittest ~/immich-android-homeserver/saver/test_immich_saver.py
   ```
4. Preview with a dry run (does not modify Immich), then test on 1 real asset:
   ```bash
   ~/immich-android-homeserver/saver/run_saver.sh --dry-run --limit 1
   ~/immich-android-homeserver/saver/run_saver.sh --limit 1
   ```
5. Restart Immich once so `start_immich.sh` automatically launches the **02:00 AM** `saver_daemon.sh` scheduler:
   ```bash
   ~/immich-android-homeserver/runtime/stop_immich.sh
   ~/immich-android-homeserver/runtime/start_immich.sh
   ```

---

### Step 7: Level Up Your Setup (Tailscale + ntfy + Auto-Boot)

Turning a phone into a real home server you can leave at home (for example while away at college) works best with three additions:

#### 1. Remote Access Anywhere with Tailscale
Instead of exposing ports on your home router, install **Tailscale** on the server phone and on your laptop/daily phone:
1. Install Tailscale on the Android server and sign in.
2. In the [Tailscale Admin Console](https://login.tailscale.com/admin/machines), click the **`...` menu** on your Android server → **Disable key expiry** (so it never signs itself out).
3. On Android: **Settings → Network & internet → VPN → Tailscale** → enable **Always-on VPN**.
4. Make sure SSH (`sshd`) has your laptop's public key in `~/.ssh/authorized_keys`, then set a Termux SSH password or key login:
   ```bash
   mkdir -p ~/.ssh && chmod 700 ~/.ssh
   # Append your laptop's ~/.ssh/id_ed25519.pub to ~/.ssh/authorized_keys, then:
   sshd
   ```
5. Connect from anywhere in the world:
   - **Immich Web / Mobile App URL:** `http://<phone-tailscale-ip>:2283`
   - **Remote maintenance SSH:** `ssh -p 8022 <termux-user>@<phone-tailscale-ip>` *(check your Termux username with `whoami`, usually `u0_a...`)*

#### 2. Instant Push Notifications with `ntfy`
You don't want to SSH in every day just to see if backups, compression, or reboots succeeded.
1. Install the **ntfy** app on your daily phone (or open `https://ntfy.sh` in a browser).
2. Pick a random hard-to-guess topic name (treat it like a password), subscribe to it in the `ntfy` app, and set `NTFY_TOPIC=...` inside `~/immich/compressor.env`.
3. Test it immediately:
   ```bash
   ~/immich-android-homeserver/saver/run_saver.sh --test-ntfy
   ```
Now you will automatically get push notifications when:
- The server finishes booting (**`Immich Server Booted`** with Wi-Fi IP, Tailscale IP, `sshd`, and SD card status)
- The nightly Storage Saver finishes (**`Compressed X photos + Y videos: ... (saved ...)`**)
- The watchdog detects & restarts a crashed service (**`Immich Watchdog`**) or notices the SD card disconnected.

#### 3. Hands-Free Auto-Boot & Watchdog (`Termux:Boot`)
If the power goes out and the phone restarts:
1. Copy the boot script into `~/.termux/boot/`:
   ```bash
   mkdir -p ~/.termux/boot
   cp ~/immich-android-homeserver/runtime/boot_start_server.sh ~/.termux/boot/start_server.sh
   chmod 700 ~/.termux/boot/start_server.sh
   ```
   *(If you cloned the repo somewhere other than `~/immich-android-homeserver`, set `REPO_DIR` inside `~/.termux/boot/start_server.sh`.)*
2. Whitelist **Termux**, **Termux:Boot**, and **Tailscale** so Android/Samsung doesn't kill them in the background:
   - On the phone: **Settings → Apps → [App] → Battery → Unrestricted**, and remove them from **Sleeping / Deep sleeping apps**.
   - Over USB ADB from your laptop (optional, extra protection):
     ```bash
     adb shell dumpsys deviceidle whitelist +com.termux +com.termux.boot +com.tailscale.ipn
     adb shell appops set com.termux SYSTEM_ALERT_WINDOW allow
     adb shell appops set com.termux.boot SYSTEM_ALERT_WINDOW allow
     adb shell appops set com.termux RUN_ANY_IN_BACKGROUND allow
     adb shell appops set com.termux.boot RUN_ANY_IN_BACKGROUND allow
     adb shell appops set com.tailscale.ipn RUN_ANY_IN_BACKGROUND allow
     ```
3. **Important for unattended reboots:** Android blocks `BOOT_COMPLETED` apps and external storage until the screen is unlocked once after reboot unless the lock screen PIN/password is removed (**Swipe** or **None**). For a dedicated headless home server kept at home, removing the lock-screen PIN lets `Termux:Boot` and `sshd` start automatically right after a power cycle.
4. Keep the **5-minute watchdog** running (`boot_start_server.sh` starts it automatically, or start it manually):
   ```bash
   nohup ~/immich-android-homeserver/runtime/watchdog.sh >> ~/immich/logs/watchdog.log 2>&1 &
   echo $! > ~/immich/pids/watchdog.pid
   ```
