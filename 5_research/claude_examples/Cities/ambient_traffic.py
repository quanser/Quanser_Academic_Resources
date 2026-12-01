"""Parked-still QCars for ambience: a queue at each red light and a few cars
scattered along the roads, each in its lane and facing its direction of
travel.

Used by campus_scene.py; `python campus_scene.py <site> --no-cars` leaves
them out. The cars are QCar2s at scale 1, which is full size in scene
metres, with dynamics off so nothing rolls, drifts or gets shunted, and brake
lights on for the ones waiting at a light.

Placement is seeded from the site name, so a rebuild puts every car back
where it was -- a test that starts from the same scene sees the same
traffic.
"""

import math
import random
import zlib

import numpy as np

import concept_path  # noqa: F401  (puts ../Concept on the path)
from city_roads import GROUND_Z, filleted_path, point_at_distance, polyline_length, trim_polyline
import campus_roads as roads

# calibrate_qcar.py: at scale 1 the QCar2 model is already full size in
# scene metres -- 4.1 m long, 1.75 m wide. Scale 10, from the real QCar
# being 1:10, made every car about 41 m long.
CAR_SCALE = 1.0
CAR_LENGTH_M = 4.1
QUEUE_GAP_M = 1.8              # bumper to bumper, and behind the stop line
MAX_QUEUE = 2                  # cars waiting per red approach
SCATTER_EVERY_M = 120.0        # one scattered car per this much road
MAX_SCATTERED = 30
JUNCTION_CLEAR_M = 25.0        # scattered cars stay this far from a junction
CAR_SPACING_M = 12.0           # and this far from each other
FIRST_ACTOR = 100              # actor numbers from here: your own QCar keeps 0


def _lane_count(link):
    widest = max(link["edges"], key=lambda e: e["width"])
    return widest.get("lanes") or max(1, round(link["width"] / roads.lane_width(widest["highway"])))


def _lane_offsets(link, forward):
    """Lateral offsets (positive = left of the link's point order) of the
    centres of the lanes carrying traffic in `forward` direction, kerb lane
    first. None if nothing travels that way."""
    width, lanes = link["width"], _lane_count(link)
    lane = width / lanes
    if all(e.get("oneway") for e in link["edges"]):
        runs_with = roads._runs_with_travel(link)
        if runs_with is None or runs_with != forward:
            return None
        # kerb lane is on the right of travel in North America, left in the UK
        order = range(lanes) if roads.DRIVES_ON_LEFT == forward else reversed(range(lanes))
        return [width / 2 - (k + 0.5) * lane for k in order]
    per_side = max(1, lanes // 2)
    inner = lane / 2 if lanes % 2 and lanes >= 3 else 0.0
    # which side of the centre line a direction drives on
    side = 1.0 if roads.DRIVES_ON_LEFT == forward else -1.0
    kerb_first = [side * (inner + (per_side - 1 - k + 0.5) * lane) for k in range(per_side)]
    return kerb_first


def _car_at(line, station, lateral, forward, braking):
    p = np.array(point_at_distance(line, station), dtype=float)
    ahead = np.array(point_at_distance(line, min(station + 0.5, polyline_length(line))), dtype=float)
    behind = np.array(point_at_distance(line, max(station - 0.5, 0.0)), dtype=float)
    t = ahead - behind
    t /= max(np.linalg.norm(t), 1e-9)
    left = np.array([-t[1], t[0]])
    at = p + left * lateral
    heading = t if forward else -t
    return {"x": float(at[0]), "y": float(at[1]),
            "yaw": math.degrees(math.atan2(heading[1], heading[0])), "braking": braking}


def plan_cars(name, links, junctions):
    """Where every ambient car goes, as dicts of x, y, yaw and braking."""
    rng = random.Random(zlib.crc32(name.encode()))
    cars = []

    # queues at red lights
    for junction in junctions.values():
        if junction["control"] != "traffic_signals":
            continue
        for approach, *_line in roads.control_posts(junction):
            if not any(a is approach for a in junction["gives_way"]):
                continue                                  # green: nobody waiting
            outward = approach["outward_points"]
            link = approach["link"]
            # travelling toward the junction = against the outward direction
            forward = approach["which"] == "end_trim"
            offsets = _lane_offsets(link, forward)
            if not offsets:
                continue
            # the lane offsets are measured on the link's own order; the
            # outward line runs the other way from the end of a link
            flip = -1.0 if approach["which"] == "end_trim" else 1.0
            first = roads.stop_line_reach(junction, approach) + QUEUE_GAP_M + CAR_LENGTH_M / 2
            for lane_offset in offsets:
                queue = rng.randint(1, MAX_QUEUE)
                for k in range(queue):
                    station = first + k * (CAR_LENGTH_M + QUEUE_GAP_M)
                    if station > approach["reach"] - CAR_LENGTH_M:
                        break
                    cars.append(_car_at(outward, station, flip * lane_offset, False, True))

    # scattered along the roads
    candidates = []
    for link in links:
        if polyline_length(link["shape"]) < 2 * JUNCTION_CLEAR_M + CAR_LENGTH_M:
            continue
        line = filleted_path(link["shape"], roads.CORNER_RADIUS)
        clear_start = max(JUNCTION_CLEAR_M, link["start_mark_trim"] + CAR_LENGTH_M)
        clear_end = max(JUNCTION_CLEAR_M, link["end_mark_trim"] + CAR_LENGTH_M)
        usable = polyline_length(line) - clear_start - clear_end
        if usable <= 0:
            continue
        candidates.append((link, line, clear_start, usable))
    total = sum(c[3] for c in candidates)
    wanted = min(MAX_SCATTERED, int(total / SCATTER_EVERY_M))
    placed = [np.array([c["x"], c["y"]]) for c in cars]
    attempts = 0
    while wanted > 0 and candidates and attempts < wanted * 20:
        attempts += 1
        link, line, start, usable = rng.choices(candidates, weights=[c[3] for c in candidates])[0]
        forward = rng.random() < 0.5
        offsets = _lane_offsets(link, forward) or _lane_offsets(link, not forward)
        if not offsets:
            continue
        if _lane_offsets(link, forward) is None:
            forward = not forward
        car = _car_at(line, start + rng.random() * usable, rng.choice(offsets), forward, False)
        here = np.array([car["x"], car["y"]])
        if any(np.linalg.norm(here - p) < CAR_SPACING_M for p in placed):
            continue
        cars.append(car)
        placed.append(here)
        wanted -= 1
    return cars


def build_cars(qlabs, cars):
    from qvl.qcar2 import QLabsQCar2
    for i, car in enumerate(cars):
        qcar = QLabsQCar2(qlabs)
        location = [car["x"], car["y"], GROUND_Z]
        rotation = [0, 0, car["yaw"]]
        qcar.spawn_id_degrees(actorNumber=FIRST_ACTOR + i, location=location, rotation=rotation,
                              scale=[CAR_SCALE] * 3, configuration=0, waitForConfirmation=True)
        # still, and lit like the car it is: brakes on in a queue
        qcar.set_transform_and_request_state_degrees(
            location=location, rotation=rotation, enableDynamics=False, headlights=False,
            leftTurnSignal=False, rightTurnSignal=False, brakeSignal=car["braking"],
            reverseSignal=False, waitForConfirmation=True)
