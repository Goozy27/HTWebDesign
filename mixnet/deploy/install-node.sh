#!/usr/bin/env bash
#
# Install and start one mix node as a hardened systemd service on a
# Debian/Ubuntu server.  Run as root from the repository root:
#
#   sudo deploy/install-node.sh --name relay1 --port 9001 --advertise 203.0.113.10
#
# --advertise is the PUBLIC address other parties use to reach this node
# (its public IP, optionally :port).  On success the node's public info is
# written to ./<name>.pub.json — collect that file from every server and feed
# them all to `mixnet make-directory` to build the client's directory.json.
set -euo pipefail

NAME=""
PORT="9001"
ADVERTISE=""
while [ $# -gt 0 ]; do
  case "$1" in
    --name) NAME="$2"; shift 2 ;;
    --port) PORT="$2"; shift 2 ;;
    --advertise) ADVERTISE="$2"; shift 2 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
done

[ -n "$NAME" ] || { echo "error: --name is required" >&2; exit 2; }
[ -n "$ADVERTISE" ] || { echo "error: --advertise <public-ip>[:port] is required" >&2; exit 2; }
[ "$(id -u)" = "0" ] || { echo "error: run as root (sudo)" >&2; exit 2; }

REPO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
PREFIX=/opt/mixnet
CONF_DIR=/etc/mixnet

echo ">> installing prerequisites"
apt-get update -qq
apt-get install -y -qq python3 python3-venv python3-pip >/dev/null

echo ">> creating service user 'mixnet'"
id -u mixnet >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin mixnet

echo ">> installing package into $PREFIX/venv"
mkdir -p "$PREFIX" "$CONF_DIR"
python3 -m venv "$PREFIX/venv"
"$PREFIX/venv/bin/pip" install --quiet --upgrade pip
"$PREFIX/venv/bin/pip" install --quiet "$REPO_DIR"

CONFIG="$CONF_DIR/$NAME.json"
if [ -f "$CONFIG" ]; then
  echo ">> keeping existing key at $CONFIG"
else
  echo ">> generating node identity"
  "$PREFIX/venv/bin/python" -m mixnet keygen \
    --name "$NAME" \
    --listen "0.0.0.0:$PORT" \
    --advertise "$ADVERTISE" \
    --out "$CONFIG" \
    --pub-out "$REPO_DIR/$NAME.pub.json"
fi
chown -R mixnet:mixnet "$CONF_DIR"
chmod 600 "$CONFIG"

echo ">> installing systemd unit"
cp "$REPO_DIR/deploy/mixnode@.service" /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now "mixnode@$NAME"

if command -v ufw >/dev/null 2>&1; then
  echo ">> opening firewall port $PORT/tcp"
  ufw allow "$PORT/tcp" >/dev/null || true
fi

echo
echo "== node '$NAME' is running =="
systemctl --no-pager --lines=0 status "mixnode@$NAME" || true
echo
echo "Public info written to: $REPO_DIR/$NAME.pub.json"
echo "Copy that file off this server and combine all nodes with:"
echo "  mixnet make-directory relay1.pub.json relay2.pub.json relay3.pub.json --out directory.json"
