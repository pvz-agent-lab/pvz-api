#!/bin/bash
# Build a separate DLL against local AvZ sources, never replace a worker image.
set -euo pipefail
cd /api/native/online
cxx=i686-w64-mingw32-g++-posix
flags=(-std=c++20 -I/repo/inc -DNOMINMAX -Wall -Wextra -Wno-unused-parameter
       -Wno-deprecated-declarations -Wno-volatile -Wno-unknown-pragmas
       -Wno-ignored-qualifiers -Wno-sign-compare)
"$cxx" "${flags[@]}" -DPVZ_OFFLINE_VIDEO -O2 -static -shared -Wl,--no-insert-timestamp \
    bridge.cpp /build/{asm,branch,checkpoint,rng}.o -o /build/libavz.dll -lgdi32
