#!/bin/bash
# From the pvz-api checkout, pass the sibling AvZ sources and a new build directory.
set -euo pipefail
avz=$(realpath "$1")
api=$(cd "$(dirname "$0")/.." && pwd)
test -s "$avz/inc/avz_draw.h"
mkdir -m 700 "$2"
out=$(realpath "$2")
docker run --rm --pull=never --network none --cap-drop ALL --security-opt no-new-privileges \
    -u "$(id -u):$(id -g)" -v "$avz:/repo:ro" -v "$api:/api:ro" -v "$out:/build" \
    --entrypoint bash pvz-worker-wine:0.4.0-rc.1 -ec '
    mkdir /tmp/fp-home
    export XDG_RUNTIME_DIR=/tmp/fp-home
    chmod 700 "$XDG_RUNTIME_DIR"
    export HOME=/tmp/fp-home WINEPREFIX=/tmp/fp-home/prefix WINEARCH=win32 WINEDEBUG=-all WINEDLLOVERRIDES="mscoree,mshtml="
    rev=$(python3 -B /api/video_recorder/check_source.py /repo)
    bash /repo/tools/en1051/build.sh /build "$rev"
    i686-w64-mingw32-g++-posix -std=c++20 -I/repo/inc -DNOMINMAX -O2 -static \
        /repo/tests/branch/capture_fp.cpp /build/{asm,branch,checkpoint,rng}.o -o /tmp/fp.exe
    i686-w64-mingw32-g++-posix -std=c++20 -I/repo/inc -DNOMINMAX -O2 -static \
        /api/native/video/test_layers.cpp -o /tmp/layers.exe
    wine /tmp/fp.exe
    wine /tmp/layers.exe
    wineserver -w
    bash /api/native/video/build.sh
    cd /build
    sha256sum libavz.dll > video.sha256
    '
