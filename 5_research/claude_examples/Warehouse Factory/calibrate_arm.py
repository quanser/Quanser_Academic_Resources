"""Measure where a QArm's gripper really goes for a given IK target, and test a widget pick.

Spawns one QArm (through MultiAgent) away from the cell, commands an IK target,
then sweeps beam sensors to find the gripper in the world. Finally drops a
widget at the measured grip point, closes the gripper, lifts and checks whether
the widget came with it. Clears the scene first.

    python calibrate_arm.py [--yaw 0] [--target 0.45 0 0.03]
"""

import argparse
import math
import time

import numpy as np

from qvl.qlabs import QuanserInteractiveLabs
from qvl.generic_sensor import QLabsGenericSensor
from qvl.qarm import QLabsQArm
from qvl.widget import QLabsWidget
from qvl.multi_agent import MultiAgent
from pal.products.qarm import QArm
from hal.products.qarm import QArmUtilities

import layout as L
from robots import stop_rt_models

BASE = [0.0, -3.0, 0.0]


def hold(arm, phi, grip, seconds):
    end = time.time() + seconds
    while time.time() < end:
        arm.read_write_std(phiCMD=phi, gprCMD=grip, baseLED=np.array([0, 0, 1], dtype=np.float64))
        time.sleep(0.01)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--yaw", type=float, default=0.0)
    parser.add_argument("--target", type=float, nargs=3, default=[0.45, 0.0, 0.03], help="IK target x y z (z 0.03 = part centre on the floor)")
    args = parser.parse_args()

    stop_rt_models()
    qlabs = QuanserInteractiveLabs()
    if not qlabs.open("localhost") or not qlabs.ping():
        print("QLabs is not answering")
        return
    qlabs.destroy_all_spawned_actors()

    spawns = MultiAgent([{"RobotType": "QArm", "Location": BASE, "Rotation": [0, 0, args.yaw], "ActorNumber": 0}])
    spawns.qlabs.close()
    hilPort = spawns.robotsDict["QA_0"]["hilPort"]
    time.sleep(2.0)

    arm = QArm(hardware=0, hilPort=hilPort)
    utils = QArmUtilities()
    ik = np.array(args.target, dtype=np.float64)
    _, phi = utils.inverse_kinematics(ik, 0, np.zeros(4))
    print("IK target", ik, "-> joints (deg)", np.round(np.degrees(phi), 1))

    # where the target should be in the world, using layout.ARM_FRAME_YAW_OFFSET
    a = math.radians(args.yaw + L.ARM_FRAME_YAW_OFFSET)
    expect = [BASE[0] + math.cos(a) * ik[0] - math.sin(a) * ik[1],
              BASE[1] + math.sin(a) * ik[0] + math.cos(a) * ik[1], BASE[2] + ik[2]]
    print("expected world point", np.round(expect, 3))

    hold(arm, phi, L.GRIPPER_OPEN, 4.0)
    print("joint error after 4 s (rad)", np.round(arm.measJointPosition[0:4] - phi, 3))

    # sweep beams through the expected point to find the gripper (QArm class 10)
    beam = QLabsGenericSensor(qlabs)
    beam.spawn_id_degrees(actorNumber=0, location=[0, 0, 5], rotation=[0, 0, 0], scale=[1, 1, 1])
    beam.set_beam_size(startDistance=0, endDistance=1.2, heightOrRadius=0.003, width=0.003)

    def cast(location, yaw):
        beam.set_transform_degrees(location=location, rotation=[0, 0, yaw], scale=[1, 1, 1])
        ok, hit, cls, _, dist = beam.test_beam_hit()
        return dist if hit and cls == QLabsQArm.ID_QARM else None

    lowest = None
    for k in range(0, 40):
        z = expect[2] - 0.15 + k * 0.01
        if z < 0.003:
            continue
        # beams along world x and world y through the expected point
        dx = cast([expect[0] - 0.6, expect[1], z], 0)
        dy = cast([expect[0], expect[1] - 0.6, z], 90)
        if (dx is not None and abs(expect[0] - 0.6 + dx - expect[0]) < 0.15) or \
           (dy is not None and abs(expect[1] - 0.6 + dy - expect[1]) < 0.15):
            lowest = z
            hx = None if dx is None else round(expect[0] - 0.6 + dx, 3)
            hy = None if dy is None else round(expect[1] - 0.6 + dy, 3)
            print(f"lowest gripper hit near target at z={z:.3f}  (x-beam face {hx}, y-beam face {hy})")
            break
    if lowest is None:
        print("no gripper found within 0.15 m of the expected point")

    # widget pick test: lift clear, let a widget settle at the target, then grip and lift
    up = ik + np.array([0, 0, 0.15])
    _, phi_up = utils.inverse_kinematics(up, 0, phi)
    hold(arm, phi_up, L.GRIPPER_OPEN, 3.0)
    QLabsWidget(qlabs).spawn(location=[expect[0], expect[1], expect[2] + 0.03], rotation=[0, 0, 0],
                             scale=[L.PART_SIZE] * 3, configuration=QLabsWidget.CYLINDER, color=[1, 0, 1],
                             properties="probe")
    time.sleep(1.5)
    beam.set_beam_size(startDistance=0, endDistance=1.2, heightOrRadius=0.01, width=0.01)

    def widget_span(axis_yaw, fixed):
        """z levels where a beam through the target hits the widget, plus the hit face."""
        found = []
        for z in np.arange(0.005, 0.6, 0.01):
            if axis_yaw == 0:
                loc = [expect[0] - 0.6, expect[1], z]
            else:
                loc = [expect[0], expect[1] - 0.6, z]
            beam.set_transform_degrees(location=loc, rotation=[0, 0, axis_yaw], scale=[1, 1, 1])
            r = beam.test_beam_hit_widget()
            if r[1]:
                found.append((round(z, 3), round(r[2] - 0.6, 3)))
        return found

    before = widget_span(0, None) or widget_span(90, None)
    print("widget before pick (z, face offset):", before[:1], "..", before[-1:])
    hold(arm, phi, L.GRIPPER_OPEN, 3.0)
    hold(arm, phi, L.GRIPPER_CLOSED, 1.5)
    print("joint error while gripping (rad)", np.round(arm.measJointPosition[0:4] - phi, 3),
          " gripper", np.round(arm.measJointPosition[4], 3))
    hold(arm, phi_up, L.GRIPPER_CLOSED, 3.0)
    after = widget_span(0, None) or widget_span(90, None)
    print("widget after lift (z, face offset):", after[:1], "..", after[-1:])
    if before and after:
        print("PICK OK" if after[0][0] > before[0][0] + 0.08 else "PICK FAILED (widget did not rise)")
    elif before and not after:
        print("widget no longer on the beam lines (knocked away or carried off-axis)")

    arm.terminate()
    beam.destroy()
    QLabsWidget(qlabs).destroy_all_spawned_widgets()
    stop_rt_models()
    qlabs.close()


if __name__ == "__main__":
    main()
