#!/bin/bash
# p89 + remediation: NT Commerce daily backup — mongodump (gzip) + env/compose configs, strict failure exit, 0600/0700 perms, 14-day retention.
set -u
umask 077
exec 9>/tmp/ntc_daily_backup.lock
flock -n 9 || { echo "[$(date -Is)] another daily backup is running — skip"; exit 0; }
BASE="/opt/ntcommerce/backups/daily"
STAMP="$(date +%Y-%m-%d_%H%M)"
DEST="$BASE/$STAMP"
LOG="$BASE/backup.log"
TMP_CONTAINER="/tmp/ntc_backup_$$.archive"
mkdir -p "$BASE"
chmod 700 "$BASE"
mkdir -p "$DEST"
chmod 700 "$DEST"

echo "[$(date -Is)] start $STAMP" >> "$LOG"

if ! docker exec ntcommerce-mongodb mongodump --archive="$TMP_CONTAINER" --gzip >/dev/null 2>>"$LOG"; then
  echo "[$(date -Is)] MONGO DUMP FAILED" >> "$LOG"
  /opt/ntcommerce/scripts/alert.sh "فشل النسخ الاحتياطي اليومي لقاعدة البيانات!" || true
  docker exec ntcommerce-mongodb rm -f "$TMP_CONTAINER" >/dev/null 2>&1 || true
  exit 1
fi
if ! docker cp "ntcommerce-mongodb:$TMP_CONTAINER" "$DEST/mongo.archive.gz" 2>>"$LOG"; then
  echo "[$(date -Is)] DOCKER CP FAILED" >> "$LOG"
  /opt/ntcommerce/scripts/alert.sh "فشل نقل ملف النسخ الاحتياطي من الحاوية!" || true
  docker exec ntcommerce-mongodb rm -f "$TMP_CONTAINER" >/dev/null 2>&1 || true
  exit 1
fi
docker exec ntcommerce-mongodb rm -f "$TMP_CONTAINER" >/dev/null 2>&1 || true

if [ ! -s "$DEST/mongo.archive.gz" ] || ! gzip -t "$DEST/mongo.archive.gz" 2>>"$LOG"; then
  echo "[$(date -Is)] ARCHIVE INTEGRITY CHECK FAILED" >> "$LOG"
  /opt/ntcommerce/scripts/alert.sh "ملف النسخ الاحتياطي اليومي تالف أو فارغ!" || true
  exit 1
fi
chmod 600 "$DEST/mongo.archive.gz"
SIZE=$(du -h "$DEST/mongo.archive.gz" | cut -f1)
echo "[$(date -Is)] mongo OK ($SIZE)" >> "$LOG"

cp /opt/ntcommerce/backend/.env "$DEST/backend.env" 2>/dev/null || true
cp /opt/ntcommerce/frontend/.env "$DEST/frontend.env" 2>/dev/null || true
cp /opt/ntcommerce/docker-compose.yml "$DEST/docker-compose.yml" 2>/dev/null || true
[ -f /opt/ntcommerce/yalidine_proxy.py ] && cp /opt/ntcommerce/yalidine_proxy.py "$DEST/yalidine_proxy.py"
chmod 600 "$DEST"/* 2>/dev/null || true

find "$BASE" -maxdepth 1 -type d -name '20*' -mtime +14 -exec rm -rf {} \; 2>>"$LOG"

echo "[$(date -Is)] done $STAMP" >> "$LOG"
exit 0
