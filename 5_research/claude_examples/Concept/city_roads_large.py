"""A larger version of the city_roads scene: one long avenue crossing three
cross streets, giving three signalised intersections instead of one, with
noticeably longer road segments between them.

The geometry helpers and the shared dimensions (lane widths, colours, signal
timings) are imported from city_roads.py so the two scenes stay consistent;
only the layout is defined here.
"""

import os
import time

import numpy as np

from qvl.qlabs import QuanserInteractiveLabs
from qvl.environment_outdoors import QLabsEnvironmentOutdoors
from qvl.basic_shape import QLabsBasicShape
from qvl.spline_line import QLabsSplineLine
from qvl.crosswalk import QLabsCrosswalk
from qvl.traffic_light import QLabsTrafficLight
from qvl.stop_sign import QLabsStopSign
from qvl.yield_sign import QLabsYieldSign
from qvl.roundabout_sign import QLabsRoundaboutSign
from qvl.traffic_cone import QLabsTrafficCone
from qvl.person import QLabsPerson

from city_roads import (
    ROAD_WIDTH, MINOR_WIDTH, SIDEWALK_WIDTH, BOX_HALF, GROUND_Z,
    CROSSWALK_OFFSET, STOP_LINE_OFFSET, MARK_CLEAR,
    ASPHALT, LANE_WHITE, LANE_YELLOW, GRASS, ISLAND_GREEN, ROOF_TRIM,
    GREEN_TIME, YELLOW_TIME, ALL_RED_TIME,
    SIDE_LEG_IN, SIDE_TURN_RADIUS, SIDE_LEG_OUT, SIDE_CORRIDOR_HALF,
    ROUNDABOUT_RING_WIDTH, ROUNDABOUT_RING_RADIUS, ROUNDABOUT_ISLAND_RADIUS,
    spline_segment, l_street_path,
    draw_dashed_line, draw_road_pavement, draw_sidewalk_side, draw_lane_markings,
    build_side_street, set_group_color, send_crossings,
)

# ---------------------------------------------------------------------------
# Layout
# ---------------------------------------------------------------------------

AVENUE_WEST_END = -95.0                # the avenue's west end feeds a roundabout
AVENUE_EAST_END = 90.0
INTERSECTION_XS = [-55.0, 0.0, 55.0]   # three signalised intersections along the avenue
CROSS_HALF = 38.0                      # how far each cross street runs either side

MAIN_CORRIDOR_HALF = ROAD_WIDTH / 2 + SIDEWALK_WIDTH   # road + sidewalk half width
SIDEWALK_OFFSET = ROAD_WIDTH / 2 + SIDEWALK_WIDTH / 2  # sidewalk centreline offset

# L-shaped side streets: (start point on a main road's edge, direction out of
# that road, turn direction, which sign controls it).
SIDE_STREETS = [
    ([25.0, BOX_HALF], 'N', -1, 'stop'),                        # off the avenue, north side
    ([-28.0, -BOX_HALF], 'S', -1, 'yield'),                     # off the avenue, south side
    ([INTERSECTION_XS[2] - BOX_HALF, 22.0], 'W', -1, 'stop'),   # off the east cross street
]

# Signal timing. One full cycle serves the avenue then the cross street.
CYCLE_LENGTH = 2 * (GREEN_TIME + YELLOW_TIME + ALL_RED_TIME)
WAVE_SPEED = 11.0                      # m/s the green wave is tuned for (~40 km/h)

BUILDING_PALETTE = [
    [0.75, 0.35, 0.25], [0.85, 0.78, 0.60], [0.55, 0.60, 0.65], [0.70, 0.55, 0.35],
    [0.90, 0.90, 0.85], [0.40, 0.45, 0.50], [0.55, 0.35, 0.30], [0.80, 0.80, 0.75],
]


# ---------------------------------------------------------------------------
# Splitting a road around the things that interrupt it
# ---------------------------------------------------------------------------

def surviving_segments(p0, p1, blocked, min_piece=1.5):
    """Splits the straight run p0->p1 around the `blocked` (lo, hi) intervals,
    measured as distances along the path from p0, and returns the surviving
    [start, end] point pairs. Pieces shorter than min_piece are dropped rather
    than left as stray slivers."""
    a = np.array(p0, dtype=float)
    b = np.array(p1, dtype=float)
    total = np.linalg.norm(b - a)
    direction = (b - a) / total

    pieces = []
    pos = 0.0
    for lo, hi in sorted(blocked):
        lo, hi = max(lo, 0.0), min(hi, total)
        if hi <= pos:
            continue
        if lo - pos > min_piece:
            pieces.append([(a + direction * pos).tolist(), (a + direction * lo).tolist()])
        pos = max(pos, hi)
    if total - pos > min_piece:
        pieces.append([(a + direction * pos).tolist(), b.tolist()])
    return pieces


def build_straight_road(qlabs, p0, p1, width, sidewalk_blocks, marking_blocks):
    """Draws a straight main road: continuous pavement, with sidewalks and lane
    markings split around whatever interrupts them (intersections, side
    streets). Sidewalk and marking gaps are listed separately because markings
    stop further back than sidewalks do, to leave room for the crossings."""
    road = QLabsSplineLine(qlabs)
    draw_road_pavement(road, p0, p1, width)

    walk = QLabsSplineLine(qlabs)
    for side in (SIDEWALK_OFFSET, -SIDEWALK_OFFSET):
        blocks = sidewalk_blocks(side)
        for seg_start, seg_end in surviving_segments(p0, p1, blocks):
            draw_sidewalk_side(walk, seg_start, seg_end, side)

    paint = QLabsSplineLine(qlabs)
    for seg_start, seg_end in surviving_segments(p0, p1, marking_blocks):
        draw_lane_markings(paint, seg_start, seg_end, width)


def build_avenue(qlabs):
    p0 = [AVENUE_WEST_END, 0.0]
    p1 = [AVENUE_EAST_END, 0.0]
    start_x = AVENUE_WEST_END

    def sidewalk_blocks(side):
        blocks = []
        # each intersection: sidewalk stops at the cross street's pavement edge
        for cx in INTERSECTION_XS:
            blocks.append((cx - BOX_HALF - start_x, cx + BOX_HALF - start_x))
        # the roundabout swallows the west end of both sidewalks
        ring_outer = ROUNDABOUT_RING_RADIUS + ROUNDABOUT_RING_WIDTH / 2
        blocks.append((0.0, ring_outer))
        # side streets leaving the avenue, on whichever side they leave from
        for start, out_dir, _turn, _sign in SIDE_STREETS:
            if out_dir == 'N' and side > 0:
                blocks.append((start[0] - SIDE_CORRIDOR_HALF - start_x,
                               start[0] + SIDE_CORRIDOR_HALF - start_x))
            elif out_dir == 'S' and side < 0:
                blocks.append((start[0] - SIDE_CORRIDOR_HALF - start_x,
                               start[0] + SIDE_CORRIDOR_HALF - start_x))
        return blocks

    marking_blocks = [(cx - MARK_CLEAR - start_x, cx + MARK_CLEAR - start_x)
                      for cx in INTERSECTION_XS]
    marking_blocks.append((0.0, ROUNDABOUT_RING_RADIUS + ROUNDABOUT_RING_WIDTH / 2))

    build_straight_road(qlabs, p0, p1, ROAD_WIDTH, sidewalk_blocks, marking_blocks)


def build_cross_street(qlabs, cx):
    p0 = [cx, -CROSS_HALF]
    p1 = [cx, CROSS_HALF]
    start_y = -CROSS_HALF

    def sidewalk_blocks(side):
        blocks = [(-BOX_HALF - start_y, BOX_HALF - start_y)]
        for start, out_dir, _turn, _sign in SIDE_STREETS:
            # A side street leaving this cross street's east or west edge. The
            # street runs south->north, and a positive sidewalk offset is the
            # left of that direction, i.e. the west side, so 'E' blocks the
            # negative sidewalk and 'W' the positive one.
            if out_dir == 'E' and abs(start[0] - (cx + BOX_HALF)) < 1e-6 and side < 0:
                blocks.append((start[1] - SIDE_CORRIDOR_HALF - start_y,
                               start[1] + SIDE_CORRIDOR_HALF - start_y))
            elif out_dir == 'W' and abs(start[0] - (cx - BOX_HALF)) < 1e-6 and side > 0:
                blocks.append((start[1] - SIDE_CORRIDOR_HALF - start_y,
                               start[1] + SIDE_CORRIDOR_HALF - start_y))
        return blocks

    marking_blocks = [(-MARK_CLEAR - start_y, MARK_CLEAR - start_y)]
    build_straight_road(qlabs, p0, p1, ROAD_WIDTH, sidewalk_blocks, marking_blocks)


# ---------------------------------------------------------------------------
# Intersections, side streets, roundabout
# ---------------------------------------------------------------------------

def build_intersection(qlabs, cx):
    """One signalised intersection where a cross street meets the avenue.
    Returns the handles the traffic controller needs."""
    crosswalk_z = GROUND_Z + 0.035
    cw = CROSSWALK_OFFSET + BOX_HALF

    crosswalk = QLabsCrosswalk(qlabs)
    # across the cross street, north and south of the box
    crosswalk.spawn_degrees(location=[cx, cw, crosswalk_z], rotation=[0, 0, 0],
                             scale=[1, 1, 1], configuration=0, waitForConfirmation=True)
    crosswalk.spawn_degrees(location=[cx, -cw, crosswalk_z], rotation=[0, 0, 0],
                             scale=[1, 1, 1], configuration=0, waitForConfirmation=True)
    # across the avenue, east and west of the box
    crosswalk.spawn_degrees(location=[cx + cw, 0.0, crosswalk_z], rotation=[0, 0, 90],
                             scale=[1, 1, 1], configuration=0, waitForConfirmation=True)
    crosswalk.spawn_degrees(location=[cx - cw, 0.0, crosswalk_z], rotation=[0, 0, 90],
                             scale=[1, 1, 1], configuration=0, waitForConfirmation=True)

    paint = QLabsSplineLine(qlabs)
    sl = BOX_HALF + STOP_LINE_OFFSET
    spline_segment(paint, [cx - BOX_HALF, sl], [cx + BOX_HALF, sl], 0.35, LANE_WHITE, z=GROUND_Z + 0.022)
    spline_segment(paint, [cx - BOX_HALF, -sl], [cx + BOX_HALF, -sl], 0.35, LANE_WHITE, z=GROUND_Z + 0.022)
    spline_segment(paint, [cx + sl, -BOX_HALF], [cx + sl, BOX_HALF], 0.35, LANE_WHITE, z=GROUND_Z + 0.022)
    spline_segment(paint, [cx - sl, -BOX_HALF], [cx - sl, BOX_HALF], 0.35, LANE_WHITE, z=GROUND_Z + 0.022)

    setback = BOX_HALF + 0.8
    lights = {k: QLabsTrafficLight(qlabs) for k in ('N', 'S', 'E', 'W')}
    lights['S'].spawn_degrees(location=[cx + setback, setback, GROUND_Z], rotation=[0, 0, 0],
                               scale=[1, 1, 1], waitForConfirmation=True)
    lights['N'].spawn_degrees(location=[cx - setback, -setback, GROUND_Z], rotation=[0, 0, 180],
                               scale=[1, 1, 1], waitForConfirmation=True)
    lights['W'].spawn_degrees(location=[cx - setback, setback, GROUND_Z], rotation=[0, 0, 90],
                               scale=[1, 1, 1], waitForConfirmation=True)
    lights['E'].spawn_degrees(location=[cx + setback, -setback, GROUND_Z], rotation=[0, 0, -90],
                               scale=[1, 1, 1], waitForConfirmation=True)

    edge = BOX_HALF + SIDEWALK_WIDTH / 2 + 0.3
    person_z = GROUND_Z + 1.0
    cross_street_crossings = [
        {'person': QLabsPerson(qlabs), 'a': [cx - edge, cw, person_z],
         'b': [cx + edge, cw, person_z], 'at_a': True},
        {'person': QLabsPerson(qlabs), 'a': [cx - edge, -cw, person_z],
         'b': [cx + edge, -cw, person_z], 'at_a': True},
    ]
    avenue_crossings = [
        {'person': QLabsPerson(qlabs), 'a': [cx + cw, -edge, person_z],
         'b': [cx + cw, edge, person_z], 'at_a': True},
        {'person': QLabsPerson(qlabs), 'a': [cx - cw, -edge, person_z],
         'b': [cx - cw, edge, person_z], 'at_a': True},
    ]
    for c in cross_street_crossings + avenue_crossings:
        c['person'].spawn_degrees(location=c['a'], rotation=[0, 0, 0], scale=[1, 1, 1],
                                   configuration=0, waitForConfirmation=True)

    return {
        'x': cx,
        # the avenue runs east-west, so its lights are the E/W pair
        'avenue_lights': [lights['E'], lights['W']],
        'cross_lights': [lights['N'], lights['S']],
        'avenue_crossings': avenue_crossings,
        'cross_crossings': cross_street_crossings,
        'avenue_state': None,
        'cross_state': None,
    }


def build_side_streets(qlabs):
    for start, out_dir, turn_sign, sign_kind in SIDE_STREETS:
        build_side_street(qlabs, start, out_dir, turn_sign, MINOR_WIDTH)

        # Stop/yield line and sign just outside the main road it joins.
        half_minor = MINOR_WIDTH / 2
        d = {'N': [0, 1], 'S': [0, -1], 'E': [1, 0], 'W': [-1, 0]}[out_dir]
        line_pos = [start[0] + d[0] * STOP_LINE_OFFSET, start[1] + d[1] * STOP_LINE_OFFSET]
        paint = QLabsSplineLine(qlabs)

        if out_dir in ('N', 'S'):
            a = [line_pos[0] - half_minor, line_pos[1]]
            b = [line_pos[0] + half_minor, line_pos[1]]
            sign_at = [line_pos[0] + half_minor + 0.8, line_pos[1]]
            sign_yaw = -90
        else:
            a = [line_pos[0], line_pos[1] - half_minor]
            b = [line_pos[0], line_pos[1] + half_minor]
            sign_at = [line_pos[0], line_pos[1] + half_minor + 0.8]
            sign_yaw = 180

        if sign_kind == 'stop':
            spline_segment(paint, a, b, 0.3, LANE_WHITE, z=GROUND_Z + 0.022)
            sign = QLabsStopSign(qlabs)
        else:
            draw_dashed_line(paint, a, b, dash=0.3, gap=0.2, width=0.3,
                              color=LANE_WHITE, z=GROUND_Z + 0.022)
            sign = QLabsYieldSign(qlabs)

        sign.spawn_degrees(location=[sign_at[0], sign_at[1], GROUND_Z],
                            rotation=[0, 0, sign_yaw], scale=[1, 1, 1],
                            waitForConfirmation=True)


def build_roundabout(qlabs, center_x):
    ring = QLabsSplineLine(qlabs)
    ring.spawn_degrees(location=[center_x, 0.0, GROUND_Z], rotation=[0, 0, 0],
                        scale=[1, 1, 1], configuration=1, waitForConfirmation=True)
    ring.circle_from_center(radius=ROUNDABOUT_RING_RADIUS, lineWidth=ROUNDABOUT_RING_WIDTH,
                             color=ASPHALT, numSplinePoints=24, waitForConfirmation=True)

    lane_ring = QLabsSplineLine(qlabs)
    lane_ring.spawn_degrees(location=[center_x, 0.0, GROUND_Z + 0.021], rotation=[0, 0, 0],
                             scale=[1, 1, 1], configuration=1, waitForConfirmation=True)
    lane_ring.circle_from_center(radius=ROUNDABOUT_RING_RADIUS, lineWidth=0.12,
                                  color=LANE_YELLOW, numSplinePoints=24, waitForConfirmation=True)

    island_height = 0.3
    island = QLabsBasicShape(qlabs)
    island.spawn_degrees(location=[center_x, 0.0, GROUND_Z + 0.08 + island_height / 2],
                          rotation=[0, 0, 0],
                          scale=[ROUNDABOUT_ISLAND_RADIUS * 2, ROUNDABOUT_ISLAND_RADIUS * 2,
                                 island_height],
                          configuration=island.SHAPE_CYLINDER, waitForConfirmation=True)
    island.set_material_properties(color=ISLAND_GREEN, roughness=0.9, metallic=False)

    sign = QLabsRoundaboutSign(qlabs)
    sign.spawn_degrees(
        location=[center_x + ROUNDABOUT_RING_RADIUS + ROUNDABOUT_RING_WIDTH / 2 + 1.5,
                  MAIN_CORRIDOR_HALF + 0.5, GROUND_Z],
        rotation=[0, 0, 180], scale=[1, 1, 1], waitForConfirmation=True)

    cone = QLabsTrafficCone(qlabs)
    for s in (-1.0, 1.0):
        cone.spawn_degrees(
            location=[center_x, s * (ROUNDABOUT_RING_RADIUS + ROUNDABOUT_RING_WIDTH / 2 - 0.3),
                      GROUND_Z],
            rotation=[0, 0, 0], scale=[1, 1, 1], waitForConfirmation=True)


# ---------------------------------------------------------------------------
# Buildings: candidates laid out along each frontage, then filtered so none can
# land on a road. Filtering rather than hand-placing keeps the scene safe if
# the layout constants above are retuned.
# ---------------------------------------------------------------------------

def road_corridors():
    """Every road centreline paired with the half-width it needs kept clear."""
    corridors = [([[AVENUE_WEST_END, 0.0], [AVENUE_EAST_END, 0.0]], MAIN_CORRIDOR_HALF)]
    for cx in INTERSECTION_XS:
        corridors.append(([[cx, -CROSS_HALF], [cx, CROSS_HALF]], MAIN_CORRIDOR_HALF))
    for start, out_dir, turn_sign, _sign in SIDE_STREETS:
        path = l_street_path(start, out_dir, SIDE_LEG_IN, turn_sign,
                              SIDE_TURN_RADIUS, SIDE_LEG_OUT, num=24)
        corridors.append((path, SIDE_CORRIDOR_HALF))
    return corridors


def _densify(path, step=1.0):
    pts = []
    for i in range(len(path) - 1):
        a = np.array(path[i], dtype=float)
        b = np.array(path[i + 1], dtype=float)
        length = np.linalg.norm(b - a)
        n = max(int(length / step), 1)
        for k in range(n):
            pts.append((a + (b - a) * (k / n)).tolist())
    pts.append(list(path[-1]))
    return pts


def _clears(rect, corridors, margin=0.8):
    x0, x1, y0, y1 = rect
    for path, half in corridors:
        for px, py in _densify(path):
            dx = max(x0 - px, 0.0, px - x1)
            dy = max(y0 - py, 0.0, py - y1)
            if (dx * dx + dy * dy) ** 0.5 < half + margin:
                return False
    return True


def _overlaps(rect, kept, gap=1.5):
    x0, x1, y0, y1 = rect
    for k in kept:
        if x0 - gap < k[1] and k[0] < x1 + gap and y0 - gap < k[3] and k[2] < y1 + gap:
            return True
    return False


def building_specs():
    """Lots along both sides of the avenue and both sides of each cross street,
    keeping only those that clear every road."""
    corridors = road_corridors()
    kept = []
    specs = []
    setback = 3.0
    depth = 8.0

    def consider(cx, cy, w, d):
        rect = (cx - w / 2, cx + w / 2, cy - d / 2, cy + d / 2)
        if not _clears(rect, corridors) or _overlaps(rect, kept):
            return
        kept.append(rect)
        # taller towards the middle of the corridor, lower out at the edges
        height = max(4.0, 14.0 - (abs(cx) + abs(cy)) / 9.0)
        colour = BUILDING_PALETTE[len(specs) % len(BUILDING_PALETTE)]
        specs.append((cx, cy, w, d, round(height, 1), colour))

    # Two rows of frontage either side of the avenue: a near row on the street
    # and a back row behind it, the back row offset half a lot along so the
    # blocks don't read as a grid of identical boxes.
    near_y = MAIN_CORRIDOR_HALF + setback + depth / 2
    back_y = near_y + depth + 3.0
    for row_y, x_start, width in ((near_y, 11.0, 8.0), (back_y, 17.5, 7.0)):
        x = AVENUE_WEST_END + x_start
        while x < AVENUE_EAST_END - 5.0:
            for side in (1, -1):
                consider(x, side * row_y, width, depth)
            x += 13.0

    # Frontages along each cross street, above and below the avenue blocks.
    row_x = MAIN_CORRIDOR_HALF + setback + depth / 2
    for cx in INTERSECTION_XS:
        y = 16.0
        while y < CROSS_HALF - 4.0:
            for side in (1, -1):
                for sy in (1, -1):
                    consider(cx + side * row_x, sy * y, depth, 8.0)
            y += 11.0

    return specs


def build_buildings(qlabs):
    shape = QLabsBasicShape(qlabs)
    for cx, cy, w, d, height, colour in building_specs():
        shape.spawn_degrees(location=[cx, cy, GROUND_Z + height / 2], rotation=[0, 0, 0],
                             scale=[w, d, height], configuration=shape.SHAPE_CUBE,
                             waitForConfirmation=True)
        shape.set_material_properties(color=colour, roughness=0.6, metallic=False)

        shape.spawn_degrees(location=[cx, cy, GROUND_Z + height + 0.1], rotation=[0, 0, 0],
                             scale=[w * 0.9, d * 0.9, 0.2], configuration=shape.SHAPE_CUBE,
                             waitForConfirmation=True)
        shape.set_material_properties(color=ROOF_TRIM, roughness=0.8, metallic=False)


def build_ground(qlabs):
    ground = QLabsBasicShape(qlabs)
    ground.spawn_degrees(location=[0, 0, GROUND_Z - 0.1], rotation=[0, 0, 0],
                          scale=[280, 140, 0.2], configuration=ground.SHAPE_CUBE,
                          waitForConfirmation=True)
    ground.set_material_properties(color=GRASS, roughness=0.9, metallic=False)


# ---------------------------------------------------------------------------
# Traffic control: all three intersections on one clock, offset along the
# avenue so a vehicle driving it at WAVE_SPEED meets a green at each one.
# ---------------------------------------------------------------------------

def phase_at(t):
    """(avenue colour, cross street colour) at time t within one cycle."""
    RED = QLabsTrafficLight.COLOR_RED
    YELLOW = QLabsTrafficLight.COLOR_YELLOW
    GREEN = QLabsTrafficLight.COLOR_GREEN

    if t < GREEN_TIME:
        return GREEN, RED
    t -= GREEN_TIME
    if t < YELLOW_TIME:
        return YELLOW, RED
    t -= YELLOW_TIME
    if t < ALL_RED_TIME:
        return RED, RED
    t -= ALL_RED_TIME
    if t < GREEN_TIME:
        return RED, GREEN
    t -= GREEN_TIME
    if t < YELLOW_TIME:
        return RED, YELLOW
    return RED, RED


def run_corridor_forever(intersections):
    GREEN = QLabsTrafficLight.COLOR_GREEN
    start = time.time()

    print("Traffic control running on {} intersections (green wave, {:.0f}s cycle)."
          .format(len(intersections), CYCLE_LENGTH))
    print("Press Ctrl+C to stop and leave the scene in place.")
    try:
        while True:
            now = time.time() - start
            for inter in intersections:
                offset = -inter['x'] / WAVE_SPEED
                avenue, cross = phase_at((now + offset) % CYCLE_LENGTH)

                if avenue != inter['avenue_state']:
                    set_group_color(inter['avenue_lights'], avenue)
                    inter['avenue_state'] = avenue
                    # avenue green means the cross street is stopped, so the
                    # crossings over the cross street are the safe ones
                    if avenue == GREEN:
                        send_crossings(inter['cross_crossings'])

                if cross != inter['cross_state']:
                    set_group_color(inter['cross_lights'], cross)
                    inter['cross_state'] = cross
                    if cross == GREEN:
                        send_crossings(inter['avenue_crossings'])

            time.sleep(0.2)
    except KeyboardInterrupt:
        print("\nStopping traffic control. The scene remains in QLabs.")


def main():
    os.system('cls' if os.name == 'nt' else 'clear')
    qlabs = QuanserInteractiveLabs()

    print("Connecting to QLabs...")
    if not qlabs.open("localhost"):
        print("Unable to connect to QLabs")
        return

    print("Connected")
    qlabs.destroy_all_spawned_actors()

    env = QLabsEnvironmentOutdoors(qlabs)
    env.set_time_of_day(14.0)
    env.set_weather_preset(env.CLEAR_SKIES)

    build_ground(qlabs)

    print("Building roads...")
    build_avenue(qlabs)
    for cx in INTERSECTION_XS:
        build_cross_street(qlabs, cx)
    build_side_streets(qlabs)
    build_roundabout(qlabs, AVENUE_WEST_END)

    print("Building intersections...")
    intersections = [build_intersection(qlabs, cx) for cx in INTERSECTION_XS]

    print("Building blocks...")
    build_buildings(qlabs)

    print("Scene built. Starting traffic light cycle and pedestrian crossings...")
    run_corridor_forever(intersections)

    qlabs.close()
    print('Done!')


if __name__ == "__main__":
    main()
