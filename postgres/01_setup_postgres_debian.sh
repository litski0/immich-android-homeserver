#!/bin/bash
# =============================================================================
# 01_setup_postgres_debian.sh
# Run INSIDE proot-distro Debian (as root):
#   proot-distro login debian -- bash /path/to/01_setup_postgres_debian.sh
#
# Fixes over upstream:
#   - Avoids broken packages.tensorchord.ai DNS by installing VectorChord 1.1.1
#     directly from GitHub Releases (.deb for arm64) + Debian postgresql-17-pgvector.
#   - Compiles /usr/local/lib/pg_shm.so (LD_PRELOAD SysV SHM shim) so initdb and
#     postgres work on Android kernels (e.g. Linux 4.14) where shmget() hangs or fails.
#   - Initializes cluster cleanly as the postgres user with trust local auth.
# =============================================================================

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VCHORD_DEB_URL="https://github.com/supervc-stack/VectorChord/releases/download/1.1.1/postgresql-17-vchord_1.1.1-1_arm64.deb"

echo "==> [1/6] Installing PostgreSQL 17, pgvector, curl, and gcc..."
apt-get update
apt-get install -y postgresql postgresql-contrib postgresql-17-pgvector curl gcc ca-certificates

echo "==> [2/6] Installing VectorChord 1.1.1 (arm64) from GitHub..."
curl -fL -o /tmp/vchord.deb "$VCHORD_DEB_URL"
dpkg -i /tmp/vchord.deb
rm -f /tmp/vchord.deb

echo "==> [3/6] Compiling pg_shm.so LD_PRELOAD shim..."
if [ ! -f "$SCRIPT_DIR/pg_shm.c" ]; then
    echo "ERROR: pg_shm.c not found next to this script ($SCRIPT_DIR/pg_shm.c)" >&2
    exit 1
fi
gcc -shared -fPIC -O2 -pthread "$SCRIPT_DIR/pg_shm.c" -o /usr/local/lib/pg_shm.so

echo "==> [4/6] Preparing clean PostgreSQL 17 data directory..."
rm -rf /var/lib/postgresql/17/main /etc/postgresql/17/main
mkdir -p /var/lib/postgresql/17/main /var/run/postgresql /var/log/postgresql
chown -R postgres:postgres /var/lib/postgresql /var/run/postgresql /var/log/postgresql
chmod 700 /var/lib/postgresql/17/main
chmod 777 /var/run/postgresql /var/log/postgresql

echo "==> [5/6] Running initdb and starting PostgreSQL with pg_shm.so..."
su -s /bin/bash postgres -c "LD_PRELOAD=/usr/local/lib/pg_shm.so /usr/lib/postgresql/17/bin/initdb \
    -D /var/lib/postgresql/17/main \
    --encoding=UTF8 \
    --locale=C \
    --auth-local=trust \
    --auth-host=scram-sha-256"

su -s /bin/bash postgres -c "
    echo \"shared_preload_libraries = 'vchord.so'\" >> /var/lib/postgresql/17/main/postgresql.conf
    echo \"unix_socket_directories = '/var/run/postgresql'\" >> /var/lib/postgresql/17/main/postgresql.conf
"

nohup su -s /bin/bash postgres -c "LD_PRELOAD=/usr/local/lib/pg_shm.so /usr/lib/postgresql/17/bin/postgres -D /var/lib/postgresql/17/main" \
    > /var/log/postgresql/immich.log 2>&1 &

for _ in $(seq 1 20); do
    if su -s /bin/bash postgres -c "/usr/lib/postgresql/17/bin/pg_isready -h /var/run/postgresql -p 5432" >/dev/null 2>&1; then
        break
    fi
    sleep 1
done

if ! su -s /bin/bash postgres -c "/usr/lib/postgresql/17/bin/pg_isready -h /var/run/postgresql -p 5432" >/dev/null 2>&1; then
    echo "ERROR: PostgreSQL did not become ready. Tail of /var/log/postgresql/immich.log:" >&2
    tail -n 30 /var/log/postgresql/immich.log >&2 || true
    exit 1
fi

echo "==> [6/6] Creating Immich database, role, and vector extensions..."
DB_PASSWORD=$(tr -dc 'A-Za-z0-9' < /dev/urandom | head -c 32)

su -s /bin/bash postgres -c "psql -h /var/run/postgresql -d postgres" <<SQL
CREATE DATABASE immich;
CREATE USER immich WITH ENCRYPTED PASSWORD '${DB_PASSWORD}';
GRANT ALL PRIVILEGES ON DATABASE immich TO immich;
ALTER DATABASE immich OWNER TO immich;
ALTER USER immich WITH SUPERUSER;
SQL

su -s /bin/bash postgres -c "psql -h /var/run/postgresql -d immich" <<SQL
CREATE EXTENSION IF NOT EXISTS vector CASCADE;
CREATE EXTENSION IF NOT EXISTS vchord CASCADE;
\dx
SQL

TERMUX_HOME="/data/data/com.termux/files/home"
if [ -d "$TERMUX_HOME" ]; then
    echo "$DB_PASSWORD" > "$TERMUX_HOME/immich_db_password.tmp"
    chmod 600 "$TERMUX_HOME/immich_db_password.tmp" 2>/dev/null || true
    PW_NOTE="Saved to $TERMUX_HOME/immich_db_password.tmp"
else
    echo "$DB_PASSWORD" > /tmp/immich_db_password.tmp
    PW_NOTE="Saved to /tmp/immich_db_password.tmp"
fi

echo ""
echo "============================================"
echo "PostgreSQL 17 + pgvector + VectorChord ready."
echo "  DB_PASSWORD=${DB_PASSWORD}"
echo "  ${PW_NOTE}"
echo "Put this DB_PASSWORD into ~/immich/env before starting Immich."
echo "============================================"
