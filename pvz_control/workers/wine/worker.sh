#!/bin/bash
# Disposable container only. The original game package is mounted read-only.
set -euo pipefail
test -e /.dockerenv
export DISPLAY=:85 WINEARCH=win32 WINEPREFIX=/tmp/avz-prefix WINEDEBUG=-all WINEDLLOVERRIDES='mscoree,mshtml='
Xvfb :85 -screen 0 1024x768x24 -nolisten tcp >/tmp/display.log 2>&1 &
mkdir /tmp/pvz
mkdir -p "$WINEPREFIX"
cd /tmp/pvz
mkdir bin userdata
cp /pkg/{libavz.dll,injector.exe,selfcheck.exe} bin/
python3 -B /game.py
python3 - <<'PY'
from pathlib import Path
import struct
# AvZ validates the read-only scenario before invoking the game's loader.
Path('userdata/users.dat').write_bytes(struct.pack('<ihh7sii',14,1,7,b'ABProbe',1,1))
a=[12,1,1000,2]+[0]*100+[1]*9+[0]*71+[0]*300
a[125]=4
a[126]=a[133]=1
Path('userdata/user1.dat').write_bytes(struct.pack('<%di'%len(a),*a))
PY
wine reg add 'HKCU\Software\PopCap\PlantsVsZombies' /v ScreenMode /t REG_DWORD /d 0 /f
wine reg add 'HKCU\Software\Wine\Direct3D' /v renderer /d gdi /f
wine reg add 'HKCU\Software\PopCap\PlantsVsZombies' /v Is3D /t REG_DWORD /d 0 /f
wine reg add 'HKCU\Software\Wine\Drivers' /v Audio /d "" /f
wine bin/selfcheck.exe > /out/selfcheck.log
save="$WINEPREFIX/drive_c/ProgramData/PopCap Games/PlantsVsZombies/userdata"
mkdir -p "$save"; cp userdata/* "$save/"
printf '%s\n' "$1" >config.txt
wine PlantsVsZombies.exe &
pid=$!
for i in {1..150}; do
    win=$(xdotool search --onlyvisible --name '^Plants vs. Zombies$' | head -1 || true)
    if test -n "$win"; then break; fi
    sleep .1
done
test -n "$win"
sleep 2
xdotool windowfocus "$win" windowmove "$win" 0 0
xdotool mousemove 410 548 click 1 mousemove 799 599
sleep .6
wine bin/injector.exe &
for i in {1..50}; do
    if grep -sq '^UI 1[[:space:]]*$' /out/probe.log || test -s /out/finished; then break; fi
    xdotool mousemove 405 548 click 1 mousemove 840 650
    sleep .4
done
# Lifetime belongs to this worker. Reconnects require a surviving game.
while ! test -s /out/finished; do
    kill -0 "$pid" || break
    sleep .1
done
cat /out/probe.log
grep -q '^completed[[:space:]]*$' /out/finished
