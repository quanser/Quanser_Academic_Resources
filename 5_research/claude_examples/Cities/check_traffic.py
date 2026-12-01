"""Checks that a campus's roads and cars agree about which way traffic runs.
No QLabs needed: it works from the same plan campus_scene.py builds.

    python check_traffic.py              # every fetched campus
    python check_traffic.py mathworks    # one

Exits non-zero if any check fails, so it can sit in front of a build.

What it looks for came out of MathWorks, where Route 9 is a divided road
and the scene had only its eastbound half. That half was drawn as the whole
road, so every car on it looked to be on the wrong side, and where the
extract cut it, it ran on round a bend into a two-way road as one link and
got cars facing both ways. So:

  mixed links      a link that is one-way along part of it and two-way along
                   the rest, which gets neither direction's cars or paint right
  one-way cars     a car on a one-way link facing against its travel
  two-way cars     a car on a two-way link on the wrong side of the centre
                   line for the site's convention
  dual tails       a one-way dead end running on from a merged dual road of
                   its own name, half the road's width and off its line

and, as a warning only, a long one-way road of several lanes on a major
route, which is how half a divided road looks when its twin is missing.
Genuine one-way streets look the same, so this one is for a person to judge.
"""

import contextlib
import io
import math
import os
import sys

import numpy as np

import campus_scene
import campus_sites
import ambient_traffic
import campus_roads as roads
from city_roads import filleted_path

HALF_ROAD_CLASSES = {"motorway", "trunk", "primary"}
HALF_ROAD_MIN_M = 150.0


def _nearest_on(path, p):
    """(nearest point, unit tangent there) on a polyline."""
    pts = np.asarray(path, dtype=float)
    a, b = pts[:-1], pts[1:]
    ab = b - a
    length = np.maximum((ab * ab).sum(1), 1e-12)
    t = np.clip(((p - a) * ab).sum(1) / length, 0.0, 1.0)
    near = a + t[:, None] * ab
    i = int(np.argmin(np.linalg.norm(near - p, axis=1)))
    return near[i], ab[i] / math.sqrt(length[i])


def _link_for(car, links):
    """The link a car stands on, its nearest point on it, and the
    raw edge under the car -- which says what the road is at that spot even
    where a link gets it wrong."""
    p = np.array([car["x"], car["y"]])
    best = None
    for link in links:
        path = filleted_path(link["shape"], roads.CORNER_RADIUS)
        near, tangent = _nearest_on(path, p)
        gap = float(np.linalg.norm(near - p))
        if gap <= link["width"] / 2 + 0.5 and (best is None or gap < best[0]):
            best = (gap, link, near, tangent)
    if best is None:
        return None
    _gap, link, near, _tangent = best
    edge = min(link["edges"], key=lambda e: float(np.linalg.norm(_nearest_on(e["points"], p)[0] - p)))
    return link, near, edge


def check(name):
    print(f"{name}:")
    # load() prints its own simplification report; keep only the verdicts
    with contextlib.redirect_stdout(io.StringIO()):
        _data, _nodes, links, junctions, _buildings = campus_scene.load(name)
    failures, warnings = [], []

    for link in links:
        flows = {bool(e.get("oneway")) for e in link["edges"]}
        if len(flows) > 1:
            failures.append(f"mixed link {link['start']} -> {link['end']}: one-way "
                            f"and two-way edges in one road")

    for car in ambient_traffic.plan_cars(name, links, junctions):
        found = _link_for(car, links)
        if found is None:
            continue                           # in a junction box
        link, near, edge = found
        heading = np.array([math.cos(math.radians(car["yaw"])),
                            math.sin(math.radians(car["yaw"]))])
        where = f"car at ({car['x']:.0f}, {car['y']:.0f}) yaw {car['yaw']:.0f}"
        road = edge.get("name") or "road"
        travel = edge.get("travel")
        if edge.get("oneway") and travel:
            _near, along_edge = _nearest_on(edge["points"], np.array([car["x"], car["y"]]))
            runs_u_to_v = travel[0] == edge["u"]
            if (float(np.dot(heading, along_edge)) > 0) != runs_u_to_v:
                failures.append(f"{where}: faces against one-way {road}")
            continue
        if all(e.get("oneway") for e in link["edges"]):
            continue
        offset = np.array([car["x"], car["y"]]) - near
        left_of_heading = heading[0] * offset[1] - heading[1] * offset[0] > 0
        if float(np.linalg.norm(offset)) > 0.3 and left_of_heading != roads.DRIVES_ON_LEFT:
            side = "left" if left_of_heading else "right"
            failures.append(f"{where}: on the {side} of {road}")

    degree = {}
    for link in links:
        for end in (link["start"], link["end"]):
            degree[end] = degree.get(end, 0) + 1
    merged_ends = {}
    for link in links:
        if any(e.get("merged_pair") for e in link["edges"]):
            for end in (link["start"], link["end"]):
                merged_ends.setdefault(end, set()).add(link["edges"][0].get("name"))
    for link in links:
        if not all(e.get("oneway") for e in link["edges"]):
            continue
        name_here = link["edges"][0].get("name")
        for start, end in ((link["start"], link["end"]), (link["end"], link["start"])):
            if degree.get(end) == 1 and name_here in merged_ends.get(start, ()):
                failures.append(f"dual tail {start} -> {end}: one-way {name_here} "
                                f"running on past its merged road")

        length = roads.polyline_length(link["shape"])
        lanes = max((e.get("lanes") or 1) for e in link["edges"])
        if (link["edges"][0]["highway"] in HALF_ROAD_CLASSES and lanes >= 2
                and length >= HALF_ROAD_MIN_M):
            warnings.append(f"{name_here or 'unnamed'} {link['start']} -> {link['end']}: "
                            f"{length:.0f} m of {lanes}-lane one-way "
                            f"{link['edges'][0]['highway']} -- half a divided road?")

    for line in failures:
        print(f"  FAIL  {line}")
    for line in warnings:
        print(f"  warn  {line}")
    if not failures:
        print("  ok")
    return not failures


def main():
    names = sys.argv[1:] or [n for n in sorted(campus_sites.CAMPUS_SITES)
                             if os.path.exists(campus_sites.data_path(n))]
    results = [check(name) for name in names]
    if not all(results):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
