#!/usr/bin/env bash
# Daily compressed PostgreSQL backup with 14-day retention for Oracle Always Free VM
set -euo pipefail

BACKUP_DIR="${BACKUP_DIR:-$HOME/dvt-backups}"
mkdir -p "$BACKUP_DIR"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
OUT_FILE="$BACKUP_DIR/dvt_talent_${STAMP}.sql.gz"

docker exec dvt_db pg_dump -U dvt_user -d dvt_talent | gzip > "$OUT_FILE"
find "$BACKUP_DIR" -name "dvt_talent_*.sql.gz" -mtime +14 -delete
echo "[$(date -u +%FT%TZ)] Backup written: $OUT_FILE ($(du -h "$OUT_FILE" | cut -f1))"
