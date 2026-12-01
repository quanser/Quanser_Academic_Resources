"""Measures how long a QCar2 is at scale 1, so ambient cars can be sized to
a real car.

    python campus_scene.py quanser --no-cars   # any built scene, left open
    python calibrate_qcar.py quanser

The first ambient cars were spawned at scale 10 on the assumption that the
model is the 1:10 QCar's real size at scale 1. It is not -- at 10 they came
out several times the width of the road. This photographs one at scale 1
and one at scale 5 against three markers at known positions and prints
their measured length and width, then the scale that makes one 4.6 m long.

The cars and markers are left in the scene; rebuild it to clear them.
"""

import os
import sys
import time

import cv2
import numpy as np

from qvl.qlabs import QuanserInteractiveLabs
from qvl.free_camera import QLabsFreeCamera
from qvl.basic_shape import QLabsBasicShape
from qvl.qcar2 import QLabsQCar2

import concept_path  # noqa: F401  (puts ../Concept on the path)
from city_roads import GROUND_Z
from calibrate_qlabs import empty_spot
from calibrate_crosswalk import MARKERS, pixel_to_world
import campus_scene

TARGET_LENGTH_M = 4.6
CARS = [("scale 1", (4.0, 5.0), 1.0), ("scale 5", (18.0, 5.0), 5.0)]
WINDOW_M = 7.0
ACTOR_BASE = 900              # well clear of anything else in the scene


def main():
    if len(sys.argv) < 2:
        raise SystemExit("usage: python calibrate_qcar.py <campus that is built>")
    _data, nodes, links, _junctions, _buildings = campus_scene.load(sys.argv[1])
    (x0, y0), clear = empty_spot(nodes, links, margin=60.0)
    x0, y0 = float(x0), float(y0)
    print(f"Testing at ({x0:.0f}, {y0:.0f}), {clear:.0f} m from the nearest road.")

    qlabs = QuanserInteractiveLabs()
    if not qlabs.open("localhost"):
        raise SystemExit("Unable to connect to QLabs. Is the scene open?")
    marker = QLabsBasicShape(qlabs)
    for dx, dy in MARKERS:
        marker.spawn_degrees(location=[x0 + dx, y0 + dy, GROUND_Z + 0.3], rotation=[0, 0, 0],
                             scale=[1.2, 1.2, 0.5], configuration=marker.SHAPE_CUBE,
                             waitForConfirmation=True)
        marker.set_material_properties(color=[0.9, 0.05, 0.05], roughness=0.9, metallic=False)
    for i, (_label, (dx, dy), scale) in enumerate(CARS):
        car = QLabsQCar2(qlabs)
        where, rotation = [x0 + dx, y0 + dy, GROUND_Z], [0, 0, 0]
        car.spawn_id_degrees(actorNumber=ACTOR_BASE + i, location=where, rotation=rotation,
                             scale=[scale] * 3, configuration=0, waitForConfirmation=True)
        car.set_transform_and_request_state_degrees(
            location=where, rotation=rotation, enableDynamics=False, headlights=False,
            leftTurnSignal=False, rightTurnSignal=False, brakeSignal=False,
            reverseSignal=False, waitForConfirmation=True)

    camera = QLabsFreeCamera(qlabs)
    camera.spawn_degrees(location=[x0 + 10, y0 + 5, GROUND_Z + 45.0], rotation=[0, 90, 0])
    camera.possess()
    camera.set_image_capture_resolution(1600, 1200)
    time.sleep(1.5)
    ok, image = camera.get_image()
    qlabs.close()
    if not ok or image is None:
        raise SystemExit("Capture failed.")
    os.makedirs("inspection_calibration", exist_ok=True)
    path = os.path.join("inspection_calibration", "qcar.png")
    cv2.imwrite(path, image)
    print(f"Wrote {path}\n")

    affine = pixel_to_world(image)
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    # the car is dark and grey; grass and its shadows are green
    car_px = (hsv[:, :, 2] < 140) & (hsv[:, :, 1] < 90)
    ys, xs = np.nonzero(car_px)
    world = (affine @ np.vstack([xs, ys, np.ones_like(xs)])).T
    scales = []
    for label, (dx, dy), scale in CARS:
        inside = world[(np.abs(world[:, 0] - dx) < WINDOW_M) & (np.abs(world[:, 1] - dy) < WINDOW_M)]
        if len(inside) < 20:
            print(f"{label}: car not found in the capture")
            continue
        length = inside[:, 0].max() - inside[:, 0].min()
        width = inside[:, 1].max() - inside[:, 1].min()
        per_unit = length / scale
        scales.append(TARGET_LENGTH_M / per_unit)
        print(f"{label}: {length:.2f} m long, {width:.2f} m wide  ({per_unit:.2f} m per unit of scale)")
    if scales:
        print(f"\nScale for a {TARGET_LENGTH_M} m car: {np.mean(scales):.2f}")


if __name__ == "__main__":
    main()
