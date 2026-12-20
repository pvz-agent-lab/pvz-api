#!/usr/bin/env bash
# Install the published Linux client and an independent demo scenario into a new directory.
set -euo pipefail
umask 077
version=0.2.0
base="https://github.com/pvz-agent-lab/pvz-control/releases/download/v$version"
image="pvz-worker-wine:$version"
image_id=sha256:fb876e3a13985af1531996f3bba8c5343f8f56facecfad0b570b51a43bb96653
dest=${1:-"$HOME/pvz-0.2.0"}
[[ $# -le 1 && -n "$dest" ]] || { echo "usage: bash install.sh [new-directory]" >&2; exit 2; }
[[ $(uname -sm) == 'Linux x86_64' ]] || { echo "Use an x86-64 Linux or WSL2 shell." >&2; exit 2; }
for exe in docker sha256sum tar install; do command -v "$exe" >/dev/null || { echo "Missing $exe" >&2; exit 2; }; done
docker info >/dev/null || { echo "Start the local Docker Engine and check Docker permissions." >&2; exit 2; }
[[ ! -e "$dest" && ! -L "$dest" ]] || { echo "Choose a new directory. Already exists: $dest" >&2; exit 2; }
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
fetch() {
  local asset="$1" digest="$2"
  if [[ -n ${PVZ_ASSETS:-} ]]; then
    cp -- "$PVZ_ASSETS/$asset" "$tmp/$asset"
  else
    echo "Downloading $asset" >&2
    curl -fLsS --retry 3 --connect-timeout 20 -o "$tmp/$asset" "$base/$asset"
  fi
  (cd "$tmp"; printf '%s  %s\n' "$digest" "$asset" | sha256sum -c -)
}
fetch pvz-linux-amd64 df11e13328feb27a9850357cfa5c99f0a9acd2483c5ea2662f12b3d4437833c4
fetch fe-liangyi-2022.tar.gz 0fb24d9ab6cdccd74c07a73ef19fa9e808d6153089783aae6f7a0248db7feeca
installed=$(docker image inspect "$image" --format '{{.Id}}' 2>/dev/null || true)
if [[ -n "$installed" && "$installed" != "$image_id" ]]; then
  echo "Existing Docker tag $image points to a different image. Resolve the conflict before installing." >&2
  exit 2
fi
if [[ -z "$installed" || ${PVZ_VERIFY_DOWNLOAD:-0} == 1 ]]; then
  fetch pvz-worker-wine-linux-amd64.tar.gz 95339b39a1de7b6e002bb2493b86e2bb850a0f138879cd676748ce89e4ff19a2
  docker load -i "$tmp/pvz-worker-wine-linux-amd64.tar.gz"
fi
[[ "$(docker image inspect "$image" --format '{{.Id}}')" == "$image_id" ]] || exit 2
mkdir -p -- "$(dirname -- "$dest")"
mkdir -- "$dest"
install -m 0755 "$tmp/pvz-linux-amd64" "$dest/pvz"
tar --no-same-owner -xzf "$tmp/fe-liangyi-2022.tar.gz" -C "$dest"
"$dest/pvz" version
printf 'Installed. Run:\n  cd %q\n  ./pvz play --game "$GAME_ZIP" --scenario fe-liangyi/scenarios/2022/scenario.json\n  ./pvz observe --brief\n' "$dest"
