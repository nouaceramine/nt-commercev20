#!/usr/bin/env bash
# Dry-run by default. Pass --apply to actually delete older releases beyond KEEP_RELEASES.
set -euo pipefail
KEEP_RELEASES="${KEEP_RELEASES:-3}"
APPLY="${1:-}"
echo "=== Releases in /var/www/ntcommerce-releases (keeping latest $KEEP_RELEASES) ==="
mapfile -t OLD_RELS < <(ls -1dt /var/www/ntcommerce-releases/* 2>/dev/null | tail -n +$((KEEP_RELEASES + 1)) || true)
for r in "${OLD_RELS[@]}"; do
  [ -z "$r" ] && continue
  if [ "$APPLY" = "--apply" ]; then
    echo "Deleting $r"
    rm -rf "$r"
  else
    echo "[DRY-RUN] Would delete $r ($(du -sh "$r" 2>/dev/null | cut -f1))"
  fi
done
df -h /
