"""Measures the QLabs crosswalk asset: its length, its depth, which axis is
which, and what scaling one axis at a time does to it.

    python campus_scene.py quanser          # any built scene, left open
    python calibrate_crosswalk.py quanser   # draws, captures, measures

Only the length was ever measured (13.1 m, off a screenshot). Crossings
were scaled uniformly by road width / 13.1, which on a two-lane road shrank
them to half their depth as well as half their length, and every spacing
round a crossing -- the stop line behind it, where it sits off the junction
-- assumed a depth nobody had checked. This measures it from a capture,
against three markers at known positions, and prints the numbers.

The test pieces are left in the scene; rebuild it to clear them.
"""

import os
import sys
import time

import cv2
import numpy as np

from qvl.qlabs import QuanserInteractiveLabs
from qvl.free_camera import QLabsFreeCamera
from qvl.basic_shape import QLabsBasicShape
from qvl.spline_line import QLabsSplineLine
from qvl.crosswalk import QLabsCrosswalk

import concept_path  # noqa: F401  (puts ../Concept on the path)
from city_roads import GROUND_Z, ASPHALT, spline_segment
from calibrate_qlabs import empty_spot
import campus_scene

CAPTURE_WIDTH, CAPTURE_HEIGHT = 1600, 1200
CAMERA_HEIGHT = 45.0

# world offsets from the chosen origin, in metres
MARKERS = [(-8.0, -8.0), (28.0, -8.0), (-8.0, 18.0)]
TESTS = [   # label, centre, yaw, scale
    ("A  scale 1, yaw 0", (0.0, 0.0), 0.0, [1.0, 1.0, 1.0]),
    ("B  scale 1, yaw 90", (20.0, 0.0), 90.0, [1.0, 1.0, 1.0]),
    # First run: x 0.5 changed nothing and y 0.5 halved the depth, so the
    # length has to be on z. These two confirm it, and that it scales both ways.
    ("C  z 0.5 only, yaw 0", (0.0, 12.0), 0.0, [1.0, 1.0, 0.5]),
    ("D  z 1.5 only, yaw 0", (20.0, 12.0), 0.0, [1.0, 1.0, 1.5]),
]
WINDOW = (9.5, 5.0)        # half-size of the box each test is measured in
BIN_M = 0.1


def build(qlabs, origin):
    x0, y0 = float(origin[0]), float(origin[1])
    pad = QLabsSplineLine(qlabs)
    spline_segment(pad, [x0 - 12, y0 + 5], [x0 + 32, y0 + 5], 34.0, ASPHALT,
                   z=GROUND_Z + 0.005, configuration=QLabsSplineLine.LINEAR)
    marker = QLabsBasicShape(qlabs)
    for dx, dy in MARKERS:
        marker.spawn_degrees(location=[x0 + dx, y0 + dy, GROUND_Z + 0.3], rotation=[0, 0, 0],
                             scale=[1.2, 1.2, 0.5], configuration=marker.SHAPE_CUBE,
                             waitForConfirmation=True)
        marker.set_material_properties(color=[0.9, 0.05, 0.05], roughness=0.9, metallic=False)
    crosswalk = QLabsCrosswalk(qlabs)
    for _label, (dx, dy), yaw, scale in TESTS:
        crosswalk.spawn_degrees(location=[x0 + dx, y0 + dy, GROUND_Z + 0.035],
                                rotation=[0, 0, yaw], scale=scale, configuration=0,
                                waitForConfirmation=True)


def pixel_to_world(image):
    """Affine map from pixels to metres relative to the origin, from the
    three red markers. Which marker is which follows from their spacing."""
    b, g, r = cv2.split(image.astype(int))
    red = ((r > 150) & (g < 90) & (b < 90)).astype(np.uint8)
    count, _labels, stats, centres = cv2.connectedComponentsWithStats(red)
    blobs = sorted(range(1, count), key=lambda i: -stats[i, cv2.CC_STAT_AREA])[:3]
    if len(blobs) < 3:
        raise SystemExit(f"found {len(blobs)} of the 3 red markers -- is the camera over them?")
    pts = [centres[i] for i in blobs]
    d = {(i, j): np.linalg.norm(pts[i] - pts[j]) for i in range(3) for j in range(3) if i < j}
    far = max(d, key=d.get)                      # markers 1 and 2 are furthest apart
    m0 = ({0, 1, 2} - set(far)).pop()
    a, c = far
    m1, m2 = (a, c) if np.linalg.norm(pts[m0] - pts[a]) > np.linalg.norm(pts[m0] - pts[c]) else (c, a)
    src = np.float32([pts[m0], pts[m1], pts[m2]])
    dst = np.float32(MARKERS)
    return cv2.getAffineTransform(src, dst)


def measure(image, affine):
    b, g, r = cv2.split(image.astype(int))
    white = (r > 150) & (g > 150) & (b > 150)
    ys, xs = np.nonzero(white)
    world = (affine @ np.vstack([xs, ys, np.ones_like(xs)])).T
    results = []
    for label, (cx, cy), yaw, scale in TESTS:
        hx, hy = WINDOW if yaw == 0 else WINDOW[::-1]
        inside = world[(np.abs(world[:, 0] - cx) < hx) & (np.abs(world[:, 1] - cy) < hy)]
        if len(inside) < 50:
            results.append((label, None))
            continue
        # full extent: the thin rails at each end are part of the crossing
        ext_x = inside[:, 0].max() - inside[:, 0].min()
        ext_y = inside[:, 1].max() - inside[:, 1].min()
        # stripes: runs of white along the long axis, in bins no finer than
        # a pixel (about 5.6 cm here), or empty bins split a stripe in two
        along = inside[:, 0] if ext_x >= ext_y else inside[:, 1]
        bins = np.histogram(along, bins=np.arange(along.min(), along.max() + BIN_M, BIN_M))[0]
        filled = bins > bins.max() * 0.25
        widths = []
        run = 0
        for f in list(filled) + [False]:
            if f:
                run += 1
            elif run:
                widths.append(run * BIN_M)
                run = 0
        stripes = len(widths)
        results.append((label, (ext_x, ext_y, stripes, float(np.median(widths)) if widths else 0.0)))
    return results


def main():
    if len(sys.argv) < 2:
        raise SystemExit("usage: python calibrate_crosswalk.py <campus that is built>")
    name = sys.argv[1]
    _data, nodes, links, _junctions, _buildings = campus_scene.load(name)
    origin, clear = empty_spot(nodes, links, margin=60.0)
    print(f"Testing at ({origin[0]:.0f}, {origin[1]:.0f}), {clear:.0f} m from the nearest road.")

    qlabs = QuanserInteractiveLabs()
    if not qlabs.open("localhost"):
        raise SystemExit("Unable to connect to QLabs. Is the scene open?")
    build(qlabs, origin)
    camera = QLabsFreeCamera(qlabs)
    camera.spawn_degrees(location=[origin[0] + 10, origin[1] + 5, GROUND_Z + CAMERA_HEIGHT],
                         rotation=[0, 90, 0])
    camera.possess()
    camera.set_image_capture_resolution(CAPTURE_WIDTH, CAPTURE_HEIGHT)
    time.sleep(1.5)
    ok, image = camera.get_image()
    qlabs.close()
    if not ok or image is None:
        raise SystemExit("Capture failed.")

    os.makedirs("inspection_calibration", exist_ok=True)
    path = os.path.join("inspection_calibration", "crosswalk.png")
    cv2.imwrite(path, image)
    print(f"Wrote {path}\n")

    affine = pixel_to_world(image)
    print(f"{'test':24}{'along x':>9}{'along y':>9}{'stripes':>9}{'stripe w':>10}")
    for label, found in measure(image, affine):
        if found is None:
            print(f"{label:24}   nothing white found in its window")
            continue
        ext_x, ext_y, stripes, width = found
        print(f"{label:24}{ext_x:8.2f}m{ext_y:8.2f}m{stripes:9d}{width:9.2f}m")


if __name__ == "__main__":
    main()
