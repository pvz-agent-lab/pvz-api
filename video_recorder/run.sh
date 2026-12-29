#!/bin/bash
# run.sh BUILD PLAN SEED OUTPUT [video|loop|logic] [--hide-fog] [--hide-drops] [--hide-sun]
set -euo pipefail
: "${GAME_ZIP:?load the private environment first}"
test -r "$GAME_ZIP"
build=$(realpath "$1")
plan=$(realpath "$2")
test -s "$plan/route.json" && test -s "$plan/root.txt" && test -s "$build/libavz.dll" || exit 2
seed=$3
dest=$4
shift 4
mode=video
case ${1:-} in video|loop|logic) mode=$1; shift ;; esac
[[ $seed =~ ^[1-9][0-9]{0,9}$ && $seed -le 2147483647 ]]
mkdir -m 700 "$dest"
result=$(realpath "$dest")
video=$(cd "$(dirname "$0")" && pwd)
sha=$(sha256sum < "$GAME_ZIP" | cut -d' ' -f1)
exec docker run --rm --pull=never --network none --cap-drop ALL --security-opt no-new-privileges \
    -u "$(id -u):$(id -g)" -e HOME=/tmp/pvz -e USER=game -e LOGNAME=game \
    -e PVZ_INPUT_SHA256="$sha" --tmpfs /out:rw,mode=1777,size=512m --shm-size 256m \
    -v "$GAME_ZIP:/input.zip:ro" -v "$plan:/scenario:ro" -v "$build/libavz.dll:/pkg/libavz.dll:ro" \
    -e PYTHONPATH=/api -v "$video/../pvz_api:/api/pvz_api:ro" \
    -v "$video:/video:ro" -v "$result:/result" --entrypoint python3 \
    pvz-worker-wine:0.4.0-rc.1 -B /video/record.py "$seed" "$mode" "$@"
