#!/bin/sh
# Fetch the source packages of sources.env at their pinned commits into $1, one directory each:
# both, or only those named after it (panel-flowdash, datashader-rs).
set -eu
DEST=$1
shift
HERE=$(cd "$(dirname "$0")" && pwd)
. "$HERE/sources.env"
fetch() {
    mkdir -p "$DEST/$1"
    git -C "$DEST/$1" init -q
    # Treeless, with the tags: hatch-vcs derives the version from the history.
    git -C "$DEST/$1" fetch -q --filter=tree:0 --tags "$2" "$3"
    git -C "$DEST/$1" checkout -q FETCH_HEAD
}
[ $# -gt 0 ] || set -- panel-flowdash datashader-rs
for name in "$@"; do
    case $name in
        panel-flowdash) fetch panel-flowdash "$FLOWDASH_REPO" "$FLOWDASH_SHA" ;;
        datashader-rs) fetch datashader-rs "$DATASHADER_REPO" "$DATASHADER_SHA" ;;
        *) echo "unknown source $name" >&2; exit 1 ;;
    esac
done
