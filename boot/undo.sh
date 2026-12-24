#!/bin/bash
# Take the boot unit out of use and put every raised card back to 877.5 MHz. Needs idle cards and sudo.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
agent=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["agent"])' "$here/../machine.json")
safe_boot() {
  sudo journalctl -k -b -q --no-pager -o cat |
    awk '/Xid/{x++} END{if (!NR || x) {print "STOP journal or Xid"; exit 1}}'
}
safe_boot
sudo systemctl disable v100-hbm-clock.service
list=$(python3 "$here/boot.py" raised)
cards=()
while read -r bdf; do cards+=(--card "$bdf"); done <<<"$list"
nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits |
  awk '$0 !~ /^0$/{busy++} END{if (!NR || busy) {print "STOP a card is in use"; exit 1}}'
clients=$(nvidia-smi --query-compute-apps=pid --format=csv,noheader,nounits)
[[ -z $clients ]] || { echo "STOP a program is on a card"; exit 1; }
safe_boot
rc=0
sudo "$agent" restore "${cards[@]}" || rc=$?
if ((rc == 4 || rc >= 128)); then echo STATE-UNKNOWN; exit 4; fi
safe_boot
status_rc=0
result=$(sudo "$agent" status "${cards[@]}") || status_rc=$?
printf '%s\n' "$result"
if ((status_rc)) || ! awk -v want=$((${#cards[@]} / 2)) '
  /877[.]5 MHz [(]NDIV 65[)] · metered [0-9]+[.][0-9]$/ &&
  $NF >= 876.5 && $NF <= 878.5 && !seen[$1]++ {ok++}
  END{exit (NR!=want || ok!=want)}' <<<"$result"; then
  echo STATE-UNKNOWN
  exit 4
fi
safe_boot
echo "Verified: every card that was raised is back at stock. Restore exit $rc."
exit "$rc"
