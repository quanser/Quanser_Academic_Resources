"""Switch the QLabs view to one of the cell cameras:  python set_view.py overview|line|storage"""

import sys

from qvl.qlabs import QuanserInteractiveLabs
from qvl.free_camera import QLabsFreeCamera

import layout as L
from scene import CAMERA_IDS


def main():
    name = sys.argv[1] if len(sys.argv) > 1 else L.START_CAMERA
    if name not in CAMERA_IDS:
        print(f"Unknown view '{name}'. Choose from: {', '.join(CAMERA_IDS)}")
        return
    qlabs = QuanserInteractiveLabs()
    if not qlabs.open("localhost"):
        print("Unable to connect to QLabs")
        return
    cam = QLabsFreeCamera(qlabs)
    cam.actorNumber = CAMERA_IDS[name]
    cam.possess()
    qlabs.close()


if __name__ == "__main__":
    main()
