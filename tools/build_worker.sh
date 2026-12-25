#!/bin/bash
# Publisher only. Build the online kit from a fixed pair of source revisions.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
avz=$(realpath "${1:-$root/../AsmVsZombies}")
tag=${2:-pvz-worker-wine:rebuilt}
reference_archive=952094b4692b32b00430ced621b76271753cbec731d6d395c812046551f7120e
base=${PVZ_BUILD_IMAGE:-pvz-worker-wine:local}
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
mkdir "$tmp/image" "$tmp/api"
paths=(native/online pvz_control/workers/wine)
if [[ -e "$root/.git" ]]; then
    api=$(git -C "$root" rev-parse --verify 'HEAD^{commit}')
    git -C "$root" archive "$api" "${paths[@]}" | tar xf - -C "$tmp/api"
    # Always pair the lock and builder with the same API revision.
    git -C "$root" diff --quiet "$api" -- tools/build_worker.sh tools/pin_avz.sh tools/assemble_worker.sh || {
        echo "Commit builder changes before packaging" >&2; exit 1;
    }
else
    api=${PVZ_API_REVISION:?Provide full pvz-api commit for exported sources}
    [[ $api =~ ^[a-f0-9]{40}$ ]] || exit 1
    (cd "$root" && cp -a --parents "${paths[@]}" "$tmp/api/")
fi
online="$tmp/api/native/online"
cmp "$online/avz.lock" "$root/native/online/avz.lock"
bash "$root/tools/pin_avz.sh" --prepare "$avz" "$tmp/source"
read -r rev _ < "$online/avz.lock"
baseid=$(docker image inspect "$base" --format '{{.Id}}')
cp "$tmp/api"/pvz_control/workers/wine/{worker.sh,game.py} "$tmp/image/"
docker run --pull=never --rm --network none --user "$(id -u):$(id -g)" --cap-drop ALL --security-opt no-new-privileges \
    -v "$tmp/source:/repo:ro" -v "$online:/online:ro" -v "$tmp/image:/out" \
    "$baseid" bash /online/build.sh "$api" "$baseid"

kit="$tmp/worker-kit.tar.gz"
(
    cd "$tmp/image"
    # The worker runs as the caller UID, not the image build user.
    # Only these public kit files enter the image. Keep private scratch dirs private.
    chmod 755 pkg
    chmod 644 pkg/* worker.sh game.py checksums AVZ-LICENSE native-manifest.json
    sha256sum -c checksums
    cat >Dockerfile <<'EOF'
ARG BASE=debian:trixie-slim
FROM ${BASE}
ARG OFFLINE=0
RUN if [ "$OFFLINE" = 0 ]; then dpkg --add-architecture i386 && apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends wine32:i386 wine xvfb xauth xdotool x11-utils python3 fonts-dejavu-core && rm -rf /var/lib/apt/lists/*; fi
COPY pkg /pkg
COPY checksums worker.sh game.py AVZ-LICENSE native-manifest.json /
WORKDIR /
RUN sha256sum -c /checksums
EOF
    printf 'LABEL lab.pvz.runtime=files-v5 lab.pvz.avz="%s" lab.pvz.api="%s"\n' "$rev" "$api" >> Dockerfile
    printf 'LABEL lab.pvz.checksums="%s"\n' "$(paste -sd ';' checksums)" >> Dockerfile
    printf 'LABEL lab.pvz.archive-sha256="%s" lab.pvz.build="%s"\n' "$reference_archive" "$baseid" >> Dockerfile
    tar -czf "$kit" Dockerfile pkg worker.sh game.py AVZ-LICENSE checksums native-manifest.json
)
if [[ -n ${PVZ_NATIVE_OUTPUT:-} ]]; then
    cp "$kit" "$PVZ_NATIVE_OUTPUT"
    sha256sum "$PVZ_NATIVE_OUTPUT"
fi
if [[ "$tag" == --kit-only ]]; then
    : "${PVZ_NATIVE_OUTPUT:?Set PVZ_NATIVE_OUTPUT for --kit-only}"
else
    bash "$root/tools/assemble_worker.sh" "$kit" "$(sha256sum "$kit" | cut -d' ' -f1)" "$tag" "$base"
fi
