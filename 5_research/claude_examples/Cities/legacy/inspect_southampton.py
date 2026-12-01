"""Flies a free camera to the spots in the Southampton scene most likely to
show a geometry problem, and saves a screenshot of each.

Run city_roads_southampton.py first to build the scene, leave QLabs open, then
run this. It spawns its own camera and captures; it never destroys anything,
so the scene is left exactly as it was.

    python inspect_southampton.py [output_dir]

The viewpoints are worked out from the scene data rather than hard-coded, so
they always frame the current worst cases -- the tightest curvature, the
sharpest junction, the most steeply angled crossing. That matters because the
failure modes here are specific and local: a ribbon that flaps where the road
changes direction, a spline that bulges off a bend, a zebra rotated out of
square. A general fly-through mostly shows the 95% that was never broken.
"""

import math
import os
import sys
import time

import cv2
import numpy as np

from qvl.qlabs import QuanserInteractiveLabs
from qvl.free_camera import QLabsFreeCamera

import concept_path  # noqa: F401  (puts ../Concept on the path)
from city_roads import (filleted_path, trim_polyline, self_intersects,
                        resample_polyline, point_at_distance, polyline_length)
import city_roads_southampton as scene

CAPTURE_WIDTH, CAPTURE_HEIGHT = 1280, 960
SETTLE_SECONDS = 0.6           # let the view redraw before grabbing the frame

# Spots that were reported broken, kept so a fix can be confirmed where it was
# actually seen to fail rather than only where the data says to look.
REPORTED = [
    (-134.3, 159.6, 37.9, 58.2, "reported: T junction",
     "far pavement continuous, and how far the road runs into the junction"),
    (-128.1, 259.1, 28, 90, "reported: T junction, top down",
     "nothing reaching past the through road's kerb into the pavement"),
    (437, 58, 75, 90, "reported: corner flap", "sidewalk spiking past the bend"),
    (104, 62, 62, 90, "reported: slight bend", "sidewalk flaring off the road"),
    (-96, 0, 45, 90, "reported: shallow kink", "wedges of asphalt past the kink"),
]


def catmull_rom(points, samples=8):
    """The smooth curve a CURVE spline draws through these points, sampled."""
    P = np.asarray(points, float)
    if len(P) < 3:
        return P
    ext = np.vstack([P[0] + (P[0] - P[1]), P, P[-1] + (P[-1] - P[-2])])
    p0, p1, p2, p3 = ext[:-3], ext[1:-2], ext[2:-1], ext[3:]
    t = np.arange(samples) / samples
    t2, t3 = t * t, t * t * t
    seg = 0.5 * ((2 * p1)[:, None, :]
                 + (-p0 + p2)[:, None, :] * t[None, :, None]
                 + (2 * p0 - 5 * p1 + 4 * p2 - p3)[:, None, :] * t2[None, :, None]
                 + (-p0 + 3 * p1 - 3 * p2 + p3)[:, None, :] * t3[None, :, None])
    return np.vstack([seg.reshape(-1, 2), P[-1][None, :]])


def furthest_from(curve, polyline):
    """(distance, point) of the curve's furthest departure from the polyline."""
    poly = np.asarray(polyline, float)
    a, b = poly[:-1], poly[1:]
    ab = b - a
    lengths = (ab * ab).sum(1)
    lengths[lengths < 1e-12] = 1e-12
    t = np.clip(((curve[:, None, :] - a[None, :, :]) * ab[None, :, :]).sum(2)
                / lengths[None, :], 0, 1)
    projected = a[None, :, :] + t[:, :, None] * ab[None, :, :]
    gaps = np.linalg.norm(curve[:, None, :] - projected, axis=2).min(1)
    worst = gaps.argmax()
    return gaps[worst], curve[worst]


def drawn_paths(link):
    """Every ribbon centreline this link contributes, as the builder makes it."""
    paths = []
    carriageway = trim_polyline(filleted_path(link["shape"], scene.CORNER_RADIUS),
                                 link["start_road_trim"], link["end_road_trim"])
    if carriageway:
        paths.append(carriageway)
    offset = link["width"] / 2 + scene.SIDEWALK_WIDTH / 2
    for side in (offset, -offset):
        path = filleted_path(link["shape"], scene.CORNER_RADIUS, offset=side)
        if self_intersects(path):
            continue
        trimmed = trim_polyline(path, link["start_trim"], link["end_trim"])
        if trimmed:
            paths.append(trimmed)
    return paths


def diagnostic_viewpoints(nodes, links, junctions, limit=12):
    """Where to point the camera, worst case first."""
    views = []

    # Where the drawn spline departs furthest from the path it was given.
    worst = (0.0, None)
    for link in links:
        for path in drawn_paths(link):
            sampled = resample_polyline(path, scene.RESAMPLE_STEP)
            if len(sampled) < 3:
                continue
            gap, where = furthest_from(catmull_rom(sampled), sampled)
            if gap > worst[0]:
                worst = (gap, where)
    if worst[1] is not None:
        views.append((worst[1][0], worst[1][1], 55, 90,
                      f"tightest curvature, spline departs {worst[0]:.2f} m",
                      "road or sidewalk bowing away from its true line"))

    # Sharpest junction: where carriageways overlap furthest past the node.
    sharp = (0.0, None)
    for node_id, junction in junctions.items():
        arms = junction["approaches"]
        for i in range(len(arms)):
            for k in range(i + 1, len(arms)):
                cosine = float(np.clip(np.dot(arms[i]["direction"],
                                               arms[k]["direction"]), -1, 1))
                angle = math.acos(cosine)
                if math.sin(angle) < 1e-6 or angle > math.radians(170):
                    continue
                wedge = ((arms[k]["width"] / 2 + arms[i]["width"] / 2 * cosine)
                         / math.sin(angle))
                if wedge > sharp[0]:
                    sharp = (wedge, node_id, math.degrees(angle))
    if sharp[1] is not None:
        node = nodes[sharp[1]]
        views.append((node["x"], node["y"], 60, 90,
                      f"sharpest junction, {sharp[2]:.0f} deg, {sharp[0]:.1f} m wedge",
                      "asphalt running on past the fork"))

    # The crossing on the most steeply angled road -- where a rotation error
    # in the zebra shows up largest.
    angled = (-1.0, None)
    for junction in junctions.values():
        for approach in junction["approaches"]:
            if not scene.crossing_here(junction, approach):
                continue
            reach = approach["trim"] + scene.CROSSWALK_OFFSET
            if approach["reach"] < reach + scene.CROSSING_CLEARANCE:
                continue
            heading = math.degrees(math.atan2(approach["direction"][1],
                                               approach["direction"][0]))
            skew = abs((heading + 45) % 90 - 45)      # 45 = furthest off-axis
            if skew > angled[0]:
                angled = (skew, point_at_distance(approach["outward_points"], reach),
                          heading)
    if angled[1] is not None:
        views.append((angled[1][0], angled[1][1], 40, 90,
                      f"crossing on a road at {angled[2]:.0f} deg",
                      "zebra square across the carriageway, not skewed"))

    # Close in on a junction corner, where the pavement now wraps round, and
    # on the arm whose zebra and give-way line sit closest together. Both are
    # small features that a 55 m frame reduces to a few pixels.
    corner_at = None
    for junction in junctions.values():
        pts = scene.kerb_corner_points(junction)
        if pts:
            corner_at = pts[0][0]              # (point, road direction)
            break
    if corner_at is not None:
        views.append((corner_at[0], corner_at[1], 14, 90, "kerb corner close-up",
                      "pavement wrapping the corner, no notch of grass"))

    tightest = None
    for junction in junctions.values():
        for approach in junction["minor"]:
            if not scene.crossing_here(junction, approach):
                continue
            gap = (scene.stop_line_reach(junction, approach)
                   - scene.crossing_reach(approach))
            if tightest is None or gap < tightest[0]:
                tightest = (gap, scene.point_at_distance(
                    approach["outward_points"], scene.crossing_reach(approach)))
    if tightest is not None:
        views.append((tightest[1][0], tightest[1][1], 20, 90,
                      "zebra and give-way line",
                      "zebra clear of the kerbs, give-way line behind it"))

    # A couple of the junctions with the most arms, which stack the most
    # geometry into one place.
    busiest = sorted(junctions.items(), key=lambda kv: -len(kv[1]["approaches"]))
    for node_id, junction in busiest[:2]:
        node = nodes[node_id]
        views.append((node["x"], node["y"], 55, 90,
                      f"{len(junction['approaches'])}-arm junction",
                      "sidewalks, kerbs and crossings meeting cleanly"))

    return (views + REPORTED)[:limit]


def capture(views, output_dir):
    qlabs = QuanserInteractiveLabs()
    print("Connecting to QLabs...")
    if not qlabs.open("localhost"):
        print("Unable to connect to QLabs. Is it running, with the scene built?")
        return False
    print("Connected")

    camera = QLabsFreeCamera(qlabs)
    camera.spawn_degrees(location=[views[0][0], views[0][1], views[0][2]],
                          rotation=[0, views[0][3], 0])
    camera.possess()
    if not camera.set_image_capture_resolution(CAPTURE_WIDTH, CAPTURE_HEIGHT):
        print("Could not set capture resolution; images may fail.")

    os.makedirs(output_dir, exist_ok=True)
    for index, (x, y, z, pitch, title, looking_for) in enumerate(views, start=1):
        # 90 looks straight down, which shows ribbon geometry without
        # perspective hiding half of it; a reported view keeps its own angle
        camera.set_transform_degrees(location=[x, y, z], rotation=[0, pitch, 0])
        time.sleep(SETTLE_SECONDS)
        ok, image = camera.get_image()
        if not ok or image is None:
            print(f"  {index}. FAILED to capture at ({x:.0f}, {y:.0f}, {z})")
            continue
        path = os.path.join(output_dir, f"{index:02d}_{_slug(title)}.png")
        cv2.imwrite(path, image)
        print(f"  {index}. ({x:7.1f}, {y:7.1f}, {z:3.0f}) pitch {pitch:.0f}  {title}")
        print(f"      look for: {looking_for}")
        print(f"      -> {path}")

    qlabs.close()
    return True


def _slug(text):
    keep = [c if c.isalnum() else "_" for c in text.lower()]
    return "".join(keep).strip("_")[:48]


def main():
    output_dir = sys.argv[1] if len(sys.argv) > 1 else "inspection"

    data = scene.load_data()
    nodes = data["nodes"]
    edges = scene.orient_edges(nodes, data["edges"])
    adjacency = scene.build_adjacency(nodes, edges)
    links = scene.build_links(nodes, edges, adjacency)
    junctions = scene.classify_junctions(nodes, links, adjacency)

    views = diagnostic_viewpoints(nodes, links, junctions)
    print(f"{len(views)} viewpoints chosen from the scene data:\n")
    capture(views, output_dir)
    print(f"\nDone. Screenshots in {os.path.abspath(output_dir)}")


if __name__ == "__main__":
    main()
