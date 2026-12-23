#!/usr/bin/env bash
# Network check for the QAR System Utility.
#
# Tests every link the GUI depends on:
#   1. QArm SBC reachable (ping)
#   2. SBC SSH port (used by the ROS 2 pack/unpack sequence)
#   3. SBC QArm driver port (the QUARC stream app connects to it)
#   4. QUARC target on the NVIDIA computer (quarc_run downloads/runs the model here)
#   5. Stream app port on the NVIDIA computer (the GUI connects here; only open
#      while the stream app is running)
#
# Usage:
#   bash network_test.sh [--sbc IP] [--quarc-host HOST] [--stream-port PORT]
#                        [--qarm-port PORT] [--target-port PORT]
# The GUI passes the values from config/qarm_settings.json.

SBC_ADDRESS=192.168.10.20
QUARC_HOST=localhost
STREAM_PORT=18888
QARM_PORT=18905
TARGET_PORT=17000

while (($#)); do
    case "$1" in
        --sbc)         SBC_ADDRESS=$2; shift 2 ;;
        --quarc-host)  QUARC_HOST=$2; shift 2 ;;
        --stream-port) STREAM_PORT=$2; shift 2 ;;
        --qarm-port)   QARM_PORT=$2; shift 2 ;;
        --target-port) TARGET_PORT=$2; shift 2 ;;
        *) echo "Unknown argument: $1" >&2; exit 2 ;;
    esac
done

FAILS=0
WARNS=0

pass() { echo "  PASS  $1"; }
fail() { echo "  FAIL  $1"; [[ -n "$2" ]] && echo "        -> $2"; FAILS=$((FAILS + 1)); }
warn() { echo "  WARN  $1"; [[ -n "$2" ]] && echo "        -> $2"; WARNS=$((WARNS + 1)); }

# TCP connect test using bash's /dev/tcp (no extra tools needed)
port_open() {
    timeout 3 bash -c "exec 3<>/dev/tcp/$1/$2" 2>/dev/null
}

echo "========================================"
echo "QAR System Utility - network check"
echo "Time:        $(date '+%F %T')"
echo "QArm SBC:    $SBC_ADDRESS"
echo "QUARC host:  $QUARC_HOST (stream port $STREAM_PORT)"
echo "========================================"

echo
echo "[QArm SBC]"
if ping -c 2 -W 2 "$SBC_ADDRESS" >/dev/null 2>&1; then
    pass "ping $SBC_ADDRESS"
else
    fail "ping $SBC_ADDRESS" "check the network cable / IP settings, and network.qarm_sbc_ip"
fi

if port_open "$SBC_ADDRESS" 22; then
    pass "SSH port 22 on $SBC_ADDRESS (ROS 2 pack/unpack)"
else
    fail "SSH port 22 on $SBC_ADDRESS (ROS 2 pack/unpack)" "SBC is off, SSH is disabled, or the IP is wrong"
fi

if port_open "$SBC_ADDRESS" "$QARM_PORT"; then
    pass "QArm driver port $QARM_PORT on $SBC_ADDRESS"
else
    fail "QArm driver port $QARM_PORT on $SBC_ADDRESS" \
         "the QArm service on the SBC is not listening; the stream app cannot reach the arm"
fi

echo
echo "[NVIDIA computer / QUARC]"
if port_open "$QUARC_HOST" "$TARGET_PORT"; then
    pass "QUARC target port $TARGET_PORT on $QUARC_HOST"
else
    fail "QUARC target port $TARGET_PORT on $QUARC_HOST" \
         "QUARC target service not running (quarc_run cannot start the stream app)"
fi

if port_open "$QUARC_HOST" "$STREAM_PORT"; then
    pass "Stream app port $STREAM_PORT on $QUARC_HOST (GUI connection)"
else
    warn "Stream app port $STREAM_PORT on $QUARC_HOST is closed" \
         "normal if the stream app is stopped; if it is running, the port in stream.uri does not match the model"
fi

echo
echo "========================================"
if ((FAILS == 0)); then
    echo "TEST RESULT: PASS ($WARNS warning(s))"
    exit 0
fi
echo "TEST RESULT: FAIL ($FAILS failure(s), $WARNS warning(s))"
exit 1
