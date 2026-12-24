#!/bin/bash
# Fast stop beside soak.py, whose ECC sweep can leave many seconds without a temperature reading.
# Ends the load at 80 C on any card. soak.py starts it in the run folder.
while [ ! -e stop ]; do
  t=$(nvidia-smi --query-gpu=temperature.gpu --format=csv,noheader | tr "\n" " ")
  [ -n "$t" ] || { touch stop heat80; echo "STOP: no temperature reading $(date -u +%T)" >> guard80.log; exit 1; }
  echo "$(date +%s.%N | cut -c1-13) $t" >> guard80.heat
  for v in $t; do
    if [ "$v" -ge 80 ]; then
      touch stop heat80
      echo "STOP at 80 C $(date -u +%T): $t" >> guard80.log
      exit
    fi
  done
  sleep 0.4
done
