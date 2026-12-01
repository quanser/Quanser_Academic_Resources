"""Photographs one QLabs traffic light from above and from all four sides, to
settle which way its arm reaches and which way its lamps face at yaw 0.

    python campus_scene.py quanser             # any built scene, left open
    python calibrate_traffic_light.py quanser

Placing lights needs both. Facing was checked once, from road level, and
the arm never was: on the four-lane roads the arms turned out to reach
along the road toward the junction instead of out over the lanes. One
light at yaw 0, lit green, with a red marker on +x and a blue one on +y:

    top.png    -- straight down: the arm's direction against the markers
    from_+x.png, from_-x.png, from_+y.png, from_-y.png
               -- looking back at it from each side: lit lamps show which
                  side the heads face

The light and markers are left in the scene; rebuild it to clear them.
"""

import os
import sys
import time

import cv2

from qvl.qlabs import QuanserInteractiveLabs
from qvl.free_camera import QLabsFreeCamera
from qvl.basic_shape import QLabsBasicShape
from qvl.traffic_light import QLabsTrafficLight

import concept_path  # noqa: F401  (puts ../Concept on the path)
from city_roads import GROUND_Z
from calibrate_qlabs import empty_spot
import campus_scene

OUT_DIR = os.path.join("inspection_calibration", "traffic_light")
SIDE_DISTANCE = 14.0
SIDE_HEIGHT = 4.5


def main():
    if len(sys.argv) < 2:
        raise SystemExit("usage: python calibrate_traffic_light.py <campus that is built>")
    _data, nodes, links, _junctions, _buildings = campus_scene.load(sys.argv[1])
    (x0, y0), clear = empty_spot(nodes, links, margin=60.0)
    x0, y0 = float(x0), float(y0)
    print(f"Testing at ({x0:.0f}, {y0:.0f}), {clear:.0f} m from the nearest road.")

    qlabs = QuanserInteractiveLabs()
    if not qlabs.open("localhost"):
        raise SystemExit("Unable to connect to QLabs. Is the scene open?")

    marker = QLabsBasicShape(qlabs)
    for (dx, dy), colour in (((4.0, 0.0), [0.9, 0.05, 0.05]), ((0.0, 4.0), [0.05, 0.2, 0.9])):
        marker.spawn_degrees(location=[x0 + dx, y0 + dy, GROUND_Z + 0.3], rotation=[0, 0, 0],
                             scale=[1.0, 1.0, 0.6], configuration=marker.SHAPE_CUBE,
                             waitForConfirmation=True)
        marker.set_material_properties(color=colour, roughness=0.9, metallic=False)

    light = QLabsTrafficLight(qlabs)
    light.spawn_degrees(location=[x0, y0, GROUND_Z], rotation=[0, 0, 0], scale=[1, 1, 1],
                        configuration=0, waitForConfirmation=True)
    light.set_color(light.COLOR_GREEN)

    views = [
        ("top", [x0, y0, GROUND_Z + 18.0], [0, 90, 0]),
        ("from_+x", [x0 + SIDE_DISTANCE, y0, GROUND_Z + SIDE_HEIGHT], [0, 5, 180]),
        ("from_-x", [x0 - SIDE_DISTANCE, y0, GROUND_Z + SIDE_HEIGHT], [0, 5, 0]),
        ("from_+y", [x0, y0 + SIDE_DISTANCE, GROUND_Z + SIDE_HEIGHT], [0, 5, -90]),
        ("from_-y", [x0, y0 - SIDE_DISTANCE, GROUND_Z + SIDE_HEIGHT], [0, 5, 90]),
    ]
    camera = QLabsFreeCamera(qlabs)
    camera.spawn_degrees(location=views[0][1], rotation=views[0][2])
    camera.possess()
    camera.set_image_capture_resolution(1280, 960)
    os.makedirs(OUT_DIR, exist_ok=True)
    for name, where, rotation in views:
        camera.set_transform_degrees(location=where, rotation=rotation)
        time.sleep(1.0)
        ok, image = camera.get_image()
        if ok and image is not None:
            cv2.imwrite(os.path.join(OUT_DIR, f"{name}.png"), image)
            print(f"  wrote {name}.png")
        else:
            print(f"  {name}: capture failed")
    qlabs.close()


if __name__ == "__main__":
    main()
