#!/bin/bash
# Offline, no native game. Only private same-run recordings under $1.
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
data=$(realpath "$1")
avz=$(realpath "${2:-../AsmVsZombies}")
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
python3 -B - "$data" "$tmp" <<'PY'
from pathlib import Path
import sys, zipfile
d, tmp = map(Path,sys.argv[1:])
with zipfile.ZipFile(d/'fix-fog/snapshots.zip') as z:
    for key,name in [('C/0','p'),('A/0','a'),('C/1','u')]:
        (tmp/name).write_bytes(z.read(key))
(tmp/'r').write_bytes((d/'fix-pool/C/root.pvz').read_bytes())
PY
if command -v g++ >/dev/null; then
    g++ -std=c++20 -O2 -I"$avz/src" tests/slot_preflight.cpp -o "$tmp/test"
    "$tmp/test" "$tmp"/{p,a,u,r}
else
    docker run --network none --rm --pull=never --cap-drop ALL --security-opt no-new-privileges \
        --user "$(id -u):$(id -g)" -v "$avz/src:/src:ro" -v "$PWD/tests/slot_preflight.cpp:/test.cpp:ro" \
        -v "$tmp:/inputs:ro" "${PVZ_BUILD_IMAGE:-pvz-worker-wine:local}" bash -c '
        set -e
        cd /tmp
        export HOME=$(mktemp -d) WINEARCH=win32 WINEDEBUG=-all WINEDLLOVERRIDES=mscoree,mshtml=
        export XDG_RUNTIME_DIR="$HOME"
        i686-w64-mingw32-g++-posix -std=c++20 -O2 -static -I/src /test.cpp -o test.exe
        wine test.exe Z:/inputs/p Z:/inputs/a Z:/inputs/u Z:/inputs/r'
fi
