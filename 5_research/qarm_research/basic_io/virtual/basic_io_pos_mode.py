"""
basic_io_pos_mode.py
Basic I/O example for the QArm_Research in its four operating modes:

    0  Joint position        move_joint_positions        6 angles (rad)
    1  End effector position move_task_space             X, Y, Z (m); yaw, pitch, roll (rad)
    2  Joint speed           move_joint_velocities       6 joint speeds (rad/s)
    3  End effector speed    move_task_space_velocities  linear (m/s); angular (rad/s)

Commands come from a control window, which can also plot measured and
commanded values in real time. Run this file only; the window is built in
qarm_research_gui.py, which this script imports.

The arm I/O runs on its own thread (arm_loop). Every cycle it calls
qarm.read_write_std(), which reads the newest arm state and sends the current
command fields once. The main thread only keeps the window (and the optional
camera view) drawn, so slow drawing never delays the arm.

Optional extras, set below or on the command line:
    plots   real-time plots in the window (--scope / --no-scope)
    camera  RealSense colour stream (--camera / --no-camera)

Usage:
    python basic_io_pos_mode.py
    python basic_io_pos_mode.py --no-scope --camera

Needs PyQt6 and pyqtgraph, from 1_setup/requirements.txt.

NOTE: The operating mode is sent in element 0 of every command packet. The
stream interface must be built to honour that value at run time; one compiled
for a single mode via HIL Advanced settings will ignore the other modes.
"""

import argparse
import subprocess
import threading
import time

import numpy as np
from pal.products.qarm_research import QArm_Research, QArm_Research_RealSense
from qarm_research_gui import (
    ArmGUI, MODE_EE_POSITION, MODE_EE_SPEED, MODE_JOINT_POSITION,
    MODE_JOINT_SPEED, MODE_NAMES, describe, state_summary,
)

# ---- Settings --------------------------------------------------------------
QARM_IP = "192.168.3.35"
QARM_PORT = 18888
USE_SCOPE = True    # default; override with --scope / --no-scope
USE_CAMERA = False  # default; override with --camera / --no-camera
SIM_TIME = 120      # s before the example ends by itself

MAX_JOINT_VELOCITY = np.pi / 2  # rad/s, limit applied in every mode
MAX_JOINT_ACCELERATION = np.pi  # rad/s^2
HOME_POSITION = np.array([0, np.pi / 2, -np.pi / 2, np.pi, np.pi / 2, 0])  # rad
# End effector home: [x, y, z (m), yaw, pitch, roll (rad)], used by Home on the
# EE position tab. None = use the pose measured once the arm reaches
# HOME_POSITION at start-up, so both Home buttons go to the same place.
EE_HOME_POSE = None

JOINT_TOLERANCE = 0.1  # rad, joint position target reached
EE_POSITION_TOLERANCE = 0.01  # m, end effector position target reached
EE_ANGLE_TOLERANCE = 0.05  # rad, end effector orientation target reached

STREAM_INTERFACE = "QArm_Research_Stream_Interface.rt-win64"
QUARC_TARGET = "tcpip://localhost:17000"


# ---- Sending commands --------------------------------------------------------

def send_command(qarm, mode, values):
    """Switch the arm to `mode` and set the command for that mode.

    The values are sent on the next qarm.read_write_std() call.
    """
    if qarm.qarm_research_operating_mode != mode:
        # Never carry an old speed into a new mode.
        qarm.joint_velocity_commands = np.zeros(6)
        qarm.task_space_velocity_commands = np.zeros(6)
    qarm.qarm_research_operating_mode = mode

    max_vel = np.array([MAX_JOINT_VELOCITY])
    max_acc = np.array([MAX_JOINT_ACCELERATION])
    if mode == MODE_JOINT_POSITION:
        qarm.move_joint_positions(values, max_vel, max_acc)
    elif mode == MODE_EE_POSITION:
        qarm.move_task_space(values, max_vel, max_acc)
    elif mode == MODE_JOINT_SPEED:
        qarm.move_joint_velocities(values, max_vel, max_acc)
    elif mode == MODE_EE_SPEED:
        qarm.move_task_space_velocities(values, max_vel, max_acc)


def learn_ee_home(qarm, gui):
    """Store the measured end effector pose as the EE home pose."""
    pose = np.concatenate([qarm.task_space_linear_positions_measured,
                           qarm.task_space_angular_positions_measured])
    gui.set_ee_home(pose)
    print("EE home set from the measured pose:", describe(MODE_EE_POSITION, pose))


def hold_position(qarm):
    """Hold the arm where it is, in joint position mode."""
    send_command(qarm, MODE_JOINT_POSITION, qarm.joint_positions_measured.copy())


# ---- Reading the arm state ---------------------------------------------------

def target_reached(qarm, mode, target):
    """True once a joint or end effector position target has been reached."""
    if mode == MODE_JOINT_POSITION:
        error = np.abs(qarm.joint_positions_measured - target)
        return np.linalg.norm(error) < JOINT_TOLERANCE

    if mode == MODE_EE_POSITION:
        position_error = qarm.task_space_linear_positions_measured - target[:3]
        angle_error = qarm.task_space_angular_positions_measured - target[3:]
        angle_error = (angle_error + np.pi) % (2 * np.pi) - np.pi  # wrap
        return (np.linalg.norm(position_error) < EE_POSITION_TOLERANCE
                and np.max(np.abs(angle_error)) < EE_ANGLE_TOLERANCE)

    return False  # speed modes have no target


# ---- Arm thread ----------------------------------------------------------------

def arm_loop(qarm, gui, stop_event):
    """Exchange data with the arm and act on commands from the window.

    Runs on its own thread until stop_event is set. On the way out it holds
    the arm in place, so it is never left moving at a commanded speed.
    """
    try:
        if EE_HOME_POSE is not None:
            gui.set_ee_home(EE_HOME_POSE)
        send_command(qarm, MODE_JOINT_POSITION, HOME_POSITION)
        gui.set_mode(MODE_JOINT_POSITION)
        gui.set_status("Moving to home position", "run")
        print("Sent home position")
        target, target_mode = HOME_POSITION, MODE_JOINT_POSITION
        have_data = False
        collision_reported = False

        while not stop_event.is_set():
            # One exchange: read the newest arm state, send the current command.
            if qarm.read_write_std():
                have_data = True
                gui.sample(qarm)  # plot measured vs commanded values
            else:
                time.sleep(0.0005)  # nothing new yet; let the other thread run
                continue

            if qarm.collision_detected and not collision_reported:
                print("WARNING: collision detected.")
            collision_reported = bool(qarm.collision_detected)

            command = gui.take_command()
            if command is not None and command.is_stop:
                hold_position(qarm)
                gui.set_mode(MODE_JOINT_POSITION)
                gui.set_status("Stopped: holding position", "warn")
                print("STOP: holding current joint positions.")
                target = None
            elif command is not None:
                send_command(qarm, command.mode, command.values)
                gui.set_mode(command.mode)
                print("Sent", describe(command.mode, command.values))
                if command.mode in (MODE_JOINT_SPEED, MODE_EE_SPEED):
                    moving = np.any(command.values != 0)
                    gui.set_status("Moving at commanded speed" if moving
                                   else "Speed zero: holding", "run" if moving else "ok")
                    target = None
                else:
                    gui.set_status(f"Moving to target ({MODE_NAMES[command.mode]})", "run")
                    target, target_mode = command.values, command.mode

            if target is not None and target_reached(qarm, target_mode, target):
                print("Target reached.")
                print(state_summary(qarm))
                gui.set_status("Target reached", "ok")
                at_joint_home = (target_mode == MODE_JOINT_POSITION
                                 and np.allclose(target, HOME_POSITION))
                if at_joint_home and gui.ee_home_pose is None:
                    learn_ee_home(qarm, gui)
                target = None

        if have_data:
            stop_arm(qarm)
    finally:
        stop_event.set()  # if this thread fails, end the example too


def stop_arm(qarm, timeout=0.5):
    """Send a position hold a few times before the stream closes."""
    hold_position(qarm)
    deadline = time.time() + timeout
    sent = 0
    while sent < 3 and time.time() < deadline:
        if qarm.read_write_std():
            sent += 1
        time.sleep(0.001)
    if sent == 0:
        print("WARNING: could not send the exit hold command.")


# ---- Main thread: window and camera ----------------------------------------------

def run_io(qarm, use_scope, camera):
    stop_event = threading.Event()
    gui = ArmGUI(HOME_POSITION, stop_event, show_scope=use_scope)
    arm_thread = threading.Thread(target=arm_loop, args=(qarm, gui, stop_event))
    arm_thread.start()

    start = time.time()
    try:
        while not stop_event.is_set():
            gui.update(qarm)
            if camera is not None:
                show_camera(camera, stop_event)
            if time.time() - start > SIM_TIME:
                print("Simulation time elapsed.")
                stop_event.set()
            time.sleep(0.02)
    finally:
        stop_event.set()
        arm_thread.join(timeout=2)
        gui.close()
        if camera is not None:
            import cv2
            cv2.destroyAllWindows()


def show_camera(camera, stop_event):
    """Show one RealSense colour frame. Press q in that window to exit."""
    import cv2

    camera.read_RGB()
    cv2.imshow("Color Image", camera.imageBufferRGB)
    if cv2.waitKey(1) & 0xFF == ord("q"):
        stop_event.set()


# ---- Setup -------------------------------------------------------------------

def run_quarc(command):
    """Run QUARC with its diagnostics visible in the terminal."""
    print(f"Running: {' '.join(command)}", flush=True)
    subprocess.run(command)


def open_camera():
    """Open the RealSense camera, or return None if it is not available."""
    try:
        return QArm_Research_RealSense()
    except Exception as error:  # missing camera, driver or OpenCV
        print(f"Camera unavailable, continuing without it: {error}")
        return None


def main(use_scope=USE_SCOPE, use_camera=USE_CAMERA):
    qarm = None
    camera = None
    stream_started = False
    stop_command = [
        "quarc_run", "-q", "-Q", "-t", QUARC_TARGET, STREAM_INTERFACE, "-d", "/tmp"
    ]

    try:
        # run_quarc(stop_command)
        # run_quarc([
        #     "quarc_run", "-r", "-t", QUARC_TARGET, STREAM_INTERFACE, "-d", "/tmp",
        # ])
        # stream_started = True
        # time.sleep(2)
        # print("Stream interface running.")

        qarm = QArm_Research(ip_address=QARM_IP, driverPort=QARM_PORT)
        camera = open_camera() if use_camera else None
        run_io(qarm, use_scope, camera)
    except KeyboardInterrupt:
        print("Interrupted. Exiting...")
    finally:
        print("Example ended.")
        try:
            if qarm is not None:
                qarm.terminate()
        finally:
            try:
                if camera is not None:
                    camera.terminate()
            finally:
                if stream_started:
                    run_quarc(stop_command)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Control the QArm_Research in all four operating modes."
    )
    parser.add_argument(
        "--scope",
        action=argparse.BooleanOptionalAction,
        default=USE_SCOPE,
        help="plot measured and commanded values in the window (default: %(default)s)",
    )
    parser.add_argument(
        "--camera",
        action=argparse.BooleanOptionalAction,
        default=USE_CAMERA,
        help="show the RealSense colour stream (default: %(default)s)",
    )
    args = parser.parse_args()
    main(use_scope=args.scope, use_camera=args.camera)
