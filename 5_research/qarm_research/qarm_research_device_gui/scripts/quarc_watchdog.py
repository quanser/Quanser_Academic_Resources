#!/usr/bin/env python3
"""QUARC model watchdog for the QAR System Utility.

Started by the GUI as a separate process (its own session / process group).
The GUI holds the write end of this process's stdin pipe and sends:

    arm      a QUARC model may be running; quit it if the GUI goes away
    disarm   the model has been quit cleanly; nothing to do on exit

When the GUI process ends for ANY reason (window closed, Ctrl+C, kill,
kill -9, crash, out-of-memory), the operating system closes the pipe, this
process reads end-of-file and, if armed, runs:

    quarc_run -q -Q -t <target_uri> <model file>

Because it runs in its own session, a Ctrl+C in the GUI's terminal does not
reach it, and SIGINT/SIGHUP/SIGTERM are ignored so it always gets to finish.

Usage (normally only by quarc_manager.py):
    quarc_watchdog.py --quarc-run quarc_run --target tcpip://localhost:17000
                      --model MODEL.rt-linux_qcar2 --log quarc_watchdog.log
"""

import argparse
import os
import signal
import subprocess
import sys
import time


def log(path, text):
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} [watchdog pid {os.getpid()}] {text}"
    try:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--quarc-run", required=True)
    ap.add_argument("--target", required=True)
    ap.add_argument("--model", required=True)
    ap.add_argument("--workdir", default=os.path.dirname(os.path.abspath(__file__)))
    ap.add_argument("--log", default=os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                  "quarc_watchdog.log"))
    ap.add_argument("--timeout", type=float, default=30.0)
    args = ap.parse_args()

    # Survive the signals that end the GUI so the cleanup always runs
    for sig in (signal.SIGINT, signal.SIGHUP, signal.SIGTERM):
        try:
            signal.signal(sig, signal.SIG_IGN)
        except (OSError, ValueError):
            pass

    parent = os.getppid()
    log(args.log, f"started for GUI pid {parent}, model {args.model}")
    armed = False
    try:
        for line in sys.stdin:          # blocks until the GUI writes or exits
            cmd = line.strip()
            if cmd == "arm":
                armed = True
            elif cmd == "disarm":
                armed = False
    except (OSError, ValueError):
        pass                            # pipe broke: same as end-of-file

    if not armed:
        log(args.log, "GUI exited, model already stopped: nothing to do")
        return 0

    log(args.log, "GUI exited while the model may be running: quitting it")
    cmd = [args.quarc_run, "-q", "-Q", "-t", args.target, args.model]
    try:
        res = subprocess.run(cmd, cwd=args.workdir, timeout=args.timeout,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        log(args.log, f"{' '.join(cmd)} -> exit code {res.returncode} {res.stdout.strip()}")
        return res.returncode
    except Exception as exc:
        log(args.log, f"{' '.join(cmd)} failed: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
