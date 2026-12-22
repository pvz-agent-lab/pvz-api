#!/bin/bash
# Build-time only. A player needs the resulting image, never a compiler or AvZ checkout.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
avz=$(realpath "${1:-$root/../avz}")
tag=${2:-pvz-worker-wine:0.3.1}
reference_archive=952094b4692b32b00430ced621b76271753cbec731d6d395c812046551f7120e
base=${PVZ_BUILD_IMAGE:-pvz-worker-wine:local}
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
mkdir "$tmp/source" "$tmp/image" "$tmp/image/pkg"
if [[ -e "$avz/.git" ]]; then
  rev=$(git -C "$avz" rev-parse --verify 'HEAD^{commit}')
  git -C "$avz" archive "$rev" inc src tools/injector/src runtime/online LICENSE | tar x -C "$tmp/source"
else
  rev=${AVZ_SOURCE_ID:-source-archive}
  cp -R "$avz"/{inc,src,tools,runtime,LICENSE} "$tmp/source/"
fi
baseid=$(docker image inspect "$base" --format '{{.Id}}')
docker run --pull=never --rm --network none --user "$(id -u):$(id -g)" --cap-drop ALL --security-opt no-new-privileges \
  -v "$tmp/source:/repo:ro" -v "$tmp/image/pkg:/out" "$baseid" bash /repo/runtime/online/build.sh
cp "$root"/pvz_control/workers/wine/{worker.sh,game.py} "$tmp/image/"
cp "$tmp/source/LICENSE" "$tmp/image/AVZ-LICENSE"
cd "$tmp/image"
sha256sum pkg/{libavz.dll,injector.exe,selfcheck.exe} worker.sh game.py > checksums
if [[ -n ${PVZ_NATIVE_OUTPUT:-} ]]; then
  # A small fallback for installations that can build an image but cannot fetch the full archive.
  cat >Dockerfile <<'EOF'
FROM debian:trixie-slim
RUN dpkg --add-architecture i386 && apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends wine32:i386 wine xvfb xauth xdotool x11-utils python3 fonts-dejavu-core && rm -rf /var/lib/apt/lists/*
COPY pkg /pkg
COPY checksums worker.sh game.py AVZ-LICENSE /
WORKDIR /
EOF
  printf 'LABEL lab.pvz.runtime=files-v3 lab.pvz.avz="%s"\n' "$rev" >> Dockerfile
  printf 'LABEL lab.pvz.checksums="%s"\n' "$(paste -sd ';' checksums)" >> Dockerfile
  printf 'LABEL lab.pvz.archive-sha256="%s"\n' "$reference_archive" >> Dockerfile
  tar -czf "$PVZ_NATIVE_OUTPUT" Dockerfile pkg worker.sh game.py AVZ-LICENSE checksums
fi
cat > Dockerfile <<'EOF'
ARG BASE
FROM ${BASE}
COPY pkg /pkg
COPY checksums worker.sh game.py AVZ-LICENSE /
WORKDIR /
EOF
docker build --network none --build-arg BASE="$base" --label lab.pvz.avz="$rev" --label lab.pvz.build="$baseid" \
 --label lab.pvz.runtime=files-v3 --label lab.pvz.archive-sha256="$reference_archive" \
 --label lab.pvz.checksums="$(cat checksums)" -t "$tag" .
docker image inspect "$tag" --format '{{.Id}}'
cat checksums
