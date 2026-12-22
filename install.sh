#!/usr/bin/env bash
# Run only after bash has received the entire function, including when piped from curl.
install_pvz() (
  set -euo pipefail
  umask 077
  version=0.3.0
  base="https://github.com/pvz-agent-lab/pvz-api/releases/download/v$version"
  image="pvz-worker-wine:$version"
  image_id=sha256:8349493b2f43a6953a3b6bd10ecfccee57a96cddbd620004fc741a30f93eb491
  binary=28e297b07ed8960eaff86640695e25e76bfd43752fe2cf7bfb3e986af2d21146
  scene=fe-liangyi/scenarios/2022
  demo=1
  if [[ ${1:-} == --runtime-only ]]; then demo=0; shift; fi
  dest=${1:-"$HOME/pvz-$version"}
  fail() { echo "PvZ API: $*" >&2; exit 2; }
  [[ $# -le 1 && -n "$dest" && "$dest" != -* ]] || fail "Usage: bash install.sh [--runtime-only] [directory]"
  [[ $(uname -sm) == 'Linux x86_64' ]] || fail "Use an x86-64 Linux or WSL2 shell."
  for exe in docker sha256sum tar install mktemp; do command -v "$exe" >/dev/null || fail "Missing $exe"; done
  docker info >/dev/null || fail "Start Docker and check docker info in this WSL shell."
  verify() { [[ -f "$1" && ! -L "$1" && $(sha256sum <"$1") == "$2  -" ]]; }
  verified_install() {
    [[ -d "$dest" && ! -L "$dest" && -x "$dest/pvz" ]] && verify "$dest/pvz" "$binary" || return 1
    (( ! demo )) || {
      verify "$dest/$scene/scenario.json" 54bb213395ade23cdd54a21a4214c29e6fee18ad611652533d30b3dc38a18b1d &&
      verify "$dest/$scene/game1_14.dat" 86a94e250d5919afe65bf5c1b7544e21ff03192da446a1d264328ca72fad31b5
    }
  }
  mkdir -p -- "$(dirname -- "$dest")"
  tmp=$(mktemp -d "$(dirname -- "$dest")/.pvz-install.XXXXXXXX")
  trap 'rm -rf -- "$tmp"' EXIT
  fetch() {
    local asset="$1" digest="$2"
    if [[ -n ${PVZ_ASSETS:-} ]]; then
      cp -- "$PVZ_ASSETS/$asset" "$tmp/$asset"
    else
      echo "Downloading $asset" >&2
      curl -fLsS --retry 3 --connect-timeout 20 -o "$tmp/$asset" "$base/$asset"
    fi
    verify "$tmp/$asset" "$digest" || fail "SHA-256 mismatch: $asset"
  }
  if [[ -e "$dest" || -L "$dest" ]]; then
    verified_install || fail "Existing directory differs from v$version. Choose a new directory. Nothing overwritten: $dest"
  else
    mkdir "$tmp/app"
    fetch pvz-linux-amd64 "$binary"
    install -m 0755 "$tmp/pvz-linux-amd64" "$tmp/app/pvz"
    if (( demo )); then
      fetch fe-liangyi-2022.tar.gz 4561fe9e44fcef1ed1891914ffe4954e8f451b9c94c2d16036f008c14951ea61
      tar --no-same-owner -xzf "$tmp/fe-liangyi-2022.tar.gz" -C "$tmp/app"
    fi
    "$tmp/app/pvz" version >/dev/null
  fi
  installed=$(docker image inspect "$image" --format '{{.Id}}' 2>/dev/null || true)
  [[ -z "$installed" || "$installed" == "$image_id" ]] || fail "Docker tag $image belongs to a different image. Nothing overwritten."
  if [[ -z "$installed" || ${PVZ_VERIFY_DOWNLOAD:-0} == 1 ]]; then
    fetch pvz-worker-wine-linux-amd64.tar.gz f5d16d32f665b4dc122bf063ed5adaf30117d969e1247061b72fb042024b34b6
    docker load -i "$tmp/pvz-worker-wine-linux-amd64.tar.gz" >&2
  fi
  [[ $(docker image inspect "$image" --format '{{.Id}}') == "$image_id" ]] || fail "Worker image verification failed."
  if [[ -d "$tmp/app" ]]; then mv -nT -- "$tmp/app" "$dest"; fi
  verified_install || fail "Cannot verify $dest"
  "$dest/pvz" version
  if (( demo )); then
    printf 'Ready. In WSL, replace GAME.zip with your game path. For a new game:\n  cd %q\n  ./pvz play --game "GAME.zip" --scenario %s/scenario.json --seed random\nFor an existing game in this directory:\n  ./pvz observe --brief\n' "$dest" "$scene" >&2
  else
    printf 'Runtime ready in %q. Supply your own --scenario file.\n' "$dest" >&2
  fi
)
install_pvz "$@" </dev/null
