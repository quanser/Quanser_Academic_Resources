#!/usr/bin/env bash
# Run the ROS 2 pack/unpack sequence on the QArm SBC.
#
# Copies move_qarm_research.py to the SBC and runs it over SSH. Every argument
# other than --address is passed to the Python script, for example:
#   bash remote_command.sh --address 192.168.10.20 unpack --stop-on-stdin
#
# This script's stdin is forwarded to the SBC by ssh. With --stop-on-stdin the
# Python script keeps ROS 2 running until it reads "stop" (or end-of-file) on
# stdin; the GUI's "Close ROS Connection" button sends it. The exit code is the
# Python script's: 0 only when ROS 2 is verified stopped.

set -e

SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)

SBC_ADDRESS=192.168.10.20
SBC_USERNAME=root
REMOTE_PATH=/root
KEY=/home/nvidia/.ssh/sbc
LOCAL_SCRIPT="$SCRIPT_DIR/move_qarm_research.py"
SCRIPT_ARGS=()

while (($#)); do
    case "$1" in
        --address)
            if (($# < 2)); then
                echo "Error: --address requires an IP address" >&2
                exit 1
            fi
            SBC_ADDRESS=$2
            shift 2
            ;;
        *)
            SCRIPT_ARGS+=("$1")
            shift
            ;;
    esac
done

if ((${#SCRIPT_ARGS[@]} == 0)); then
    SCRIPT_ARGS=(--verbose)
fi

if [[ ! -f "$KEY" ]]; then
    echo "Error: SSH private key not found at $KEY" >&2
    exit 1
fi
if [[ ! -f "$LOCAL_SCRIPT" ]]; then
    echo "Error: $LOCAL_SCRIPT not found" >&2
    exit 1
fi

target="${SBC_USERNAME}@${SBC_ADDRESS}"
echo "Copying $(basename "$LOCAL_SCRIPT") to ${target}:${REMOTE_PATH}..."
scp -i "$KEY" "$LOCAL_SCRIPT" "${target}:${REMOTE_PATH}/" </dev/null

printf -v quoted_args '%q ' "${SCRIPT_ARGS[@]}"
remote_command="cd $(printf '%q' "$REMOTE_PATH") && python3 $(printf '%q' "$(basename "$LOCAL_SCRIPT")") ${quoted_args}"
echo "Executing $(basename "$LOCAL_SCRIPT") on the SBC with arguments: ${SCRIPT_ARGS[*]}"
rc=0
ssh -i "$KEY" "$target" "$remote_command" || rc=$?
if ((rc == 0)); then
    echo "SBC script finished: ROS 2 stopped"
else
    echo "SBC script finished with exit code $rc" >&2
fi
exit "$rc"
