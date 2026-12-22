#!/bin/sh
# Serve the ship traffic example with `flowdash serve`. Arguments are added to its command line.
#
# $SHIPS_STATE_DIR moves the SQLite databases (assets.db: the dashboards, reports and chats;
# flowdash.db: the usage ledger, audit log, user directory and OAuth tokens) out of the
# container's copy of the project, and $SHIPS_FILES_DIR (default: the state directory) the
# plain files: the project file the admin view edits and .flowdash/ (schedules). With
# $LITESTREAM_REPLICA_URL the databases are restored from the newest replica under it, if
# there is one, and replicated to a new one while the app runs.
set -eu
PROJECT=/app/ship_traffic
PROJECT_FILE=/app/flowdash.yaml
cmd="flowdash serve $PROJECT --address 0.0.0.0 --port ${PORT:-8080} --use-xheaders --liveness"
for origin in $(printf '%s' "${SHIPS_ALLOW_WEBSOCKET_ORIGIN:-}" | tr ',' ' '); do
    cmd="$cmd --allow-websocket-origin $origin"
done
if [ -n "${SHIPS_STATE_DIR:-}" ]; then
    mkdir -p "$SHIPS_STATE_DIR"
    export SHIP_TRAFFIC_DB="$SHIPS_STATE_DIR/assets.db"
    export FLOWDASH_DATABASE_URL="sqlite:///$SHIPS_STATE_DIR/flowdash.db"
    FILES=${SHIPS_FILES_DIR:-$SHIPS_STATE_DIR}
    mkdir -p "$FILES/.flowdash"
    [ -e "$FILES/flowdash.yaml" ] || cp /app/flowdash.yaml "$FILES/flowdash.yaml"
    ln -sfn "$FILES/.flowdash" "$PROJECT/.flowdash"
    PROJECT_FILE="$FILES/flowdash.yaml"
elif [ -n "${LITESTREAM_REPLICA_URL:-}" ]; then
    echo "LITESTREAM_REPLICA_URL needs SHIPS_STATE_DIR" >&2
    exit 1
fi
cmd="$cmd --project $PROJECT_FILE"
for arg in "$@"; do
    cmd="$cmd '$(printf '%s' "$arg" | sed "s/'/'\\\\''/g")'"
done
if [ -n "${LITESTREAM_REPLICA_URL:-}" ]; then
    # Each instance replicates to a directory of its own (see replica.py) and restores from
    # the newest one that restores. Without one, init_state.py seeds the databases.
    # A failed listing stops the start: seeding then would hide the state from later instances.
    if [ ! -e "$SHIPS_STATE_DIR/assets.db" ] && [ ! -e "$SHIPS_STATE_DIR/flowdash.db" ]; then
        candidates=$(python /app/replica.py candidates "$LITESTREAM_REPLICA_URL")
        for source in $candidates; do
            restored=1
            for db in assets.db flowdash.db; do
                litestream restore -o "$SHIPS_STATE_DIR/$db" "$source/$db" || restored=
            done
            if [ -n "$restored" ]; then
                echo "restored from $source"
                break
            fi
            echo "could not restore from $source" >&2
            rm -f "$SHIPS_STATE_DIR"/assets.db* "$SHIPS_STATE_DIR"/flowdash.db*
        done
    fi
    python /app/replica.py prune "$LITESTREAM_REPLICA_URL" || true
    SHIPS_REPLICA_URL="$LITESTREAM_REPLICA_URL/$(date -u +%Y%m%dT%H%M%SZ)-$(od -An -N4 -tx1 /dev/urandom | tr -d ' \n')"
    export SHIPS_REPLICA_URL
    echo "replicating to $SHIPS_REPLICA_URL"
fi
if [ -n "${SHIPS_STATE_DIR:-}" ]; then
    python /app/init_state.py "$PROJECT"
fi
if [ -n "${LITESTREAM_REPLICA_URL:-}" ]; then
    exec litestream replicate -exec "$cmd"
fi
eval "exec $cmd"
