#!/usr/bin/env python3
"""
QArm Research Script - Automated ROS2 Launch and Stop

This script performs the following operations:
  1. Ensures the Docker container named "open_manipulator" is running.
  2. Detects the installed ROS2 distribution inside the container.
  3. Detects an optional workspace overlay setup script inside the container.
  4. Executes a ROS2 launch command inside the container for pack or unpack operations, optionally streaming output.
  5. Keeps ROS2 running until one of these happens:
       - a stop is requested: "stop" (or end-of-file) on stdin when run with
         --stop-on-stdin (the GUI's "Close ROS Connection" button), Ctrl+C or SIGTERM
       - the ros2 launch exits by itself
       - the optional --run-time limit is reached (default: no limit)
  6. Shuts ROS2 down and VERIFIES it stopped, so it cannot fight another
     application (the QUARC stream app) for the arm:
       a. SIGINT to the ros2 launch inside the container (graceful shutdown,
          lets ros2_control release the hardware), waiting up to 10 s
       b. docker stop (docker kill if that fails)
       c. checks the container is no longer running and that no ROS2 launch /
          ros2_control processes are left on the SBC itself
     Step 6 runs in a finally block: it also runs on errors, Ctrl+C, SIGTERM and
     when the SSH connection from the GUI drops (SIGHUP is ignored and output
     errors are swallowed so the script is not killed half way).

Exit code: 0 only when ROS2 is verified stopped; 2 if it may still be running.
The last line printed is ROS2_STOPPED_VERIFIED or ROS2_STOP_NOT_VERIFIED.

Usage:
  python move_qarm_research.py         # run unpack with output suppressed
  python move_qarm_research.py -v      # run unpack with verbose ROS2 output
  python move_qarm_research.py pack    # run pack action with output suppressed
  python move_qarm_research.py unpack  # run unpack action with output suppressed
  python move_qarm_research.py pack -v # run pack action with verbose output
  python move_qarm_research.py unpack --stop-on-stdin  # run until "stop" is read on stdin
  python move_qarm_research.py pack --run-time 15      # stop automatically after 15 s
  python move_qarm_research.py --command ls -la  # run a custom OS command
  python move_qarm_research.py -c echo Hello      # run a custom OS command
"""

import argparse
import builtins
import signal
import subprocess
import time
import sys
import os
import threading

CONTAINER_NAME = "open_manipulator"
LAUNCH_PATTERN = "ros2 launch open_manipulator_bringup"
# ROS2 processes that would hold the arm if left running on the SBC itself
HOST_ROS_PATTERN = "ros2 launch|ros2_control_node|controller_manager"
LOG_FILE = "/tmp/move_qarm_research.log"

STOP_REQUESTED = False


def print(*args, **kwargs):  # noqa: A001  (shadow builtin on purpose)
    """print() that never kills the script.

    When the GUI closes or the SSH link drops, stdout goes away and writes raise
    BrokenPipeError. Swallow that so the ROS2 shutdown still runs, and keep a
    copy of every line in LOG_FILE on the SBC."""
    try:
        with open(LOG_FILE, "a") as fh:
            builtins.print(time.strftime("%H:%M:%S"), *args, file=fh)
    except OSError:
        pass
    try:
        builtins.print(*args, **kwargs, flush=True)
    except (OSError, ValueError):
        pass


def install_signal_handlers():
    """Make sure the shutdown in main()'s finally block always gets to run."""
    signal.signal(signal.SIGHUP, signal.SIG_IGN)   # SSH session closed by the GUI

    def _stop(signum, _frame):
        global STOP_REQUESTED
        STOP_REQUESTED = True                      # end the wait loop, then clean up
    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)


def watch_stdin_for_stop():
    """Request a stop when "stop" or end-of-file is read on stdin.

    Used with --stop-on-stdin: the GUI keeps the SSH session's stdin open while
    ROS2 should run and writes "stop" when the user presses Close ROS Connection.
    End-of-file (GUI closed, SSH dropped) also stops ROS2."""
    def _reader():
        global STOP_REQUESTED
        try:
            for line in sys.stdin:
                if line.strip().lower() == "stop":
                    print("Stop received on stdin")
                    break
            else:
                print("stdin closed")
        except (OSError, ValueError):
            pass
        STOP_REQUESTED = True
    threading.Thread(target=_reader, daemon=True).start()


def _run(cmd, timeout=30):
    """Run a command quietly; return CompletedProcess or None."""
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                              stdin=subprocess.DEVNULL)
    except Exception as exc:
        print(f"  ({' '.join(cmd)} failed: {exc})")
        return None


def container_running(name):
    r = _run(["docker", "inspect", "-f", "{{.State.Running}}", name])
    if r is None:
        return None                  # unknown
    if r.returncode != 0:
        return False                 # container does not exist
    return r.stdout.strip() == "true"


def launch_running_in_container(name):
    r = _run(["docker", "exec", name, "pgrep", "-f", LAUNCH_PATTERN], timeout=10)
    return r is not None and r.returncode == 0 and r.stdout.strip() != ""


def host_ros_pids():
    r = _run(["pgrep", "-f", HOST_ROS_PATTERN], timeout=10)
    if r is None or r.returncode != 0:
        return []
    me = str(os.getpid())
    return [p for p in r.stdout.split() if p != me]


def shutdown_ros2(container_name, ros2_process=None, started_container=False):
    """Stop ROS2 and verify it is gone. Returns True only when verified."""
    print("Step 4: Shutting down ROS2 and verifying it has stopped...")

    # a. graceful: SIGINT to ros2 launch so it stops its nodes and releases the arm
    if container_running(container_name):
        _run(["docker", "exec", container_name, "pkill", "-INT", "-f", LAUNCH_PATTERN], timeout=10)
        deadline = time.time() + 10
        while time.time() < deadline and launch_running_in_container(container_name):
            time.sleep(0.5)
        if launch_running_in_container(container_name):
            print("  ros2 launch did not stop on SIGINT within 10 s; stopping the container")
        else:
            print("  ros2 launch stopped")

    # b. stop the container (this ends every process inside it)
    if container_running(container_name) is not False:
        r = _run(["docker", "stop", "-t", "10", container_name], timeout=40)
        if r is None or r.returncode != 0:
            print("  docker stop failed; trying docker kill")
            _run(["docker", "kill", container_name], timeout=20)

    # the local 'docker exec' client
    if ros2_process is not None and ros2_process.poll() is None:
        ros2_process.terminate()
        try:
            ros2_process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            ros2_process.kill()

    # c. ROS2 started directly on the SBC (outside Docker) would also hold the arm
    pids = host_ros_pids()
    if pids:
        print(f"  ROS2 processes running on the SBC itself: {' '.join(pids)}; stopping them")
        _run(["kill", "-INT"] + pids)
        time.sleep(3)
        pids = host_ros_pids()
        if pids:
            _run(["kill", "-KILL"] + pids)
            time.sleep(1)

    # verify
    running = container_running(container_name)
    left = host_ros_pids()
    if running is False and not left:
        print(f"  Verified: container '{container_name}' stopped, no ROS2 processes left")
        print("ROS2_STOPPED_VERIFIED")
        return True
    if running is None:
        print("  ERROR: could not query Docker; ROS2 may still be running")
    elif running:
        print(f"  ERROR: container '{container_name}' is still running")
    if left:
        print(f"  ERROR: ROS2 processes still running on the SBC: {' '.join(left)}")
    print("ROS2_STOP_NOT_VERIFIED")
    return False

def run_command(command, capture_output=False):
    """Run a shell command and optionally capture its output.

    This helper prints the command being executed, captures stdout/stderr when
    requested, and returns the completed process object.
    """
    try:
        print(f"Running command: {' '.join(command)}")
        if capture_output:
            result = subprocess.run(command, capture_output=True, text=True, timeout=30,
                                    stdin=subprocess.DEVNULL)
            print(f"Command result: returncode={result.returncode}")
            if result.stdout:
                print(f"Command stdout: {result.stdout.strip()}")
            if result.stderr:
                print(f"Command stderr: {result.stderr.strip()}")
            return result
        else:
            result = subprocess.run(command, timeout=30, stdin=subprocess.DEVNULL)
            return result
    except subprocess.TimeoutExpired:
        print(f"Command timed out: {' '.join(command)}")
        return None
    except FileNotFoundError:
        print(f"Command not found: {command[0]}")
        return None
    except Exception as e:
        print(f"Error running command {' '.join(command) if isinstance(command, list) else command}: {e}")
        return None

def stream_process_output(process):
    """Stream process output to the console.

    This reads lines from the subprocess stdout pipe and prints them live.
    """
    if process.stdout is None:
        return
    for line in iter(process.stdout.readline, ""):
        print(line, end="")
    process.stdout.close()

def find_ros2_setup(container_name):
    """Find the ROS2 setup script in the container.

    Checks common ROS2 distribution install paths and returns the first valid
    setup.bash path found.
    """
    ros2_distributions = ["jazzy", "iron", "humble", "galactic", "foxy", "noetic", "rolling"]

    for dist in ros2_distributions:
        setup_path = f"/opt/ros/{dist}/setup.bash"
        check_cmd = ["docker", "exec", container_name, "test", "-f", setup_path]

        try:
            result = subprocess.run(check_cmd, capture_output=True, stdin=subprocess.DEVNULL)
            if result.returncode == 0:
                print(f"Found ROS2 {dist} installation")
                return setup_path
        except:
            continue

    return None

def find_workspace_setup(container_name):
    """Find a ROS2 workspace overlay setup script in the container.

    If the ROS2 package lives in a workspace overlay, sourcing this setup script
    makes the package available to the ros2 CLI inside the container.
    """
    workspace_candidates = [
        "/root/ros2_ws/install/setup.bash",
        "/root/ros2_ws/install/local_setup.bash",
        "/ros2_ws/install/setup.bash",
        "/ros2_ws/install/local_setup.bash",
        "/home/ros2_ws/install/setup.bash",
        "/home/ros2_ws/install/local_setup.bash",
        "/workspace/ros2_ws/install/setup.bash",
        "/workspace/ros2_ws/install/local_setup.bash"
    ]

    for setup_path in workspace_candidates:
        check_cmd = ["docker", "exec", container_name, "test", "-f", setup_path]

        try:
            result = subprocess.run(check_cmd, capture_output=True, stdin=subprocess.DEVNULL)
            if result.returncode == 0:
                print(f"Found workspace setup: {setup_path}")
                return setup_path
        except:
            continue

    return None

def main():
    """Parse arguments and orchestrate the ROS2 Docker workflow.

    The entry-point handles optional custom commands, starts the Docker
    container if needed, sources the ROS2 environment, launches the requested
    pack/unpack ROS2 application, keeps it running until a stop is requested
    (or the launch exits / the optional time limit is reached), and then stops
    the container cleanly.
    """
    parser = argparse.ArgumentParser(description="Launch ROS2 inside Docker for pack/unpack operations with optional verbose output")
    parser.add_argument("action", nargs="?", default="unpack", choices=["pack", "unpack"], help="Action to perform: pack or unpack (default: unpack)")
    parser.add_argument("--verbose", "-v", action="store_true", help="Show ROS2 terminal output")
    parser.add_argument("--run-time", type=float, default=0.0,
                        help="Shut ROS2 down after this many seconds (default 0 = no limit, "
                             "run until a stop is requested or the launch exits)")
    parser.add_argument("--stop-on-stdin", action="store_true",
                        help="Shut ROS2 down when 'stop' or end-of-file is read on stdin "
                             "(used by the GUI's Close ROS Connection button)")
    parser.add_argument("--command", "-c", nargs=argparse.REMAINDER, help="Run a custom OS command instead of the ROS2 launch")
    args = parser.parse_args()
    install_signal_handlers()
    if args.stop_on_stdin:
        watch_stdin_for_stop()

    if args.command is not None and len(args.command) == 0:
        parser.error("--command requires a command to run")

    container_name = CONTAINER_NAME
    verbose = args.verbose
    action = args.action
    custom_command = args.command

    print("Starting QArm Research automation...")
    print("=" * 50)

    if custom_command:
        print("Running custom OS command instead of ROS2 launch...")
        print(f"Custom command: {' '.join(custom_command)}")
        result = run_command(custom_command)
        if result and result.returncode == 0:
            print("Custom command completed successfully")
            print("=" * 50)
            print("QArm Research automation complete!")
            sys.exit(0)
        else:
            print("Custom command failed")
            sys.exit(result.returncode if result else 1)

    # Step 1: Check if Docker container is running, start if needed
    # This ensures the container exists and is ready before running ROS2.
    print("Step 1: Ensuring Docker container is running...")

    # Check if container is running
    check_cmd = ["docker", "ps", "--filter", f"name={container_name}", "--format", "{{.Names}}"]
    check_result = run_command(check_cmd, capture_output=True)

    if check_result and check_result.returncode == 0:
        if container_name in check_result.stdout.strip():
            print(f"Container '{container_name}' is already running")
        else:
            print(f"Container '{container_name}' is not running. Starting it...")
            start_cmd = ["docker", "start", container_name]
            start_result = run_command(start_cmd, capture_output=True)

            if start_result and start_result.returncode == 0:
                print("Container started successfully")
                time.sleep(3)  # Give container time to fully initialize
            else:
                print(f"Failed to start container: {start_result.stderr if start_result else 'Unknown error'}")
                sys.exit(1)
    else:
        print("Failed to check container status")
        sys.exit(1)

    ros2_process = None
    output_thread = None
    verified = False
    try:
        # Step 1.5: Find ROS2 installation
        print("Step 1.5: Detecting ROS2 installation...")
        ros2_setup_path = find_ros2_setup(container_name)
        if not ros2_setup_path:
            print("Error: Could not find ROS2 installation in container")
            print("Please ensure ROS2 is installed in the container")
            return 1

        # Step 1.6: Find workspace overlay setup, if present
        print("Step 1.6: Detecting ROS2 workspace overlay...")
        workspace_setup_path = find_workspace_setup(container_name)
        if workspace_setup_path:
            print(f"Using workspace overlay: {workspace_setup_path}")
        else:
            print("No ROS2 workspace overlay detected; running only base ROS installation")

        if STOP_REQUESTED:
            print("Stop requested before ROS2 was launched; not launching")
            raise SystemExit
        # Step 2: Execute ROS2 command inside the running container
        print(f"Step 2: Launching ROS2 {action} application inside Docker container...")
        source_command = f"source {ros2_setup_path}"
        if workspace_setup_path:
            source_command += f" && source {workspace_setup_path}"
        launch_file = "omy_3m_pack.launch.py" if action == "pack" else "omy_3m_unpack.launch.py"
        # 'exec' makes ros2 launch replace bash, so the SIGINT in the shutdown
        # step reaches it directly
        source_command += f" && exec {LAUNCH_PATTERN} {launch_file}"
        ros2_cmd = ["docker", "exec", container_name, "bash", "-c", source_command]
        print(f"Running: {' '.join(ros2_cmd)}")

        if verbose:
            ros2_process = subprocess.Popen(ros2_cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                            stderr=subprocess.STDOUT, text=True, bufsize=1)
            output_thread = threading.Thread(target=stream_process_output,
                                             args=(ros2_process,), daemon=True)
            output_thread.start()
            print(f"ROS2 {action} application started successfully")
        else:
            ros2_process = subprocess.Popen(ros2_cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                            stderr=subprocess.DEVNULL)
            print(f"ROS2 {action} application started successfully (output suppressed)")

        # Step 3: keep ROS2 running until a stop is requested (stdin "stop",
        # Ctrl+C, SIGTERM), the launch exits by itself, or the optional time
        # limit is reached
        print("ROS2_LAUNCH_STARTED")
        if args.run_time > 0:
            print(f"Step 3: Running until stopped (at most {args.run_time:g} seconds)...")
        else:
            print("Step 3: Running until a stop is requested...")
        start_time = time.time()
        while True:
            if ros2_process.poll() is not None:
                print(f"ROS2 launch exited by itself (code {ros2_process.returncode})")
                break
            if STOP_REQUESTED:
                print("Stop requested: shutting ROS2 down")
                break
            if args.run_time > 0 and time.time() - start_time >= args.run_time:
                print("Run time reached")
                break
            time.sleep(0.1)
    except SystemExit:
        pass
    except Exception as exc:
        print(f"Error during ROS2 sequence: {exc}")
    finally:
        # Step 4 always runs: ROS2 must never be left driving the arm
        verified = shutdown_ros2(container_name, ros2_process)
        if output_thread is not None and output_thread.is_alive():
            output_thread.join(timeout=1)

    print("=" * 50)
    if verified:
        print("QArm Research automation complete! ROS2 is stopped.")
        return 0
    print("WARNING: ROS2 may still be running on the QArm. Do not start the QUARC "
          f"stream app until the '{container_name}' container is stopped.")
    return 2


if __name__ == "__main__":
    sys.exit(main() or 0)