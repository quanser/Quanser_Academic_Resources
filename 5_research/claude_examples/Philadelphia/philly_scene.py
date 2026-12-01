"""Center City Philadelphia in QLabs, for promotional images.

    python fetch_philly.py                   # once, needs network
    python philly_scene.py                   # build it in QLabs (Open World, Plane)
    python philly_scene.py --view broad      # just move the camera
    python philly_scene.py --preview out.png # top-down map, no QLabs needed

The streets, kerbs, crosswalks, signals and OSM buildings come from the
Cities pipeline unchanged. What this adds:

- a crop to the few blocks a street-level camera sees, looking north up
  South Broad Street at City Hall. Towers taller than SKYLINE_MIN_HEIGHT_M
  are kept from the whole fetch, so the skyline behind is still there.
- City Hall, One and Two Liberty Place and Comcast Center built by hand
  (landmarks.py), in place of their OSM boxes.
- city colours: brick, limestone and glass instead of the campus palette,
  and paving instead of grass.
- a hero QCar on Broad Street, pedestrians on the crosswalks and sidewalks,
  and a free camera at the promo viewpoint.

Nothing moves except the pedestrians crossing; it is a set for a picture.
"""

import math
import os
import random
import sys

import numpy as np

import philly_site
import campus_scene
import campus_roads as roads
import ambient_traffic
import landmarks
from city_roads import GROUND_Z, point_at_distance, polyline_length

from qvl.qlabs import QuanserInteractiveLabs
from qvl.environment_outdoors import QLabsEnvironmentOutdoors
from qvl.free_camera import QLabsFreeCamera
from qvl.person import QLabsPerson
from qvl.qcar2 import QLabsQCar2

NAME = philly_site.NAME

# the blocks that get streets: Broad Street from Spruce up to City Hall, and
# a block or two either side (x east, y north, metres from City Hall)
CROP = (-300.0, 200.0, -520.0, 160.0)          # x min, x max, y min, y max
SKYLINE_MIN_HEIGHT_M = 60.0

PAVING = [0.42, 0.41, 0.39]
LOW_RISE = [[0.55, 0.30, 0.24], [0.62, 0.36, 0.27], [0.47, 0.27, 0.22],   # brick
            [0.78, 0.74, 0.64], [0.70, 0.66, 0.57], [0.84, 0.81, 0.73]]   # limestone
GLASS = [[0.45, 0.52, 0.58], [0.58, 0.63, 0.66], [0.36, 0.40, 0.45]]
HIGH_RISE = GLASS + [[0.72, 0.70, 0.64], [0.62, 0.58, 0.52],           # and stone towers
                     [0.58, 0.40, 0.30], [0.74, 0.64, 0.50]]            # brick and tan
HIGH_RISE_FROM_M = 45.0

PEOPLE_SEED = 1682                 # the year Penn landed
PEOPLE_ON_SIDEWALKS = 26
PEOPLE_PER_CROSSING = (0, 3)
PEOPLE_AREA = (-120.0, 60.0, -470.0, -60.0)    # around Broad, in view
PERSON_CONFIGURATIONS = range(6)

HERO_ACTOR = 0                     # ambient cars start at 100
BROAD = None                       # (centre, northward unit vector) of South Broad, set in main
# promo viewpoints: (x, y, z, pitch, yaw), pitch positive looks down
VIEWS = {
    # the hero car crossing Broad, side-on, City Hall behind it
    "hero": None,
    # just behind and left of the hero car driving up Broad (HERO_MODE "along")
    "hero_along": None,
    # low behind the hero car on South Broad, City Hall at the end of the street
    "broad": (-57.0, -333.0, 1.4, -8.0, None),
    # higher, from the middle of Broad at Walnut, for the whole tower
    "broad_high": (-60.0, -380.0, 12.0, -14.0, None),
    # down the axis from above Sansom
    "aerial": (-40.0, -330.0, 80.0, 6.0, None),
}


def _in(box, x, y):
    return box[0] <= x <= box[1] and box[2] <= y <= box[3]


def crop(data):
    """Keeps the streets in CROP, the buildings in it, and every tower tall
    enough to be skyline."""
    nodes = data["nodes"]
    inside = {k for k, n in nodes.items() if _in(CROP, n["x"], n["y"])}
    data["edges"] = [e for e in data["edges"] if e["u"] in inside and e["v"] in inside]
    used = {e["u"] for e in data["edges"]} | {e["v"] for e in data["edges"]}
    data["nodes"] = {k: n for k, n in nodes.items() if k in used}
    data["buildings"] = [b for b in data["buildings"]
                         if b.get("name") not in landmarks.REPLACES
                         and (_in(CROP, b["x"], b["y"])
                              or b["height"] >= SKYLINE_MIN_HEIGHT_M)]
    if data.get("control_points"):
        data["control_points"] = [p for p in data["control_points"]
                                  if _in(CROP, p["x"], p["y"])]
    return data


_load_data = roads.load_data
roads.load_data = lambda path: crop(_load_data(path))
# skyline towers stand well away from the cropped streets
campus_scene.BUILDING_MAX_ROAD_DISTANCE_M = 1000.0
campus_scene.GRASS = PAVING


def building_colour(index, building):
    palette = HIGH_RISE if building["height"] >= HIGH_RISE_FROM_M else LOW_RISE
    return palette[(index * 7 + int(building["x"])) % len(palette)]


# Facades get windows only where a street-level camera sees them: within
# FACADE_REACH_M of Broad's centreline, between Spruce and City Hall.
FACADE_REACH_M = 75.0
FACADE_Y = (-520.0, -60.0)
WINDOW_GLASS = [0.20, 0.25, 0.32]
STOREFRONT_M = 5.0
FLOOR_M = 3.8


def facade(shapes, part, height, colour, trim, glass_tower):
    """Windows for one box: a glass body, a masonry band at every floor
    wrapped round all four sides as a single shape, and piers up each face.
    A glass tower gets thin bands and widely spaced mullions instead."""
    x, y, w, d, angle = part["x"], part["y"], part["width"], part["depth"], part["angle"]
    band_h, pier_w, bay = (0.5, 0.35, 4.5) if glass_tower else (1.5, 0.9, 3.4)
    rough = 0.3 if glass_tower else 0.7
    shapes.add([x, y, GROUND_Z + height / 2], [0, 0, angle], [w, d, height],
               WINDOW_GLASS, roughness=0.15)
    shapes.add([x, y, GROUND_Z + 0.5], [0, 0, angle], [w + 0.4, d + 0.4, 1.0], trim)
    z = STOREFRONT_M
    while z < height - 1.0:
        shapes.add([x, y, GROUND_Z + z], [0, 0, angle], [w + 0.3, d + 0.3, band_h],
                   colour, roughness=rough)
        z += FLOOR_M
    shapes.add([x, y, GROUND_Z + height - 0.4], [0, 0, angle], [w + 0.7, d + 0.7, 0.8], trim)
    c, s_ = math.cos(math.radians(angle)), math.sin(math.radians(angle))
    pier_h = height - STOREFRONT_M
    pier_z = GROUND_Z + STOREFRONT_M + pier_h / 2
    for along, across, length, yaw in ((w, d, w, angle), (d, w, d, angle + 90)):
        n = max(1, int(length / bay))
        for side in (1, -1):
            for k in range(n + 1):
                t = -length / 2 + k * length / n
                # t runs along this face; the face sits `across/2` out from the centre
                if yaw == angle:
                    u, v = t, side * across / 2
                else:
                    u, v = side * across / 2, t
                px = x + u * c - v * s_
                py = y + u * s_ + v * c
                shapes.add([px, py, pier_z], [0, 0, yaw], [pier_w, 0.5, pier_h],
                           colour, roughness=rough)


def build_buildings(qlabs, buildings):
    """campus_scene's buildings in city colours, each capped with a
    cornice, and with windows where the camera can see them."""
    shapes = landmarks.Shapes(qlabs, first_id=2_000_000)
    centre, direction = BROAD
    detailed = 0
    for index, building in enumerate(buildings):
        height = building["height"]
        colour = building_colour(index, building)
        trim = [c * 0.8 for c in colour]
        offset = np.array([building["x"], building["y"]]) - centre
        near = (abs(offset[0] * direction[1] - offset[1] * direction[0]) < FACADE_REACH_M
                and FACADE_Y[0] <= building["y"] <= FACADE_Y[1])
        detailed += near
        for part in campus_scene.building_parts(building):
            if near:
                facade(shapes, part, height, colour, trim, colour in GLASS)
                continue
            shapes.add([part["x"], part["y"], GROUND_Z + height / 2], [0, 0, part["angle"]],
                       [part["width"], part["depth"], height], colour, roughness=0.6)
            shapes.add([part["x"], part["y"], GROUND_Z + height - 0.4], [0, 0, part["angle"]],
                       [part["width"] + 0.6, part["depth"] + 0.6, 0.8], trim, roughness=0.7)
    shapes.finish()
    print(f"  {shapes.count} shapes, {detailed} buildings with windows")


campus_scene.build_buildings = build_buildings


# ---------------------------------------------------------------------------
# Broad Street, the hero car and the camera
# ---------------------------------------------------------------------------

def link_name(link):
    return link["edges"][0].get("name") or ""


def broad_axis(links):
    """A point on South Broad's centreline near the camera, and its
    northward heading in degrees, from the road as built."""
    points = np.array([p[:2] for link in links if link_name(link) == "South Broad Street"
                       and link["width"] > 15 for p in link["shape"]])
    # least-squares line through the centreline points, pointing north
    centre = points.mean(axis=0)
    _, _, vt = np.linalg.svd(points - centre)
    direction = vt[0] if vt[0][1] > 0 else -vt[0]
    return centre, direction


def along_broad(links, y):
    """The centreline point of South Broad at northing y, and the unit
    vectors along it (north) and to its right (east)."""
    centre, d = broad_axis(links)
    at = centre + d * ((y - centre[1]) / d[1])
    return at, d, np.array([d[1], -d[0]])


# "crossing": the hero car drives across Broad on HERO_STREET, side-on to a
# camera on South Broad looking north. "along": it drives up Broad toward
# City Hall with the camera behind it.
HERO_MODE = os.environ.get("PHILLY_HERO", "crossing")
HERO_STREET = os.environ.get("PHILLY_STREET", "Walnut Street")
# which way each one-way cross street runs, along the grid's east
ONE_WAY_EAST = {"Chestnut Street": 1, "Walnut Street": -1, "Sansom Street": -1}
HERO_PAST_BROAD_M = -2.5           # past Broad's centreline (negative: not there yet, so right of the tower)
CAMERA_BACK_M = 11.0               # camera south of the cross street's centreline
CAMERA_SIDE_M = -2.0               # and this far east of Broad's (negative: west)

HERO_Y = -318.0                    # "along": where on Broad
HERO_LANE = 1.5                    # lanes right of the yellow line


def crossing(links, street):
    """Where `street` crosses South Broad, and its direction of travel."""
    centre, north = broad_axis(links)
    east = np.array([north[1], -north[0]])
    # length-weighted mean direction of the street's segments near Broad,
    # each turned to point east; a line fitted through the points was pulled
    # off by Walnut's jog a few blocks west
    total, mids, weights = np.zeros(2), [], []
    for link in links:
        if link_name(link) != street:
            continue
        shape = np.array([p[:2] for p in link["shape"]], dtype=float)
        for p0, p1 in zip(shape[:-1], shape[1:]):
            mid_point = (p0 + p1) / 2
            if abs((mid_point - centre) @ east) > 120:
                continue
            seg = p1 - p0
            if seg @ east < 0:
                seg = -seg
            total += seg
            mids.append(mid_point)
            weights.append(np.linalg.norm(seg))
    if not mids:
        raise SystemExit(f"{street} does not cross Broad in the cropped scene")
    travel = total / np.linalg.norm(total) * ONE_WAY_EAST.get(street, 1)
    mid = np.average(np.array(mids), axis=0, weights=weights)
    # Broad:  centre + a*north;  street:  mid + b*travel
    a, _b = np.linalg.solve(np.column_stack([north, -travel]), mid - centre)
    return centre + a * north, travel, north


def hero_pose(links):
    if HERO_MODE == "along":
        at, d, right = along_broad(links, HERO_Y)
        pos = at + right * (21.0 / 6) * HERO_LANE
        return pos, math.degrees(math.atan2(d[1], d[0]))
    at, travel, _north = crossing(links, HERO_STREET)
    pos = at + travel * HERO_PAST_BROAD_M
    return pos, math.degrees(math.atan2(travel[1], travel[0]))


def hero_car(qlabs, links):
    """The hero QCar, headlights on, at hero_pose."""
    pos, yaw = hero_pose(links)
    car = QLabsQCar2(qlabs)
    location = [float(pos[0]), float(pos[1]), GROUND_Z]
    car.spawn_id_degrees(actorNumber=HERO_ACTOR, location=location, rotation=[0, 0, yaw],
                         scale=[1, 1, 1], configuration=0, waitForConfirmation=True)
    car.set_transform_and_request_state_degrees(
        location=location, rotation=[0, 0, yaw], enableDynamics=False, headlights=True,
        leftTurnSignal=False, rightTurnSignal=False, brakeSignal=False,
        reverseSignal=False, waitForConfirmation=True)
    return pos, yaw


def view_pose(links, view):
    """(x, y, z, pitch, yaw) for a named view; z is above the ground."""
    if view == "hero_along" or (view == "hero" and HERO_MODE == "along"):
        pos, yaw = hero_pose(links)
        _at, d, right = along_broad(links, HERO_Y)
        eye = pos - d * 7.0 - right * 2.2
        return float(eye[0]), float(eye[1]), 1.1, -4.0, yaw + 4.0
    if view == "hero":
        # low on Broad, south of the crossing, looking up Broad at the tower
        at, _travel, north = crossing(links, HERO_STREET)
        east = np.array([north[1], -north[0]])
        eye = at - north * CAMERA_BACK_M + east * CAMERA_SIDE_M
        yaw = math.degrees(math.atan2(north[1], north[0]))
        return float(eye[0]), float(eye[1]), 0.9, -9.0, yaw
    x, y, z, pitch, yaw = VIEWS[view]
    if yaw is None:
        # straight up Broad at the tower
        _at, d, _right = along_broad(links, y)
        yaw = math.degrees(math.atan2(d[1], d[0]))
    return x, y, z, pitch, yaw


def place_camera(qlabs, links, view):
    x, y, z, pitch, yaw = view_pose(links, view)
    camera = QLabsFreeCamera(qlabs)
    camera.spawn_degrees(location=[x, y, GROUND_Z + z], rotation=[0, pitch, yaw])
    camera.possess()
    return camera


# ---------------------------------------------------------------------------
# Pedestrians
# ---------------------------------------------------------------------------

def spawn_person(person, x, y, heading, rng):
    return person.spawn_degrees(location=[x, y, GROUND_Z + 1.0], rotation=[0, 0, heading],
                                scale=[1, 1, 1], configuration=rng.choice(PERSON_CONFIGURATIONS),
                                waitForConfirmation=True)


def build_people(qlabs, links, junctions, walk=True):
    """People waiting at and walking over the crosswalks near Broad, and
    strolling the sidewalks. Crossers are sent to the far kerb once, so a
    picture taken in the first half minute catches them mid-stride."""
    rng = random.Random(PEOPLE_SEED)
    count = 0
    walkers = []
    for junction in junctions.values():
        for approach, pos, heading in roads.crossings(junction):
            if not _in(PEOPLE_AREA, pos[0], pos[1]):
                continue
            across = math.radians(heading + 90)
            a = np.array([math.cos(across), math.sin(across)])
            half = approach["width"] / 2 + 1.0
            for _ in range(rng.randint(*PEOPLE_PER_CROSSING)):
                side = rng.choice((1, -1))
                start = np.array(pos[:2]) + a * side * rng.uniform(-half, half)
                start += np.array([math.cos(math.radians(heading)),
                                   math.sin(math.radians(heading))]) * rng.uniform(-0.8, 0.8)
                facing = heading + 90 if side < 0 else heading - 90
                person = QLabsPerson(qlabs)
                spawn_person(person, start[0], start[1], facing, rng)
                walkers.append((person, start - a * side * 2 * half))
                count += 1

    runs = [run for link in links for side in (1, -1) for run in link["walk_runs"][side]
            if len(run) >= 2 and polyline_length(run) > 10]
    runs = [run for run in runs if any(_in(PEOPLE_AREA, p[0], p[1]) for p in run)]
    placed = 0
    attempts = 0
    while runs and placed < PEOPLE_ON_SIDEWALKS and attempts < 500:
        attempts += 1
        run = rng.choice(runs)
        length = polyline_length(run)
        s = rng.uniform(0, length)
        p = point_at_distance(run, s)
        if not _in(PEOPLE_AREA, p[0], p[1]):
            continue
        q = point_at_distance(run, min(length, s + 1.0))
        heading = math.degrees(math.atan2(q[1] - p[1], q[0] - p[0]))
        forward = rng.random() < 0.5
        if not forward:
            heading += 180
        person = QLabsPerson(qlabs)
        spawn_person(person, p[0], p[1], heading, rng)
        if rng.random() < 0.6:
            end = point_at_distance(run, max(0.0, min(length, s + (30 if forward else -30))))
            walkers.append((person, np.array(end[:2])))
        placed += 1
        count += 1

    if walk:
        for person, target in walkers:
            person.move_to(location=[float(target[0]), float(target[1]), GROUND_Z + 1.0],
                           speed=QLabsPerson.WALK, waitForConfirmation=False)
    return count


# ---------------------------------------------------------------------------

def main():
    if "--preview" in sys.argv:
        where = sys.argv[sys.argv.index("--preview") + 1]
        cx, cy = (CROP[0] + CROP[1]) / 2, (CROP[2] + CROP[3]) / 2
        span = max(CROP[1] - CROP[0], CROP[3] - CROP[2]) / 2 + 40
        campus_scene.preview(NAME, where, (cx, cy, span))
        return
    view = sys.argv[sys.argv.index("--view") + 1] if "--view" in sys.argv else "hero"

    data, nodes, links, junctions, buildings = campus_scene.load(NAME)
    global BROAD
    BROAD = broad_axis(links)
    print(f"  {len(links)} road links, {len(junctions)} junctions, "
          f"{len(buildings)} buildings")

    qlabs = QuanserInteractiveLabs()
    print("Connecting to QLabs...")
    if not qlabs.open("localhost"):
        raise SystemExit("Unable to connect to QLabs")

    if "--view" not in sys.argv:
        qlabs.destroy_all_spawned_actors()
        env = QLabsEnvironmentOutdoors(qlabs)
        env.set_time_of_day(float(os.environ.get("PHILLY_HOUR", 16.5)))
        env.set_weather_preset(env.CLEAR_SKIES)

        # nothing parked on the hero car, or between it and the camera
        hero, _yaw = hero_pose(links)
        eye = np.array(view_pose(links, "hero")[:2])
        def in_the_way(c):
            p = np.array([c["x"], c["y"]])
            seg = hero - eye
            t = np.clip((p - eye) @ seg / (seg @ seg), 0, 1)
            return (np.linalg.norm(p - hero) < 15
                    or np.linalg.norm(p - (eye + t * seg)) < 6)
        cars = [c for c in ambient_traffic.plan_cars(NAME, links, junctions)
                if not in_the_way(c)]
        campus_scene.build(qlabs, nodes, links, junctions, buildings, cars)
        print("Building landmarks...")
        by_name = {b["name"]: b for b in data["buildings"] if b.get("name")}
        shapes = landmarks.Shapes(qlabs, first_id=1_000_000)
        print(f"  {landmarks.build_all(shapes, by_name)} shapes")
        hero_car(qlabs, links)
        print(f"Placing people... {build_people(qlabs, links, junctions)}")

    place_camera(qlabs, links, view)
    qlabs.close()
    print("Done!")


if __name__ == "__main__":
    main()
