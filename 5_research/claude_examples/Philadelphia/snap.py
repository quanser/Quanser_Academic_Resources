"""Saves a picture from a free camera in the built scene.

    python snap.py hero                        # a named view from philly_scene.VIEWS
    python snap.py x y z pitch yaw [name]      # anywhere; z above ground, pitch + looks down
    python snap.py hero --size 1920 1080
    python snap.py hero --gamma 0.75           # brightness lift; 1 leaves the capture as is

The camera capture comes back much darker than QLabs draws the same view on
screen, as if it skips the viewport's exposure. Each picture is saved twice:
as captured (<name>_raw.png), and lifted by a gamma curve (<name>.png;
below 1 brightens the shadows and mid-tones without clipping the sky).

Pictures go in output/. The camera is left possessed, so the QLabs window
shows the same view for a full-resolution screenshot.
"""

import os
import sys
import time

import cv2
import numpy as np

import philly_scene
from philly_scene import GROUND_Z, VIEWS, QuanserInteractiveLabs, QLabsFreeCamera

DEFAULT_GAMMA = 0.65
OUTPUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "output")


def main():
    args = [a for a in sys.argv[1:]]
    size = (1280, 720)
    gamma = DEFAULT_GAMMA
    if "--gamma" in args:
        at = args.index("--gamma")
        gamma = float(args[at + 1])
        del args[at:at + 2]
    if "--size" in args:
        at = args.index("--size")
        size = (int(args[at + 1]), int(args[at + 2]))
        del args[at:at + 3]
    if args and args[0] in VIEWS:
        name = args[0]
        _d, _n, links, _j, _b = philly_scene.campus_scene.load(philly_scene.NAME)
        x, y, z, pitch, yaw = philly_scene.view_pose(links, name)
    else:
        x, y, z, pitch, yaw = (float(v) for v in args[:5])
        name = args[5] if len(args) > 5 else "custom"

    qlabs = QuanserInteractiveLabs()
    if not qlabs.open("localhost"):
        raise SystemExit("Unable to connect to QLabs")
    camera = QLabsFreeCamera(qlabs)
    camera.spawn_degrees(location=[x, y, GROUND_Z + z], rotation=[0, pitch, yaw])
    camera.possess()
    camera.set_image_capture_resolution(*size)
    time.sleep(1.5)
    ok, image = camera.get_image()
    qlabs.close()
    if not ok or image is None:
        raise SystemExit("No image came back")
    os.makedirs(OUTPUT, exist_ok=True)
    cv2.imwrite(os.path.join(OUTPUT, f"{name}_raw.png"), image)
    lut = (255.0 * (np.arange(256) / 255.0) ** gamma).clip(0, 255).astype(np.uint8)
    path = os.path.join(OUTPUT, f"{name}.png")
    cv2.imwrite(path, cv2.LUT(image, lut))
    print(f"Wrote {path}")


if __name__ == "__main__":
    main()
