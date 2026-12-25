#!/bin/bash
# Inside the offline compiler container. /repo and /online are read-only.
set -euo pipefail
export LC_ALL=C.UTF-8
cd /online
read -r revision sha < avz.lock
bash /repo/tools/en1051/build.sh /tmp/core "$revision"
mkdir /out/pkg
cp /tmp/core/{injector.exe,selfcheck.exe} /out/pkg/
cp /repo/LICENSE /out/AVZ-LICENSE
cmp LICENSE /repo/LICENSE

i686-w64-mingw32-g++-posix -std=c++20 -I/repo/inc -DNOMINMAX \
    -Wall -Wextra -Wno-unused-parameter -Wno-deprecated-declarations -Wno-volatile \
    -Wno-unknown-pragmas -Wno-ignored-qualifiers -Wno-sign-compare \
    -O2 -static -shared -Wl,--no-insert-timestamp bridge.cpp /tmp/core/{asm,branch,checkpoint,rng}.o -o /out/pkg/libavz.dll -lgdi32
cd /out
sha256sum pkg/{libavz.dll,injector.exe,selfcheck.exe} worker.sh game.py > checksums
python3 - "$revision" "$sha" "$1" "$2" <<'PY'
import hashlib
import json
import sys
from pathlib import Path

rev, digest, api_rev, image = sys.argv[1:]
core = Path('/tmp/core')
avz = json.loads((core / 'manifest.json').read_text())
for field, expected in [('avz_revision', rev), ('architecture', 'i686'),
                        ('game', 'EN-1051'), ('selfcheck', 'passed')]:
    if avz[field] != expected:
        raise SystemExit(f'Incompatible AvZ {field}')
for f in ('asm.o', 'branch.o', 'checkpoint.o', 'rng.o', 'injector.exe', 'selfcheck.exe'):
    if hashlib.sha256((core / f).read_bytes()).hexdigest() != avz['sha256'][f]:
        raise SystemExit(f'AvZ checksum mismatch: {f}')
avz.update(api_revision=api_rev, avz_source_sha256=digest, bridge='files-v5',
           compiler_image=image, license='AVZ-LICENSE',
           avz_source=f'https://github.com/pvz-agent-lab/AsmVsZombies/tree/{rev}',
           api_source=f'https://github.com/pvz-agent-lab/pvz-api/tree/{api_rev}')
avz['sha256'] = {name: sha for sha, name in
                 (line.split() for line in Path('checksums').read_text().splitlines())}
avz['sha256']['AVZ-LICENSE'] = hashlib.sha256(Path('AVZ-LICENSE').read_bytes()).hexdigest()
Path('native-manifest.json').write_text(json.dumps(avz, sort_keys=True, indent=2) + '\n')
PY
