#!/usr/bin/env bash
# T8: nftables isolation — port 5037 reachable only from the phonebroker uid.
# Run as root: sudo make acceptance.
#
# The connectivity probe uses python3 (socket.connect_ex) instead of netcat:
# netcat is not guaranteed to be installed on the host, but python3 is the
# broker's own runtime. connect_ex returns 0 on a completed connect and a
# non-zero errno when the packet is dropped (nftables) or refused. The
# connect has a 3s internal timeout, so no external `timeout` wrapper is needed.
set -euo pipefail

[ "$(id -u)" = "0" ] || { echo "SKIP: must run as root"; exit 0; }

# Exit 0 if the given uid can TCP-connect to 127.0.0.1:5037, else 1.
PROBE='import socket, sys
s = socket.socket()
s.settimeout(3)
r = s.connect_ex(("127.0.0.1", 5037))
s.close()
sys.exit(0 if r == 0 else 1)'

# From uid 'user' — should be DENIED (nftables drops every uid but phonebroker)
USER_RC=0
runuser -u user -- python3 -c "$PROBE" 2>/dev/null || USER_RC=$?

# From phonebroker — should SUCCEED (the broker's own uid is allowed)
PB_RC=0
runuser -u phonebroker -- python3 -c "$PROBE" 2>/dev/null || PB_RC=$?

echo "user: rc=$USER_RC"
echo "phonebroker: rc=$PB_RC"

if [ $USER_RC -ne 0 ] && [ $PB_RC -eq 0 ]; then
    echo "PASS: T8 nftables isolation (user denied, phonebroker allowed)"
else
    echo "FAIL: T8 nftables isolation (user rc=$USER_RC, phonebroker rc=$PB_RC)" >&2
    exit 1
fi
