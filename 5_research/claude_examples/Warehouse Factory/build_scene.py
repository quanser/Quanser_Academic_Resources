"""Build the warehouse manufacturing cell without running production.

Open QLabs in Open World > Warehouse first, then:

    python build_scene.py            # empty cell, robots idle
    python build_scene.py --dress    # adds parts on the belt and the put-away rack for renders
"""

import argparse
import math
import os
import sys
import time

from qvl.qlabs import QuanserInteractiveLabs

import layout as L
import scene
from parts import spawn_part
from robots import spawn_robots, stop_rt_models


def setup():
    """Build the static cell, spawn robots via MultiAgent, attach totes.

    Returns (qlabs, handles, robotsDict) with qlabs connected.
    """
    # QLabs ignores connections opened while robot RT models are running, so
    # stop any left over from a previous run before connecting.
    stop_rt_models()

    qlabs = QuanserInteractiveLabs()
    print("Connecting to QLabs...")
    if not qlabs.open("localhost"):
        print("Unable to connect to QLabs")
        sys.exit(1)
    if not qlabs.ping():
        print("QLabs accepted the connection but is not answering; restart QLabs and try again")
        sys.exit(1)
    print("Connected")

    qlabs.destroy_all_spawned_actors()
    handles = scene.build_static(qlabs)

    # a second connection for the tote mover thread; it must exist before the RT models start
    tote_qlabs = QuanserInteractiveLabs()
    if not tote_qlabs.open("localhost") or not tote_qlabs.ping():
        print("Unable to open the tote connection to QLabs")
        sys.exit(1)
    handles["tote_qlabs"] = tote_qlabs

    # Keep this connection open through MultiAgent. Once the QArm and QBot RT
    # models are running, QLabs accepts new connections but never answers them,
    # so a close-and-reopen here leaves every later call failing silently.
    print("Spawning robots through MultiAgent...")
    robotsDict = spawn_robots(qlabs)
    time.sleep(2.0)

    if not qlabs.ping():
        print("QLabs stopped responding after the robots were spawned")
        sys.exit(1)
    handles["totes"] = [scene.draw_tote(qlabs, i, (spec["location"][0], spec["location"][1], math.radians(spec["yaw"])))
                        for i, spec in enumerate(L.QBOT_SPAWNS)]

    return qlabs, handles, robotsDict


def dress(qlabs):
    """Parts for screenshots: a few on the belt and most of the put-away rack filled."""
    n = 900
    for k in range(4):
        x = L.LINE_START_X + 0.4 + k * 0.4
        spawn_part(qlabs, n, L.p(x, L.LINE_Y, L.BELT_TOP_Z + L.PART_SIZE / 2 + 0.01), k == 2)
        n += 1
    for slot in L.putaway_slots()[:7]:
        spawn_part(qlabs, n, slot, False)
        n += 1


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dress", action="store_true", help="add static parts for renders")
    args = parser.parse_args()

    os.system("cls")
    qlabs, handles, robotsDict = setup()
    if args.dress:
        dress(qlabs)
    for name, info in robotsDict.items():
        print(f"  {name}: {info}")
    handles["tote_qlabs"].close()
    qlabs.close()
    print("Done!")


if __name__ == "__main__":
    main()
