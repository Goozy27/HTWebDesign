#!/usr/bin/env bash
# Spin up a local 3-node mixnet plus the SOCKS5 client for hands-on testing.
#
#   ./run_local.sh
#   # then, in another terminal:
#   curl --socks5-hostname 127.0.0.1:1080 https://example.com
#
# Ctrl-C tears everything down.
set -euo pipefail
cd "$(dirname "$0")"

DIR="${1:-topology}"
HOPS="${HOPS:-3}"
BASE_PORT="${BASE_PORT:-9401}"
LISTEN="${LISTEN:-127.0.0.1:1080}"

if [ ! -f "$DIR/directory.json" ]; then
  echo ">> generating $HOPS-node topology in $DIR/"
  python -m mixnet gen-topology --count "$HOPS" --base-port "$BASE_PORT" --out-dir "$DIR"
fi

pids=()
cleanup() { echo; echo ">> stopping"; kill "${pids[@]}" 2>/dev/null || true; }
trap cleanup EXIT INT TERM

for i in $(seq 1 "$HOPS"); do
  echo ">> starting node$i"
  python -m mixnet node --config "$DIR/node$i.json" &
  pids+=($!)
done

sleep 1
echo ">> starting SOCKS5 client on $LISTEN"
python -m mixnet client --directory "$DIR/directory.json" --listen "$LISTEN" --hops "$HOPS" &
pids+=($!)

wait
