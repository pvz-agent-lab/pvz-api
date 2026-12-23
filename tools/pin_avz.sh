#!/bin/bash
# Explicit maintainer operation. Never resolve a branch while building a release.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
lock="$root/native/online/avz.lock"
paths=(inc src tools/injector/src tools/en1051 LICENSE)

# Hash relative paths and file contents, independent of tar headers and uid.
digest() (
    cd "$1"
    if [[ -n $(find . ! -type f ! -type d -print -quit) ]]; then
        echo "Unexpected AvZ source file type" >&2
        exit 1
    fi
    find . -type f -print0 | LC_ALL=C sort -z | xargs -0 sha256sum | sha256sum | cut -d' ' -f1
)
archive() {
    git -C "$1" archive "$2" "${paths[@]}" | tar xf - -C "$3"
}
if [[ ${1:-} == --prepare ]]; then
    read -r revision sha <"$lock"
    [[ $revision =~ ^[a-f0-9]{40}$ && $sha =~ ^[a-f0-9]{64}$ ]] || exit 1
    mkdir "$3"
    if [[ -e "$2/.git" ]]; then
        archive "$2" "$revision" "$3"
    else
        # Standalone source unpacked from the matching release.
        (cd "$2" && cp -a --parents "${paths[@]}" "$3/")
    fi
    [[ $(digest "$3") == "$sha" ]] || { echo "AvZ source digest mismatch" >&2; exit 1; }
else
    if [[ $# != 2 || ! $2 =~ ^[a-f0-9]{40}$ ]]; then
        echo "usage: bash tools/pin_avz.sh <AsmVsZombies repo> <full commit SHA>" >&2
        exit 1
    fi
    tmp=$(mktemp -d)
    trap 'rm -rf -- "$tmp"' EXIT
    archive "$1" "$2" "$tmp"
    sha=$(digest "$tmp")
    printf '%s %s\n' "$2" "$sha" > "$lock"
fi
