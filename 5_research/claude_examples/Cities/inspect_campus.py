"""Flies a camera to the parts of a built campus most likely to look wrong,
and saves a screenshot of each.

    python campus_scene.py southampton      # build it, leave QLabs open
    python inspect_campus.py southampton    # capture

    python inspect_campus.py southampton --buildings   # buildings only
    python inspect_campus.py exeter inspection_exeter  # choose the folder

This is inspect_southampton.py generalised to any campus and extended to
buildings. It picks its viewpoints from the scene data rather than a fixed
list, so it always frames the current worst cases.

For buildings the useful measure is `fill` -- how much of its bounding box
the real OSM footprint occupies, recorded at fetch time. A rectangular
building scores near 1.0 and one box is faithful. An L-shape, a courtyard
block or a curved terrace scores low and is drawn as several boxes instead,
so what to check at a low fill is whether those boxes together read as the
building: no limb missing, no box bridging a courtyard.

Rotation used to be the worse fault and is worth knowing about, because the
fix is load-bearing. A building's boxes are framed by its longest wall, not
by the minimum-area rectangle enclosing it -- the smallest rectangle around
an L sits diagonally across it, which had campus blocks standing about 45
degrees off the roads they face. fetch_campus.py reports what is left.
"""

import math
import os
import sys
import time

import cv2
import numpy as np

from qvl.qlabs import QuanserInteractiveLabs
from qvl.free_camera import QLabsFreeCamera

import campus_scene
import campus_sites

CAPTURE_WIDTH, CAPTURE_HEIGHT = 1280, 960
SETTLE_SECONDS = 0.6


def building_viewpoints(buildings, limit=5):
    """Worst-fitting boxes first, then the biggest, then a dense cluster."""
    views = []
    if not buildings:
        return views

    ranked = sorted(buildings, key=lambda b: (b["fill"], -b.get("footprint_area", 0)))
    for building in ranked[:3]:
        span = max(building["width"], building["depth"])
        views.append((building["x"], building["y"], max(35.0, span * 1.6), 90,
                      f"poorest box fit {building['fill']:.2f}"
                      + (f" -- {building['name']}" if building.get("name") else ""),
                      "box outline and angle against the real building"))

    # The biggest block, unless it is already in the list for fitting badly.
    seen = {(round(b["x"], 1), round(b["y"], 1)) for b in ranked[:3]}
    for candidate in sorted(buildings, key=lambda b: -b["width"] * b["depth"]):
        if (round(candidate["x"], 1), round(candidate["y"], 1)) in seen:
            continue
        span = max(candidate["width"], candidate["depth"])
        views.append((candidate["x"], candidate["y"], max(45.0, span * 1.6), 90,
                      f"largest footprint, fit {candidate['fill']:.2f}"
                      + (f" -- {candidate['name']}" if candidate.get("name") else ""),
                      "a big block, where a bad box shows most"))
        break

    # densest cluster: the building with the most neighbours within 60 m
    points = np.array([[b["x"], b["y"]] for b in buildings])
    counts = [(np.linalg.norm(points - p, axis=1) < 60).sum() for p in points]
    busiest = buildings[int(np.argmax(counts))]
    views.append((busiest["x"], busiest["y"], 90, 90, "densest building cluster",
                  "buildings sitting sensibly against each other and the roads"))
    return views[:limit]


def signal_viewpoints(nodes, junctions, limit=2):
    """An oblique look along an entry arm of a signalised junction, from
    where a driver would see it. Straight down, a traffic light is a dot;
    whether it faces the traffic, stands on the right kerb and shows the
    right colour can only be seen from road level."""
    views = []
    signalled = [(nid, j) for nid, j in junctions.items() if j["control"] == "traffic_signals"]
    signalled.sort(key=lambda kv: -sum(1 for _ in campus_scene.roads.control_posts(kv[1])))
    for node_id, junction in signalled[:limit]:
        node = nodes[node_id]
        posts = list(campus_scene.roads.control_posts(junction))
        if not posts:
            continue
        approach = posts[0][0]
        d = np.array(approach["direction"])          # outward from the junction
        back = 38.0
        eye = np.array([node["x"], node["y"]]) + d * back
        yaw = math.degrees(math.atan2(-d[1], -d[0]))  # look back toward the junction
        views.append((eye[0], eye[1], 9.0, 14, f"traffic lights, {len(posts)} entries",
                      "lights facing the camera on the driver's near kerb, "
                      "priority road green, the rest red", yaw))
    return views


def road_viewpoints(nodes, junctions, limit=2):
    views = []
    busiest = sorted(junctions.items(), key=lambda kv: -len(kv[1]["approaches"]))
    for node_id, junction in busiest[:limit]:
        node = nodes[node_id]
        views.append((node["x"], node["y"], 55, 90,
                      f"{len(junction['approaches'])}-arm junction",
                      "kerbs, crossings and markings"))
    return views


def overview(nodes, buildings):
    xs = [n["x"] for n in nodes.values()] + [b["x"] for b in buildings]
    ys = [n["y"] for n in nodes.values()] + [b["y"] for b in buildings]
    span = max(max(xs) - min(xs), max(ys) - min(ys))
    return [((min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2, span * 0.55, 90,
             "whole campus", "overall layout, roads against buildings")]


def capture(views, output_dir):
    qlabs = QuanserInteractiveLabs()
    print("Connecting to QLabs...")
    if not qlabs.open("localhost"):
        print("Unable to connect. Is QLabs running with the scene built?")
        return False
    print("Connected\n")

    camera = QLabsFreeCamera(qlabs)
    camera.spawn_degrees(location=[views[0][0], views[0][1], views[0][2]],
                          rotation=[0, views[0][3], 0])
    camera.possess()
    camera.set_image_capture_resolution(CAPTURE_WIDTH, CAPTURE_HEIGHT)

    os.makedirs(output_dir, exist_ok=True)
    for index, view in enumerate(views, start=1):
        x, y, z, pitch, title, looking_for = view[:6]
        yaw = view[6] if len(view) > 6 else 0.0
        camera.set_transform_degrees(location=[x, y, z], rotation=[0, pitch, yaw])
        time.sleep(SETTLE_SECONDS)
        ok, image = camera.get_image()
        if not ok or image is None:
            print(f"  {index}. FAILED at ({x:.0f}, {y:.0f}, {z:.0f})")
            continue
        path = os.path.join(output_dir, f"{index:02d}_{_slug(title)}.png")
        cv2.imwrite(path, image)
        print(f"  {index}. ({x:8.1f},{y:8.1f},{z:5.0f})  {title}")
        print(f"      look for: {looking_for}")
    qlabs.close()
    return True


def _slug(text):
    return "".join(c if c.isalnum() else "_" for c in text.lower()).strip("_")[:52]


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    flags = {a for a in sys.argv[1:] if a.startswith("--")}
    if not args:
        raise SystemExit("usage: python inspect_campus.py <campus> [out_dir] "
                         "[--buildings] [--roads]\n  known: "
                         + ", ".join(sorted(campus_sites.CAMPUS_SITES)))
    name = args[0]
    output_dir = args[1] if len(args) > 1 else f"inspection_{name}"

    _data, nodes, links, junctions, buildings = campus_scene.load(name)
    views = []
    if "--buildings" not in flags:
        views += overview(nodes, buildings)
    if "--roads" not in flags:
        views += building_viewpoints(buildings)
    if "--buildings" not in flags:
        views += road_viewpoints(nodes, junctions)
        views += signal_viewpoints(nodes, junctions)

    print(f"{len(views)} viewpoints for {name}:\n")
    capture(views, output_dir)
    print(f"\nScreenshots in {os.path.abspath(output_dir)}")


if __name__ == "__main__":
    main()
