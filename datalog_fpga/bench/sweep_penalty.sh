#!/usr/bin/env bash
set -e
cd "$(dirname "$0")/.."
for pen in 0 2 4 8; do
  cc -O2 -DSWITCH_PENALTY=$pen -Isrc -o /tmp/dlp datalog_accel.c
  for g in chain_128 layered_8 skew_120 fanin_120; do
    printf "pen=%s %s " "$pen" "$g"
    /tmp/dlp bench/$g.dl | awk '$1=="policy" && $2!="rows"{printf "%s=%s ", $2, $4} END{print ""}'
  done
done
