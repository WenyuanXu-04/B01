#!/usr/bin/env bash
# P31 Round 002: download additional adsb.lol daily archives on the lab server.
# Isolation: everything lives under DATA_ROOT; delete that directory to reclaim space.
# Resumable: partial files keep the .part suffix and `curl -C -` continues them.
# Idempotent: a day is skipped when both part files and their .sha256 exist.
set -euo pipefail

DATA_ROOT="${DATA_ROOT:-/data/cj/b01/p31/data/external/globe_history}"
DAYS="${DAYS:-04 05 06}"
YEAR_MONTH="${YEAR_MONTH:-2026.12}"
REPO="adsblol/globe_history_2026"

mkdir -p "$DATA_ROOT"
cd "$DATA_ROOT"

for d in $DAYS; do
  tag="v${YEAR_MONTH}.${d}-planes-readsb-prod-0"
  for part in aa ab; do
    f="${tag}.tar.${part}"
    if [ -f "$f" ] && [ -f "$f.sha256" ]; then
      echo "[skip] $f"
      continue
    fi
    url="https://github.com/${REPO}/releases/download/${tag}/${f}"
    echo "[get ] $f"
    curl -L --fail --retry 10 --retry-delay 5 --retry-all-errors -C - -o "${f}.part" "$url"
    mv "${f}.part" "$f"
    sha256sum "$f" | awk '{print $1}' > "${f}.sha256"
    echo "[done] $f $(stat -c %s "$f") bytes"
  done
done

echo "COMPLETE $(date -u +%Y-%m-%dT%H:%M:%SZ)" > "${DATA_ROOT}/.download_complete"
echo "ALL_DONE"
