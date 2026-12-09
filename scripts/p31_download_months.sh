#!/usr/bin/env bash
# Download two additional months of adsb.lol archives on the lab server.
set -euo pipefail
cd /data/cj/b01/p31
YEAR_MONTH=2026.10 DAYS="01 02 03 04 05 06 07" bash p31_download_globe_days.sh > dl_oct.log 2>&1
YEAR_MONTH=2026.09 DAYS="01 02 03 04 05 06 07" bash p31_download_globe_days.sh > dl_sep.log 2>&1
echo "MONTHS_DONE $(date -u +%Y-%m-%dT%H:%M:%SZ)" > dl_months_complete.txt
