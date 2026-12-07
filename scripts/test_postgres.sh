#!/usr/bin/env bash
# Run the asset store contract tests and the SQLAlchemy store's tests on a
# throwaway PostgreSQL server, bound to localhost and removed afterwards.
# Run it with `pixi run -e test-postgres test-postgres [pytest arguments]`.
set -euo pipefail

data=$(mktemp -d)
port=${FLOWDASH_TEST_POSTGRES_PORT:-55432}
trap 'pg_ctl -D "$data/db" -m immediate stop >/dev/null 2>&1 || true; rm -rf "$data"' EXIT

# A password, as a real server has, so the tests pass it on to other processes.
echo flowdash-test > "$data/pw"
initdb -D "$data/db" -U flowdash --auth=scram-sha-256 --pwfile="$data/pw" >/dev/null
export PGPASSWORD=flowdash-test
pg_ctl -D "$data/db" -l "$data/log" -o "-c listen_addresses=127.0.0.1 -p $port -k $data" -w start >/dev/null
createdb -h 127.0.0.1 -p "$port" -U flowdash flowdash_test

export FLOWDASH_TEST_DATABASE_URL="postgresql+psycopg://flowdash:flowdash-test@127.0.0.1:$port/flowdash_test"
pytest tests/test_sql_store.py "$@"
pytest tests/test_asset_store.py tests/test_save_conflicts.py tests/test_chats.py \
    tests/test_history.py -k "sql and not sqlite" "$@"
