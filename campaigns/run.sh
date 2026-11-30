#!/bin/sh
# One injected-churn run.
#
# usage: sh campaigns/run.sh LABEL HOSTS WAVES SPINES PROFILE [ENV=value ...]
#   PROFILE  reference (no BMP) or bmp (BMP route mirroring; routes are counted after the run)
#   LEAVES=n and PLANES=n in the environment change the fabric (defaults 4 and 1).
# example: sh campaigns/run.sh smoke 400 2 2 reference
#          sh campaigns/run.sh softin 4000 0 2 reference CAPSTONE_INJECT_SCENARIOS=bgp:softin-spines
. "$(dirname "$0")/common.sh"
[ $# -ge 5 ] || { sed -n '2,9p' "$0"; exit 2; }
wait_idle
run_injected "$@"
[ "$5" = bmp ] && count_routes "$RUN_DIR"
