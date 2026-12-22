#!/bin/sh
# Serve the ship traffic example with `flowdash serve`. Arguments are added to its command line.
#
# $SHIPS_STATE_DIR moves the SQLite databases (assets.db: the dashboards, reports and chats;
# flowdash.db: the usage ledger, audit log, user directory and OAuth tokens) out of the
# container's copy of the project, and $SHIPS_FILES_DIR (default: the state directory) the
# plain files: the project file the admin view edits and .flowdash/ (schedules). With
# $LITESTREAM_REPLICA_URL the databases are restored from the replica if it has them and
# replicated while the app runs.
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
    for db in assets.db flowdash.db; do
        litestream restore -if-db-not-exists -if-replica-exists "$SHIPS_STATE_DIR/$db"
    done
fi
if [ -n "${SHIPS_STATE_DIR:-}" ]; then
    python /app/init_state.py "$PROJECT"
fi
if [ -n "${LITESTREAM_REPLICA_URL:-}" ]; then
    exec litestream replicate -exec "$cmd"
fi
eval "exec $cmd"
