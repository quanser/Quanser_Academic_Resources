"""Measures how QLabs actually draws a spline ribbon, against known geometry.

Several defects in the campus scenes have come down to the drawn ribbon
not matching the point list it was given -- flapping at direction changes,
overshooting on a tight circle, and a seam where two ribbons meet end to end.
Each was diagnosed by inference from screenshots. This measures it instead.

It spawns a handful of test shapes on an empty patch of the scene, captures
them from straight overhead, and prints what it asked for so the capture can
be measured against it. Nothing else in the scene is touched, and the test
shapes are spawned last so they can be cleared by rebuilding.

    python calibrate_qlabs.py <campus> [output_dir]

The scale bar is two markers a known distance apart. Their centres are
unambiguous however the renderer treats extents, so everything else in the
frame can be measured against them -- which is the point: length and width
are exactly what's in question, so they can't be assumed to calibrate with.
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

import concept_path  # noqa: F401  (puts ../Concept on the path)
from city_roads import GROUND_Z, ASPHALT, LANE_WHITE, SIDEWALK_COLOR, spline_segment, spline_path
import campus_roads as scene
import campus_sites

MARKER_SPACING = 60.0        # metres between the two scale markers
RIBBON_WIDTH = 6.0           # width asked for on every test ribbon
RIBBON_LENGTH = 60.0         # length asked for on the single-segment ribbon
CAPTURE_WIDTH, CAPTURE_HEIGHT = 1600, 1200


def empty_spot(nodes, links, margin=90.0):
    """A patch of ground with no road anywhere near it, to draw tests on."""
    xs = [n["x"] for n in nodes.values()]
    ys = [n["y"] for n in nodes.values()]
    road_points = np.array([p for link in links for p in link["shape"]], dtype=float)

    best, best_clear = None, -1.0
    for x in np.arange(min(xs) + margin, max(xs) - margin, 25.0):
        for y in np.arange(min(ys) + margin, max(ys) - margin, 25.0):
            here = np.array([x, y])
            # needs room for the whole test pattern, not just its centre
            clear = np.linalg.norm(road_points - here, axis=1).min()
            if clear > best_clear:
                best, best_clear = here, clear
    return best, best_clear


def build_tests(qlabs, origin):
    """Draws the test pattern. Every dimension here is what we ASKED for; the
    capture says what we got."""
    x0, y0 = float(origin[0]), float(origin[1])
    asked = []

    # Scale bar: two markers a known distance apart. Centres only.
    marker = QLabsBasicShape(qlabs)
    for dx in (0.0, MARKER_SPACING):
        marker.spawn_degrees(location=[x0 + dx, y0, GROUND_Z + 0.5],
                              rotation=[0, 0, 0], scale=[3, 3, 1],
                              configuration=marker.SHAPE_CUBE, waitForConfirmation=True)
        marker.set_material_properties(color=[0.9, 0.1, 0.1], roughness=0.8, metallic=False)
    asked.append(f"scale bar: two markers {MARKER_SPACING} m apart, centres at "
                 f"({x0:.1f},{y0:.1f}) and ({x0 + MARKER_SPACING:.1f},{y0:.1f})")

    # 1. One straight ribbon, two points. Tests length and width directly.
    ribbon = QLabsSplineLine(qlabs)
    spline_segment(ribbon, [x0, y0 + 25], [x0 + RIBBON_LENGTH, y0 + 25],
                    RIBBON_WIDTH, ASPHALT, z=GROUND_Z, configuration=QLabsSplineLine.LINEAR)
    asked.append(f"1. single segment, {RIBBON_LENGTH} m long, {RIBBON_WIDTH} m wide, "
                 f"from ({x0:.1f},{y0 + 25:.1f}) to ({x0 + RIBBON_LENGTH:.1f},{y0 + 25:.1f})")

    # 2. Two ribbons butted end to end at the midpoint. Tests whether a join
    #    leaves a seam, and how wide.
    half = RIBBON_LENGTH / 2
    for a, b in (([x0, y0 + 45], [x0 + half, y0 + 45]),
                 ([x0 + half, y0 + 45], [x0 + RIBBON_LENGTH, y0 + 45])):
        spline_segment(ribbon, a, b, RIBBON_WIDTH, SIDEWALK_COLOR,
                        z=GROUND_Z + 0.03, configuration=QLabsSplineLine.LINEAR)
    asked.append(f"2. two segments butted at ({x0 + half:.1f},{y0 + 45:.1f}) -- "
                 f"any gap there is a join seam")

    # 3. Same join, overlapped by 3 m instead of butted.
    for a, b in (([x0, y0 + 65], [x0 + half + 1.5, y0 + 65]),
                 ([x0 + half - 1.5, y0 + 65], [x0 + RIBBON_LENGTH, y0 + 65])):
        spline_segment(ribbon, a, b, RIBBON_WIDTH, SIDEWALK_COLOR,
                        z=GROUND_Z + 0.03, configuration=QLabsSplineLine.LINEAR)
    asked.append(f"3. same join overlapped by 3 m -- should have no seam")

    # 4. A multi-point path with one direction change, drawn CURVE, evenly
    #    spaced, exactly as the scene draws its roads.
    kink = [[x0, y0 + 90], [x0 + half, y0 + 90], [x0 + RIBBON_LENGTH, y0 + 100]]
    dense = []
    for i in range(len(kink) - 1):
        a, b = np.array(kink[i], float), np.array(kink[i + 1], float)
        steps = max(1, int(np.linalg.norm(b - a) / 3.0))
        dense.extend((a + (b - a) * t / steps).tolist() for t in range(steps))
    dense.append(kink[-1])
    spline_path(ribbon, dense, RIBBON_WIDTH, ASPHALT, z=GROUND_Z,
                 configuration=QLabsSplineLine.CURVE)
    asked.append(f"4. {len(dense)}-point path, evenly spaced ~3 m, CURVE, one "
                 f"direction change at ({x0 + half:.1f},{y0 + 90:.1f})")

    return asked


def main():
    if len(sys.argv) < 2:
        raise SystemExit("usage: python calibrate_qlabs.py <campus> [output_dir]\n"
                         "  known: " + ", ".join(sorted(campus_sites.CAMPUS_SITES)))
    output_dir = sys.argv[2] if len(sys.argv) > 2 else "inspection"

    data = scene.load_data(campus_sites.data_path(sys.argv[1]))
    nodes = data["nodes"]
    edges = scene.orient_edges(nodes, data["edges"])
    adjacency = scene.build_adjacency(nodes, edges)
    links = scene.build_links(nodes, edges, adjacency)

    origin, clearance = empty_spot(nodes, links)
    print(f"Drawing tests at ({origin[0]:.0f}, {origin[1]:.0f}); "
          f"nearest road is {clearance:.0f} m away.\n")

    qlabs = QuanserInteractiveLabs()
    print("Connecting to QLabs...")
    if not qlabs.open("localhost"):
        print("Unable to connect. Is QLabs running with the scene built?")
        return
    print("Connected\n")

    asked = build_tests(qlabs, origin)
    print("asked for:")
    for line in asked:
        print("   " + line)

    camera = QLabsFreeCamera(qlabs)
    camera.spawn_degrees(location=[origin[0] + MARKER_SPACING / 2, origin[1] + 55, 120],
                          rotation=[0, 90, 0])
    camera.possess()
    camera.set_image_capture_resolution(CAPTURE_WIDTH, CAPTURE_HEIGHT)
    time.sleep(1.0)
    ok, image = camera.get_image()

    os.makedirs(output_dir, exist_ok=True)
    if ok and image is not None:
        path = os.path.join(output_dir, "00_calibration.png")
        cv2.imwrite(path, image)
        print(f"\nWrote {path}")
    else:
        print("\nCapture failed.")
    qlabs.close()


if __name__ == "__main__":
    main()
