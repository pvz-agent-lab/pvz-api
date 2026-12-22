#!/usr/bin/env bash
# Run only after bash has received the entire function, including when piped from curl.
install_pvz() (
  set -euo pipefail
  umask 077
  version=0.3.1
  base="https://github.com/pvz-agent-lab/pvz-api/releases/download/v$version"
  image="pvz-worker-wine:$version"
  image_id=sha256:8349493b2f43a6953a3b6bd10ecfccee57a96cddbd620004fc741a30f93eb491
  binary=570ce2b5bf65dd3ede670674b03d1b9967b5da3b0f3fe0e7072790fb4218b690
  # Accept the previous invocation for existing automation.
  if [[ ${1:-} == --runtime-only ]]; then shift; fi
  dest=${1:-"$HOME/pvz-$version"}
  fail() { echo "PvZ API: $*" >&2; exit 2; }
  [[ $# -le 1 && -n "$dest" && "$dest" != -* ]] || fail "Usage: bash install.sh [directory]"
  [[ $(uname -sm) == 'Linux x86_64' ]] || fail "Use an x86-64 Linux or WSL2 shell."
  for exe in docker sha256sum install mktemp; do command -v "$exe" >/dev/null || fail "Missing $exe"; done
  docker info >/dev/null || fail "Start Docker and check docker info in this WSL shell."
  verify() { [[ -f "$1" && ! -L "$1" && $(sha256sum <"$1") == "$2  -" ]]; }
  verified_install() {
    [[ -d "$dest" && ! -L "$dest" && -x "$dest/pvz" ]] && verify "$dest/pvz" "$binary" || return 1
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
    "$tmp/app/pvz" version >/dev/null
  fi
  installed=$(docker image inspect "$image" --format '{{.Id}}' 2>/dev/null || true)
  [[ -z "$installed" || "$installed" == "$image_id" ]] || fail "Docker tag $image belongs to a different image. Nothing overwritten."
  if [[ -z "$installed" || ${PVZ_VERIFY_DOWNLOAD:-0} == 1 ]]; then
    fetch pvz-worker-wine-linux-amd64.tar.gz d2b922889ab03adeda997cbf287471d3ebdb0fe258243e7fafa25b7c5dfdebdb
    docker load -i "$tmp/pvz-worker-wine-linux-amd64.tar.gz" >&2
  fi
  [[ $(docker image inspect "$image" --format '{{.Id}}') == "$image_id" ]] || fail "Worker image verification failed."
  if [[ -d "$tmp/app" ]]; then mv -nT -- "$tmp/app" "$dest"; fi
  verified_install || fail "Cannot verify $dest"
  "$dest/pvz" version
  printf 'PvZ API ready in %q. Supply --game and --scenario to play.\n' "$dest" >&2
)
install_pvz "$@" </dev/null
