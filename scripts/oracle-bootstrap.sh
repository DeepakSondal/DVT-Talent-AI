#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────
# DVT Talent AI — Oracle Always Free (Ubuntu 24.04 ARM64) Bootstrap
# Installs Docker, validates .env-production, runs Alembic migrations,
# starts the hybrid stack + Cloudflare Tunnel, and installs daily DB backup cron.
# ─────────────────────────────────────────────────────────────────
set -euo pipefail

REPO_DIR="${REPO_DIR:-$HOME/DVT-Talent-AI}"

if ! command -v docker >/dev/null 2>&1; then
  echo "[1/5] Installing Docker Engine & Compose plugin..."
  curl -fsSL https://get.docker.com | sudo sh
  sudo usermod -aG docker "$USER"
  echo "Docker installed. If the next command fails with permission denied, re-login and re-run this script."
fi

# Add 2 GB swap safety net if none exists
if ! swapon --show | grep -q '/swapfile'; then
  echo "[2/5] Configuring 2 GB swap file..."
  sudo fallocate -l 2G /swapfile
  sudo chmod 600 /swapfile
  sudo mkswap /swapfile
  sudo swapon /swapfile
  echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab >/dev/null
fi

cd "$REPO_DIR"
if [ ! -f ".env-production" ]; then
  echo "ERROR: .env-production not found in $REPO_DIR."
  echo "Copy .env.oracle.example to .env-production, fill in your secrets, and re-run."
  exit 1
fi

echo "[3/5] Building and starting Oracle hybrid containers..."
docker compose --env-file .env-production -f docker-compose.oracle.yml up -d --build db redis
sleep 5
docker compose --env-file .env-production -f docker-compose.oracle.yml up -d --build api worker scheduler cloudflared uptime-kuma

echo "[4/5] Running Alembic database migrations..."
docker compose --env-file .env-production -f docker-compose.oracle.yml exec -T api alembic upgrade head

echo "[5/5] Installing daily PostgreSQL backup cron (03:00 UTC)..."
chmod +x "$REPO_DIR/scripts/backup-postgres.sh"
CRON_LINE="0 3 * * * $REPO_DIR/scripts/backup-postgres.sh >> $HOME/dvt-backup.log 2>&1"
(crontab -l 2>/dev/null | grep -v "backup-postgres.sh"; echo "$CRON_LINE") | crontab -

echo "Done! Check status with: docker compose -f docker-compose.oracle.yml ps"
