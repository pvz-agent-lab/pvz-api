#!/bin/bash
# Consume a trusted release kit. Neither checkout nor compiler is mounted.
set -euo pipefail
if [[ $# != 4 || ! $2 =~ ^[0-9a-f]{64}$ ]]; then
    echo "usage: bash tools/assemble_worker.sh <kit> <trusted SHA256> <tag> <local Wine image>" >&2
    exit 1
fi
[[ $(sha256sum <"$1" | cut -d' ' -f1) == "$2" ]] || { echo "Worker kit digest mismatch" >&2; exit 1; }
docker image inspect "$4" >/dev/null
docker build --network none --build-arg BASE="$4" --build-arg OFFLINE=1 -t "$3" - < "$1"
docker image inspect "$3" --format '{{.Id}}'
